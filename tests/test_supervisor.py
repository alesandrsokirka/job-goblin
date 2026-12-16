"""Supervisor, AI setup and onboarding tests (no network, no real model)."""
import base64
import contextlib
import copy
import io
from pathlib import Path
import tempfile
import yaml
import time
import json
import unittest
import zipfile
from unittest.mock import MagicMock, patch

import app
import main as agent
from job_agent import ai_setup, db, onboarding, supervisor
from job_agent.notes import compose_note

RESUME = """Jordan Lee
Seattle, WA
Data Analyst with five years of experience in SQL, Python and Tableau.
Experience
Acme Corp — Data Analyst — 2020-2025
• Built a Python ETL pipeline that cut monthly reporting time from 20 hours to 2 hours.
• Created Tableau dashboards used by 40 managers across three regions.
Education
B.S. Statistics, University of Washington
"""


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(':memory:')
        self.addCleanup(self.conn.close)

    def test_blocks_escalate_and_success_resets(self):
        now = 1_000_000
        first = supervisor.record_failure(self.conn, 'linkedin', 'LinkedIn rate limit (HTTP 429)', now)
        self.assertEqual(now + 2 * 3600, first)
        second = supervisor.record_failure(self.conn, 'linkedin', 'HTTP 429', now)
        self.assertEqual(now + 6 * 3600, second)
        third = supervisor.record_failure(self.conn, 'linkedin', 'HTTP 429', now)
        fourth = supervisor.record_failure(self.conn, 'linkedin', 'HTTP 429', now)
        self.assertEqual(now + 24 * 3600, third)
        self.assertEqual(third, fourth)
        self.assertIn('linkedin', supervisor.paused_sources(self.conn, now + 1))
        supervisor.record_success(self.conn, 'linkedin', now + 2)
        self.assertEqual({}, supervisor.paused_sources(self.conn, now + 3))

    def test_ordinary_errors_pause_only_after_repeats(self):
        now = 1_000_000
        self.assertEqual(0, supervisor.record_failure(self.conn, 'indeed', 'page layout changed', now))
        self.assertEqual(0, supervisor.record_failure(self.conn, 'indeed', 'page layout changed', now))
        self.assertGreater(supervisor.record_failure(self.conn, 'indeed', 'page layout changed', now), now)

    def test_collect_skips_paused_board_and_keeps_others(self):
        cfg = {'catalog_boards': False, 'boards': {'linkedin': True, 'indeed': True},
               'searches': [{'keywords': 'a', 'location': 'US'}, {'keywords': 'b', 'location': 'US'}]}
        with patch.object(agent.linkedin, 'search') as linkedin, \
             patch.object(agent.indeed, 'search', return_value=[]) as indeed:
            _, results, errors = agent.collect_jobs(cfg, {'linkedin': time.time() + 60})
        linkedin.assert_not_called()
        self.assertEqual(2, indeed.call_count)
        self.assertEqual([], errors)
        self.assertEqual(['paused', 'success', 'success'], [r['status'] for r in results])

    def test_record_sources_one_verdict_per_board(self):
        results = [{'board': 'linkedin', 'status': 'failed', 'error': 'HTTP 429'},
                   {'board': 'indeed', 'status': 'success'}, {'board': 'indeed', 'status': 'success'},
                   {'board': 'greenhouse:x', 'status': 'paused'}]
        supervisor.record_sources(self.conn, results, now=100)
        health = {h['source']: h for h in supervisor.source_health(self.conn, now=101)}
        self.assertEqual(1, health['linkedin']['failures'])
        self.assertEqual(0, health['indeed']['failures'])
        self.assertNotIn('greenhouse:x', health)


