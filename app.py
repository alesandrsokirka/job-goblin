"""Local Job Agent app; launch with the project's Python environment."""
import argparse
import base64
import contextlib
import copy
import hashlib
import datetime as dt
import json
import logging
import os
import re
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote_plus, urlsplit

import yaml

import main as pipeline
from job_agent import __version__, addlink, ai_setup, apply_window, db, direct, letters, onboarding, salary, supervisor, window
from job_agent.brain import Brain, flourish_ok, mostly_from
from job_agent.notes import ai_story_ids, compose_note
from job_agent.remote import MODE_NAMES, clean_modes, mode_allowed, work_mode, work_modes

ROOT = Path(__file__).resolve().parent
STATES = {'new', 'saved', 'applying', 'applied', 'dismissed'}
SCHEMA = '''CREATE TABLE IF NOT EXISTS application_answers (
 question TEXT PRIMARY KEY, label TEXT, answer TEXT NOT NULL, updated_at REAL);
CREATE TABLE IF NOT EXISTS app_jobs (
 job_id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'new', note TEXT,
 style TEXT DEFAULT 'witty', variant INTEGER DEFAULT 0, updated_at REAL,
 applied_at REAL, opened_at REAL);
CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT);'''


STAGES = {'': 'Waiting for a reply', 'replied': 'They replied', 'interview': 'Interview', 'offer': 'Offer', 'rejected': 'Not this time'}
FOLLOW_UP_DAYS = 7


def connection():
    c = db.connect()
    c.executescript(SCHEMA)
    columns = {r[1] for r in c.execute('PRAGMA table_info(app_jobs)')}
    for name, kind in (('stage', "TEXT DEFAULT ''"), ('stage_at', 'REAL'), ('followup_at', 'REAL'), ('prep', 'TEXT')):
        if name not in columns:   # what happened after applying
            c.execute(f'ALTER TABLE app_jobs ADD COLUMN {name} {kind}')
    direct.ensure(c)
    return c


def follow_up_due(job, now=None):
    """Applied a week ago (or followed up a week ago) and still no reply."""
    if job.get('status') != 'applied' or job.get('stage') or not job.get('applied_at'):
        return False
    return (now or time.time()) - max(job['applied_at'], job.get('followup_at') or 0) >= FOLLOW_UP_DAYS * 86400


def tracker_stats(jobs, now=None):
    """Plain numbers about applications sent: replies, interviews, offers, follow-ups waiting."""
    now = now or time.time()
    applied = [j for j in jobs if j.get('status') == 'applied']
    count = lambda *stages: sum(1 for j in applied if (j.get('stage') or '') in stages)
    answered = count('replied', 'interview', 'offer', 'rejected')
    return {'applied': len(applied), 'this_week': sum(1 for j in applied if (j.get('applied_at') or 0) > now - 7 * 86400),
            'waiting': count(''), 'answered': answered, 'interviews': count('interview', 'offer'), 'offers': count('offer'),
            'rejected': count('rejected'), 'reply_rate': round(100 * answered / len(applied)) if applied else 0,
            'follow_ups': sum(1 for j in applied if follow_up_due(j, now))}


def follow_up_text(job, profile):
    """A short, honest check-in in the person's own voice. Nothing here is invented."""
    when = time.strftime('%B %d', time.localtime(job.get('applied_at') or time.time())).replace(' 0', ' ')
    name = str(profile.get('preferred_name') or profile.get('name') or '').strip()
    return (f"Hello {job.get('company') or 'there'} team,\n\n"
            f"I applied for the {job.get('title') or 'open'} role on {when} and wanted to check in. "
            f"I'm still very interested and glad to share anything that would help with your decision.\n\n"
            f"Thank you for your time,\n{name}").strip()


def interview_prep(job, profile, brain=None):
    """Likely interview questions, each tied to one of the person's verified stories.

    The model proposes questions and picks a story for each; the story text itself is never rewritten.
    """
    stories = [s for s in profile.get('cover_letter_stories') or [] if s.get('id') and s.get('body')]
    if not stories:
        return []
    by_id = {s['id']: s for s in stories}
    text = (str(job.get('title') or '') + ' ' + str(job.get('description') or '')).lower()
    ranked = sorted(stories, key=lambda s: -sum(1 for k in s.get('keywords') or [] if str(k).lower() in text))
    picks = []
    if brain is not None and getattr(brain, 'online', False):
        catalog = [{'id': s['id'], 'story': s['body'][:500]} for s in stories]
        prompt = ("List the six interview questions this employer is most likely to ask for this job: a mix of technical "
                  "questions about the main tools and duties in the posting and behavioral questions. For each, pick the ONE "
                  "verified candidate story that best supports an answer, and give a short 'angle' (max 25 words) saying which "
                  "part of that story to emphasize. Use only facts from the stories and the posting; add no numbers or tools. "
                  'Reply ONLY with JSON: {"questions": [{"question": "...", "story_id": "...", "angle": "..."}]}\n'
                  "VERIFIED STORIES: " + json.dumps(catalog, ensure_ascii=False) + "\n" + brain._posting(job))
        try:
            data = brain.generate_json(prompt, max_tokens=900)
            facts = ' '.join(s['body'] for s in stories)
            for item in (data.get('questions') if isinstance(data, dict) else None) or []:
                question = str((item or {}).get('question') or '').strip()
                story = by_id.get(str(item.get('story_id') or ''))
                if not question or len(question) > 240 or not story:
                    continue
                angle = str(item.get('angle') or '').strip()
                if not flourish_ok(angle, facts, text, [str(job.get('company') or '')], 220) \
                        or not mostly_from(angle, story['body'] + ' ' + ' '.join(map(str, story.get('keywords') or []))):
                    angle = ''   # the question is still useful; the unverified hint is not
                picks.append({'question': question, 'story_id': story['id'], 'angle': angle})
        except Exception as exc:
            logging.getLogger('app').warning('Interview prep by AI failed: %s', exc)
    if not picks:   # no AI: standard questions matched to the most relevant stories
        standard = ['Walk me through a project you are proud of and your part in it.',
                    'Tell me about a time data quality or a failing process caused a problem. What did you do?',
                    'How do you decide what to automate and what a person should still check?',
                    f"Why are you interested in the {job.get('title') or 'role'} position at {job.get('company') or 'our company'}?"]
        picks = [{'question': q, 'story_id': ranked[i % len(ranked)]['id'], 'angle': ''} for i, q in enumerate(standard)]
    return [{**x, 'story': by_id[x['story_id']]['body'].strip(), 'url': by_id[x['story_id']].get('url', '')} for x in picks[:6]]


