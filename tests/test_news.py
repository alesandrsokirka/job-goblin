import datetime as dt
import unittest
from email.utils import format_datetime
from unittest.mock import Mock, patch

import requests

from job_agent.news import fetch_context, parse_feed


NOW = dt.datetime(2026, 12, 9, 16, 0, tzinfo=dt.timezone.utc)


def item(title="Reliable data agents", url="https://example.com/story", date=None,
         summary="A test summary."):
    published = format_datetime(NOW - dt.timedelta(days=1)) if date is None else date
    return (f"<item><title>{title}</title><link>{url}</link><pubDate>{published}</pubDate>"
            f"<description><![CDATA[{summary}]]></description></item>")


def feed(*items):
    return ("<rss><channel>" + "".join(items) + "</channel></rss>").encode()


def response_for(data):
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.iter_content.return_value = [data]
    return response


class NewsTests(unittest.TestCase):
    def test_recent_article_retains_date_title_and_link(self):
        article = parse_feed(feed(item()), now=NOW)[0]
        self.assertEqual(article["published"], "2026-12-08")
        self.assertEqual(article["title"], "Reliable data agents")
        self.assertEqual(article["url"], "https://example.com/story")

    def test_old_future_and_invalid_dates_are_skipped(self):
        data = feed(
            item(title="Old", date=format_datetime(NOW - dt.timedelta(days=15))),
            item(title="Future", date=format_datetime(NOW + dt.timedelta(minutes=1))),
            item(title="Broken", date="nonsense"),
            item(title="Current"))
        self.assertEqual([a["title"] for a in parse_feed(data, now=NOW)], ["Current"])

    def test_exact_age_boundary_is_inclusive(self):
        data = feed(item(date=format_datetime(NOW - dt.timedelta(days=14))))
        self.assertEqual(len(parse_feed(data, now=NOW, max_age_days=14)), 1)
        self.assertEqual(parse_feed(data, now=NOW, max_age_days=13), [])

    def test_timezone_offsets_are_compared_as_instants(self):
        data = feed(item(date="Wed, 09 Dec 2026 08:00:00 -0800"))
        self.assertEqual(len(parse_feed(data, now=NOW)), 1)

    def test_undated_items_are_not_presented_as_news(self):
        data = b"<rss><channel><item><title>Unverified date</title><link>https://example.com/</link></item></channel></rss>"
        self.assertEqual(parse_feed(data, now=NOW), [])

    def test_plain_http_javascript_and_file_urls_are_rejected(self):
        data = feed(*(item(url=url) for url in (
            "http://example.com/story", "javascript:alert(1)", "file:///C:/private")))
        self.assertEqual(parse_feed(data, now=NOW), [])

    def test_https_link_requires_host(self):
        self.assertEqual(parse_feed(feed(item(url="https:///missing-host")), now=NOW), [])

    def test_html_summary_is_plain_text_and_bounded(self):
        article = parse_feed(feed(item(title="x" * 400,
            summary="<p>Hello <b>data</b></p><script>alert('x')</script>" + "z" * 1000)), now=NOW)[0]
        self.assertTrue(article["summary"].startswith("Hello data"))
        self.assertNotIn("<", article["summary"])
        self.assertNotIn("alert", article["summary"])
        self.assertEqual(len(article["summary"]), 900)
        self.assertEqual(len(article["title"]), 250)

    def test_doctype_and_entities_are_rejected(self):
        declarations = [b'<!DOCTYPE rss [<!ENTITY text "Injected">]>',
                        b'<!DOCTYPE rss SYSTEM "file:///private">']
        for declaration in declarations:
            with self.subTest(declaration=declaration), self.assertRaises(ValueError):
                parse_feed(declaration + feed(item()), now=NOW)

    def test_utf16_doctype_is_also_rejected(self):
        payload = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE rss [<!ENTITY text "Injected">]><rss><channel/></rss>'
        with self.assertRaises(ValueError):
            parse_feed(payload.encode("utf-16"), now=NOW)

    @patch("job_agent.news.requests.get")
    def test_disabled_news_makes_no_requests(self, get):
        self.assertIsNone(fetch_context({"news": {"enabled": False}}))
        get.assert_not_called()

    @patch("job_agent.news.parse_feed")
    @patch("job_agent.news.requests.get")
    def test_download_limit_rejects_feed_before_parsing(self, get, parse):
        get.return_value = response_for(b"x" * 2_000_001)
        self.assertIsNone(fetch_context({"news": {"feeds": ["https://example.com/rss"]}}))
        parse.assert_not_called()

    @patch("job_agent.news.requests.get")
    def test_fallback_feed_after_request_failure(self, get):
        current_date = format_datetime(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1))
        get.side_effect = [requests.ConnectionError("offline"),
                           response_for(feed(item(date=current_date)))]
        result = fetch_context({"news": {"feeds": ["https://one.example/rss", "https://two.example/rss"]}})
        self.assertEqual(result["title"], "Reliable data agents")
        self.assertNotIn("_date", result)
        self.assertEqual(get.call_count, 2)

    @patch("job_agent.news.requests.get")
    def test_fallback_feed_after_empty_feed(self, get):
        current_date = format_datetime(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1))
        get.side_effect = [response_for(feed()), response_for(feed(item(date=current_date)))]
        self.assertIsNotNone(fetch_context({"news": {"feeds": ["https://one.example/rss", "https://two.example/rss"]}}))

    @patch("job_agent.news.requests.get", side_effect=requests.Timeout("slow"))
    def test_feed_attempts_are_bounded(self, get):
        feeds = [f"https://{index}.example/rss" for index in range(10)]
        self.assertIsNone(fetch_context({"news": {"feeds": feeds}}))
        self.assertEqual(get.call_count, 3)


if __name__ == "__main__":
    unittest.main()