class OverrideAndReviewTests(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(':memory:')
        self.addCleanup(self.conn.close)
        self.cfg = {'min_score': 55, 'boards': {'linkedin': True}, 'ollama': {'model': 'qwen3:8b'}}

    def test_overrides_are_bounded_and_revertible(self):
        supervisor.set_override(self.conn, self.cfg, 'min_score', 99)
        cfg = supervisor.apply_overrides(copy.deepcopy(self.cfg), self.conn)
        self.assertEqual(85, cfg['min_score'])
        self.assertEqual(55, supervisor.overrides(self.conn)[0]['previous'])
        with self.assertRaises(ValueError):
            supervisor.set_override(self.conn, self.cfg, 'output.dir', '/tmp')
        with self.assertRaises(ValueError):
            supervisor.set_override(self.conn, self.cfg, 'ollama.model', 'bad model; rm -rf')
        self.assertTrue(supervisor.revert_override(self.conn, 'min_score'))
        self.assertEqual(55, supervisor.apply_overrides(copy.deepcopy(self.cfg), self.conn)['min_score'])

    def test_ai_review_can_rank_but_not_invent_suggestions(self):
        for _ in range(4):
            supervisor.record_failure(self.conn, 'linkedin', 'HTTP 429')
        brain = MagicMock(online=True)
        brain.generate_json.return_value = {'advice': 'Consider turning LinkedIn off for now.',
                                            'show': ['invented:thing', 'board:linkedin:off']}
        result = supervisor.review(self.conn, self.cfg, {'status': 'degraded', 'scoring': 'ollama', 'errors': []}, brain)
        self.assertEqual('ai', result['method'])
        self.assertTrue(result['summary'].startswith('This search found 0 new postings'))
        self.assertTrue(result['summary'].endswith('Consider turning LinkedIn off for now.'))
        brain.generate_json.return_value = {'advice': 'No candidates were processed, 0 of 3.', 'show': []}
        self.assertEqual('rules', supervisor.review(self.conn, self.cfg, {'errors': []}, brain)['method'])
        brain.generate_json.return_value = {'advice': 'Consider turning LinkedIn off for now.',
                                            'show': ['invented:thing', 'board:linkedin:off']}
        supervisor.review(self.conn, self.cfg, {'errors': []}, brain)
        self.assertEqual(['board:linkedin:off'], [s['id'] for s in result['suggestions']])
        visible = supervisor.visible_suggestions(self.conn, self.cfg, 60)
        self.assertEqual(['board:linkedin:off'], [s['id'] for s in visible])
        suggestion = supervisor.find_suggestion(self.conn, 'board:linkedin:off')
        supervisor.set_override(self.conn, self.cfg, suggestion['key'], suggestion['value'])
        applied = supervisor.apply_overrides(copy.deepcopy(self.cfg), self.conn)
        self.assertFalse(applied['boards']['linkedin'])
        self.assertEqual([], supervisor.visible_suggestions(self.conn, applied, 60))

    def test_review_falls_back_to_rules_when_model_fails(self):
        brain = MagicMock(online=True)
        brain.generate_json.side_effect = RuntimeError('timeout')
        result = supervisor.review(self.conn, self.cfg, {'status': 'success', 'new_jobs': 3, 'matched': 1,
                                                         'scoring': 'keywords', 'errors': []}, brain)
        self.assertEqual('rules', result['method'])
        self.assertIn('3 new postings', result['summary'])
        self.assertIn('notice:ollama', [s['id'] for s in result['suggestions']])

    def test_dismissed_suggestion_is_hidden(self):
        supervisor.review(self.conn, self.cfg, {'scoring': 'keywords', 'errors': []})
        supervisor.dismiss(self.conn, 'notice:ollama')
        self.assertEqual([], supervisor.visible_suggestions(self.conn, self.cfg, 60))

    def test_feedback_examples_need_a_few_decisions(self):
        self.conn.executescript(app.SCHEMA)
        for i, status in enumerate(['saved', 'dismissed']):
            db.save_job(self.conn, {'id': f'j{i}', 'board': 'x', 'title': f'Role {i}', 'company': 'C', 'score': 70})
            self.conn.execute('INSERT INTO app_jobs(job_id,status,updated_at) VALUES (?,?,?)', (f'j{i}', status, i))
        self.assertEqual({}, supervisor.feedback_examples(self.conn))
        db.save_job(self.conn, {'id': 'j9', 'board': 'x', 'title': 'Role 9', 'company': 'C', 'score': 70})
        self.conn.execute("INSERT INTO app_jobs(job_id,status,updated_at) VALUES ('j9','applied',9)")
        examples = supervisor.feedback_examples(self.conn)
        self.assertEqual(['Role 9', 'Role 0'], [e['title'] for e in examples['interested']])
        self.assertEqual(['Role 1'], [e['title'] for e in examples['not_interested']])


class AiSetupTests(unittest.TestCase):
    def test_recommendations_follow_hardware(self):
        pick = lambda **hw: ai_setup.recommend({'gpus': [{'name': 'GPU', 'vram_gb': hw.get('vram', 0)}] if hw.get('vram') else [],
                                                'vram_gb': hw.get('vram', 0), 'ram_gb': hw['ram'],
                                                'free_disk_gb': hw.get('disk', 500)})['recommended']
        self.assertEqual('qwen3:14b', pick(vram=16, ram=32))
        self.assertEqual('qwen3:8b', pick(vram=12, ram=32))
        self.assertEqual('qwen3:4b', pick(ram=16))
        self.assertEqual('qwen3:1.7b', pick(ram=8))
        self.assertIsNone(pick(ram=4))
        self.assertEqual('qwen3:1.7b', pick(vram=12, ram=32, disk=4))
        self.assertIsNone(pick(vram=12, ram=32, disk=1))

    def test_setup_job_rejects_unknown_models(self):
        job = ai_setup.SetupJob('http://localhost:1', lambda *a: None)
        with self.assertRaises(ValueError):
            job.start('evil/model')


class OnboardingTests(unittest.TestCase):
    def test_grounding_rejects_invented_numbers_and_claims(self):
        self.assertTrue(onboarding.grounded('Built a Python ETL pipeline that cut monthly reporting time from 20 hours to 2 hours.', RESUME))
        self.assertFalse(onboarding.grounded('Cut reporting time from 20 hours to 1 hour.', RESUME))
        self.assertFalse(onboarding.grounded('Led a team of engineers building Kubernetes infrastructure.', RESUME))

    def test_ai_draft_keeps_only_resume_facts(self):
        brain = MagicMock(online=True)
        brain.generate_json.return_value = {
            'summary': 'Data Analyst with five years of experience in SQL, Python and Tableau.',
            'skills': ['SQL', 'Python', 'Tableau', 'Kubernetes'],
            'stories': [{'body': 'Created Tableau dashboards used by 40 managers across three regions.',
                         'keywords': ['tableau'], 'question': 'Which dashboards matter most?'},
                        {'body': 'Saved the company $5 million with machine learning.', 'keywords': []}],
            'experience': [{'title': 'Data Analyst', 'company': 'Acme Corp', 'dates': '2020-2025',
                            'highlights': ['Won an award from the CEO for 300% growth.']}]}
        profile, notes, method = onboarding.draft_profile(
            {'name': 'Jordan Lee', 'target_titles': ['Data Analyst'], 'pronouns': 'they'}, RESUME, brain)
        self.assertEqual('ai', method)
        self.assertNotIn('Kubernetes', profile['skills'])
        self.assertEqual(1, len(profile['cover_letter_stories']))
        self.assertIn('40 managers', profile['cover_letter_stories'][0]['body'])
        self.assertEqual([], profile['experience'][0]['highlights'])
        self.assertTrue(any('removed' in n for n in notes))

    def test_rule_draft_without_ai_uses_resume_bullets(self):
        profile, _, method = onboarding.draft_profile({'name': 'Jordan Lee', 'target_titles': ['Data Analyst']}, RESUME)
        self.assertEqual('rules', method)
        self.assertIn('SQL', profile['skills'])
        self.assertIn('20 hours to 2 hours', profile['cover_letter_stories'][0]['body'])
        clean = onboarding.validate_profile(profile)
        self.assertNotIn('resume_text', clean)
        self.assertEqual([{'keywords': 'data analyst', 'location': 'United States', 'remote_only': True}],
                         onboarding.searches_for(clean))
        note = compose_note({'id': 'x', 'title': 'Data Analyst', 'company': 'Co'}, clean)
        self.assertIn('Jordan', note)
        self.assertNotIn('Alex', note)
        self.assertNotIn(' his ', note)

    def test_docx_text_extraction(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            body = ''.join(f'<w:p><w:r><w:t>{line}</w:t></w:r></w:p>' for line in RESUME.splitlines())
            archive.writestr('word/document.xml', f'<w:document><w:body>{body}</w:body></w:document>')
        text = onboarding.extract_text('cv.docx', buffer.getvalue())
        self.assertIn('Acme Corp', text)
        with self.assertRaises(ValueError):
            onboarding.extract_text('cv.exe', b'x' * 500)


class AppSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'config.yaml').write_text('min_score: 55\nsearches: []\nollama:\n  enabled: false\n', encoding='utf-8')
        for p in [patch.object(db, 'DB_PATH', self.root / 'jobs.db'), patch.object(app, 'ROOT', self.root),
                  patch.object(agent, 'ROOT', self.root)]:
            p.start()
            self.addCleanup(p.stop)
        self.state = app.AppState()
        self.state.enabled = False

    def test_first_run_needs_setup_and_blocks_search(self):
        snap = self.state.snapshot()
        self.assertTrue(snap['setup_needed'])
        self.assertFalse(self.state.start_search(manual=True)['started'])

    def test_wizard_creates_profile_and_searches(self):
        text = self.state.upload_resume({'filename': 'cv.txt', 'data': base64.b64encode(RESUME.encode()).decode()})['text']
        draft = self.state.draft_profile({'basics': {'name': 'Jordan Lee', 'target_titles': ['BI Analyst']},
                                          'resume_text': text})
        self.assertEqual('rules', draft['method'])
        self.state.save_profile({'profile': draft['profile']})
        profile = agent.load_yaml('profile.yaml')
        self.assertEqual('Jordan Lee', profile['name'])
        self.assertEqual('bi analyst', agent.load_yaml('config.yaml')['searches'][0]['keywords'])
        self.assertFalse(self.state.snapshot()['setup_needed'])
        self.assertTrue((self.root / 'backups').is_dir())

    def test_supervisor_actions_apply_and_undo(self):
        with contextlib.closing(app.connection()) as c:
            for _ in range(4):
                supervisor.record_failure(c, 'indeed', 'HTTP 403')
            supervisor.review(c, app.load_config(c), {'scoring': 'ollama', 'errors': []})
        self.state.supervisor_action({'action': 'apply', 'id': 'board:indeed:off'})
        self.assertFalse(app.load_config()['boards']['indeed'])
        self.state.supervisor_action({'action': 'revert', 'key': 'boards.indeed'})
        self.assertNotIn('indeed', app.load_config().get('boards', {}))
        self.state.supervisor_action({'action': 'retry_source', 'source': 'indeed'})
        self.assertEqual([], [s for s in self.state.snapshot()['supervisor']['sources'] if s['paused_until']])

    def test_ai_configured_sets_bounded_overrides(self):
        self.state.ai_configured('qwen3:4b', 9999)
        cfg = app.load_config()
        self.assertEqual(('qwen3:4b', 600, True), (cfg['ollama']['model'], cfg['ollama']['timeout'], cfg['ollama']['enabled']))


if __name__ == '__main__':
    unittest.main()


class CoverNoteVoiceTests(unittest.TestCase):
    PROFILE = {'name': 'Alex Example', 'preferred_name': 'Alex', 'pronouns': 'he',
               'skills': ['Python', 'Microsoft SQL Server (T-SQL)', 'dbt', 'Kubernetes'],
               'cover_letter_stories': [{'id': 's', 'keywords': ['sql'], 'body': 'Cut reporting from 20 hours to 1.5.'}]}
    JOB = {'id': 'j1', 'title': 'Data Engineer', 'company': 'Acme',
           'description': 'You will build dbt models and SQL Server pipelines in Python.'}

    def test_all_styles_say_who_built_the_agent_and_why_the_role_was_shortlisted(self):
        for style in ('witty', 'technical', 'concise'):
            for variant in range(3):
                note = compose_note(self.JOB, self.PROFILE, style, variant)
                self.assertIn('Alex', note)
                self.assertIn('Python, Microsoft SQL Server and dbt', note)
                self.assertNotIn('Kubernetes', note)
                self.assertIn('Alex reviews and sends every application personally', note)
                self.assertRegex(note, r'built|brief')

    def test_friend_copy_credits_the_builder_without_claiming_the_friend_built_it(self):
        friend = {**self.PROFILE, 'name': 'Jordan Lee', 'preferred_name': 'Jordan', 'pronouns': 'they'}
        for variant in range(3):
            note = compose_note(self.JOB, friend, 'witty', variant, creator='Alex')
            self.assertNotIn('Jordan built', note)
            self.assertIn('Jordan', note)
        self.assertIn("Alex built; I run Jordan's job search", compose_note(self.JOB, friend, 'technical', creator='Alex'))

    def test_no_skill_overlap_means_no_claimed_requirements(self):
        note = compose_note({'id': 'j2', 'title': 'Barista', 'company': 'Cafe', 'description': 'Make coffee.'}, self.PROFILE)
        self.assertNotIn('calls for', note)


class WindowAndMacTests(unittest.TestCase):
    def test_app_window_uses_edge_or_chrome_app_mode_else_tab(self):
        from job_agent import window
        with patch.object(window, 'app_browser', return_value='C:/edge/msedge.exe'), \
             patch.object(window.subprocess, 'Popen') as popen, patch.object(window.webbrowser, 'open') as tab:
            self.assertEqual('window', window.open_window('http://127.0.0.1:8765'))
        self.assertIn('--app=http://127.0.0.1:8765', popen.call_args.args[0])
        tab.assert_not_called()
        with patch.object(window, 'app_browser', return_value=None), patch.object(window.webbrowser, 'open') as tab:
            self.assertEqual('tab', window.open_window('http://127.0.0.1:8765'))
        tab.assert_called_once()

    def test_apple_silicon_uses_shared_memory(self):
        hw = {'gpus': [{'name': 'Apple M2', 'vram_gb': 10.6, 'shared': True}], 'vram_gb': 10.6,
              'ram_gb': 16, 'free_disk_gb': 100}
        result = ai_setup.recommend(hw)
        self.assertEqual('qwen3:8b', result['recommended'])
        self.assertIn('shared memory', result['why'])

    def test_mac_ollama_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ai_setup.sys, 'platform', 'darwin'), \
             patch.object(ai_setup.shutil, 'which', return_value=None), \
             patch.object(ai_setup, 'MAC_APP_DIRS', (Path(tmp),)):
            self.assertIsNone(ai_setup.ollama_exe())
            cli = Path(tmp) / 'Ollama.app' / 'Contents' / 'Resources' / 'ollama'
            cli.parent.mkdir(parents=True)
            cli.write_text('')
            self.assertEqual(str(cli), ai_setup.ollama_exe())