def load_config(c=None):
    """config.yaml plus the adjustments the user approved in the app."""
    cfg = pipeline.load_yaml('config.yaml')
    if c is not None:
        return supervisor.apply_overrides(cfg, c)
    with contextlib.closing(connection()) as conn:
        return supervisor.apply_overrides(cfg, conn)


def backup_and_write(path, text):
    if path.exists():
        stamp = time.strftime('%Y%m%d-%H%M%S')
        (path.parent / 'backups').mkdir(exist_ok=True)
        (path.parent / 'backups' / f'{path.stem}-{stamp}{path.suffix}').write_bytes(path.read_bytes())
    temp = path.with_suffix(path.suffix + '.tmp')
    temp.write_text(text, encoding='utf-8')
    temp.replace(path)


def safe_url(url):
    try:
        p = urlsplit(url or '')
        return bool(p.scheme in ('http', 'https') and p.hostname and not p.username and not p.password)
    except ValueError:
        return False


def resume_file(profile):
    """The résumé file to attach (PDF preferred, then Word), or None."""
    paths = [Path(p) for p in (profile.get('resume_sources') or {}).values() if p]
    usable = [p for p in paths if p.is_file() and p.suffix.lower() in ('.pdf', '.docx')]
    return str(sorted(usable, key=lambda p: p.suffix.lower() != '.pdf')[0]) if usable else None


STANDARD_QUESTIONS = {
    'work_authorized': 'Are you legally authorized to work in the United States? (Yes/No)',
    'needs_sponsorship': 'Will you now or in the future require visa sponsorship? (Yes/No)',
    'salary': 'Your salary expectation (e.g. $120,000)',
}


def load_standard(c):
    return {r[0][4:]: r[1] for r in c.execute("SELECT key, value FROM app_settings WHERE key LIKE 'std.%'") if r[1]}


def employer_key(name):
    """'Acme, Inc.' and 'Acme' are the same employer."""
    return (direct.slugs(name) or [direct.company_key(name)])[0]


def learned_standard(question, answer):
    """(key, value) when a form answer settles a standard question: Yes/No on authorization or sponsorship."""
    answer = str(answer or '').strip()
    for key, pattern in apply_window.STANDARD:
        if pattern.search(question or ''):
            if key == 'salary':
                return (key, answer[:200]) if re.search(r'\d', answer) and len(answer) <= 60 else None
            word = re.match(r'(yes|no)\b', answer, re.I)
            return (key, word.group(1).capitalize()) if word else None
    return None


def code_build():
    """Fingerprint of the app's code, so a newer copy can replace an older running one."""
    files = [ROOT / 'app.py', *sorted((ROOT / 'job_agent').rglob('*.py')), *sorted((ROOT / 'web').glob('*'))]
    stamp = ';'.join(f'{f.name}:{f.stat().st_mtime_ns}:{f.stat().st_size}' for f in files if f.is_file())
    return hashlib.sha1(stamp.encode()).hexdigest()[:12]


BUILD = code_build()

def project_stories(profile):
    """Cover-note stories, with one written from each linked project that has no story yet.

    Stories written by hand (or by setup) stay as they are; stories made here follow their project.
    """
    projects = profile.get('projects') or []
    by_url = {str(x.get('url') or '').rstrip('/'): x for x in projects if x.get('url')}
    kept = [s for s in profile.get('cover_letter_stories') or []
            if not s.get('from_project') or str(s.get('url') or '').rstrip('/') in by_url]
    covered = {str(s.get('url') or '').rstrip('/') for s in kept if not s.get('from_project')}
    kept = [s for s in kept if not s.get('from_project')]
    skills = [re.sub(r'\s*\(.*?\)', '', str(k)) for k in profile.get('skills') or []]
    for url, project in by_url.items():
        if url in covered:
            continue
        facts = ' '.join(project['highlights'])
        keywords = [k for k in skills if k and k.lower() in facts.lower()]
        keywords += [w for w in re.findall(r'[a-z][a-z0-9+#-]{3,}', (project['name'] + ' ' + facts).lower())][:12]
        kept.append({'id': 'p-' + re.sub(r'[^a-z0-9]+', '-', project['name'].lower()).strip('-')[:40],
                     'from_project': True, 'keywords': list(dict.fromkeys(keywords))[:15],
                     'body': f"My {project['name']} project: " + ' '.join(
                         h if h.endswith(('.', '!', '?')) else h + '.' for h in project['highlights']),
                     'url': project['url']})
    return kept


def applied_roles(c):
    """Roles already applied to: [(company_key, title, applied_at, job_id)]."""
    return [(employer_key(r[1]), r[2], r[3], r[0]) for r in c.execute(
        '''SELECT j.id, j.company, j.title, COALESCE(a.applied_at, j.first_seen) FROM jobs j
           LEFT JOIN app_jobs a ON a.job_id=j.id WHERE a.status='applied' OR j.applied=1''')]


def applied_before(job, roles):
    """The earlier application to the same role at the same company (any job board), or None."""
    key = employer_key(job.get('company'))
    for company, title, when, job_id in roles:
        if job_id != job.get('id') and company == key and direct.same_role(job.get('title') or '', title or ''):
            return {'id': job_id, 'title': title, 'date': time.strftime('%b %d, %Y', time.localtime(when or 0))}
    return None


def apply_readiness(profile, ai_online=None):
    """What applications still need. 'missing' blocks applying; 'warnings' don't."""
    missing = []
    standard = profile.get('standard_answers') or {}
    for key, question in STANDARD_QUESTIONS.items():
        if not str(standard.get(key) or '').strip():
            missing.append('Answer: ' + question.split(' (')[0])
    if not resume_file(profile):
        missing.append('Your résumé file (PDF or Word): employers need it, and the AI reads it to answer form questions')
    for key, text in (('name', 'Your full name'), ('email', 'Your email'), ('phone', 'Your phone number'),
                      ('location', 'Your city and state')):
        if not str(profile.get(key) or '').strip():
            missing.append(text)
    warnings = []
    if not profile.get('cover_letter_stories'):
        warnings.append('No achievement stories yet, so there is no cover note to attach')
    if not str(profile.get('linkedin') or '').strip():
        warnings.append('No LinkedIn link; many forms ask for one')
    if ai_online is False:
        warnings.append('The local AI is not running, so only standard fields will be filled (see AI setup)')
    return {'ready': not missing, 'missing': missing, 'warnings': warnings}


