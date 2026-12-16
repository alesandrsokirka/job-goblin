"""Local supervisor: source cooldowns, bounded self-tuning and run reviews.

Three jobs:
1. Source regulation (deterministic): a board that answers with a block or rate
   limit is paused for 2h, then 6h, then 24h, so the agent stops hammering it.
2. Run review: the local model reads run statistics and explains them in plain
   words. It may only rank adjustments that code proposed from the data; it
   cannot invent settings. Adjustments apply only when the user clicks.
3. Preference examples: the user's Saved/Applied/Dismissed decisions become
   examples in the scoring prompt.
"""
import json
import logging
import re
import statistics
import time

log = logging.getLogger('supervisor')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS source_health (
 source TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0,
 cooldown_until REAL NOT NULL DEFAULT 0, last_error TEXT, last_ok REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS supervisor_reviews (
 id INTEGER PRIMARY KEY, created_at REAL, summary TEXT, method TEXT, suggestions TEXT);
CREATE TABLE IF NOT EXISTS supervisor_overrides (
 key TEXT PRIMARY KEY, value TEXT, previous TEXT, reason TEXT, applied_at REAL);
CREATE TABLE IF NOT EXISTS supervisor_dismissed (suggestion_id TEXT PRIMARY KEY, dismissed_at REAL);
'''

HOUR = 3600
BLOCK_COOLDOWNS = (2 * HOUR, 6 * HOUR, 24 * HOUR)
OTHER_FAILURES_BEFORE_PAUSE = 3
OTHER_COOLDOWN = 2 * HOUR
DISMISS_DAYS = 7
BLOCK_PATTERN = re.compile(r'HTTP (429|403)|rate limit|verification|sign-in|captcha', re.I)
POSITIVE = ('saved', 'applying', 'applied')

# Settings the supervisor (or AI setup) may change, with hard bounds.
OVERRIDABLE = {
    'min_score': ('int', 40, 85),
    'boards.linkedin': ('bool',),
    'boards.indeed': ('bool',),
    'ollama.model': ('model',),
    'ollama.timeout': ('int', 30, 600),
    'ollama.enabled': ('bool',),
}
MODEL_NAME = re.compile(r'^[a-z0-9][a-z0-9._-]{0,60}(:[a-z0-9][a-z0-9._-]{0,40})?$')


def ensure(conn):
    conn.executescript(SCHEMA)


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


# ---------------------------------------------------------------- overrides

def _validate(key, value):
    rule = OVERRIDABLE.get(key)
    if not rule:
        raise ValueError(f'Setting {key!r} cannot be changed by the supervisor')
    if rule[0] == 'int':
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f'{key} must be a whole number')
        return max(rule[1], min(rule[2], value))
    if rule[0] == 'bool':
        if not isinstance(value, bool):
            raise ValueError(f'{key} must be true or false')
        return value
    if not isinstance(value, str) or not MODEL_NAME.match(value):
        raise ValueError('Invalid model name')
    return value


def _get(cfg, key):
    node = cfg
    for part in key.split('.'):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _set(cfg, key, value):
    parts = key.split('.')
    node = cfg
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


RETRY_BOARD_AFTER = 24 * 3600


def apply_overrides(cfg, conn):
    """Layer user-approved adjustments over config.yaml (which stays untouched)."""
    ensure(conn)
    # A job board switched off because it was blocking gets another chance after a day;
    # the usual cooldown still protects it if the block is still there.
    back = conn.execute('''DELETE FROM supervisor_overrides WHERE key LIKE 'boards.%' AND value='false'
                           AND reason LIKE '%blocked%' AND applied_at<?''', (time.time() - RETRY_BOARD_AFTER,)).rowcount
    if back:
        conn.commit()
        log.info('Switched %d blocked job board(s) back on to try again', back)
    for row in conn.execute('SELECT key,value FROM supervisor_overrides'):
        try:
            _set(cfg, row[0], _validate(row[0], json.loads(row[1])))
        except (ValueError, TypeError) as exc:
            log.warning('Ignoring invalid override %s: %s', row[0], exc)
    return cfg


def set_override(conn, cfg, key, value, reason=''):
    ensure(conn)
    value = _validate(key, value)
    existing = conn.execute('SELECT previous FROM supervisor_overrides WHERE key=?', (key,)).fetchone()
    previous = existing[0] if existing else json.dumps(_get(cfg, key))
    conn.execute('INSERT OR REPLACE INTO supervisor_overrides VALUES (?,?,?,?,?)',
                 (key, json.dumps(value), previous, reason, time.time()))
    conn.commit()
    return value


def revert_override(conn, key):
    ensure(conn)
    changed = conn.execute('DELETE FROM supervisor_overrides WHERE key=?', (key,)).rowcount
    conn.commit()
    return changed > 0


def overrides(conn):
    ensure(conn)
    return [{'key': r[0], 'value': json.loads(r[1]), 'previous': json.loads(r[2]) if r[2] else None,
             'reason': r[3], 'applied_at': r[4]}
            for r in conn.execute('SELECT key,value,previous,reason,applied_at FROM supervisor_overrides ORDER BY applied_at')]


# ---------------------------------------------------------- source cooldowns

def paused_sources(conn, now=None):
    ensure(conn)
    now = now or time.time()
    return {r[0]: r[1] for r in conn.execute(
        'SELECT source,cooldown_until FROM source_health WHERE cooldown_until>?', (now,))}


def record_failure(conn, source, error, now=None):
    ensure(conn)
    now = now or time.time()
    row = conn.execute('SELECT failures FROM source_health WHERE source=?', (source,)).fetchone()
    failures = (row[0] if row else 0) + 1
    if BLOCK_PATTERN.search(error or ''):
        until = now + BLOCK_COOLDOWNS[min(failures, len(BLOCK_COOLDOWNS)) - 1]
    elif failures >= OTHER_FAILURES_BEFORE_PAUSE:
        until = now + OTHER_COOLDOWN
    else:
        until = 0
    conn.execute('''INSERT INTO source_health(source,failures,cooldown_until,last_error,updated_at)
        VALUES (?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET failures=excluded.failures,
        cooldown_until=excluded.cooldown_until,last_error=excluded.last_error,updated_at=excluded.updated_at''',
                 (source, failures, until, (error or '')[:300], now))
    conn.commit()
    if until:
        log.info('Pausing %s until %s after %d failure(s): %s', source,
                 time.strftime('%Y-%m-%d %H:%M', time.localtime(until)), failures, error)
    return until


def record_success(conn, source, now=None):
    ensure(conn)
    now = now or time.time()
    conn.execute('''INSERT INTO source_health(source,failures,cooldown_until,last_ok,updated_at)
        VALUES (?,0,0,?,?) ON CONFLICT(source) DO UPDATE SET failures=0,cooldown_until=0,
        last_ok=excluded.last_ok,updated_at=excluded.updated_at''', (source, now, now))
    conn.commit()


def record_sources(conn, results, now=None):
    """Update health from collect_jobs results; one verdict per board."""
    verdicts = {}
    for result in results:
        source = result.get('board')
        if not source or result.get('status') == 'paused':
            continue
        current = verdicts.get(source)
        if result.get('status') == 'failed':
            verdicts[source] = ('failed', result.get('error', ''))
        elif current is None:
            verdicts[source] = ('success', '')
    for source, (status, error) in verdicts.items():
        if status == 'failed':
            record_failure(conn, source, error, now)
        else:
            record_success(conn, source, now)


def reset_source(conn, source):
    ensure(conn)
    changed = conn.execute('UPDATE source_health SET cooldown_until=0,failures=0 WHERE source=?', (source,)).rowcount
    conn.commit()
    return changed > 0


def source_health(conn, now=None):
    ensure(conn)
    now = now or time.time()
    return [{'source': r[0], 'failures': r[1], 'paused_until': r[2] if r[2] > now else None,
             'last_error': r[3], 'last_ok': r[4]}
            for r in conn.execute('SELECT source,failures,cooldown_until,last_error,last_ok FROM source_health ORDER BY source')]


# ------------------------------------------------------ preference examples

def decisions(conn):
    if not _has_table(conn, 'app_jobs'):
        return []
    return [dict(r) for r in conn.execute('''SELECT a.status, a.updated_at, j.title, j.company, j.score
        FROM app_jobs a JOIN jobs j ON j.id=a.job_id
        WHERE a.status IN ('saved','applying','applied','dismissed') ORDER BY a.updated_at DESC''')]


def feedback_examples(conn, limit=4, minimum=3):
    rows = decisions(conn)
    if len(rows) < minimum:
        return {}
    pick = lambda wanted: [{'title': r['title'], 'company': r['company']}
                           for r in rows if (r['status'] in POSITIVE) == wanted][:limit]
    examples = {'interested': pick(True), 'not_interested': pick(False)}
    return {k: v for k, v in examples.items() if v}


# --------------------------------------------------------------- run review

def _app_interval(conn):
    if not _has_table(conn, 'app_settings'):
        return None
    row = conn.execute("SELECT value FROM app_settings WHERE key='interval'").fetchone()
    return int(row[0]) if row else 60


def gather_stats(conn, cfg, info):
    runs = []
    for row in conn.execute("SELECT status,summary FROM runs WHERE status!='running' ORDER BY id DESC LIMIT 8"):
        try:
            summary = json.loads(row[1] or '{}')
        except ValueError:
            summary = {}
        runs.append({'status': row[0], **{k: summary.get(k, 0) for k in ('new_jobs', 'processed', 'matched')}})
    rows = decisions(conn)
    min_score = cfg.get('min_score', 55)
    dismissed = [r['score'] for r in rows if r['status'] == 'dismissed' and r['score'] is not None]
    return {
        'this_run': {k: info.get(k) for k in ('status', 'collected', 'new_jobs', 'processed', 'matched',
                                              'queued', 'letters', 'scoring', 'elapsed_seconds')},
        'errors': [str(e)[:160] for e in info.get('errors', [])][:6],
        'recent_runs': runs,
        'sources': [{k: s[k] for k in ('source', 'failures', 'paused_until')} for s in source_health(conn)],
        'decisions': {'positive': sum(r['status'] in POSITIVE for r in rows),
                      'dismissed': len(dismissed),
                      'dismissed_median_score': statistics.median(dismissed) if dismissed else None},
        'settings': {'min_score': min_score, 'interval_minutes': _app_interval(conn),
                     'model': cfg.get('ollama', {}).get('model'),
                     'ollama_enabled': cfg.get('ollama', {}).get('enabled', True)},
    }


def candidate_suggestions(stats):
    """Data-driven, bounded adjustments. The model may rank these, never add to them."""
    out = []
    settings, d = stats['settings'], stats['decisions']
    min_score = settings['min_score']
    total = d['positive'] + d['dismissed']
    if total >= 6 and d['dismissed'] / total >= 0.6 and (d['dismissed_median_score'] or 0) >= min_score and min_score < 85:
        value = min(85, min_score + 5)
        out.append({'id': f'min_score:{value}', 'kind': 'setting', 'key': 'min_score', 'value': value,
                    'title': f'Raise match threshold to {value}',
                    'why': f"You dismissed {d['dismissed']} of {total} reviewed matches."})
    completed = [r for r in stats['recent_runs'] if r['status'] in ('success', 'degraded')][:6]
    if (len(completed) >= 4 and sum(r['processed'] or 0 for r in completed) >= 15
            and not any(r['matched'] for r in completed) and min_score > 45):
        value = max(45, min_score - 5)
        out.append({'id': f'min_score:{value}', 'kind': 'setting', 'key': 'min_score', 'value': value,
                    'title': f'Lower match threshold to {value}',
                    'why': f'The last {len(completed)} searches evaluated jobs but none passed {min_score}.'})
    interval = settings['interval_minutes']
    recent = stats['recent_runs'][:6]
    if interval and interval < 120 and len(recent) >= 6 and not any(r['new_jobs'] for r in recent):
        out.append({'id': 'interval:120', 'kind': 'interval', 'key': 'interval', 'value': 120,
                    'title': 'Search every 2 hours instead',
                    'why': 'The last 6 searches found no new postings; fewer requests also reduce blocking.'})
    for source in stats['sources']:
        board = source['source']
        if board in ('linkedin', 'indeed') and source['failures'] >= 4:
            out.append({'id': f'board:{board}:off', 'kind': 'setting', 'key': f'boards.{board}', 'value': False,
                        'title': f'Turn off {board.title()} for now',
                        'why': f"{board.title()} has blocked {source['failures']} searches in a row."})
    if stats['this_run'].get('scoring') == 'keywords' and settings['ollama_enabled']:
        out.append({'id': 'notice:ollama', 'kind': 'notice', 'title': 'Local AI was not reachable',
                    'why': 'Scoring fell back to keywords. Open "AI setup" to check or install a model.'})
    return out


def _plain_summary(stats):
    run = stats['this_run']
    paused = [s['source'] for s in stats['sources'] if s['paused_until'] and ':' not in s['source']]
    paused += ['some employer boards'] * any(s['paused_until'] and ':' in s['source'] for s in stats['sources'])
    parts = [f"This search found {run.get('new_jobs') or 0} new postings; {run.get('matched') or 0} match your profile"
             + (f" and {run['letters']} have notes ready." if run.get('letters') else '.')]
    if paused:
        names = {'linkedin': 'LinkedIn', 'indeed': 'Indeed'}
        parts.append(' and '.join(names.get(p, p) for p in paused)
                     + ' blocked automated searches, so the agent paused them for a while; other sources keep working.')
    elif stats['errors']:
        parts.append(f"{len(stats['errors'])} source issue(s) were reported.")
    else:
        parts.append('All sources responded normally.')
    return ' '.join(parts)


def review(conn, cfg, info, brain=None):
    """Store a review of this run; never raises into the pipeline."""
    ensure(conn)
    try:
        stats = gather_stats(conn, cfg, info)
        candidates = candidate_suggestions(stats)
        summary, method, ordered = _plain_summary(stats), 'rules', candidates
        if brain is not None and getattr(brain, 'online', False):
            prompt = (
                'You supervise a local job-search agent. The user already sees these facts: "'
                + summary + '"\nBelow are run statistics and candidate adjustments computed by code. '
                'Write ONE short, friendly sentence of advice for a non-technical user: what, if '
                'anything, they should do next (for example review new matches, or nothing because '
                'blocked sites retry automatically). Do not repeat the facts and do not use numbers. '
                'Then choose which candidate ids are worth showing, most important first. You cannot '
                'invent adjustments. Reply ONLY with JSON: {"advice": "...", "show": ["candidate id", ...]}\n'
                'STATISTICS:\n' + json.dumps(stats, ensure_ascii=False) +
                '\nCANDIDATES:\n' + json.dumps([{k: c[k] for k in ('id', 'title', 'why')} for c in candidates],
                                               ensure_ascii=False))
            try:
                data = brain.generate_json(prompt)
                text = data.get('advice') if isinstance(data, dict) else None
                show = data.get('show', []) if isinstance(data, dict) else []
                # Facts always come from code; advice containing numbers is discarded.
                if (isinstance(text, str) and 10 <= len(text.strip()) <= 300 and isinstance(show, list)
                        and not re.search(r'\d', text)):
                    by_id = {c['id']: c for c in candidates}
                    ranked = [by_id[i] for i in show if isinstance(i, str) and i in by_id]
                    # Notices about broken components are always shown.
                    ordered = ranked + [c for c in candidates if c['kind'] == 'notice' and c not in ranked]
                    summary, method = summary + ' ' + text.strip(), 'ai'
            except Exception as exc:  # the review is advisory; keep the rule-based result
                log.warning('AI review unavailable: %s', exc)
        conn.execute('INSERT INTO supervisor_reviews(created_at,summary,method,suggestions) VALUES (?,?,?,?)',
                     (time.time(), summary, method, json.dumps(ordered, ensure_ascii=False)))
        conn.execute('DELETE FROM supervisor_reviews WHERE id NOT IN (SELECT id FROM supervisor_reviews ORDER BY id DESC LIMIT 50)')
        conn.commit()
        return {'summary': summary, 'method': method, 'suggestions': ordered}
    except Exception:
        log.exception('Supervisor review failed')
        return None


def latest_review(conn):
    ensure(conn)
    row = conn.execute('SELECT created_at,summary,method,suggestions FROM supervisor_reviews ORDER BY id DESC LIMIT 1').fetchone()
    if not row:
        return None
    return {'created_at': row[0], 'summary': row[1], 'method': row[2], 'suggestions': json.loads(row[3] or '[]')}


def _is_current(suggestion, cfg, interval):
    if suggestion['kind'] == 'interval':
        return interval == suggestion['value']
    if suggestion['kind'] == 'setting':
        return _get(cfg, suggestion['key']) == suggestion['value']
    return False


def visible_suggestions(conn, cfg, interval, now=None):
    latest = latest_review(conn)
    if not latest:
        return []
    now = now or time.time()
    dismissed = {r[0] for r in conn.execute('SELECT suggestion_id FROM supervisor_dismissed WHERE dismissed_at>?',
                                            (now - DISMISS_DAYS * 86400,))}
    return [s for s in latest['suggestions'] if s['id'] not in dismissed and not _is_current(s, cfg, interval)]


def find_suggestion(conn, suggestion_id):
    latest = latest_review(conn) or {'suggestions': []}
    for suggestion in latest['suggestions']:
        if suggestion['id'] == suggestion_id:
            return suggestion
    raise ValueError('This suggestion is no longer available')


def dismiss(conn, suggestion_id):
    ensure(conn)
    conn.execute('INSERT OR REPLACE INTO supervisor_dismissed VALUES (?,?)', (suggestion_id, time.time()))
    conn.commit()


def panel(conn, cfg, interval):
    latest = latest_review(conn)
    return {'summary': latest['summary'] if latest else '', 'method': latest['method'] if latest else '',
            'reviewed_at': latest['created_at'] if latest else None,
            'suggestions': visible_suggestions(conn, cfg, interval),
            'overrides': overrides(conn), 'sources': source_health(conn)}