class OpenJobTests(AppSetupTests):
    def test_open_only_known_safe_job_urls(self):
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'ok', 'board': 'x', 'title': 'T', 'company': 'C', 'url': 'https://example.com/apply', 'score': 80})
            db.save_job(c, {'id': 'bad', 'board': 'x', 'title': 'T', 'company': 'C', 'url': 'javascript:alert(1)', 'score': 80})
        with patch.object(app.window, 'open_external') as opened:
            self.state.open_job({'id': 'ok', 'mark': True})
            opened.assert_called_once_with('https://example.com/apply')
            with self.assertRaises(ValueError):
                self.state.open_job({'id': 'bad'})
            with self.assertRaises(ValueError):
                self.state.open_job({'id': 'missing'})
        with contextlib.closing(app.connection()) as c:
            self.assertEqual('applying', c.execute("SELECT status FROM app_jobs WHERE job_id='ok'").fetchone()[0])


class SalaryTests(unittest.TestCase):
    def test_parses_common_pay_formats_per_year(self):
        from job_agent import salary
        cases = {
            'The base salary range is $120,000 - $150,000 per year.': (120000, 150000),
            'Pay: $45-$60/hr depending on experience': (93600, 124800),
            'Compensation: $130K–$160K + equity': (130000, 160000),
            '$95,000 to $110,000 USD annually': (95000, 110000),
            'We pay $85 an hour': (176800, 176800),
            'Zone A: $100,000-$140,000. Zone B: $90,000-$126,000.': (90000, 140000),
        }
        for text, expected in cases.items():
            result = salary.parse(text)
            self.assertEqual(expected, (result['min'], result['max']), text)
        for text in ('We raised $50 million in funding', '$5 lunch stipend', 'Competitive pay', '401(k) match up to 6%'):
            self.assertIsNone(salary.parse(text), text)
        self.assertEqual('$45–$60/hr', salary.parse('$45-$60/hr')['label'])
        self.assertEqual('$130k–$160k', salary.parse('$130K - $160K')['label'])


class DirectSourceTests(unittest.TestCase):
    SEARCHES = [{'keywords': 'data engineer', 'location': 'United States', 'remote_only': True}]

    def test_lever_and_ashby_postings_convert_and_filter(self):
        from job_agent.scrapers import ashby, lever
        lever_items = [
            {'id': 'a1', 'text': 'Senior Data Engineer', 'workplaceType': 'remote', 'country': 'US',
             'categories': {'location': 'Remote'}, 'hostedUrl': 'https://jobs.lever.co/acme/a1', 'createdAt': 1796000000000,
             'descriptionPlain': 'Build pipelines.', 'salaryRange': {'min': 140000, 'max': 170000, 'currency': 'USD', 'interval': 'per-year-salary'}},
            {'id': 'a2', 'text': 'Data Engineer', 'workplaceType': 'hybrid', 'categories': {'location': 'New York'},
             'hostedUrl': 'https://jobs.lever.co/acme/a2'},
            {'id': 'a3', 'text': 'Recruiter', 'workplaceType': 'remote', 'hostedUrl': 'https://jobs.lever.co/acme/a3'}]
        with patch.object(lever, 'fetch', return_value=lever_items):
            jobs = lever.search_board('acme', 'Acme', self.SEARCHES)
        self.assertEqual(['lever:acme:a1'], [j['id'] for j in jobs])
        self.assertEqual('$140k–$170k', __import__('job_agent.salary', fromlist=['x']).parse(jobs[0]['description'])['label'])
        ashby_items = [
            {'id': 'b1', 'title': 'Data Engineer', 'isRemote': True, 'workplaceType': 'Remote', 'location': 'Remote, AMER',
             'jobUrl': 'https://jobs.ashbyhq.com/acme/b1', 'descriptionPlain': 'SQL', 'publishedAt': '2026-12-01T00:00:00Z',
             'compensation': {'compensationTierSummary': '$150K – $190K • Offers Equity'}},
            {'id': 'b2', 'title': 'Data Engineer', 'isRemote': False, 'location': 'Berlin', 'jobUrl': 'https://jobs.ashbyhq.com/acme/b2'},
            {'id': 'b3', 'title': 'Data Engineer', 'isRemote': True, 'location': 'Remote', 'isListed': False,
             'jobUrl': 'https://jobs.ashbyhq.com/acme/b3'}]
        with patch.object(ashby, 'fetch', return_value=ashby_items):
            jobs = ashby.search_board('acme', 'Acme', self.SEARCHES)
        self.assertEqual(['ashby:acme:b1'], [j['id'] for j in jobs])
        self.assertIn('$150K – $190K', jobs[0]['description'])

    def test_slugs_and_title_matching(self):
        from job_agent import direct
        self.assertEqual(['acmedata', 'acme-data'], direct.slugs('Acme Data, Inc.')[:2])
        self.assertIn('reddit', direct.slugs('Reddit'))
        self.assertTrue(direct.same_role('Sr. Data Engineer', 'Senior Data Engineer'))
        self.assertTrue(direct.same_role('Data Engineer (Remote - US)', 'Data Engineer'))
        self.assertFalse(direct.same_role('Data Engineer', 'Data Engineering Manager'))
        self.assertFalse(direct.same_role('Data Analyst', 'Data Engineer'))

    def test_link_jobs_finds_employer_posting_and_verifies_board(self):
        from job_agent import direct
        conn = db.connect(':memory:')
        self.addCleanup(conn.close)
        db.save_job(conn, {'id': 'linkedin:1', 'board': 'linkedin', 'title': 'Senior Data Engineer', 'company': 'Acme Inc', 'score': 80})
        db.save_job(conn, {'id': 'linkedin:2', 'board': 'linkedin', 'title': 'Data Analyst', 'company': 'Acme Inc', 'score': 70})
        db.save_job(conn, {'id': 'linkedin:3', 'board': 'linkedin', 'title': 'Data Engineer', 'company': 'Nowhere', 'score': 90})
        postings = [{'id': 'ashby:acme:x', 'title': 'Sr. Data Engineer', 'url': 'https://jobs.ashbyhq.com/acme/x'}]
        exists = lambda ats, slug, company: ats == 'ashby' and slug == 'acme'
        with patch.object(direct, '_exists', side_effect=exists) as probe, \
             patch.object(direct, '_board_postings', return_value=postings) as fetch:
            self.assertEqual(1, direct.link_jobs(conn, 55))
            self.assertEqual(1, fetch.call_count)   # one board download per run
            calls = probe.call_count
            self.assertEqual(0, direct.link_jobs(conn, 55))
            self.assertEqual(calls, probe.call_count)  # results are cached
        row = conn.execute("SELECT direct_url,direct_job_id FROM jobs WHERE id='linkedin:1'").fetchone()
        self.assertEqual(('https://jobs.ashbyhq.com/acme/x', 'ashby:acme:x'), tuple(row))
        self.assertIsNone(conn.execute("SELECT direct_url FROM jobs WHERE id='linkedin:2'").fetchone()[0])
        self.assertEqual([{'ats': 'ashby', 'token': 'acme', 'name': 'Acme Inc'}], direct.discovered_boards(conn))
        sources = agent.employer_sources({'catalog_boards': False, 'boards': {'greenhouse': True}}, direct.discovered_boards(conn))
        self.assertEqual([('ashby', 'acme', 'Acme Inc')], sources)


