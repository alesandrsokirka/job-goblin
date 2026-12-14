"""Offline browser regression tests. No personal profile or live job site is used."""
import unittest
from unittest.mock import Mock

from job_agent import apply_window as aw
from job_agent.scrapers.greenhouse import title_matches


class HandoffTests(unittest.TestCase):
    def test_board_and_sign_in_urls_do_not_receive_details(self):
        for url in ('https://www.linkedin.com:443/jobs/view/1', 'https://www.indeed.com./apply',
                    'https://accounts.google.com/user', 'https://auth.example.org/',
                    'https://example.org/login', 'https://127.0.0.1/form', 'http://example.org/form'):
            self.assertFalse(aw.handoff_target(url), url)
        self.assertTrue(aw.handoff_target('https://careers.example.org/jobs/1234'))

    def test_new_titles_follow_search_preferences(self):
        search = [{'keywords': 'data engineer'}]
        self.assertTrue(title_matches('Senior Software Engineer, Data Platform', search))
        self.assertFalse(title_matches('Data Platform Engineer Intern', search))
        self.assertFalse(title_matches('Reporting Analyst', search))

    def test_assisted_tabs_require_current_destination_and_never_submit(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context()
            board = '<a target="_blank" rel="noopener" href="https://jobs.example.org/1">Apply</a>'
            form = ('<form><label>Email<input type="email"></label><label>First name<input></label>'
                    '<button type="submit">Submit application</button></form>')
            context.route('**/*', lambda route: route.fulfill(
                content_type='text/html',body=board if 'linkedin.com' in route.request.url else form))
            for new_tab in (True, False):
                done = Mock()
                w = aw.ApplyWindow(done)
                w.headless = True
                p = context.new_page()
                p.goto('https://www.linkedin.com/jobs/view/1')
                item = dict(job_id='x', bridge=True, profile={'name':'Test Person','email':'test@example.org'},
                            note='', files={}, job={}, labels={}, seen={})
                tracked = {p:item}
                w._follow(p,item,tracked)
                w._watch(p,item,tracked)
                self.assertEqual('board',w.snapshot()['x']['state'])
                if new_tab:
                    with context.expect_page() as popup:
                        p.locator('a').click()
                    p = popup.value
                    p.wait_for_load_state()
                else:
                    p.goto('https://jobs.example.org/1')
                self.assertIn(p,tracked)
                w._watch(p,item,tracked)
                self.assertEqual('',p.locator('input').first.input_value())
                old = w.snapshot()['x']['ticket']
                p.goto('https://other.example.org/2')
                w._approve_page(tracked,'x',old)
                w._watch(p,item,tracked)
                self.assertEqual('',p.locator('input').first.input_value())
                with self.assertRaises(ValueError):
                    w.approve('x',old)
                w.approve('x',w.snapshot()['x']['ticket'])
                w._approve_page(tracked,*w.commands.get_nowait()[1])
                w._watch(p,item,tracked)
                self.assertEqual('test@example.org',p.locator('input').first.input_value())
                self.assertEqual('Test',p.locator('input').last.input_value())
                p.locator('input').first.fill('edited@example.org')
                p.evaluate("""() => document.querySelector('form').insertAdjacentHTML(
                    'beforeend','<label>Last name<input></label>')""")
                w.refill('x')
                self.assertEqual(('refill','x'),w.commands.get_nowait())
                item.update(filled_url=None, tries=0, refill=True)
                w._watch(p,item,tracked)
                self.assertEqual('Person',p.locator('input').last.input_value())
                self.assertEqual('edited@example.org',p.locator('input').first.input_value())
                self.assertEqual('https://other.example.org/2',p.url)
                done.assert_not_called()
            browser.close()
