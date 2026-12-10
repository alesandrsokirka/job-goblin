import contextlib
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import requests
import app
from job_agent import db

PROFILE = {'name': 'Alex', 'cover_letter_stories': [{'id': 'one', 'keywords': ['sql'],
    'body': 'I cut a reporting cycle from 20 hours to 1.5 hours.',
    'question': 'Which report needs less reconciliation?'}]}
JOB = {'id': 'test:1', 'board': 'test', 'title': 'Data Analyst', 'company': 'Test Co',
       'location': 'Remote - United States', 'description': 'SQL pipelines',
       'score': 80, 'url': 'https://example.com/job'}


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for p in [patch.object(db, 'DB_PATH', Path(self.temp.name) / 'jobs.db'),
                  patch.object(app.pipeline, 'load_yaml', side_effect=lambda name:
                      PROFILE if name == 'profile.yaml' else {'min_score': 55})]:
            p.start()
            self.addCleanup(p.stop)
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, JOB)
            db.save_job(c, {**JOB, 'id': 'test:office', 'location': 'Seattle, WA'})
        self.state = app.AppState()
        self.state.enabled = False

    def test_only_remote_inbox_and_grounded_notes(self):
        jobs = self.state.snapshot()['jobs']
        self.assertEqual(1, len(jobs))
        self.assertIn('20 hours to 1.5 hours', jobs[0]['note'])
        self.assertIn('Alex reviews and sends every application personally', jobs[0]['note'])

    def test_opening_is_not_submission_and_applied_is_reversible(self):
        self.state.update_job({'id': JOB['id'], 'opened': True})
        row = self.state.snapshot()['jobs'][0]
        self.assertEqual('applying', row['status'])
        self.assertEqual(0, row['applied'])
        self.state.update_job({'id': JOB['id'], 'status': 'applied'})
        self.assertEqual(1, self.state.snapshot()['jobs'][0]['applied'])
        self.state.update_job({'id': JOB['id'], 'status': 'new'})
        self.assertEqual(0, self.state.snapshot()['jobs'][0]['applied'])

    def test_note_edit_persists(self):
        self.state.update_job({'id': JOB['id'], 'note': 'My edited note'})
        self.assertEqual('My edited note', app.AppState().snapshot()['jobs'][0]['note'])

    def test_old_untouched_jobs_are_hidden_but_saved_history_remains(self):
        with contextlib.closing(app.connection()) as c:
            c.execute('UPDATE jobs SET first_seen=? WHERE id=?', (time.time()-90*86400, JOB['id']))
            c.commit()
        self.assertEqual([], self.state.snapshot()['jobs'])
        self.state.update_job({'id': JOB['id'], 'status': 'saved'})
        self.assertEqual(1, len(self.state.snapshot()['jobs']))

    def test_regeneration_uses_profile_stories(self):
        self.state.update_job({'id': JOB['id'], 'action': 'regenerate', 'style': 'technical'})
        self.assertIn('20 hours to 1.5 hours', self.state.snapshot()['jobs'][0]['note'])

    def test_heartbeat_and_pause_control_search(self):
        self.state.enabled = True
        with patch.object(self.state, 'start_search') as start:
            self.state.tick()
            start.assert_not_called()
            self.state.heartbeat()
            self.state.tick()
            start.assert_called_once()
            start.reset_mock()
            self.state.enabled = False
            self.state.tick()
            start.assert_not_called()

    def test_close_stops_active_process(self):
        proc = Mock()
        proc.poll.return_value = None
        self.state.process = proc
        self.state.last_heartbeat = time.time() - 100
        self.state.tick()
        proc.terminate.assert_called_once()
        self.assertIsNone(self.state.process)

    def test_http_rejects_cross_origin_and_missing_token(self):
        server = app.Server(('127.0.0.1', 0), self.state)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f'http://127.0.0.1:{server.server_port}'
            self.assertEqual(200, requests.get(url + '/api/state').status_code)
            payload = {'id': JOB['id'], 'status': 'saved'}
            self.assertEqual(403, requests.post(url + '/api/job', json=payload).status_code)
            headers = {'X-App-Token': self.state.token, 'Origin': 'https://unrelated.example'}
            self.assertEqual(403, requests.post(url + '/api/job', headers=headers, json=payload).status_code)
            headers = {'X-App-Token': self.state.token}
            self.assertEqual(200, requests.post(url + '/api/job', headers=headers, json=payload).status_code)
            self.assertEqual('saved', requests.get(url + '/api/state').json()['jobs'][0]['status'])
            self.assertEqual(404, requests.get(url + '/profile.yaml').status_code)
        finally:
            server.shutdown()
            server.server_close()

    def test_links_must_be_web_urls(self):
        self.assertFalse(app.safe_url('javascript:alert(1)'))
        self.assertFalse(app.safe_url('https://user:secret@example.com'))
        self.assertTrue(app.safe_url('https://example.com/job'))