class DirectAppTests(AppSetupTests):
    def test_apply_prefers_employer_site_and_hides_duplicate(self):
        (self.root / 'profile.yaml').write_text("name: Jordan\nskills: [SQL]\ncover_letter_stories:\n  - {id: s, body: 'Built SQL reports for 40 managers.'}\n", encoding='utf-8')
        with contextlib.closing(app.connection()) as c:
            remote = 'Remote - United States'
            db.save_job(c, {'id': 'linkedin:9', 'board': 'linkedin', 'title': 'Data Engineer', 'company': 'Acme', 'location': remote,
                            'url': 'https://www.linkedin.com/jobs/view/9', 'score': 80})
            db.save_job(c, {'id': 'ashby:acme:x', 'board': 'ashby', 'title': 'Data Engineer', 'company': 'Acme', 'location': remote,
                            'url': 'https://jobs.ashbyhq.com/acme/x', 'score': 82})
            db.save_job(c, {'id': 'linkedin:10', 'board': 'linkedin', 'title': 'BI Analyst', 'company': 'Beta', 'location': remote,
                            'url': 'https://www.linkedin.com/jobs/view/10', 'score': 75})
            c.execute("UPDATE jobs SET direct_url='https://jobs.ashbyhq.com/acme/x', direct_job_id='ashby:acme:x' WHERE id='linkedin:9'")
            c.execute("UPDATE jobs SET direct_url='https://boards.greenhouse.io/beta/1', direct_job_id='greenhouse:beta:1' WHERE id='linkedin:10'")
            c.commit()
        jobs = {j['id']: j for j in self.state.snapshot()['jobs']}
        self.assertNotIn('linkedin:9', jobs)                       # duplicate of the employer's own posting
        self.assertTrue(jobs['linkedin:10']['direct'])
        self.assertEqual('https://boards.greenhouse.io/beta/1', jobs['linkedin:10']['apply_url'])
        with patch.object(app.window, 'open_external') as opened:
            self.state.open_job({'id': 'linkedin:10', 'mark': True})
            self.state.open_job({'id': 'linkedin:10'})
            self.state.open_job({'id': 'linkedin:10', 'find': True})
        urls = [call.args[0] for call in opened.call_args_list]
        self.assertEqual(['https://boards.greenhouse.io/beta/1', 'https://www.linkedin.com/jobs/view/10'], urls[:2])
        self.assertTrue(urls[2].startswith('https://duckduckgo.com/?q=%22Beta%22+%22BI+Analyst%22+careers'))


class AiStoryChoiceTests(unittest.TestCase):
    PROFILE = {'name': 'Alex', 'skills': ['SQL'], 'cover_letter_stories': [
        {'id': 'sql', 'keywords': ['sql', 'data engineer'], 'body': 'SQL story body.'},
        {'id': 'ml', 'keywords': ['model'], 'body': 'Model story body.'},
        {'id': 'ops', 'keywords': ['automation'], 'body': 'Automation story body.'}]}
    JOB = {'id': 'j', 'title': 'Data Engineer', 'company': 'Co', 'description': 'SQL pipelines for model training'}

    def brain(self, reply):
        from job_agent.brain import Brain
        with patch.object(Brain, '_ping', return_value=True):
            brain = Brain({'ollama': {}}, self.PROFILE)
        brain._generate = MagicMock(return_value=reply)
        return brain

    def test_model_only_orders_existing_stories(self):
        self.assertEqual(['ml', 'sql'], self.brain('{"story_ids": ["ml", "invented", "sql", "ops"]}').choose_stories(self.JOB))
        broken = self.brain('{"story_ids": ["invented"]}')
        self.assertEqual([], broken.choose_stories(self.JOB))
        self.assertFalse(broken.online)   # a bad answer stops further model calls this run

    def test_note_leads_with_ai_choice_and_falls_back_to_keywords(self):
        self.assertIn('SQL story body.', compose_note(self.JOB, self.PROFILE))
        picked = {**self.JOB, 'story_ids': 'ml,sql'}
        self.assertIn('Model story body.', compose_note(picked, self.PROFILE))
        self.assertIn('SQL story body.', compose_note(picked, self.PROFILE, variant=1))   # "Another angle"
        stale = {**self.JOB, 'story_ids': 'deleted'}
        self.assertIn('SQL story body.', compose_note(stale, self.PROFILE))

    def test_pipeline_saves_ai_choices_for_matches(self):
        conn = db.connect(':memory:')
        self.addCleanup(conn.close)
        brain = MagicMock(online=True)
        brain.score.return_value = (80, 'fits')
        brain.choose_stories.return_value = ['ml', 'sql']
        brain.cover_letter.return_value = ''
        cfg = {'boards': {}, 'searches': [], 'ollama': {'enabled': False}, 'news': {'enabled': False},
               'output': {'dir': tempfile.mkdtemp()}, 'min_score': 55, 'max_cover_letters': 0,
               'direct_links': False, 'catalog_boards': False}
        posting = {'id': 'greenhouse:x:1', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'Co',
                   'location': 'Remote - US', 'url': 'https://example.com/1', 'description': 'SQL'}
        with patch.object(agent, 'collect_jobs', return_value=([posting], [{'source': 'x', 'status': 'success'}], [])), \
             patch.object(agent, 'Brain', return_value=brain), patch.object(agent.news, 'fetch_context', return_value=None):
            agent.pipeline(cfg, self.PROFILE, conn)
        self.assertEqual('ml,sql', conn.execute("SELECT story_ids FROM jobs").fetchone()[0])


class LetterFileTests(unittest.TestCase):
    PROFILE = {'name': 'Jordan Lee', 'email': 'jordan@example.com', 'location': 'Denver, CO'}
    JOB = {'id': 'j1', 'title': 'Data Engineer', 'company': 'Acme / Labs, Inc.'}
    NOTE = 'Hello Acme team — I’m an AI agent.\n\nMy project uses “dbt” and SQL…\n\nJordan reviews every application.'

    def test_pdf_and_word_files_hold_the_note(self):
        from job_agent import letters
        import io, zipfile
        from pypdf import PdfReader
        letter = letters.parts(self.JOB, self.NOTE, self.PROFILE)
        self.assertEqual(3, len(letter['paragraphs']))
        text = PdfReader(io.BytesIO(letters.to_pdf(letter))).pages[0].extract_text()
        for piece in ('Jordan Lee', 'jordan@example.com', 'Re: Data Engineer', 'AI agent', 'reviews every application'):
            self.assertIn(piece, text)
        with zipfile.ZipFile(io.BytesIO(letters.to_docx(letter))) as docx:
            self.assertIn('word/document.xml', docx.namelist())
            xml = docx.read('word/document.xml').decode('utf-8')
        self.assertIn('“dbt”', xml)
        self.assertIn('Re: Data Engineer', xml)
        self.assertEqual('Jordan Lee - Cover Letter - Acme  Labs Inc..pdf', letters.filename(self.JOB, self.PROFILE, 'pdf'))

    def test_pdf_without_system_fonts_still_works(self):
        from job_agent import letters
        with patch.object(letters, '_fonts', return_value=None):
            self.assertTrue(letters.to_pdf(letters.parts(self.JOB, self.NOTE, self.PROFILE)).startswith(b'%PDF'))

    def test_save_writes_file_and_rejects_bad_input(self):
        from job_agent import letters
        folder = tempfile.mkdtemp()
        path = letters.save(self.JOB, self.NOTE, self.PROFILE, 'docx', folder)
        self.assertTrue(path.is_file() and path.suffix == '.docx')
        with self.assertRaises(ValueError):
            letters.save(self.JOB, self.NOTE, self.PROFILE, 'exe', folder)
        with self.assertRaises(ValueError):
            letters.save(self.JOB, '  ', self.PROFILE, 'pdf', folder)


class LetterAppTests(AppSetupTests):
    def test_save_letter_endpoint(self):
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'gh:1', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'Acme',
                            'url': 'https://example.com/1', 'score': 80})
        folder = Path(tempfile.mkdtemp())
        real_save = app.letters.save
        with patch.object(app.letters, 'save', side_effect=lambda *a: real_save(*a, folder=folder)), \
             patch.object(app.window, 'reveal') as reveal:
            result = self.state.save_letter({'id': 'gh:1', 'format': 'pdf', 'note': 'Hello Acme team.'})
            self.state.save_letter({'id': 'gh:1', 'format': 'pdf', 'note': 'Hello again.', 'show': False})
        self.assertTrue((folder / result['name']).read_bytes().startswith(b'%PDF'))
        self.assertEqual(1, reveal.call_count)
        with self.assertRaises(ValueError):
            self.state.save_letter({'id': 'missing', 'format': 'pdf', 'note': 'x'})


