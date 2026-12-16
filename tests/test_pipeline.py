"""Pipeline integration tests using temp storage, sample jobs and mocked sources."""
import copy
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import main as agent
from job_agent import db
from job_agent.runtime import AlreadyRunning, run_lock


def posting(job_id='linkedin:test', board='linkedin', description='SQL Python ETL'):
    return {'id': job_id, 'board': board, 'title': 'Data Analyst', 'company': 'Example',
            'location': 'Seattle, WA', 'url': 'https://example.com/job', 'description': description}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = {
            'boards': {'linkedin': True, 'indeed': True},
            'searches': [{'keywords': 'data analyst', 'location': 'Seattle'},
                         {'keywords': 'data engineer', 'location': 'Seattle'}],
            'ollama': {'enabled': False}, 'news': {'enabled': False},
            'output': {'dir': str(self.root / 'output'), 'open_in_browser': False},
            'min_score': 55, 'max_cover_letters': 0, 'blacklist_keywords': ['commission only'],
            'max_new_jobs_per_run': 35, 'max_runtime_minutes': 5, 'direct_links': False, 'catalog_boards': False,
            'linkedin': {'search_delay_seconds': 0, 'description_delay_seconds': 0},
        }
        self.profile = {'target_titles': ['Data Analyst', 'Data Engineer'],
                        'skills': ['Python', 'SQL', 'ETL'], 'requirements': {}}
        for patcher in (patch.object(agent, 'ROOT', self.root),
                        patch.object(db, 'DB_PATH', self.root / 'production.db'),
                        patch.object(agent, 'configure_logging'),
                        patch.object(agent, 'load_yaml', side_effect=lambda name: copy.deepcopy(self.cfg if name == 'config.yaml' else self.profile))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.connection = db.connect(':memory:')
        self.addCleanup(self.connection.close)

    def fake_brain(self):
        brain = MagicMock()
        brain.online = False
        brain.score.return_value = (85, 'Python and SQL match')
        return brain

    def source_success(self, postings=None):
        return (postings or [], [{'source': 'linkedin', 'status': 'success', 'count': len(postings or [])}], [])

    def test_dry_run_never_touches_production_db_or_calls_sources(self):
        production = db.connect()
        db.save_job(production, posting('preserved:job', board='sample'))
        production.close()
        before = db.DB_PATH.read_bytes()
        with patch.object(agent, 'collect_jobs', side_effect=AssertionError('network collection forbidden')), \
             patch('requests.get', side_effect=AssertionError('network forbidden')), \
             patch('requests.post', side_effect=AssertionError('network forbidden')):
            self.assertEqual(0, agent.main(['--dry-run', '--no-browser']))
            self.assertEqual(0, agent.main(['--dry-run', '--no-browser']))
        self.assertEqual(before, db.DB_PATH.read_bytes())
        summary = json.loads((self.root / 'output' / 'demo' / 'last-run.json').read_text(encoding='utf-8'))
        self.assertTrue(summary['sample'])
        self.assertEqual(len(agent.SAMPLE_JOBS), summary['new_jobs'])
        self.assertEqual('keywords', summary['scoring'])
        self.assertTrue(Path(summary['digest']).is_file())

    def test_completed_daily_run_skips_and_failed_run_retries(self):
        digest_path = self.root / 'digest.html'
        digest_path.write_text('report', encoding='utf-8')
        failed = {'status': 'failed', 'errors': ['source unavailable'], 'digest': str(digest_path)}
        success = {'status': 'success', 'errors': [], 'digest': str(digest_path)}
        with patch.object(agent, 'pipeline', side_effect=[failed, success]) as pipeline:
            self.assertEqual(1, agent.main(['--daily']))
            self.assertEqual(0, agent.main(['--daily']))
            self.assertEqual(0, agent.main(['--daily']))
        self.assertEqual(2, pipeline.call_count)
        self.assertTrue(pipeline.call_args.args[0]['indeed']['headless'])
        production = db.connect()
        try:
            self.assertEqual(['failed', 'success'], [row['status'] for row in production.execute('SELECT status FROM runs ORDER BY id')])
        finally:
            production.close()

    def test_pipeline_exception_is_recorded_and_retryable(self):
        with patch.object(agent, 'pipeline', side_effect=RuntimeError('interrupted collection')):
            self.assertEqual(1, agent.main(['--daily']))
        production = db.connect()
        try:
            self.assertFalse(db.completed_today(production, dt.datetime.now().astimezone().date().isoformat()))
            row = production.execute('SELECT status,summary FROM runs').fetchone()
            self.assertEqual('failed', row['status'])
            self.assertIn('interrupted collection', row['summary'])
        finally:
            production.close()

    def test_source_failure_trips_only_that_board(self):
        with patch.object(agent.linkedin, 'search', side_effect=RuntimeError('HTTP 429')) as linkedin, \
             patch.object(agent.indeed, 'search', return_value=[]) as indeed:
            jobs, results, errors = agent.collect_jobs(self.cfg)
        self.assertEqual([], jobs)
        self.assertEqual(1, linkedin.call_count)
        self.assertEqual(2, indeed.call_count)
        self.assertEqual(['failed', 'success', 'success'], [row['status'] for row in results])
        self.assertEqual(1, len(errors))

    def test_full_description_blacklist_runs_before_scoring(self):
        brain = self.fake_brain()
        with patch.object(agent, 'collect_jobs', return_value=self.source_success([posting(description='')])), \
             patch.object(agent.linkedin, 'fetch_description', return_value='This is a commission only opportunity'), \
             patch.object(agent, 'Brain', return_value=brain):
            info = agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        brain.score.assert_not_called()
        self.assertEqual(0, info['matched'])
        saved = self.connection.execute('SELECT score,scoring_method,description FROM jobs').fetchone()
        self.assertEqual((0, 'filter'), (saved['score'], saved['scoring_method']))
        self.assertIn('commission only', saved['description'])

    def test_failed_artifact_keeps_matches_for_recovery_delivery(self):
        brain = self.fake_brain()
        with patch.object(agent, 'collect_jobs', return_value=self.source_success([posting()])), \
             patch.object(agent, 'Brain', return_value=brain), \
             patch.object(agent, 'write_summary', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual(0, db.pending_count(self.connection))
        self.assertEqual(1, len(db.undelivered_matches(self.connection, 55)))
        with patch.object(agent, 'collect_jobs', return_value=self.source_success()), \
             patch.object(agent, 'Brain', return_value=brain):
            info = agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual(1, info['matched'])
        self.assertEqual([], db.undelivered_matches(self.connection, 55))
        self.assertEqual(1, brain.score.call_count)

    def test_pending_queue_survives_scoring_crash(self):
        brain = self.fake_brain()
        brain.score.side_effect = RuntimeError('process interrupted')
        jobs = [posting('linkedin:first'), posting('linkedin:second')]
        with patch.object(agent, 'collect_jobs', return_value=self.source_success(jobs)), \
             patch.object(agent, 'Brain', return_value=brain):
            with self.assertRaisesRegex(RuntimeError, 'process interrupted'):
                agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual(2, db.pending_count(self.connection))
        recovered_brain = self.fake_brain()
        with patch.object(agent, 'collect_jobs', return_value=self.source_success()), \
             patch.object(agent, 'Brain', return_value=recovered_brain):
            info = agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual(2, info['processed'])
        self.assertEqual(2, info['matched'])
        self.assertEqual(0, db.pending_count(self.connection))

    def test_processing_cap_keeps_remaining_jobs_queued(self):
        cfg = copy.deepcopy(self.cfg)
        cfg['max_new_jobs_per_run'] = 1
        jobs = [posting('linkedin:first'), posting('linkedin:second')]
        with patch.object(agent, 'collect_jobs', return_value=self.source_success(jobs)), \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            info = agent.pipeline(cfg, self.profile, self.connection)
        self.assertEqual(1, info['processed'])
        self.assertEqual(1, info['queued'])
        self.assertEqual(1, db.pending_count(self.connection))

    def test_all_sources_failed_is_not_successful_empty_digest(self):
        with patch.object(agent, 'collect_jobs', return_value=([], [{'source': 'linkedin', 'status': 'failed'}], ['HTTP 429'])), \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            info = agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual('failed', info['status'])
        self.assertEqual(['HTTP 429'], info['errors'])
        self.assertTrue(Path(info['digest']).is_file())

    def test_description_rate_limit_scores_from_title(self):
        jobs = [posting('linkedin:first', description=''), posting('linkedin:second', description='')]
        brain = self.fake_brain()
        with patch.object(agent, 'collect_jobs', return_value=self.source_success(jobs)), \
             patch.object(agent.linkedin, 'fetch_description', side_effect=agent.linkedin.SourceError('HTTP 429', 429)) as fetch, \
             patch.object(agent, 'Brain', return_value=brain):
            info = agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual(0, db.pending_count(self.connection))        # not stuck in the queue any more
        self.assertEqual('degraded', info['status'])
        self.assertEqual(1, fetch.call_count)                         # one block stops further requests
        methods = {r[0] for r in self.connection.execute("SELECT scoring_method FROM jobs WHERE board='linkedin'")}
        self.assertEqual({'title_only'}, methods)

    def test_confirmed_expired_description_does_not_block_other_jobs(self):
        jobs = [posting('linkedin:first', description=''), posting('linkedin:second', description='')]
        with patch.object(agent, 'collect_jobs', return_value=self.source_success(jobs)), \
             patch.object(agent.linkedin, 'fetch_description', side_effect=[agent.linkedin.SourceError('HTTP 404', 404), 'Python SQL ETL']), \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            info = agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertEqual(0, db.pending_count(self.connection))
        self.assertEqual(1, info['matched'])
        self.assertEqual('expired', self.connection.execute("SELECT scoring_method FROM jobs WHERE id='linkedin:first'").fetchone()[0])

    def test_lookback_covers_variable_sign_in_gap(self):
        with patch.object(db, 'last_completed_start', return_value=agent.time.time()-80*3600), \
             patch.object(agent, 'collect_jobs', return_value=self.source_success()) as collect, \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        self.assertGreaterEqual(collect.call_args.args[0]['posted_within_hours'], 82)

    def test_remote_gate_excludes_cached_and_new_onsite_matches(self):
        cfg = copy.deepcopy(self.cfg)
        profile = {**self.profile, 'requirements': {'needs_remote': True}}
        db.save_job(self.connection, {**posting('old:onsite'), 'score': 99})
        onsite = posting('new:onsite')
        remote = {**posting('new:remote'), 'location': 'Remote - United States'}
        brain = self.fake_brain()
        with patch.object(agent, 'collect_jobs', return_value=self.source_success([onsite, remote])), \
             patch.object(agent, 'Brain', return_value=brain):
            info = agent.pipeline(cfg, profile, self.connection)
        self.assertEqual(['new:remote'], info['job_ids'])
        self.assertEqual(1, brain.score.call_count)
        self.assertEqual('remote_filter', self.connection.execute("SELECT scoring_method FROM jobs WHERE id='new:onsite'").fetchone()[0])

    def test_lock_rejects_overlap_and_releases_after_exception(self):
        path = self.root / 'agent.lock'
        with self.assertRaisesRegex(RuntimeError, 'simulated crash'):
            with run_lock(path):
                with self.assertRaises(AlreadyRunning):
                    with run_lock(path):
                        self.fail('overlapping lock acquired')
                raise RuntimeError('simulated crash')
        with run_lock(path):
            self.assertTrue(path.exists())

    def test_linkedin_searches_pace_between_queries(self):
        cfg = copy.deepcopy(self.cfg)
        cfg['boards'] = {'linkedin': True, 'indeed': False}
        cfg['linkedin'] = {'search_delay_seconds': 6, 'max_pages': 2}
        with patch.object(agent.linkedin, 'search', return_value=[]) as li_search, \
             patch.object(agent.time, 'sleep') as sleep:
            agent.collect_jobs(cfg)
        self.assertEqual(2, li_search.call_count)
        for call in li_search.call_args_list:
            self.assertEqual(2, call.kwargs['max_pages'])
        sleep.assert_called_once()
        self.assertGreaterEqual(sleep.call_args.args[0], 6)
        self.assertLessEqual(sleep.call_args.args[0], 9)

    def test_linkedin_descriptions_pace_and_cap_per_run(self):
        cfg = copy.deepcopy(self.cfg)
        cfg['linkedin'] = {'description_delay_seconds': 4, 'max_descriptions_per_run': 2}
        jobs = [posting('linkedin:1', description=''), posting('linkedin:2', description=''),
                posting('linkedin:3', description='')]
        with patch.object(agent, 'collect_jobs', return_value=self.source_success(jobs)), \
             patch.object(agent.linkedin, 'fetch_description', return_value='Python SQL ETL') as fetch, \
             patch.object(agent.time, 'sleep') as sleep, \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            info = agent.pipeline(cfg, self.profile, self.connection)
        self.assertEqual([], info['errors'])
        self.assertEqual(2, fetch.call_count)
        sleep.assert_called_once()
        self.assertGreaterEqual(sleep.call_args.args[0], 4)
        self.assertLessEqual(sleep.call_args.args[0], 6)
        third = self.connection.execute("SELECT scoring_method FROM jobs WHERE id='linkedin:3'").fetchone()[0]
        self.assertEqual('title_only', third)

    def test_linkedin_search_failure_skips_descriptions_without_double_penalty(self):
        db.save_job(self.connection, posting('linkedin:queued', description=''))
        failed_sources = [{'source': 'linkedin: data analyst @ Seattle', 'board': 'linkedin',
                           'status': 'failed', 'count': 0, 'error': 'HTTP 429'}]
        with patch.object(agent, 'collect_jobs', return_value=([], failed_sources, ['HTTP 429'])), \
             patch.object(agent.linkedin, 'fetch_description') as fetch, \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        fetch.assert_not_called()
        method = self.connection.execute("SELECT scoring_method FROM jobs WHERE id='linkedin:queued'").fetchone()[0]
        self.assertEqual('title_only', method)
        failures = self.connection.execute("SELECT failures FROM source_health WHERE source='linkedin'").fetchone()[0]
        self.assertEqual(1, failures)

    def test_disabled_linkedin_board_skips_description_fetches(self):
        cfg = copy.deepcopy(self.cfg)
        cfg['boards'] = {'linkedin': False, 'indeed': False}
        db.save_job(self.connection, posting('linkedin:queued', description=''))
        with patch.object(agent, 'collect_jobs', return_value=([], [], [])), \
             patch.object(agent.linkedin, 'fetch_description') as fetch, \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            agent.pipeline(cfg, self.profile, self.connection)
        fetch.assert_not_called()
        method = self.connection.execute("SELECT scoring_method FROM jobs WHERE id='linkedin:queued'").fetchone()[0]
        self.assertEqual('title_only', method)


if __name__ == '__main__':
    unittest.main()


class TitleOnlyRereadTests(PipelineTests):
    def test_title_only_matches_are_read_again_when_linkedin_answers(self):
        self.connection.execute(
            "INSERT INTO jobs (id,board,title,company,location,url,description,score,score_reason,scoring_method,first_seen)"
            " VALUES ('linkedin:77','linkedin','Data Engineer','Acme','Remote - United States','https://www.linkedin.com/jobs/view/77/',"
            "'',80,'title only','title_only',?)", (agent.time.time(),))
        self.connection.commit()
        with patch.object(agent, 'collect_jobs', return_value=self.source_success([])), \
             patch.object(agent.linkedin, 'fetch_description', return_value='Fully remote role. Python SQL ETL') as fetch, \
             patch.object(agent, 'Brain', return_value=self.fake_brain()):
            agent.pipeline(copy.deepcopy(self.cfg), self.profile, self.connection)
        row = self.connection.execute("SELECT description, scoring_method FROM jobs WHERE id='linkedin:77'").fetchone()
        self.assertEqual(1, fetch.call_count)
        self.assertIn('Python SQL ETL', row[0])
        self.assertNotEqual('title_only', row[1])