class AppState:
    def __init__(self):
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.last_heartbeat = 0
        self.started = time.time()
        self.process = None
        self.enabled = True
        self.interval = 60
        self.next_search = time.time()
        self.last_started = 0
        self.message = 'Ready to search'
        self.stopping = False
        self.quiet = False
        self.resume_text = ''
        url = pipeline.load_yaml('config.yaml').get('ollama', {}).get('url', 'http://localhost:11434')
        self.ai_job = ai_setup.SetupJob(url, self.ai_configured)
        self.applier = apply_window.ApplyWindow(self.application_submitted, self.remembered_answers,
                                                self.form_brain, self.form_facts, self.remember_answers)
        with contextlib.closing(connection()) as c:
            row = c.execute("SELECT value FROM app_settings WHERE key='interval'").fetchone()
            if row:
                self.interval = max(30, min(240, int(row[0])))

    def ai_configured(self, model, timeout):
        with contextlib.closing(connection()) as c:
            cfg = load_config(c)
            supervisor.set_override(c, cfg, 'ollama.model', model, 'AI setup')
            supervisor.set_override(c, cfg, 'ollama.timeout', timeout, 'measured on this PC')
            supervisor.set_override(c, cfg, 'ollama.enabled', True, 'AI setup')

    def ready(self):
        return onboarding.profile_ready(pipeline.load_yaml('profile.yaml'))

    def heartbeat(self):
        with self.lock:
            self.last_heartbeat = time.time()

    def start_search(self, manual=False):
        with self.lock:
            if self.process and self.process.poll() is None:
                return {'started': False, 'message': 'A search is already running.'}
            if not self.ready():
                return {'started': False, 'message': 'Finish setup first: add your details and resume.'}
            if manual and time.time() - self.last_started < 120:
                return {'started': False, 'message': 'Please allow two minutes between searches.'}
            self.last_started = time.time()
            self.next_search = time.time() + self.interval * 60
            (ROOT / 'logs').mkdir(exist_ok=True)
            with (ROOT / 'logs' / 'app-search.log').open('a', encoding='utf-8') as log:
                self.process = subprocess.Popen([sys.executable, str(ROOT / 'main.py'), '--no-browser'],
                    cwd=ROOT, stdout=log, stderr=log,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.message = 'Searching employer feeds and job boards…'
            return {'started': True, 'message': self.message}

    def tick(self):
        with self.lock:
            if self.process and self.process.poll() is not None:
                self.message = 'Search finished. Your inbox is up to date.' if self.process.returncode == 0 else 'Search ended with an issue. Check source status.'
                self.process = None
            active = time.time() - self.last_heartbeat < 90
            if self.enabled and active and time.time() >= self.next_search and not self.process and self.ready():
                self.start_search()
            if not active and self.process:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                self.process = None
                self.message = 'Search stopped because the app was closed. Saved jobs are retained.'

    def stop(self):
        self.applier.close()
        with self.lock:
            self.stopping = True
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()

    def snapshot(self):
        profile = pipeline.load_yaml('profile.yaml')
        with contextlib.closing(connection()) as c:
            cfg = load_config(c)
            panel = supervisor.panel(c, cfg, self.interval)
            creator = (cfg.get('agent') or {}).get('creator')
            stats = db.agent_stats(c, cfg.get('min_score', 55))
            standard = load_standard(c)
            modes, home = work_modes(cfg, profile, c, default=None if (profile.get('requirements') or {}).get('work_modes') else ['remote']), str(profile.get('location') or '')
            rows = c.execute('''SELECT j.*, a.status AS app_status,a.note AS app_note,a.style,
                a.variant,a.applied_at,a.opened_at,a.stage,a.stage_at,a.followup_at,a.prep FROM jobs j LEFT JOIN app_jobs a ON a.job_id=j.id
                WHERE j.board!='sample' AND (j.score>=? OR j.added_by_user=1)
                ORDER BY j.added_by_user=1 AND j.score IS NULL DESC, j.score DESC, j.first_seen DESC''',
                (cfg.get('min_score', 55),)).fetchall()
            jobs = []
            for row in rows:
                j = dict(row)
                mine = bool(j.get('added_by_user'))   # pasted by the person: their call, not the filters'
                if not mine and not mode_allowed(j, modes, home):
                    continue
                j['work_mode'] = MODE_NAMES[work_mode(j)]
                j['status'] = j.pop('app_status') or ('applied' if j['applied'] else 'new')
                j['stage'] = j.get('stage') or ''
                j['follow_up_due'] = follow_up_due(j)
                try:
                    j['prep'] = json.loads(j['prep']) if j.get('prep') else None
                except ValueError:
                    j['prep'] = None
                if not mine and j['status'] == 'new' and (j.get('first_seen') or 0) < time.time() - 45 * 86400:
                    continue
                untouched = j['app_note'] is None
                j['note'] = j.pop('app_note') if not untouched else (
                    compose_note(j, profile, creator=creator, stats=stats, flourish=j.get('flourish')) if profile.get('cover_letter_stories') else '')
                j.pop('app_note', None)
                # Label only the untouched draft; edited or regenerated notes are the user's.
                j['story_by_ai'] = untouched and bool(ai_story_ids(j, profile))
                j['style'] = j.get('style') or 'witty'
                j['variant'] = j.get('variant') or 0
                pay = salary.parse(j.get('description'))
                j['salary_min'], j['salary_max'] = (pay['min'], pay['max']) if pay else (None, None)
                j['salary'] = pay['label'] if pay else ''
                j['url'] = j['url'] if safe_url(j['url']) else ''
                # Employer pages are authoritative; prefer the employer's own posting.
                j['direct'] = bool(j.get('direct_url') and safe_url(j['direct_url']))
                j['apply_url'] = j['direct_url'] if j['direct'] else j['url']
                jobs.append(j)
            # The same role found on LinkedIn/Indeed and on the employer's board: keep the employer's copy.
            present = {j['id'] for j in jobs}
            jobs = [j for j in jobs if not (j['status'] == 'new' and j.get('direct_job_id') in present)]
            # The same role at the same company you already applied to: hide new copies, flag the rest.
            roles = applied_roles(c)
            for j in jobs:
                j['applied_before'] = applied_before(j, roles) if j['status'] != 'applied' else None
            jobs = [j for j in jobs if not (j['status'] == 'new' and j['applied_before'] and not j.get('added_by_user'))]
            queued = db.pending_count(c)
        summary = {}
        try:
            summary = json.loads((ROOT / 'output' / 'last-run.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
        running = bool(self.process and self.process.poll() is None)
        return {'jobs': jobs, 'search': {'running': running, 'enabled': self.enabled,
                'interval': self.interval, 'next_search': self.next_search, 'message': self.message,
                'summary': summary, 'queued': queued},
                'profile': {'name': profile.get('name'), 'location': profile.get('location'),
                'email': profile.get('email', ''), 'pronouns': profile.get('pronouns', 'they'),
                'remote': modes == ['remote'], 'work_modes': modes,
                'minimum_salary': profile.get('requirements', {}).get('minimum_salary', ''),
                'model': cfg.get('ollama', {}).get('model'), 'titles': profile.get('target_titles', []),
                'projects': [{k: x.get(k) for k in ('name', 'url', 'highlights')} for x in profile.get('projects') or []]},
                'setup_needed': not onboarding.profile_ready(profile),
                'version': __version__, 'build': BUILD,
                'supervisor': panel,
                'applying': self.applier.snapshot(), 'tracker': tracker_stats(jobs),
                'apply_ready': apply_readiness({**profile, 'standard_answers': standard}),
                'ai': {'model': cfg.get('ollama', {}).get('model'),
                       'enabled': cfg.get('ollama', {}).get('enabled', True), 'job': self.ai_job.snapshot()}}

    def open_job(self, data):
        """Open an employer page in the default browser; only URLs of saved jobs."""
        with contextlib.closing(connection()) as c:
            row = c.execute('SELECT id,url,direct_url,title,company FROM jobs WHERE id=?', (data.get('id'),)).fetchone()
        if row and data.get('find'):
            # Search for the role on the employer's own careers pages (outside LinkedIn/Indeed).
            query = f'"{row["company"]}" "{row["title"]}" careers apply -site:linkedin.com -site:indeed.com'
            window.open_external('https://duckduckgo.com/?q=' + quote_plus(query))
            return {'ok': True}
        target = row and (row['direct_url'] if data.get('mark') and safe_url(row['direct_url']) else row['url'])
        if not row or not safe_url(target):
            raise ValueError('This posting has no valid link')
        window.open_external(target)
        if data.get('mark'):
            self.update_job({'id': row['id'], 'opened': True})
        return {'ok': True}

    def application_submitted(self, job_id, answers=None):
        """The employer's page confirmed the application; remember the final answers."""
        self.update_job({'id': job_id, 'status': 'applied'})
        self.remember_answers(answers)

    def remember_answers(self, answers):
        with contextlib.closing(connection()) as c:
            for question, answer in (answers or {}).items():
                if question and str(answer).strip():
                    c.execute('INSERT OR REPLACE INTO application_answers VALUES (?,?,?,?)',
                              (question, question, str(answer).strip()[:1500], time.time()))
                    learned = learned_standard(question, answer)
                    if learned:   # answered in a form: the next form gets it automatically
                        c.execute("INSERT OR REPLACE INTO app_settings VALUES (?,?)", ('std.' + learned[0], learned[1]))
            c.commit()

    def answers_action(self, data):
        """View, edit or forget the answers remembered from application forms."""
        with contextlib.closing(connection()) as c:
            if data.get('action') == 'delete':
                c.execute('DELETE FROM application_answers WHERE question=?', (data.get('question'),))
            elif data.get('action') == 'standard':
                key, value = data.get('key'), str(data.get('answer') or '').strip()
                if key not in STANDARD_QUESTIONS or len(value) > 200:
                    raise ValueError('Unknown question')
                if key != 'salary' and value not in ('Yes', 'No', ''):
                    raise ValueError('Answer Yes or No')
                c.execute("INSERT OR REPLACE INTO app_settings VALUES (?,?)", ('std.' + key, value))
            elif data.get('action') == 'save':
                answer = str(data.get('answer') or '').strip()
                if not answer or len(answer) > 1500:
                    raise ValueError('Answer must be 1-1500 characters')
                c.execute('UPDATE application_answers SET answer=?, updated_at=? WHERE question=?',
                          (answer, time.time(), data.get('question')))
            c.commit()
            return {'answers': [{'question': r[0], 'answer': r[1]} for r in c.execute(
                'SELECT question, answer FROM application_answers ORDER BY question')],
                    'standard': [{'key': k, 'question': q, 'answer': load_standard(c).get(k, '')}
                                 for k, q in STANDARD_QUESTIONS.items()]}

    def remembered_answers(self):
        with contextlib.closing(connection()) as c:
            return {r[0]: r[1] for r in c.execute(
                'SELECT question, answer FROM application_answers ORDER BY updated_at DESC LIMIT 300')}

    def form_brain(self):
        """The local model for answering form questions, or None when AI is off/unavailable."""
        with contextlib.closing(connection()) as c:
            cfg = load_config(c)
        if not cfg.get('apply_ai', True):
            return None
        brain = Brain(cfg, pipeline.load_yaml('profile.yaml'))
        return brain if brain.online else None

    def form_facts(self, item):
        """Everything the AI may use: profile, résumé text, and earlier answers."""
        profile = {k: v for k, v in item['profile'].items() if k not in ('resume_sources', 'resume_text')}
        resume = ''
        path = item['files'].get('resume')
        if path:
            try:
                resume = onboarding.extract_text(Path(path).name, Path(path).read_bytes())
            except Exception:
                resume = ''
        earlier = self.remembered_answers()
        # The uploaded résumé is the main source; the profile adds the details drafted from it.
        return (('RESUME TEXT:\n' + resume[:5000] + '\n' if resume else '') +
                'PROFILE:\n' + yaml.safe_dump(profile, sort_keys=False, allow_unicode=True)[:4000] +
                ('\nANSWERS THE CANDIDATE GAVE ON EARLIER APPLICATIONS:\n' +
                 json.dumps(dict(list(earlier.items())[:60]), ensure_ascii=False) if earlier else ''))

    def apply(self, data):
        """Open the application window with the form pre-filled; falls back to the browser."""
        with contextlib.closing(connection()) as c:
            row = c.execute('SELECT * FROM jobs WHERE id=?', (data.get('id'),)).fetchone()
            cfg = load_config(c)
        if not row:
            raise ValueError('Unknown job')
        with contextlib.closing(connection()) as c:
            earlier = applied_before(dict(row), applied_roles(c))
        if earlier and not data.get('again'):
            return {'ok': False, 'mode': 'duplicate', 'applied': earlier}
        if not data.get('anyway') and addlink.posting_closed(dict(row)):
            # The employer took the posting down: don't spend time on it.
            with contextlib.closing(connection()) as c:
                c.execute("UPDATE jobs SET score_reason='Closed: the employer removed this posting. ' || COALESCE(score_reason,'') WHERE id=? AND COALESCE(score_reason,'') NOT LIKE 'Closed:%'", (row['id'],))
                c.commit()
            return {'ok': False, 'mode': 'closed'}
        profile = pipeline.load_yaml('profile.yaml')
        with contextlib.closing(connection()) as c:
            profile['standard_answers'] = load_standard(c)
        readiness = apply_readiness(profile)
        if not readiness['ready']:
            return {'ok': False, 'mode': 'blocked', **readiness}
        target = row['direct_url'] if safe_url(row['direct_url']) else row['url']
        manual = str(data.get('employer_url') or '').strip()
        if manual:
            if not safe_url(manual) or not apply_window.handoff_target(manual) or len(manual) > 4096:
                raise ValueError('Paste the HTTPS address of the employer form, outside LinkedIn or Indeed.')
            addlink._public(manual)
            target = manual
        if not safe_url(target):
            raise ValueError('This posting has no valid link')
        note = str(data.get('note') or '')[:20000]
        bridge = bool(data.get('assist') and apply_window.board_url(target))
        if not cfg.get('apply_window', True) or not (bridge or apply_window.supported(target)):
            if manual:
                raise ValueError('The application window is disabled in settings.')
            self.open_job({'id': row['id'], 'mark': True})
            return {'ok': True, 'mode': 'browser'}
        files = {'resume': resume_file(profile)}
        if note.strip():
            files['letter'] = str(letters.save(dict(row), note, profile, 'pdf'))
        source = {'linkedin': 'LinkedIn', 'indeed': 'Indeed', 'remotive': 'Remotive', 'himalayas': 'Himalayas', 'jobicy': 'Jobicy'}.get(row['board'], "the company's careers page")
        self.applier.open(row['id'], target, profile, note, files,
                          approved_host=urlsplit(target).netloc if manual else None,
                          job={'title': row['title'], 'company': row['company'], 'found_via': source})
        self.update_job({'id': row['id'], 'opened': True})
        return {'ok': True, 'mode': 'handoff' if bridge else 'window', 'letter': Path(files['letter']).name if files.get('letter') else None,
                'resume': bool(files['resume'])}

    def draft_answer(self, data):
        question = str(data.get('question') or '').strip()
        if not 3 <= len(question) <= 1200 or apply_window.NEVER.search(question):
            raise ValueError('Enter one job question, without credentials, signatures or consent requests.')
        with contextlib.closing(connection()) as c:
            row = c.execute('SELECT title, company, board FROM jobs WHERE id=?', (data.get('id'),)).fetchone()
            standard = load_standard(c)
        if not row:
            raise ValueError('Unknown job')
        profile = {**pipeline.load_yaml('profile.yaml'), 'standard_answers': standard}
        field = {'key': 'q', 'label': question, 'tag': 'textarea', 'type': 'textarea', 'empty': True}
        fill, remaining = apply_window.plan([field], profile, '', {}, self.remembered_answers())
        if fill:
            return {'answer': fill[0][1], 'source': 'Saved answer'}
        if not remaining or remaining[0].get('personal'):
            raise ValueError('This needs your own answer. I do not have a saved response for it.')
        brain = self.form_brain()
        if not brain:
            raise ValueError('Local AI is offline. Check AI setup and try again.')
        facts = self.form_facts({'profile': profile, 'files': {'resume': resume_file(profile)}})
        answer = apply_window.ai_answers(brain, remaining, facts, dict(row)).get('q')
        if not answer:
            raise ValueError('I could not verify an answer from your résumé. Please answer this one yourself.')
        return {'answer': answer, 'source': 'Local AI draft'}

    def _store_added_job(self, job):
        with contextlib.closing(connection()) as c:
            existing = c.execute('SELECT description, score FROM jobs WHERE id=?', (job['id'],)).fetchone()
            db.save_job(c, job)
            if existing and len(job.get('description') or '') > len(existing['description'] or ''):
                c.execute('''UPDATE jobs SET title=?, company=?, location=?, url=COALESCE(NULLIF(?, ''), url),
                             description=?, added_by_user=1, score=NULL, score_reason=NULL,
                             scoring_method=NULL, story_ids=NULL WHERE id=?''',
                          (job.get('title') or '', job.get('company') or '', job.get('location') or '',
                           job.get('url') or '', job.get('description') or '', job['id']))
            else:
                c.execute('UPDATE jobs SET added_by_user=1 WHERE id=?', (job['id'],))
            c.commit()
            row = dict(c.execute('SELECT * FROM jobs WHERE id=?', (job['id'],)).fetchone())
        if row.get('score') is None:
            threading.Thread(target=self._score_added, args=(row,), daemon=True).start()
        return {'ok': True, 'id': row['id'], 'title': row['title'], 'company': row['company'],
                'scored': row.get('score') is not None}

    def add_link(self, data):
        """Add a job from a link the person found themselves (LinkedIn, an employer page, anywhere)."""
        job = addlink.job_from_link(data.get('url'))
        if not job.get('title') or not safe_url(job.get('url')):
            raise ValueError('No job posting was found at that link')
        return self._store_added_job(job)

    def add_job(self, data):
        """Add job(s) from links or pasted posting text, then analyze with local AI."""
        text = str(data.get('text') or '').strip()
        raw = data.get('urls')
        if isinstance(raw, list):
            urls = [str(u).strip() for u in raw if str(u).strip()]
        else:
            raw_text = str(raw if raw is not None else (data.get('url') or '')).strip()
            urls = [u.strip() for u in re.split(r'\s+', raw_text) if u.strip()]
        urls = list(dict.fromkeys(urls))[:15]
        if text:
            url = urls[0] if urls else ''
            title = str(data.get('title') or '').strip()
            company = str(data.get('company') or '').strip()
            location = str(data.get('location') or '').strip()
            brain = None
            if not (title and company and location):
                with contextlib.closing(connection()) as c:
                    cfg = load_config(c)
                if cfg.get('ollama', {}).get('enabled', True):
                    candidate = Brain(cfg, pipeline.load_yaml('profile.yaml'))
                    brain = candidate if candidate.online else None
            job = addlink.job_from_text(text, url=url, title=title, company=company, location=location, brain=brain)
            if not job.get('title'):
                raise ValueError('No job posting was found in that text')
            return {'ok': True, 'added': [self._store_added_job(job)], 'failed': []}
        if not urls:
            raise ValueError('Paste at least one job link or the job posting text')
        added, failed = [], []
        for u in urls:
            try:
                job = addlink.job_from_link(u)
                if not job.get('title') or not safe_url(job.get('url')):
                    raise ValueError('No job posting was found at that link')
                added.append(self._store_added_job(job))
            except Exception as exc:
                failed.append({'url': u, 'error': str(exc), 'needs_text': True})
        return {'ok': bool(added), 'added': added, 'failed': failed}

    def _score_added(self, job):
        try:
            with contextlib.closing(connection()) as c:
                cfg = load_config(c)
            profile = pipeline.load_yaml('profile.yaml')
            brain = Brain(cfg, {**profile, 'requirements': {**(profile.get('requirements') or {}), 'needs_remote': False}})
            job['score'], job['score_reason'] = brain.score(job)
            job.setdefault('scoring_method', 'ollama' if brain.online else 'keyword')
            if not job.get('description'):
                job['score_reason'] = 'Scored from title, company and location. ' + job['score_reason']
            ids = brain.choose_stories(job) if brain.online else []
            with contextlib.closing(connection()) as c:
                db.save_score(c, job)
                if ids:
                    db.save_story_ids(c, job['id'], ids)
        except Exception as exc:   # still listed; it just has no score
            logging.getLogger('app').warning('Scoring a pasted job failed: %s', exc)
            with contextlib.closing(connection()) as c:
                c.execute("UPDATE jobs SET score=0, score_reason=? WHERE id=?", (f'Could not score: {exc}'[:300], job['id']))
                c.commit()

    def track(self, data):
        """After applying: record the stage, a follow-up, or prepare for the interview."""
        with contextlib.closing(connection()) as c:
            row = c.execute('''SELECT j.*, a.status, a.stage, a.applied_at, a.followup_at FROM jobs j
                               JOIN app_jobs a ON a.job_id=j.id WHERE j.id=?''', (data.get('id'),)).fetchone()
            if not row or row['status'] != 'applied':
                raise ValueError('Mark the job as applied first')
            job = dict(row)
            if 'stage' in data:
                if data['stage'] not in STAGES:
                    raise ValueError('Unknown stage')
                c.execute('UPDATE app_jobs SET stage=?, stage_at=?, updated_at=? WHERE job_id=?',
                          (data['stage'], time.time(), time.time(), job['id']))
                c.commit()
                return {'ok': True, 'stage': data['stage']}
            if data.get('action') == 'follow_up_text':
                return {'ok': True, 'text': follow_up_text(job, pipeline.load_yaml('profile.yaml'))}
            if data.get('action') == 'followed_up':
                c.execute('UPDATE app_jobs SET followup_at=?, updated_at=? WHERE job_id=?', (time.time(), time.time(), job['id']))
                c.commit()
                return {'ok': True}
        if data.get('action') == 'prep':
            profile = pipeline.load_yaml('profile.yaml')
            with contextlib.closing(connection()) as c:
                brain = Brain(load_config(c), profile)
            prep = interview_prep(job, profile, brain)
            if not prep:
                raise ValueError('Add projects or stories first (Projects in the sidebar)')
            with contextlib.closing(connection()) as c:
                c.execute('UPDATE app_jobs SET prep=? WHERE job_id=?', (json.dumps(prep), job['id']))
                c.commit()
            return {'ok': True, 'prep': prep, 'by_ai': bool(getattr(brain, 'online', False))}
        raise ValueError('Unknown action')

    def save_projects(self, data):
        """Replace the project collection; each linked project also becomes a cover-note story."""
        items = data.get('projects')
        if not isinstance(items, list) or len(items) > 20:
            raise ValueError('Send up to 20 projects')
        projects = []
        for item in items:
            name = str((item or {}).get('name') or '').strip()
            url = str(item.get('url') or '').strip()
            highlights = [str(h).strip() for h in item.get('highlights') or [] if str(h).strip()][:4]
            if not name and not highlights:
                continue
            if not name or len(name) > 80:
                raise ValueError('Each project needs a name (up to 80 characters)')
            if url and not (url.startswith('https://') and safe_url(url)):
                raise ValueError(f'{name}: the link must start with https://')
            if not highlights or any(len(h) > 400 for h in highlights):
                raise ValueError(f'{name}: add 1-4 facts, each up to 400 characters')
            projects.append({'name': name, **({'url': url} if url else {}), 'highlights': highlights})
        path = ROOT / 'profile.yaml'
        profile = pipeline.load_yaml('profile.yaml')
        profile['projects'] = projects
        profile['cover_letter_stories'] = project_stories(profile)
        header = '# Created by the Launchpad setup wizard. Edit freely; stories must stay true.\n'
        backup_and_write(path, header + yaml.safe_dump(profile, sort_keys=False, allow_unicode=True, width=100))
        with contextlib.closing(connection()) as c:   # notes pick their projects again
            c.execute('UPDATE jobs SET story_ids=NULL, flourish=NULL')
            c.commit()
        return {'ok': True, 'projects': projects}

    def set_work_modes(self, data):
        """Which arrangements to look for: remote, hybrid, on-site (hybrid/on-site near home)."""
        modes = clean_modes(data.get('modes'))
        if set(modes) - {'remote'} and not str(pipeline.load_yaml('profile.yaml').get('location') or '').strip():
            raise ValueError('Add your city and state in Profile & résumé first, so hybrid and on-site jobs are near you')
        with contextlib.closing(connection()) as c:
            c.execute("INSERT OR REPLACE INTO app_settings VALUES ('work_modes',?)", (','.join(modes),))
            # Jobs skipped only because of the old choice get scored again on the next search.
            c.execute("UPDATE jobs SET score=NULL, score_reason=NULL, scoring_method=NULL WHERE scoring_method='remote_filter'")
            c.commit()
        with self.lock:
            self.next_search = time.time()
        return {'ok': True, 'modes': modes}

    def save_letter(self, data):
        """Save the current cover note as PDF or Word in Downloads/Job Agent letters."""
        with contextlib.closing(connection()) as c:
            row = c.execute('SELECT id,title,company FROM jobs WHERE id=?', (data.get('id'),)).fetchone()
        if not row:
            raise ValueError('Unknown job')
        note = str(data.get('note') or '')[:20000]
        path = letters.save(dict(row), note, pipeline.load_yaml('profile.yaml'), data.get('format'))
        if data.get('show', True):
            window.reveal(path)
        return {'ok': True, 'name': path.name, 'path': str(path)}

    # ---------------------------------------------------------------- AI setup
    def ai_hardware(self):
        cfg = load_config()
        hw = ai_setup.detect_hardware()
        return {'hardware': hw, **ai_setup.recommend(hw),
                'ollama': ai_setup.ollama_status(cfg.get('ollama', {}).get('url', 'http://localhost:11434')),
                'current': cfg.get('ollama', {}).get('model'), 'enabled': cfg.get('ollama', {}).get('enabled', True)}

    def ai_action(self, data):
        action = data.get('action')
        if action == 'install':
            self.ai_job.start(str(data.get('model', '')))
            return {'ok': True}
        if action == 'keywords':
            with contextlib.closing(connection()) as c:
                supervisor.set_override(c, load_config(c), 'ollama.enabled', False, 'chosen in AI setup')
            return {'ok': True}
        raise ValueError('Unknown AI action')

    # -------------------------------------------------------------- supervisor
    def supervisor_action(self, data):
        action = data.get('action')
        with contextlib.closing(connection()) as c:
            if action == 'apply':
                suggestion = supervisor.find_suggestion(c, str(data.get('id', '')))
                if suggestion['kind'] == 'interval':
                    with self.lock:
                        self.interval = int(suggestion['value'])
                        self.next_search = time.time() + self.interval * 60
                    c.execute("INSERT OR REPLACE INTO app_settings VALUES ('interval',?)", (str(self.interval),))
                    c.commit()
                elif suggestion['kind'] == 'setting':
                    supervisor.set_override(c, load_config(c), suggestion['key'], suggestion['value'], suggestion['why'])
                else:
                    supervisor.dismiss(c, suggestion['id'])
            elif action == 'dismiss':
                supervisor.dismiss(c, str(data.get('id', '')))
            elif action == 'revert':
                if not supervisor.revert_override(c, str(data.get('key', ''))):
                    raise ValueError('Nothing to undo')
            elif action == 'retry_source':
                supervisor.reset_source(c, str(data.get('source', '')))
            else:
                raise ValueError('Unknown supervisor action')
        return {'ok': True}

    # -------------------------------------------------------------- onboarding
    def upload_resume(self, data):
        name = Path(str(data.get('filename') or '')).name
        try:
            raw = base64.b64decode(str(data.get('data') or ''), validate=True)
        except ValueError as exc:
            raise ValueError('The file could not be uploaded') from exc
        text = onboarding.extract_text(name, raw)
        folder = ROOT / 'resume'
        folder.mkdir(exist_ok=True)
        suffix = Path(name).suffix.lower()
        (folder / ('resume' + suffix)).write_bytes(raw)
        self.resume_file = str(folder / ('resume' + suffix))
        return {'text': text}

    def draft_profile(self, data):
        basics = data.get('basics') or {}
        if not isinstance(basics, dict):
            raise ValueError('Invalid details')
        cfg = copy.deepcopy(load_config())
        cfg.setdefault('ollama', {})['timeout'] = max(300, int(cfg['ollama'].get('timeout', 120)))
        brain = Brain(cfg, {}) if cfg['ollama'].get('enabled', True) else None
        profile, notes, method = onboarding.draft_profile(basics, str(data.get('resume_text') or ''), brain)
        return {'profile': profile, 'notes': notes, 'method': method}

    def save_profile(self, data):
        profile = onboarding.validate_profile(data.get('profile'))
        resume_file = getattr(self, 'resume_file', '')
        if resume_file.endswith('.pdf'):
            profile['resume_sources'] = {'pdf': resume_file}
        elif 'resume_sources' not in profile:
            existing = pipeline.load_yaml('profile.yaml').get('resume_sources')
            if existing:
                profile['resume_sources'] = existing
        header = '# Created by the Launchpad setup wizard. Edit freely; stories must stay true.\n'
        backup_and_write(ROOT / 'profile.yaml', header + yaml.safe_dump(profile, sort_keys=False, allow_unicode=True, width=100))
        cfg_path = ROOT / 'config.yaml'
        cfg = yaml.safe_load(cfg_path.read_text(encoding='utf-8-sig')) or {}
        cfg['searches'] = onboarding.searches_for(profile)
        with contextlib.closing(connection()) as c:
            modes = clean_modes((profile.get('requirements') or {}).get('work_modes') or ['remote'])
            c.execute("INSERT OR REPLACE INTO app_settings VALUES ('work_modes',?)", (','.join(modes),))
            c.execute("UPDATE jobs SET score=NULL, score_reason=NULL, scoring_method=NULL WHERE scoring_method='remote_filter'")
            c.commit()
        backup_and_write(cfg_path, yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True, width=100))
        with self.lock:
            self.last_started = 0
            self.next_search = time.time()
        return {'ok': True, 'message': 'Profile saved. Your first search is starting.'}

    def update_job(self, data):
        with contextlib.closing(connection()) as c:
            row = c.execute('SELECT * FROM jobs WHERE id=?', (data.get('id'),)).fetchone()
            if not row:
                raise ValueError('Job not found')
            job = dict(row)
            c.execute('INSERT OR IGNORE INTO app_jobs(job_id,status) VALUES (?,?)',
                      (job['id'], 'applied' if job['applied'] else 'new'))
            if data.get('action') == 'regenerate':
                old = dict(c.execute('SELECT * FROM app_jobs WHERE job_id=?', (job['id'],)).fetchone())
                style = data.get('style', old['style'])
                if style not in ('witty', 'technical', 'concise'):
                    raise ValueError('Unknown writing style')
                variant = old['variant'] + 1 if data.get('another') else 0
                note = compose_note(job, pipeline.load_yaml('profile.yaml'), style, variant,
                                    stats=db.agent_stats(c, load_config(c).get('min_score', 55)),
                                    creator=(load_config(c).get('agent') or {}).get('creator'),
                                    flourish=job.get('flourish'))
                c.execute('UPDATE app_jobs SET note=?,style=?,variant=?,updated_at=? WHERE job_id=?',
                          (note, style, variant, time.time(), job['id']))
            if 'note' in data:
                note = data['note']
                if not isinstance(note, str) or len(note) > 30000:
                    raise ValueError('Note is too long')
                c.execute('UPDATE app_jobs SET note=?,updated_at=? WHERE job_id=?', (note,time.time(),job['id']))
            if 'status' in data:
                status = data['status']
                if status not in STATES:
                    raise ValueError('Unknown application status')
                c.execute('UPDATE app_jobs SET status=?,applied_at=?,updated_at=? WHERE job_id=?',
                          (status,time.time() if status == 'applied' else None,time.time(),job['id']))
                c.execute('UPDATE jobs SET applied=? WHERE id=?', (int(status=='applied'),job['id']))
            if data.get('opened'):
                c.execute("UPDATE app_jobs SET opened_at=?,status=CASE WHEN status='applied' THEN status ELSE 'applying' END WHERE job_id=?",(time.time(),job['id']))
            c.commit()
        return {'ok': True}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows "reuse address" lets a second copy share the port and answer for the old one.
    allow_reuse_address = sys.platform != 'win32'

    def __init__(self, address, state):
        self.state = state
        super().__init__(address, Handler)

    def server_bind(self):
        if sys.platform == 'win32':
            import socket
            self.socket.setsockopt(socket.SOL_SOCKET, getattr(socket, 'SO_EXCLUSIVEADDRUSE', -5), 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, value, content_type='application/json'):
        body = json.dumps(value, ensure_ascii=False).encode() if content_type=='application/json' else value
        self.send_response(code)
        self.send_header('Content-Type', content_type+'; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        expected = f'127.0.0.1:{self.server.server_port}'
        origin = self.headers.get('Origin')
        return self.headers.get('Host') == expected and (not origin or origin == 'http://'+expected)

    def do_GET(self):
        if not self.allowed():
            return self.respond(403, {'error':'Local app access only'})
        path = urlsplit(self.path).path
        if path == '/api/state':
            return self.respond(200, self.server.state.snapshot())
        if path == '/session.js':
            content = ('window.APP_TOKEN='+json.dumps(self.server.state.token)+';').encode()
            return self.respond(200, content, 'application/javascript')
        files = {'/': ('index.html','text/html'), '/app.js': ('app.js','application/javascript'), '/setup.js': ('setup.js','application/javascript'), '/style.css': ('style.css','text/css')}
        if path in files:
            name, mime = files[path]
            return self.respond(200,(ROOT/'web'/name).read_bytes(),mime)
        if path in ('/icon.png', '/favicon.ico', '/icon.ico'):
            name = 'icon.png' if path == '/icon.png' else 'icon.ico'
            return self.respond(200, (ROOT/'web'/name).read_bytes(), 'image/png' if name.endswith('png') else 'image/x-icon')
        if path == '/resume':
            profile = pipeline.load_yaml('profile.yaml')
            path = Path(profile.get('resume_sources', {}).get('pdf',''))
            if not path.is_file():
                return self.respond(404, {'error':'Resume file unavailable'})
            return self.respond(200,path.read_bytes(),'application/pdf')
        return self.respond(404, {'error':'Not found'})

    def do_POST(self):
        if not self.allowed() or not secrets.compare_digest(self.headers.get('X-App-Token',''),self.server.state.token):
            return self.respond(403, {'error':'Invalid app session'})
        try:
            length = int(self.headers.get('Content-Length',0))
            if length > (12_000_000 if self.path == '/api/setup/resume' else 200_000):
                raise ValueError('Request too large')
            data = json.loads(self.rfile.read(length) or b'{}')
            state = self.server.state
            if self.path == '/api/heartbeat':
                state.heartbeat(); result = {'ok':True}
            elif self.path == '/api/search':
                result = state.start_search(manual=True)
            elif self.path == '/api/settings':
                interval = int(data.get('interval',state.interval))
                if interval not in (30,60,120,240):
                    raise ValueError('Choose 30, 60, 120, or 240 minutes')
                with state.lock:
                    state.enabled = bool(data.get('enabled',state.enabled))
                    if interval != state.interval:
                        state.next_search = time.time()+interval*60
                    state.interval = interval
                with contextlib.closing(connection()) as c:
                    c.execute("INSERT OR REPLACE INTO app_settings VALUES ('interval',?)",(str(interval),));c.commit()
                result = {'ok':True}
            elif self.path == '/api/job':
                result = state.update_job(data)
            elif self.path == '/api/open':
                result = state.open_job(data)
            elif self.path == '/api/track':
                result = state.track(data)
            elif self.path == '/api/projects':
                result = state.save_projects(data)
            elif self.path == '/api/add-link':
                result = state.add_link(data)
            elif self.path == '/api/add-job':
                result = state.add_job(data)
            elif self.path == '/api/work-modes':
                result = state.set_work_modes(data)
            elif self.path == '/api/answers':
                result = state.answers_action(data)
            elif self.path == '/api/apply':
                result = state.apply(data)
            elif self.path == '/api/continue-form':
                state.applier.approve(data.get('id'), data.get('ticket'))
                result = {'ok': True}
            elif self.path == '/api/refill':
                state.applier.refill(data.get('id'))
                result = {'ok': True}
            elif self.path == '/api/draft-answer':
                result = state.draft_answer(data)
            elif self.path == '/api/letter':
                result = state.save_letter(data)
            elif self.path == '/api/supervisor':
                result = state.supervisor_action(data)
            elif self.path == '/api/ai/hardware':
                result = state.ai_hardware()
            elif self.path == '/api/ai':
                result = state.ai_action(data)
            elif self.path == '/api/setup/resume':
                result = state.upload_resume(data)
            elif self.path == '/api/setup/draft':
                result = state.draft_profile(data)
            elif self.path == '/api/setup/save':
                result = state.save_profile(data)
            elif self.path == '/api/shutdown':
                state.stop()
                threading.Thread(target=self.server.shutdown,daemon=True).start()
                result = {'ok':True}
            else:
                return self.respond(404, {'error':'Not found'})
            self.respond(200,result)
        except (ValueError,TypeError,KeyError) as exc:
            self.respond(400,{'error':str(exc)})
        except Exception:
            self.respond(500,{'error':'The action could not be saved. Please try again.'})


def launch():
    import logging
    (ROOT / 'logs').mkdir(exist_ok=True)
    logging.basicConfig(filename=ROOT / 'logs' / 'app.log', level=logging.INFO,
                        format='%(asctime)s %(name)s %(levelname)s %(message)s')
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--tab',action='store_true',help='open in a browser tab instead of an app window')
    parser.add_argument('--paused',action='store_true')
    args = parser.parse_args()
    url = f'http://127.0.0.1:{args.port}'
    try:
        state = AppState()
        state.enabled = not args.paused
        server = Server(('127.0.0.1',args.port),state)
    except OSError:
        # Only reuse a verified Job Agent instance.
        import requests
        try:
            response=requests.get(url+'/api/state',timeout=2)
            content=response.json()
            if 'jobs' not in content or 'search' not in content:
                raise ValueError('Different service')
        except Exception:
            raise RuntimeError(f'Port {args.port} is busy; choose another --port')
        if content.get('build') == BUILD:
            if not args.no_browser: window.open_window(url, not args.tab)
            return
        # An older copy is running (the app was updated): stop it and start this one.
        token = re.search(r'APP_TOKEN="([^"]+)"', requests.get(url+'/session.js',timeout=2).text).group(1)
        requests.post(url+'/api/shutdown',json={},headers={'X-App-Token':token},timeout=5)
        for _ in range(40):
            time.sleep(.25)
            try:
                server = Server(('127.0.0.1',args.port),state)
                break
            except OSError:
                pass
        else:
            raise RuntimeError('The older Job Goblin did not close; quit it and start again')
    def scheduler():
        while not state.stopping:
            state.tick()
            if time.time()-max(state.last_heartbeat,state.started)>150:
                state.stop()
                server.shutdown()
                break
            time.sleep(2)
    threading.Thread(target=scheduler,daemon=True).start()
    if not args.no_browser: window.open_window(url, not args.tab)
    if sys.stdout: print('Job Agent: '+url,flush=True)
    try: server.serve_forever(poll_interval=.5)
    finally: state.stop();server.server_close()


if __name__ == '__main__':
    launch()