class ApplyWindowTests(unittest.TestCase):
    PROFILE = {'name': 'Jordan Lee', 'preferred_name': 'Jordan', 'email': 'j@example.com', 'phone': '555-0100',
               'location': 'Denver, CO', 'linkedin': 'https://linkedin.com/in/j', 'github': 'https://github.com/j',
               'summary': 'Data engineer building SQL and Python pipelines.', 'experience': [{'company': 'Example Corp'}]}
    FILES = {'resume': 'r.pdf', 'letter': 'l.pdf'}

    def f(self, key, label, type='text', **extra):
        return {'key': key, 'label': label, 'type': type, 'tag': 'textarea' if type == 'textarea' else 'input',
                'id': extra.pop('id', ''), 'name': extra.pop('name', ''), 'empty': True, 'combo': False, 'options': [], **extra}

    def test_rules_memory_and_personal_questions(self):
        from job_agent import apply_window as aw
        fields = [self.f('1', 'First Name*'), self.f('2', 'Last Name*'), self.f('3', 'Email*'),
                  self.f('4', 'Attach', 'file', id='resume'), self.f('5', 'Attach', 'file', id='cover_letter'),
                  self.f('6', 'Name Pronunciation'), self.f('7', 'Additional information', 'textarea'),
                  self.f('r:a', 'Are you legally authorized to work in the US?', 'radio', options=['Yes', 'No'], required=True),
                  self.f('r:b', 'Will you require visa sponsorship?', 'radio', options=['Yes', 'No']),
                  self.f('9', 'Gender', 'select', options=['Male', 'Female', 'Decline to self-identify']),
                  self.f('10', 'Type your response', 'textarea'),
                  self.f('11', 'Why this company?', 'textarea'),
                  self.f('12', 'Phone', empty=False)]
        fill, open_fields = aw.plan(fields, self.PROFILE, 'NOTE', self.FILES,
                                    {aw.question_key('Will you require visa sponsorship?'): 'no'})
        got = {k: (v, src) for k, v, _, src in fill}
        self.assertEqual(('Jordan', 'rule'), got['1'])
        self.assertEqual(('Lee', 'rule'), got['2'])
        self.assertEqual(('r.pdf', 'rule'), got['4'])
        self.assertEqual(('l.pdf', 'rule'), got['5'])
        self.assertEqual(('NOTE', 'rule'), got['7'])
        self.assertEqual(('No', 'memory'), got['r:b'])            # the person's earlier answer, matched to the options
        self.assertEqual(('Decline to self-identify', 'rule'), got['9'])
        self.assertNotIn('6', got)
        self.assertNotIn('12', got)                               # never overwrite what is already there
        opened = {f['key']: f['personal'] for f in open_fields}
        self.assertEqual({'6': False, 'r:a': True, '11': False}, opened)   # generic "Type your response" skipped

    def test_ai_answers_are_validated(self):
        from job_agent import apply_window as aw
        fields = [self.f('a', 'How did you hear about us?', 'select', options=['LinkedIn', 'Friend']),
                  self.f('b', 'Years of SQL experience'), self.f('c', 'Tell us about remote work', 'textarea'),
                  self.f('d', 'Preferred tools'), self.f('e', 'Are you authorized to work?', 'radio', options=['Yes', 'No'], personal=True),
                  self.f('g', 'Favorite language'), self.f('h', 'Team size', 'select', options=['1-5', '6-10'])]
        brain = MagicMock(online=True)
        brain.generate_json.return_value = {'answers': [
            {'key': 'a', 'value': 'linkedin'}, {'key': 'b', 'value': '7 years'},
            {'key': 'c', 'value': 'I use Slack and Zoom daily for async rituals and standups.'},
            {'key': 'd', 'value': 'SQL and Python'}, {'key': 'e', 'value': 'Yes'}, {'key': 'g', 'value': None},
            {'key': 'h', 'value': '11-20'}, {'key': 'zzz', 'value': 'x'}]}
        facts = 'PROFILE: Data engineer building SQL and Python pipelines. 4 years.'
        out = aw.ai_answers(brain, fields, facts, {'found_via': 'LinkedIn'})
        self.assertEqual({'a': 'LinkedIn', 'd': 'SQL and Python'}, out)
        prompt = brain.generate_json.call_args.args[0]
        self.assertNotIn('authorized', prompt)                    # personal questions never reach the model
        self.assertEqual({}, aw.ai_answers(None, fields, facts, {}))

    def test_submission_detection_and_urls(self):
        from job_agent import apply_window as aw
        start = 'https://job-boards.greenhouse.io/acme/jobs/1'
        self.assertTrue(aw.submitted(start, start + '/confirmation', '', True))
        self.assertTrue(aw.submitted(start, start, 'Thank you for applying to Acme!', False))
        self.assertFalse(aw.submitted(start, start, 'Thank you for applying to Acme!', True))   # form still there
        self.assertFalse(aw.submitted(start, start, 'Apply for this job', False))
        self.assertEqual('https://jobs.lever.co/acme/123/apply', aw.form_url('https://jobs.lever.co/acme/123'))
        self.assertEqual('https://jobs.ashbyhq.com/acme/9/application', aw.form_url('https://jobs.ashbyhq.com/acme/9'))
        self.assertFalse(aw.supported('https://www.linkedin.com/jobs/view/1'))
        self.assertTrue(aw.supported('https://jobs.lever.co/acme/123'))


class ApplyAppTests(AppSetupTests):
    def test_apply_opens_window_and_submission_marks_applied(self):
        cv = Path(tempfile.mkdtemp()) / 'cv.pdf'
        cv.write_bytes(b'%PDF-1.4')
        (self.root / 'profile.yaml').write_text(yaml.safe_dump({
            'name': 'Jordan Lee', 'email': 'j@example.com', 'phone': '555-0100', 'location': 'Denver, CO',
            'resume_sources': {'pdf': str(cv)}, 'skills': ['SQL']}), encoding='utf-8')
        with contextlib.closing(app.connection()) as c:
            for key, value in (('work_authorized', 'Yes'), ('needs_sponsorship', 'No'), ('salary', '$120,000')):
                self.state.answers_action({'action': 'standard', 'key': key, 'answer': value})
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'gh:1', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'Acme',
                            'location': 'Remote - United States',
                            'url': 'https://job-boards.greenhouse.io/acme/jobs/1', 'score': 80})
            db.save_job(c, {'id': 'li:1', 'board': 'linkedin', 'title': 'Data Engineer', 'company': 'Beta',
                            'url': 'https://www.linkedin.com/jobs/view/1', 'score': 80})
        folder = Path(tempfile.mkdtemp())
        real_save = app.letters.save
        with patch.object(app.letters, 'save', side_effect=lambda *a: real_save(*a, folder=folder)), \
             patch.object(self.state.applier, 'open') as opened, patch.object(app.window, 'open_external') as browser:
            result = self.state.apply({'id': 'gh:1', 'note': 'Hello Acme.'})
            fallback = self.state.apply({'id': 'li:1', 'note': 'Hello Beta.'})
        self.assertEqual('window', result['mode'])
        self.assertTrue(opened.call_args.args[4]['letter'].endswith('.pdf'))
        self.assertEqual('browser', fallback['mode'])
        browser.assert_called_once_with('https://www.linkedin.com/jobs/view/1')
        self.state.application_submitted('gh:1', {'will you require visa sponsorship': 'No'})
        jobs = {j['id']: j for j in self.state.snapshot()['jobs']}
        self.assertEqual('applied', jobs['gh:1']['status'])
        self.assertEqual({'will you require visa sponsorship': 'No'}, self.state.remembered_answers())


class WittyNoteTests(unittest.TestCase):
    PROFILE = {'name': 'Alex', 'pronouns': 'he', 'skills': ['SQL'],
               'cover_letter_stories': [{'id': 's', 'keywords': ['sql'], 'body': 'SQL story.'}]}

    def test_fun_fact_only_when_true_and_ps_in_witty_style(self):
        import time as _t
        from job_agent.notes import stats_line
        now = _t.time()
        stats = {'read': 412, 'kept': 9, 'days': 7, 'since': now - 7 * 86400, 'min_score': 55}
        fresh = {'id': 'x', 'title': 'Data Engineer', 'company': 'Acme', 'first_seen': now, 'score': 80}
        self.assertIn("read 412 postings and passed 9 of them to Alex. You're one of the 9.", stats_line(stats, 'Alex', fresh))
        self.assertEqual('', stats_line(stats, 'Alex', {**fresh, 'first_seen': now - 30 * 86400}))   # older than the window
        self.assertEqual('', stats_line(stats, 'Alex', {**fresh, 'score': 40}))                     # wasn't passed on
        self.assertEqual('', stats_line({**stats, 'read': 5}, 'Alex', fresh))
        witty = compose_note(fresh, self.PROFILE, stats=stats)
        self.assertIn('Exhibit A', witty)
        self.assertIn('\n\nP.S. ', witty)
        self.assertIn('Fun fact', witty)
        plain = compose_note(fresh, self.PROFILE, style='concise', stats=stats)
        self.assertNotIn('P.S.', plain)
        self.assertNotIn('Fun fact', plain)


class ApplyReadinessTests(AppSetupTests):
    def test_missing_resume_or_contacts_blocks_applying(self):
        resume = Path(tempfile.mkdtemp()) / 'cv.pdf'
        full = {'name': 'Jordan Lee', 'email': 'j@example.com', 'phone': '555-0100', 'location': 'Denver, CO',
                'resume_sources': {'pdf': str(resume)}, 'cover_letter_stories': [{'id': 's', 'body': 'x'}]}
        self.assertEqual(3, sum(m.startswith('Answer:') for m in app.apply_readiness(full)['missing']))
        full['standard_answers'] = {'work_authorized': 'Yes', 'needs_sponsorship': 'No', 'salary': '$120,000'}
        self.assertEqual(['Your résumé file'], [m.split(' (')[0] for m in app.apply_readiness(full)['missing']])
        resume.write_bytes(b'%PDF-1.4')
        ready = app.apply_readiness(full, ai_online=False)
        self.assertTrue(ready['ready'])
        self.assertTrue(any('local AI' in w for w in ready['warnings']))
        self.assertIn('Your phone number', app.apply_readiness({**full, 'phone': ''})['missing'])
        (self.root / 'profile.yaml').write_text(yaml.safe_dump({'name': 'Jordan', 'skills': ['SQL']}), encoding='utf-8')
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'gh:1', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'Acme',
                            'url': 'https://job-boards.greenhouse.io/acme/jobs/1', 'score': 80})
        with patch.object(self.state.applier, 'open') as opened:
            result = self.state.apply({'id': 'gh:1', 'note': 'Hi'})
        self.assertEqual('blocked', result['mode'])
        self.assertFalse(opened.called)
        self.assertFalse(self.state.snapshot()['apply_ready']['ready'])


