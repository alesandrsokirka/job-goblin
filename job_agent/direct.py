"""Apply on the employer's own site instead of LinkedIn/Indeed.

For companies found on LinkedIn/Indeed, look for the company's public job board
on Greenhouse, Lever or Ashby (documented public APIs, no sign-in, no scraping of
protected pages). When the same role is there, the app's Apply button goes to the
employer's posting, and the board joins future searches as a direct source.
"""
import logging
import re
import time

import requests

from job_agent.scrapers import ashby, greenhouse, lever

log = logging.getLogger('direct')
HEADERS = {'User-Agent': 'PersonalJobAgent/2.1'}
RECHECK_DAYS = 30
SCHEMA = '''CREATE TABLE IF NOT EXISTS employer_boards (
 company_key TEXT PRIMARY KEY, company TEXT, ats TEXT, token TEXT, checked_at REAL,
 verified INTEGER NOT NULL DEFAULT 0);'''
SUFFIXES = r'\b(inc|incorporated|llc|ltd|limited|corp|corporation|co|company|plc|gmbh|group|holdings|technologies|technology|labs|hq|usa|us)\b'
STOP = {'the', 'a', 'an', 'and', 'of', 'for', 'to', 'in', 'at', 'with', '-', 'remote', 'us', 'usa'}


def ensure(conn):
    conn.executescript(SCHEMA)
    columns = {r[1] for r in conn.execute('PRAGMA table_info(jobs)')}
    for column, kind in (('direct_url', 'TEXT'), ('direct_job_id', 'TEXT'), ('direct_checked', 'REAL')):
        if column not in columns:
            conn.execute(f'ALTER TABLE jobs ADD COLUMN {column} {kind}')
    conn.commit()


def company_key(name):
    return re.sub(r'[^a-z0-9]+', ' ', str(name or '').lower()).strip()


def slugs(name):
    base = re.sub(r'\(.*?\)|,.*$', '', str(name or '').lower())
    base = re.sub(r'&', ' and ', base)
    core = re.sub(SUFFIXES, ' ', re.sub(r'[^a-z0-9& ]+', ' ', base)).split()
    words = re.sub(r'[^a-z0-9 ]+', ' ', base).split()
    out = []
    for parts in (core, words):
        if parts:
            out += [''.join(parts), '-'.join(parts)]
    return [s for s in dict.fromkeys(out) if 2 <= len(s) <= 60]


def _exists(ats, slug, company):
    try:
        if ats == 'greenhouse':
            r = requests.get(f'https://boards-api.greenhouse.io/v1/boards/{slug}', headers=HEADERS, timeout=(5, 15))
            # The board's own name must resemble the company, to avoid slug collisions.
            return r.status_code == 200 and company_key(r.json().get('name')).replace(' ', '') in \
                (company_key(company).replace(' ', ''), slug.replace('-', ''))
        if ats == 'lever':
            r = requests.get(f'https://api.lever.co/v0/postings/{slug}', params={'mode': 'json', 'limit': 1},
                             headers=HEADERS, timeout=(5, 15))
            return r.status_code == 200 and isinstance(r.json(), list) and len(r.json()) > 0
        r = requests.get(f'https://api.ashbyhq.com/posting-api/job-board/{slug}', headers=HEADERS, timeout=(5, 15))
        return r.status_code == 200 and bool(r.json().get('jobs'))
    except (requests.RequestException, ValueError, AttributeError):
        return False


def discover(conn, company, now=None):
    """Return (ats, token) for the company's public board, cached for 30 days."""
    ensure(conn)
    now = now or time.time()
    key = company_key(company)
    if not key:
        return None
    row = conn.execute('SELECT ats, token, checked_at, verified FROM employer_boards WHERE company_key=?', (key,)).fetchone()
    if row and now - (row[2] or 0) < RECHECK_DAYS * 86400:
        return (row[0], row[1]) if row[0] else None
    found = None
    for slug in slugs(company)[:2]:
        for ats in ('greenhouse', 'ashby', 'lever'):
            if _exists(ats, slug, company):
                found = (ats, slug)
                break
        if found:
            break
    conn.execute('INSERT OR REPLACE INTO employer_boards VALUES (?,?,?,?,?,?)',
                 (key, company, found[0] if found else '', found[1] if found else '', now,
                  row[3] if row is not None and len(row) > 3 and found else 0))
    conn.commit()
    if found:
        log.info('Found %s board for %s: %s', found[0], company, found[1])
    return found


def discovered_boards(conn, limit=40):
    ensure(conn)
    return [{'ats': r[0], 'token': r[1], 'name': r[2]} for r in conn.execute(
        "SELECT ats, token, company FROM employer_boards WHERE ats!='' AND verified=1 ORDER BY checked_at DESC LIMIT ?",
        (limit,))]


def _title_tokens(title):
    words = re.sub(r'[^a-z0-9+#]+', ' ', str(title).lower()).split()
    words = ['senior' if w == 'sr' else 'junior' if w == 'jr' else w for w in words]
    return {w for w in words if w not in STOP}


def same_role(a, b):
    left, right = _title_tokens(a), _title_tokens(b)
    if not left or not right:
        return False
    return len(left & right) / len(left | right) >= 0.75


def _board_postings(ats, token, company):
    module = {'greenhouse': None, 'lever': lever, 'ashby': ashby}[ats]
    if ats == 'greenhouse':
        r = requests.get(f'https://boards-api.greenhouse.io/v1/boards/{token}/jobs', headers=HEADERS, timeout=(5, 30))
        r.raise_for_status()
        return [{'id': f'greenhouse:{token}:{j["id"]}', 'title': j.get('title') or '', 'url': j.get('absolute_url') or ''}
                for j in r.json().get('jobs', []) if j.get('id')]
    return [job for job in (module.convert(token, company, item) for item in module.fetch(token)) if job]


def link_jobs(conn, min_score, limit=15, deadline=None):
    """Find employer-site postings for the best LinkedIn/Indeed matches."""
    ensure(conn)
    rows = conn.execute('''SELECT id, title, company FROM jobs WHERE board IN ('linkedin','indeed','remotive','himalayas')
        AND score>=? AND direct_checked IS NULL AND applied=0 ORDER BY score DESC, first_seen DESC LIMIT ?''',
                        (min_score, limit)).fetchall()
    boards, linked = {}, 0
    for job_id, title, company in rows:
        if deadline and time.monotonic() >= deadline:
            break
        url, direct_id = None, None
        try:
            found = discover(conn, company)
            if found:
                if found not in boards:
                    boards[found] = _board_postings(found[0], found[1], company)
                match = next((p for p in boards[found] if same_role(title, p['title'])), None)
                if match and match['url'].startswith('https://'):
                    url, direct_id = match['url'], match['id']
                    linked += 1
                    # A matching role confirms the board belongs to this employer.
                    conn.execute('UPDATE employer_boards SET verified=1 WHERE company_key=?', (company_key(company),))
        except (requests.RequestException, ValueError, KeyError) as exc:
            log.warning('Direct link lookup failed for %s: %s', company, exc)
            continue   # retry on a later run
        conn.execute('UPDATE jobs SET direct_url=?, direct_job_id=?, direct_checked=? WHERE id=?',
                     (url, direct_id, time.time(), job_id))
        conn.commit()
    return linked
