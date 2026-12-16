"""Durable job queue and daily-run history; preserves existing job IDs."""
import json
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / 'jobs.db'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, board TEXT NOT NULL, title TEXT, company TEXT,
 location TEXT, url TEXT, posted TEXT, description TEXT, score INTEGER,
 score_reason TEXT, cover_letter TEXT, first_seen REAL, applied INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runs (
 id INTEGER PRIMARY KEY, run_day TEXT NOT NULL, started_at REAL,
 finished_at REAL, status TEXT NOT NULL, summary TEXT
);
'''


def connect(path=None):
    conn = sqlite3.connect(str(path or DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    columns = {r[1] for r in conn.execute('PRAGMA table_info(jobs)')}
    if 'delivered_at' not in columns:
        conn.execute('ALTER TABLE jobs ADD COLUMN delivered_at REAL')
        conn.execute('UPDATE jobs SET delivered_at=? WHERE score IS NOT NULL', (time.time(),))
    if 'scoring_method' not in columns:
        conn.execute('ALTER TABLE jobs ADD COLUMN scoring_method TEXT')
    if 'story_ids' not in columns:   # stories ranked by the local model, comma separated
        conn.execute('ALTER TABLE jobs ADD COLUMN story_ids TEXT')
    if 'flourish' not in columns:   # model-written, fact-checked bridge line and P.S. (JSON)
        conn.execute('ALTER TABLE jobs ADD COLUMN flourish TEXT')
    if 'added_by_user' not in columns:   # pasted by the person: always shown, whatever the score
        conn.execute('ALTER TABLE jobs ADD COLUMN added_by_user INTEGER DEFAULT 0')
    conn.commit()
    return conn


def is_new(conn, job_id):
    return conn.execute('SELECT 1 FROM jobs WHERE id=?', (job_id,)).fetchone() is None


def save_job(conn, job):
    fields = ('id', 'board', 'title', 'company', 'location', 'url', 'posted',
              'description', 'score', 'score_reason', 'cover_letter', 'scoring_method')
    cursor = conn.execute(
        f"INSERT OR IGNORE INTO jobs ({','.join(fields)},first_seen) VALUES ({','.join('?' for _ in range(len(fields)+1))})",
        [job.get(k) for k in fields] + [time.time()])
    conn.commit()
    return cursor.rowcount > 0


def pending_jobs(conn, limit):
    return [dict(r) for r in conn.execute(
        'SELECT * FROM jobs WHERE score IS NULL ORDER BY first_seen,id LIMIT ?', (limit,))]


def pending_count(conn):
    return conn.execute('SELECT COUNT(*) FROM jobs WHERE score IS NULL').fetchone()[0]


def save_score(conn, job):
    conn.execute('UPDATE jobs SET description=?,score=?,score_reason=?,scoring_method=? WHERE id=?',
                 (job.get('description', ''), job['score'], job.get('score_reason', ''),
                  job.get('scoring_method', 'unknown'), job['id']))
    conn.commit()


def agent_stats(conn, min_score, days=7):
    """How many postings the agent read and how many it kept, for the cover-note fun fact."""
    since = time.time() - days * 86400
    read, kept = conn.execute("SELECT COUNT(*), SUM(score>=?) FROM jobs WHERE first_seen>=? AND board!='sample'",
                              (min_score, since)).fetchone()
    return {'read': read or 0, 'kept': kept or 0, 'days': days, 'since': since, 'min_score': min_score}


def jobs_needing_stories(conn, min_score, limit):
    return [dict(r) for r in conn.execute('''SELECT * FROM jobs WHERE score>=? AND story_ids IS NULL
        AND applied=0 AND board!='sample' ORDER BY score DESC, first_seen DESC LIMIT ?''', (min_score, limit))]


def title_only_jobs(conn, min_score, limit, days=14):
    """Recent LinkedIn matches scored without a description: worth reading properly once LinkedIn allows."""
    return [dict(r) for r in conn.execute('''SELECT * FROM jobs WHERE scoring_method='title_only' AND board='linkedin'
        AND score>=? AND applied=0 AND first_seen>? ORDER BY score DESC, first_seen DESC LIMIT ?''',
        (min_score, time.time() - days * 86400, max(0, limit)))]


def jobs_needing_flourish(conn, min_score, limit):
    return [dict(r) for r in conn.execute('''SELECT * FROM jobs WHERE (score>=? OR added_by_user=1) AND flourish IS NULL
        AND applied=0 AND board!='sample' ORDER BY score DESC, first_seen DESC LIMIT ?''', (min_score, limit))]


def save_flourish(conn, job_id, value):
    import json
    conn.execute('UPDATE jobs SET flourish=? WHERE id=?', (json.dumps(value or {}), job_id))
    conn.commit()


def save_story_ids(conn, job_id, ids):
    conn.execute('UPDATE jobs SET story_ids=? WHERE id=?', (','.join(ids), job_id))
    conn.commit()


def save_letter(conn, job):
    conn.execute('UPDATE jobs SET cover_letter=? WHERE id=?', (job.get('cover_letter', ''), job['id']))
    conn.commit()


def undelivered_matches(conn, min_score):
    return [dict(r) for r in conn.execute('''SELECT * FROM jobs
        WHERE score>=? AND delivered_at IS NULL AND applied=0
        ORDER BY score DESC, first_seen DESC''', (min_score,))]


def mark_delivered(conn, jobs):
    conn.executemany('UPDATE jobs SET delivered_at=? WHERE id=?', [(time.time(), j['id']) for j in jobs])
    conn.commit()


def mark_applied(conn, job_id):
    result = conn.execute('UPDATE jobs SET applied=1 WHERE id=?', (job_id,))
    conn.commit()
    return result.rowcount > 0


def completed_today(conn, run_day):
    return conn.execute("SELECT 1 FROM runs WHERE run_day=? AND status IN ('success','degraded') LIMIT 1",
                        (run_day,)).fetchone() is not None


def last_completed_start(conn):
    return conn.execute("SELECT MAX(started_at) FROM runs WHERE status IN ('success','degraded')").fetchone()[0]


def start_run(conn, run_day):
    conn.execute("UPDATE runs SET status='interrupted',finished_at=? WHERE status='running'", (time.time(),))
    cursor = conn.execute("INSERT INTO runs(run_day,started_at,status) VALUES (?,?,'running')", (run_day, time.time()))
    conn.commit()
    return cursor.lastrowid


def finish_run(conn, run_id, summary):
    conn.execute('UPDATE runs SET finished_at=?,status=?,summary=? WHERE id=?',
                 (time.time(), summary['status'], json.dumps(summary, ensure_ascii=False), run_id))
    conn.commit()