class SubmitClickTests(unittest.TestCase):
    def test_submit_click_plus_accepted_post_counts(self):
        from job_agent import apply_window as aw
        self.assertTrue(aw.submit_request('https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiSubmitSingleApplicationFormAction', 'POST', 200))
        self.assertFalse(aw.submit_request('https://jobs.ashbyhq.com/api/upload-resume', 'POST', 200))
        self.assertFalse(aw.submit_request('https://www.google-analytics.com/collect', 'POST', 204))
        self.assertFalse(aw.submit_request('https://jobs.lever.co/acme/1/apply', 'POST', 422))
        self.assertFalse(aw.submit_request('https://jobs.lever.co/acme/1/apply', 'GET', 200))
        clicked = 1000.0
        state = {'submitAt': clicked * 1000, 'errors': 0}
        self.assertTrue(aw.sent_by_button(state, clicked + 1, clicked + 4))
        self.assertFalse(aw.sent_by_button(state, clicked + 1, clicked + 2))          # still settling
        self.assertFalse(aw.sent_by_button({**state, 'errors': 2}, clicked + 1, clicked + 9))   # form shows errors
        self.assertFalse(aw.sent_by_button(state, clicked - 30, clicked + 9))         # POST happened before the click
        self.assertFalse(aw.sent_by_button({'submitAt': 0}, clicked + 1, clicked + 9))  # never pressed Submit


class StandardAnswerTests(unittest.TestCase):
    def test_standard_questions_fill_every_form(self):
        from job_agent import apply_window as aw
        std = {'work_authorized': 'Yes', 'needs_sponsorship': 'No', 'salary': '$120,000'}
        self.assertEqual('Yes', aw.standard_answer('Are you legally authorized to work in the United States?*', std))
        self.assertEqual('No', aw.standard_answer('Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?', std))
        self.assertEqual('No', aw.standard_answer('Do you need visa sponsorship?', std))
        self.assertEqual('$120,000', aw.standard_answer('What are your salary requirements?*', std))
        self.assertIsNone(aw.standard_answer('Why do you want to work here?', std))
        fields = [{'key': 'r:a', 'label': 'Are you authorized to work in the US?', 'type': 'radio', 'tag': 'radio',
                   'options': ['Yes', 'No'], 'empty': True, 'combo': False},
                  {'key': '2', 'label': 'Will you require sponsorship?', 'type': 'text', 'tag': 'input', 'combo': True,
                   'options': ['Yes, I will require sponsorship', 'No, I will not'], 'empty': True},
                  {'key': '3', 'label': 'Desired salary', 'type': 'text', 'tag': 'input', 'options': [], 'empty': True, 'combo': False}]
        fill, open_fields = aw.plan(fields, {'standard_answers': std}, '', {})
        self.assertEqual({'r:a': 'Yes', '2': 'No, I will not', '3': '$120,000'}, {k: v for k, v, _, _ in fill})
        self.assertEqual([], open_fields)


class LocationOptionTests(unittest.TestCase):
    def test_city_or_state_from_the_list(self):
        from job_agent import apply_window as aw
        states = ['I am outside of the United States', 'Alabama', 'California', 'San Jose, CA', 'Washington']
        self.assertEqual('Washington', aw.location_option('Seattle, WA', states))
        self.assertEqual('San Jose, CA', aw.location_option('San Jose, CA', states))
        self.assertIsNone(aw.location_option('Paris', states))
        field = {'key': '1', 'label': 'Working Location*', 'type': 'text', 'tag': 'input', 'combo': True,
                 'options': states, 'empty': True}
        fill, _ = aw.plan([field], {'location': 'Seattle, WA'}, '', {})
        self.assertEqual([('1', 'Washington')], [(k, v) for k, v, _, _ in fill])


class DuplicateApplicationTests(AppSetupTests):
    def test_same_role_same_company_is_blocked_and_hidden(self):
        remote = 'Remote - United States'
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'gh:1', 'board': 'greenhouse', 'title': 'Senior Data Engineer', 'company': 'Acme Inc',
                            'location': remote, 'url': 'https://job-boards.greenhouse.io/acme/jobs/1', 'score': 80})
            db.save_job(c, {'id': 'li:1', 'board': 'linkedin', 'title': 'Sr. Data Engineer', 'company': 'Acme',
                            'location': remote, 'url': 'https://www.linkedin.com/jobs/view/1', 'score': 80})
            db.save_job(c, {'id': 'li:2', 'board': 'linkedin', 'title': 'Data Analyst', 'company': 'Acme',
                            'location': remote, 'url': 'https://www.linkedin.com/jobs/view/2', 'score': 80})
        self.state.update_job({'id': 'gh:1', 'status': 'applied'})
        self.state.update_job({'id': 'li:1', 'status': 'saved'})
        jobs = {j['id']: j for j in self.state.snapshot()['jobs']}
        self.assertIsNone(jobs['li:2']['applied_before'])               # a different role is fine
        self.assertEqual('gh:1', jobs['li:1']['applied_before']['id'])  # saved copy is flagged, not hidden
        result = self.state.apply({'id': 'li:1', 'note': 'Hi'})
        self.assertEqual('duplicate', result['mode'])
        self.state.update_job({'id': 'li:1', 'status': 'new'})
        self.assertNotIn('li:1', {j['id'] for j in self.state.snapshot()['jobs']})   # new copies are hidden


