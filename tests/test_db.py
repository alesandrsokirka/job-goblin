"""Durability tests; every database lives in a TemporaryDirectory or memory."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from job_agent import db


LEGACY_SCHEMA = '''CREATE TABLE jobs (
    id TEXT PRIMARY KEY, board TEXT NOT NULL, title TEXT, company TEXT,
    location TEXT, url TEXT, posted TEXT, description TEXT, score INTEGER,
    score_reason TEXT, cover_letter TEXT, first_seen REAL, applied INTEGER DEFAULT 0
)'''


def job(job_id='linkedin:one', score=None):
    value = {'id': job_id, 'board': 'linkedin', 'title': 'Data Analyst',
             'company': 'Example', 'location': 'Seattle, WA',
             'url': 'https://example.com/jobs/one', 'description': 'Python SQL'}
    if score is not None:
        value.update(score=score, score_reason='A match', scoring_method='keywords')
    return value


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'jobs.db'

    def connect(self):
        connection = db.connect(self.path)
        self.addCleanup(connection.close)
        return connection

    def test_legacy_migration_preserves_applied_and_archived_jobs(self):
        legacy = sqlite3.connect(self.path)
        legacy.execute(LEGACY_SCHEMA)
        legacy.executemany(
            'INSERT INTO jobs(id,board,title,score,cover_letter,first_seen,applied) VALUES(?,?,?,?,?,?,?)',
            [('old:applied', 'linkedin', 'Data Analyst', 90, 'Saved letter', 1, 1),
             ('old:seen', 'linkedin', 'Data Engineer', 75, None, 2, 0),
             ('old:pending', 'linkedin', 'BI Analyst', None, None, 3, 0)])
        legacy.commit()
        legacy.close()
        connection = self.connect()
        applied = dict(connection.execute("SELECT * FROM jobs WHERE id='old:applied'").fetchone())
        self.assertEqual(1, applied['applied'])
        self.assertEqual('Saved letter', applied['cover_letter'])
        self.assertIsNotNone(applied['delivered_at'])
        self.assertEqual([], db.undelivered_matches(connection, 55))
        self.assertEqual(['old:pending'], [row['id'] for row in db.pending_jobs(connection, 10)])
        old_delivery = applied['delivered_at']
        connection.close()
        reopened = self.connect()
        self.assertEqual(3, reopened.execute('SELECT COUNT(*) FROM jobs').fetchone()[0])
        self.assertEqual(old_delivery, reopened.execute("SELECT delivered_at FROM jobs WHERE id='old:applied'").fetchone()[0])

    def test_queue_and_scoring_survive_reopen_without_duplicate_overwrite(self):
        connection = self.connect()
        original = job()
        self.assertTrue(db.save_job(connection, original))
        self.assertFalse(db.save_job(connection, {**original, 'title': 'Incorrect replacement'}))
        self.assertEqual(1, db.pending_count(connection))
        self.assertEqual('Data Analyst', db.pending_jobs(connection, 10)[0]['title'])
        connection.close()
        reopened = self.connect()
        scored = db.pending_jobs(reopened, 1)[0]
        scored.update(score=85, score_reason='SQL and Python', scoring_method='keywords')
        db.save_score(reopened, scored)
        self.assertEqual(0, db.pending_count(reopened))
        self.assertEqual([original['id']], [row['id'] for row in db.undelivered_matches(reopened, 55)])
        scored['cover_letter'] = 'A locally saved draft'
        db.save_letter(reopened, scored)
        self.assertEqual('A locally saved draft', db.undelivered_matches(reopened, 55)[0]['cover_letter'])
        db.mark_delivered(reopened, [scored])
        self.assertEqual([], db.undelivered_matches(reopened, 55))

    def test_applied_jobs_are_excluded_and_unknown_ids_report_false(self):
        connection = self.connect()
        db.save_job(connection, job(score=90))
        self.assertTrue(db.mark_applied(connection, 'linkedin:one'))
        self.assertFalse(db.mark_applied(connection, 'missing:job'))
        self.assertEqual([], db.undelivered_matches(connection, 55))

    def test_run_history_failed_retry_interrupted_recovery_and_completion(self):
        connection = self.connect()
        day = '2026-12-09'
        failed = db.start_run(connection, day)
        db.finish_run(connection, failed, {'status': 'failed', 'errors': ['source unavailable']})
        self.assertFalse(db.completed_today(connection, day))
        abandoned = db.start_run(connection, day)
        replacement = db.start_run(connection, day)
        self.assertEqual('interrupted', connection.execute('SELECT status FROM runs WHERE id=?', (abandoned,)).fetchone()[0])
        self.assertFalse(db.completed_today(connection, day))
        summary = {'status': 'success', 'matched': 3, 'errors': []}
        db.finish_run(connection, replacement, summary)
        self.assertTrue(db.completed_today(connection, day))
        self.assertFalse(db.completed_today(connection, '2026-12-10'))
        saved = connection.execute('SELECT summary,finished_at FROM runs WHERE id=?', (replacement,)).fetchone()
        self.assertEqual(summary, json.loads(saved['summary']))
        self.assertIsNotNone(saved['finished_at'])
        self.assertEqual('failed', connection.execute('SELECT status FROM runs WHERE id=?', (failed,)).fetchone()[0])


if __name__ == '__main__':
    unittest.main()
