import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent import digest


class DigestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.cfg = {"output": {"dir": str(self.output)}, "min_score": 55,
                    "boards": {"linkedin": True}}

    def build(self, jobs=None, info=None):
        path = digest.build(jobs or [], self.cfg, info)
        return path, path.read_text(encoding="utf-8")

    def test_untrusted_content_is_escaped_and_executable_urls_disabled(self):
        job = {"title": '<script>alert("title")</script>',
               "board": '<img src=x onerror="alert(1)">', "score": 80,
               "url": "javascript:alert(1)", "company": "A & B",
               "description": "</pre><script>bad()</script>",
               "cover_letter": "</pre><img src=x>", "score_reason": "<unsafe>"}
        _, page = self.build([job], {"errors": ["<script>source error</script>"],
                                    "source_results": [{"board": "<source>",
                                                        "error": "<failed>"}]})
        self.assertNotIn("<script>", page)
        self.assertNotIn("<img", page)
        self.assertNotIn("javascript:", page)
        self.assertIn("A &amp; B", page)
        self.assertIn("&lt;script&gt;source error&lt;/script&gt;", page)
        self.assertIn("&lt;failed&gt;", page)
        self.assertIn("Posting link unavailable.", page)

    def test_posting_links_are_http_and_open_safely(self):
        _, page = self.build([{"title": "Analyst", "score": 77,
                               "url": "https://example.com/job?a=1&b=2"}])
        self.assertIn('href="https://example.com/job?a=1&amp;b=2"', page)
        self.assertIn('target="_blank" rel="noopener noreferrer"', page)
        for value in ["data:text/html,x", "file:///C:/private", "//example.com/a",
                      "https://", "https://[broken", "https://example.com/\njob"]:
            with self.subTest(value=value):
                self.assertIsNone(digest._safe_url(value))

    def test_failed_search_is_not_reported_as_no_new_matches(self):
        _, page = self.build(info={"status": "failed", "collected": 0,
                                   "errors": ["LinkedIn returned HTTP 429"]})
        self.assertIn("Search could not complete", page)
        self.assertIn("LinkedIn returned HTTP 429", page)
        self.assertNotIn("No new matches this run", page)
        _, success = self.build(info={"status": "success", "collected": 8})
        self.assertIn("No new matches this run", success)
        self.assertIn("<strong>8</strong>", success)

    def test_latest_matches_newest_archive_and_archives_are_unique(self):
        first, _ = self.build(info={"collected": 1})
        second, content = self.build(info={"collected": 2})
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists())
        self.assertEqual((self.output / "latest.html").read_text(encoding="utf-8"),
                         content)
        self.assertFalse(list(self.output.glob("*.tmp")))

    def test_queue_and_keyword_fallback_are_visible(self):
        _, page = self.build(info={"new_jobs": 125, "processed": 35, "queued": 90,
                                   "letters": 0, "scoring": "keywords"})
        self.assertIn("New jobs saved", page)
        self.assertIn("Evaluated this run: 35", page)
        self.assertIn("Waiting for evaluation: 90", page)
        self.assertIn("Scoring at finish: Keyword estimates", page)

    def test_relative_output_is_anchored_to_project(self):
        self.cfg["output"]["dir"] = "reports"
        with patch.object(digest, "ROOT", self.output):
            path, _ = self.build()
        self.assertEqual(path.parent, self.output / "reports")

    def test_failed_atomic_replace_preserves_existing_latest(self):
        target = self.output / "latest.html"
        target.write_text("previous report", encoding="utf-8")
        with patch.object(digest.os, "replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                digest._atomic_write(target, "new report")
        self.assertEqual(target.read_text(encoding="utf-8"), "previous report")
        self.assertFalse(list(self.output.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