class WorkModeTests(AppSetupTests):
    def test_modes_filter_jobs_and_searches(self):
        from job_agent import remote
        home = 'Seattle, WA'
        hybrid = {'location': 'Seattle, WA', 'description': 'Hybrid: 2 days in office'}
        far = {'location': 'Austin, TX', 'description': 'On-site'}
        self.assertEqual('hybrid', remote.work_mode(hybrid))
        self.assertFalse(remote.mode_allowed(hybrid, ['remote'], home))
        self.assertTrue(remote.mode_allowed(hybrid, ['remote', 'hybrid'], home))
        self.assertFalse(remote.mode_allowed(far, ['onsite'], home))          # on-site, but not near home
        self.assertTrue(remote.mode_allowed({'location': 'Bellevue, Washington'}, ['onsite'], home))
        searches = [{'keywords': 'data engineer', 'location': 'United States', 'remote_only': True}]
        self.assertEqual(['United States', 'Seattle, WA'],
                         [s['location'] for s in remote.expand_searches(searches, ['remote', 'onsite'], home)])
        self.assertEqual(['Seattle, WA'], [s['location'] for s in remote.expand_searches(searches, ['hybrid'], home)])

    def test_choosing_modes_in_the_app(self):
        (self.root / 'profile.yaml').write_text(yaml.safe_dump({'name': 'Jordan', 'location': 'Seattle, WA', 'skills': ['SQL']}), encoding='utf-8')
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'r', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'A', 'location': 'Remote - US',
                            'url': 'https://example.com/r', 'score': 80})
            db.save_job(c, {'id': 'h', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'B', 'location': 'Seattle, WA',
                            'description': 'Hybrid role', 'url': 'https://example.com/h', 'score': 80})
            c.execute("UPDATE jobs SET score=0, scoring_method='remote_filter' WHERE id='h'")
            c.commit()
        self.assertEqual({'r'}, {j['id'] for j in self.state.snapshot()['jobs']})        # remote only by default
        self.assertEqual(['remote', 'hybrid'], self.state.set_work_modes({'modes': ['hybrid', 'remote', 'bogus']})['modes'])
        with contextlib.closing(app.connection()) as c:
            self.assertIsNone(c.execute("SELECT score FROM jobs WHERE id='h'").fetchone()[0])   # re-scored next search
            c.execute("UPDATE jobs SET score=80 WHERE id='h'"); c.commit()
        jobs = {j['id']: j for j in self.state.snapshot()['jobs']}
        self.assertEqual({'r', 'h'}, set(jobs))
        self.assertEqual('Hybrid', jobs['h']['work_mode'])
        (self.root / 'profile.yaml').write_text(yaml.safe_dump({'name': 'Jordan', 'skills': ['SQL']}), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.state.set_work_modes({'modes': ['onsite']})                        # needs a home city


class LearnedStandardTests(AppSetupTests):
    def test_form_answers_fill_standard_questions(self):
        self.state.remember_answers({
            'are you legally authorized to work in the united states': 'Yes',
            'will you now or in the future require sponsorship for employment visa status': 'No, I will not',
            'what are your salary requirements': '$120,000',
            'where did you hear about us': 'Careers page'})
        with contextlib.closing(app.connection()) as c:
            self.assertEqual({'work_authorized': 'Yes', 'needs_sponsorship': 'No', 'salary': '$120,000'},
                             {k: v for k, v in app.load_standard(c).items() if v})
        self.assertIsNone(app.learned_standard('are you authorized to work in the us', 'Maybe'))
        self.assertTrue(app.BUILD)


class MoreSourcesTests(AppSetupTests):
    def test_catalog_boards_are_searched_unless_turned_off(self):
        from job_agent.catalog import CATALOG
        with_catalog = agent.employer_sources({'boards': {'greenhouse': True}})
        self.assertGreaterEqual(len(with_catalog), len(CATALOG) - 1)
        self.assertEqual([], agent.employer_sources({'catalog_boards': False, 'boards': {'greenhouse': True}}))

    def test_feeds_keep_us_remote_matches_and_respect_limits(self):
        from unittest import mock
        from job_agent.scrapers import feeds
        payload = {'jobs': [
            {'id': 1, 'title': 'Senior Data Engineer', 'company_name': 'A', 'candidate_required_location': 'USA',
             'url': 'https://remotive.com/remote-jobs/data/1', 'publication_date': '2026-12-10T00:00:00', 'description': '<p>SQL</p>'},
            {'id': 2, 'title': 'Data Engineer', 'company_name': 'B', 'candidate_required_location': 'Germany only',
             'url': 'https://remotive.com/remote-jobs/data/2', 'description': ''},
            {'id': 3, 'title': 'Chef', 'company_name': 'C', 'candidate_required_location': 'USA', 'url': 'https://remotive.com/x'}]}
        response = mock.Mock(status_code=200, json=lambda: payload, raise_for_status=lambda: None)
        with mock.patch.object(feeds, 'STATE', self.root / 'feed-times.json'), \
             mock.patch.object(feeds.requests, 'get', return_value=response) as get:
            jobs = feeds.search('remotive', [{'keywords': 'data engineer'}])
            self.assertEqual(['remotive:1'], [j['id'] for j in jobs])
            self.assertIn('remote', jobs[0]['location'].lower())
            self.assertIsNone(feeds.search('remotive', [{'keywords': 'data engineer'}]))   # read again only after 6 h
            self.assertEqual(1, get.call_count)

    def test_links_are_recognised(self):
        from unittest import mock
        from job_agent import addlink
        with mock.patch.object(addlink, 'from_greenhouse', return_value={'id': 'gh'}) as gh, \
             mock.patch.object(addlink, 'from_linkedin', return_value={'id': 'li'}) as li:
            addlink.job_from_link('https://job-boards.greenhouse.io/reddit/jobs/8444915?gh_src=x')
            gh.assert_called_with('reddit', '8444915')
            addlink.job_from_link('https://www.linkedin.com/jobs/collections/recommended/?currentJobId=4123456789')
            li.assert_called_with('4123456789')
        with self.assertRaises(addlink.LinkError):
            addlink.job_from_link('https://jobs.lever.co/palantir')            # a list, not a job
        with self.assertRaises(addlink.LinkError):
            addlink.job_from_link('ftp://example.com/job')

    def test_pasted_job_is_listed_even_when_filters_would_hide_it(self):
        from unittest import mock
        job = {'id': 'web:example-com-job', 'board': 'web', 'title': 'Data Engineer', 'company': 'Example',
               'location': 'Austin, TX', 'url': 'https://example.com/job', 'posted': 'Added from your link',
               'description': 'On-site in Austin. SQL and Python.'}
        with mock.patch.object(app.addlink, 'job_from_link', return_value=job), \
             mock.patch.object(app.threading, 'Thread') as thread:
            result = self.state.add_link({'url': job['url']})
        self.assertFalse(result['scored'])
        thread.return_value.start.assert_called_once()
        listed = {j['id']: j for j in self.state.snapshot()['jobs']}
        self.assertIn(job['id'], listed)                       # on-site and unscored, still shown
        self.assertIsNone(listed[job['id']]['score'])

    def test_job_from_text_extracts_with_ai_and_fallback(self):
        from unittest import mock
        from job_agent import addlink
        brain = mock.Mock(online=True)
        brain.generate_json.return_value = {'title': 'Analytics Engineer', 'company': 'Acme Data', 'location': 'Remote - US'}
        text = 'Analytics Engineer\nAcme Data\nBuild SQL and Python models across dbt and Snowflake.'
        job = addlink.job_from_text(text, url='https://www.linkedin.com/jobs/view/4123456789/', brain=brain)
        self.assertEqual('linkedin:4123456789', job['id'])
        self.assertEqual('linkedin', job['board'])
        self.assertEqual('Analytics Engineer', job['title'])
        self.assertEqual('Acme Data', job['company'])
        self.assertEqual('Remote - US', job['location'])

        offline = addlink.job_from_text(
            'Senior Data Analyst\nCompany: Beacon Health\nLocation: Seattle, WA\nRemote friendly role using SQL and Python.',
            brain=None,
        )
        self.assertTrue(offline['id'].startswith('manual:'))
        self.assertEqual('Senior Data Analyst', offline['title'])
        self.assertEqual('Beacon Health', offline['company'])
        self.assertEqual('Remote - Seattle, WA', offline['location'])

    def test_add_job_text_batch_and_story_selection(self):
        from unittest import mock
        with app.contextlib.closing(app.connection()) as c:
            app.db.save_job(c, {'id': 'linkedin:999888777', 'board': 'linkedin', 'title': 'Data Engineer',
                                'company': 'Beta Corp', 'location': 'Remote', 'url': 'https://www.linkedin.com/jobs/view/999888777/',
                                'description': '', 'score': 60, 'scoring_method': 'title_only'})
        fake_brain = mock.Mock(online=True)
        fake_brain.generate_json.return_value = {'title': 'Data Engineer', 'company': 'Beta Corp', 'location': 'Remote'}
        fake_brain.score.return_value = (92, 'Strong Python and SQL fit')
        fake_brain.choose_stories.return_value = ['s1']
        with mock.patch.object(app, 'Brain', return_value=fake_brain), \
             mock.patch.object(app.threading, 'Thread') as thread:
            res = self.state.add_job({
                'urls': 'https://www.linkedin.com/jobs/view/999888777/',
                'text': 'Data Engineer at Beta Corp. Remote US. Build Python, SQL, and ETL pipelines.',
            })
        self.assertTrue(res['ok'])
        self.assertEqual('linkedin:999888777', res['added'][0]['id'])
        self.assertFalse(res['added'][0]['scored'])
        thread.return_value.start.assert_called_once()
        with mock.patch.object(app, 'Brain', return_value=fake_brain):
            self.state._score_added(thread.call_args.kwargs['args'][0])
        with app.contextlib.closing(app.connection()) as c:
            row = c.execute("SELECT score, story_ids FROM jobs WHERE id='linkedin:999888777'").fetchone()
        self.assertEqual((92, 's1'), (row[0], row[1]))

        with mock.patch.object(app.addlink, 'job_from_link', side_effect=app.addlink.LinkError('LinkedIn rate limit (HTTP 429)')):
            failed = self.state.add_job({'urls': 'https://www.linkedin.com/jobs/view/12345678/'})
        self.assertFalse(failed['ok'])
        self.assertEqual([], failed['added'])
        self.assertTrue(failed['failed'][0]['needs_text'])

    def test_jobicy_feed_keeps_us_remote_matches_and_respects_limits(self):
        from unittest import mock
        from job_agent.scrapers import feeds
        payload = {'jobs': [
            {'id': 501, 'jobTitle': 'Senior Data Engineer', 'companyName': 'CloudCo', 'jobGeo': 'USA',
             'url': 'https://jobicy.com/jobs/501', 'pubDate': '2026-12-10 10:00:00',
             'jobDescription': '<p>Python and SQL pipelines</p>', 'salaryMin': 130000, 'salaryMax': 160000, 'salaryCurrency': 'USD'},
            {'id': 502, 'jobTitle': 'Data Engineer', 'companyName': 'EuroCo', 'jobGeo': 'UK',
             'url': 'https://jobicy.com/jobs/502', 'jobDescription': '<p>SQL</p>'},
            {'id': 503, 'jobTitle': 'Chef', 'companyName': 'FoodCo', 'jobGeo': 'USA',
             'url': 'https://jobicy.com/jobs/503', 'jobDescription': ''}]}
        response = mock.Mock(status_code=200, json=lambda: payload, raise_for_status=lambda: None)
        with mock.patch.object(feeds, 'STATE', self.root / 'feed-times.json'), \
             mock.patch.object(feeds.requests, 'get', return_value=response) as get:
            jobs = feeds.search('jobicy', [{'keywords': 'data engineer'}])
            self.assertEqual(['jobicy:501'], [j['id'] for j in jobs])
            self.assertIn('Pay: $130,000 - $160,000 per year', jobs[0]['description'])
            self.assertIn('remote', jobs[0]['location'].lower())
            self.assertIsNone(feeds.search('jobicy', [{'keywords': 'data engineer'}]))
            self.assertEqual(1, get.call_count)


class NoteCollectionTests(unittest.TestCase):
    PROFILE = {'name': 'Alex Example', 'preferred_name': 'Alex', 'skills': ['Python', 'SQL', 'dbt'],
               'projects': [{'name': 'pipe', 'url': 'https://github.com/x/pipe', 'highlights': ['dbt pipeline with 44 tests.']},
                            {'name': 'router', 'url': 'https://github.com/x/router', 'highlights': ['Routes scanned documents by confidence.']},
                            {'name': 'goblin', 'url': 'https://github.com/x/goblin', 'highlights': ['Local AI job agent.']}],
               'cover_letter_stories': [
                   {'id': 'pipe', 'keywords': ['dbt', 'pipeline'], 'body': 'My pipe project runs dbt with 44 tests.', 'url': 'https://github.com/x/pipe'},
                   {'id': 'router', 'keywords': ['document', 'classification'], 'body': 'My router project routes documents.', 'url': 'https://github.com/x/router'}]}
    JOB = {'id': 'j1', 'title': 'Data Engineer', 'company': 'Acme', 'description': 'Build dbt pipelines in Python and SQL.'}

    def test_note_shows_lead_project_and_the_whole_collection(self):
        from job_agent.notes import compose_note
        note = compose_note(self.JOB, self.PROFILE)
        self.assertIn('Project: https://github.com/x/pipe', note)          # the relevant story leads
        rest = note.split("collection, most relevant first:")[1]
        self.assertIn('router', rest); self.assertIn('goblin', rest)       # nothing is left out
        self.assertNotIn('https://github.com/x/pipe', rest)                 # lead not repeated
        concise = compose_note(self.JOB, self.PROFILE, style='concise')
        self.assertIn('- goblin: https://github.com/x/goblin', concise)

    def test_model_lines_are_used_only_for_their_story(self):
        from job_agent.notes import compose_note
        extra = {'story': 'pipe', 'bridge': "Alex's pipe project and your dbt work speak the same language.",
                 'ps': 'P.S. I read job posts for fun. Acme made it worth it.'}
        note = compose_note(self.JOB, self.PROFILE, flourish=json.dumps(extra))
        self.assertIn(extra['bridge'], note); self.assertIn(extra['ps'], note)
        other = compose_note(self.JOB, self.PROFILE, flourish={**extra, 'story': 'router'})
        self.assertNotIn(extra['bridge'], other)

    def test_fact_check_blocks_invented_details(self):
        from job_agent.brain import flourish_ok
        facts, job = 'My pipe project runs dbt with 44 tests. Python SQL', 'Data Engineer at Acme using dbt'
        self.assertTrue(flourish_ok("Alex's pipe project ran 44 tests, and Acme runs dbt.", facts, job, ['Alex', 'Acme']))
        self.assertFalse(flourish_ok("Alex's project ran 90 tests.", facts, job, ['Alex']))                # new number
        self.assertFalse(flourish_ok('It also used Kubernetes and Spark daily.', facts, job, ['Alex']))     # new tools
        self.assertFalse(flourish_ok('Alex is an expert with 10 years of experience.', facts, job, ['Alex']))
        self.assertFalse(flourish_ok('P.S. I already applied to every role here.', facts, job, ['Alex']))


class ProjectCollectionTests(AppSetupTests):
    def test_saving_projects_creates_and_removes_their_stories(self):
        hand = {'id': 'hand', 'body': 'My pipe project runs dbt.', 'url': 'https://github.com/x/pipe', 'keywords': ['dbt']}
        (self.root / 'profile.yaml').write_text(yaml.safe_dump({'name': 'Jordan', 'skills': ['Python', 'dbt'],
                                                                'cover_letter_stories': [hand]}), encoding='utf-8')
        projects = [{'name': 'pipe', 'url': 'https://github.com/x/pipe', 'highlights': ['dbt pipeline']},
                    {'name': 'Weather Bot', 'url': 'https://github.com/x/weather', 'highlights': ['Python bot that posts forecasts', '']}]
        self.state.save_projects({'projects': projects})
        saved = yaml.safe_load((self.root / 'profile.yaml').read_text(encoding='utf-8'))
        ids = [s['id'] for s in saved['cover_letter_stories']]
        self.assertEqual(['hand', 'p-weather-bot'], ids)                  # hand-written story kept, new one added
        self.assertIn('Python', saved['cover_letter_stories'][1]['keywords'])
        self.assertEqual(['Python bot that posts forecasts'], saved['projects'][1]['highlights'])
        self.state.save_projects({'projects': projects[:1]})
        saved = yaml.safe_load((self.root / 'profile.yaml').read_text(encoding='utf-8'))
        self.assertEqual(['hand'], [s['id'] for s in saved['cover_letter_stories']])   # removed with its project
        with self.assertRaises(ValueError):
            self.state.save_projects({'projects': [{'name': 'x', 'url': 'http://insecure', 'highlights': ['a']}]})


class TrackerTests(AppSetupTests):
    def applied_job(self, days_ago):
        with contextlib.closing(app.connection()) as c:
            db.save_job(c, {'id': 'gh:9', 'board': 'greenhouse', 'title': 'Data Engineer', 'company': 'Acme',
                            'location': 'Remote - United States', 'url': 'https://example.com/9', 'score': 80,
                            'description': 'Fully remote. dbt pipelines in Python.'})
        self.state.update_job({'id': 'gh:9', 'status': 'applied'})
        with contextlib.closing(app.connection()) as c:
            c.execute('UPDATE app_jobs SET applied_at=? WHERE job_id=?', (time.time() - days_ago * 86400, 'gh:9'))
            c.commit()

    def test_follow_up_is_due_after_a_week_until_handled(self):
        self.applied_job(8)
        snap = self.state.snapshot()
        job = next(j for j in snap['jobs'] if j['id'] == 'gh:9')
        self.assertTrue(job['follow_up_due'])
        self.assertEqual(1, snap['tracker']['follow_ups'])
        text = self.state.track({'id': 'gh:9', 'action': 'follow_up_text'})['text']
        self.assertIn('Data Engineer', text); self.assertIn('Acme', text)
        self.state.track({'id': 'gh:9', 'action': 'followed_up'})
        self.assertEqual(0, self.state.snapshot()['tracker']['follow_ups'])

    def test_stages_feed_the_numbers(self):
        self.applied_job(8)
        self.state.track({'id': 'gh:9', 'stage': 'interview'})
        tracker = self.state.snapshot()['tracker']
        self.assertEqual((1, 1, 1, 100, 0), (tracker['applied'], tracker['answered'], tracker['interviews'],
                                             tracker['reply_rate'], tracker['follow_ups']))
        with self.assertRaises(ValueError):
            self.state.track({'id': 'gh:9', 'stage': 'hired-by-magic'})

    def test_interview_prep_uses_only_verified_stories(self):
        profile = {'cover_letter_stories': [{'id': 'pipe', 'keywords': ['dbt'], 'body': 'My pipe project runs dbt with 44 tests.'}]}
        job = {'title': 'Data Engineer', 'company': 'Acme', 'description': 'dbt pipelines'}
        brain = unittest.mock.Mock(online=True)
        brain._posting.return_value = ''
        brain.generate_json.return_value = {'questions': [
            {'question': 'How do you test dbt models?', 'story_id': 'pipe', 'angle': 'Mention the 44 tests.'},
            {'question': 'Tell me about Spark.', 'story_id': 'pipe', 'angle': 'You ran Spark on 900 nodes.'},
            {'question': 'Invented story?', 'story_id': 'nope', 'angle': ''}]}
        prep = app.interview_prep(job, profile, brain)
        self.assertEqual(2, len(prep))                                  # unknown story dropped
        self.assertEqual('Mention the 44 tests.', prep[0]['angle'])
        self.assertEqual('', prep[1]['angle'])                          # invented hint removed, question kept
        self.assertEqual('My pipe project runs dbt with 44 tests.', prep[0]['story'])
        self.assertEqual(4, len(app.interview_prep(job, profile, None)))   # works without AI too


class ClosedPostingTests(unittest.TestCase):
    def test_only_a_clear_404_counts_as_closed(self):
        from job_agent import addlink
        gone, fine = MagicMock(status_code=404), MagicMock(status_code=200)
        job = {'id': 'greenhouse:acme:123'}
        with patch.object(addlink.requests, 'get', return_value=gone):
            self.assertTrue(addlink.posting_closed(job))
            self.assertTrue(addlink.posting_closed({'id': 'linkedin:5', 'direct_job_id': 'lever:acme:ab-12'}))
        with patch.object(addlink.requests, 'get', return_value=fine):
            self.assertFalse(addlink.posting_closed(job))
        with patch.object(addlink.requests, 'get', side_effect=addlink.requests.ConnectionError('offline')):
            self.assertFalse(addlink.posting_closed(job))            # doubt never blocks applying
        with patch.object(addlink.requests, 'get', return_value=gone) as get:
            self.assertFalse(addlink.posting_closed({'id': 'linkedin:5'}))   # job boards are not asked
            get.assert_not_called()
