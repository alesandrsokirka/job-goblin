import sys
import types
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import requests
from bs4 import BeautifulSoup
from job_agent.scrapers import indeed, linkedin


def linkedin_card(job_id="123", urn=True):
    attribute = f'data-entity-urn="urn:li:jobPosting:{job_id}"' if urn else ""
    return (f'<li><div {attribute}>'
            f'<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/data-analyst-{job_id}/"></a>'
            '<h3 class="base-search-card__title">Data Analyst</h3>'
            '<h4 class="base-search-card__subtitle">Example Company</h4>'
            '<span class="job-search-card__location">Seattle, WA</span>'
            '<time datetime="2026-12-09">Today</time></div></li>')


def response(text, status=200):
    return types.SimpleNamespace(text=text, status_code=status, url="https://www.linkedin.com/jobs-guest/search")


class LinkedInTests(unittest.TestCase):
    def test_nested_urn_and_plain_url_id(self):
        for urn in (True, False):
            with self.subTest(urn=urn):
                card = BeautifulSoup(linkedin_card(urn=urn), "html.parser").li
                self.assertEqual("123", linkedin._job_id_from_urn(card))

    @patch.object(linkedin.time, "sleep")
    @patch.object(linkedin.requests, "get")
    def test_repeated_page_stops_and_deduplicates(self, get, sleep):
        get.return_value = response(linkedin_card() * 2)
        results = linkedin.search("data analyst", "Seattle", max_results=25)
        self.assertEqual(["linkedin:123"], [job["id"] for job in results])
        self.assertEqual(2, get.call_count)
        self.assertEqual(1, sleep.call_count)

    @patch.object(linkedin.time, "sleep")
    @patch.object(linkedin.requests, "get")
    def test_finite_pages_and_remote_filter(self, get, sleep):
        get.side_effect = [response(linkedin_card(str(number))) for number in range(4)]
        results = linkedin.search("analyst", "Seattle", max_results=100, max_pages=2, remote_only=True)
        self.assertEqual(2, len(results))
        self.assertEqual(2, get.call_count)
        self.assertIn("f_WT=2", get.call_args.args[0])

    @patch.object(linkedin.requests, "get")
    def test_http_errors_are_not_empty_success(self, get):
        for status in (403, 429, 500):
            with self.subTest(status=status):
                get.return_value = response("", status)
                with self.assertRaisesRegex(linkedin.SourceError, str(status)):
                    linkedin.search("analyst", "Seattle")

    @patch.object(linkedin.requests, "get", side_effect=requests.Timeout("timeout"))
    def test_network_error_is_reported(self, get):
        with self.assertRaisesRegex(linkedin.SourceError, "request failed"):
            linkedin.search("analyst", "Seattle")

    @patch.object(linkedin.requests, "get")
    def test_login_and_unparseable_pages_fail(self, get):
        for content in ("<title>Sign In</title>", "<li>New layout</li>", "<html>Something changed</html>"):
            with self.subTest(content=content):
                get.return_value = response(content)
                with self.assertRaises(linkedin.SourceError):
                    linkedin.search("analyst", "Seattle")

    @patch.object(linkedin.requests, "get")
    def test_max_results_has_no_extra_request_or_sleep(self, get):
        get.return_value = response(linkedin_card())
        with patch.object(linkedin.time, "sleep") as sleep:
            results = linkedin.search("analyst", "Seattle", max_results=1)
        self.assertEqual(1, len(results))
        self.assertEqual(1, get.call_count)
        sleep.assert_not_called()

    @patch.object(linkedin.requests, "get")
    def test_description_failure_is_reported(self, get):
        get.return_value = response("<html>Unavailable</html>")
        with self.assertRaisesRegex(linkedin.SourceError, "description unavailable"):
            linkedin.fetch_description({"id": "linkedin:123"})


class IndeedTests(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()
        self.page.title.return_value = "Job Search | Indeed"
        self.page.goto.return_value.status = 200
        self.page.query_selector.return_value = None
        self.page.query_selector_all.return_value = []
        self.page.locator.return_value.inner_text.return_value = ""
        self.context = MagicMock()
        self.context.pages = [self.page]
        self.playwright = MagicMock()
        self.playwright.chromium.launch_persistent_context.return_value = self.context
        self.manager = MagicMock()
        self.manager.__enter__.return_value = self.playwright
        self.module = types.ModuleType("playwright.sync_api")
        self.module.sync_playwright = MagicMock(return_value=self.manager)
        self.modules = patch.dict(sys.modules, {"playwright.sync_api": self.module})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_verification_stops_and_closes_context(self):
        self.page.title.return_value = "Additional Verification Required"
        with self.assertRaisesRegex(indeed.SourceError, "requires verification"):
            indeed.search("analyst", "Seattle", headless=True)
        self.context.close.assert_called_once()
        kwargs = self.playwright.chromium.launch_persistent_context.call_args.kwargs
        self.assertTrue(kwargs["headless"])
        self.assertNotIn("args", kwargs)

    def test_browser_start_failure_is_reported(self):
        self.playwright.chromium.launch_persistent_context.side_effect = RuntimeError("Browser missing")
        with self.assertRaisesRegex(indeed.SourceError, "Browser missing"):
            indeed.search("analyst", "Seattle")

    def test_http_error_is_reported(self):
        self.page.goto.return_value.status = 429
        with self.assertRaisesRegex(indeed.SourceError, "HTTP 429"):
            indeed.search("analyst", "Seattle")
        self.context.close.assert_called_once()

    def test_empty_known_result_page_is_success(self):
        self.page.locator.return_value.inner_text.return_value = "Your search did not match any jobs."
        self.assertEqual([], indeed.search("analyst", "Seattle"))

    def test_unrecognized_empty_page_is_error(self):
        self.page.locator.return_value.inner_text.return_value = "An unknown page"
        with self.assertRaisesRegex(indeed.SourceError, "unexpected page"):
            indeed.search("analyst", "Seattle")

    @patch.object(indeed.time, "sleep")
    @patch.object(indeed, "_parse_card")
    def test_duplicate_pages_stop(self, parse, sleep):
        self.page.query_selector.side_effect = lambda selector: (
            object() if "pagination-page-next" in selector else None
        )
        self.page.query_selector_all.return_value = [object(), object()]
        parse.return_value = {"id": "indeed:abc", "title": "Data Analyst"}
        jobs = indeed.search("analyst", "Seattle", max_results=25)
        self.assertEqual(1, len(jobs))
        self.assertEqual(2, self.page.goto.call_count)
        self.context.close.assert_called_once()

    @patch.object(indeed.time, "sleep")
    @patch.object(indeed, "_parse_card")
    def test_unique_pages_obey_page_cap(self, parse, sleep):
        self.page.query_selector.side_effect = lambda selector: (
            object() if "pagination-page-next" in selector else None
        )
        self.page.query_selector_all.return_value = [object()]
        parse.side_effect = [{"id": "indeed:a"}, {"id": "indeed:b"}]
        self.assertEqual(2, len(indeed.search("analyst", "Seattle", max_pages=2)))
        self.assertEqual(2, self.page.goto.call_count)

    def test_non_integral_days_round_up(self):
        url = indeed._build_url("www.indeed.com", "data analyst", "Seattle", 25, 0, False)
        self.assertEqual(["2"], parse_qs(urlsplit(url).query)["fromage"])


if __name__ == "__main__":
    unittest.main()
