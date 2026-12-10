import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from feeds import PartialFeedError
from primary_feeds import fetch_source


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)


class PrimaryFeedTests(unittest.TestCase):
    def test_daily_papers_keeps_arxiv_publication_time(self):
        paper = {
            "id": "2612.01234",
            "title": "An AI research paper",
            "publishedAt": "2026-12-06T01:00:00Z",
            "submittedOnDailyAt": "2026-12-09T00:00:00Z",
            "ai_summary": "A short explanation.",
            "upvotes": 7,
        }
        entries = [
            {"paper": paper},
            {"paper": {**paper, "id": "../../index"}},
            {"paper": {**paper, "id": "2612.01235", "publishedAt": "2026-11-30T01:00:00Z"}},
        ]
        with patch("primary_feeds.get_json", return_value=entries):
            records = fetch_source("huggingface", NOW)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["url"], "https://arxiv.org/abs/2612.01234")
        self.assertEqual(records[0]["published_at"], "2026-12-06T01:00:00+00:00")
        self.assertEqual(records[0]["kind"], "paper")
        self.assertEqual(records[0]["score"], 7)

    def test_opentrends_prefers_first_party_link_and_keeps_dated_coverage(self):
        story = {
            "title": "Lab releases a model",
            "summary": "A new release.",
            "firstSeenAt": "2026-12-09T06:00:00Z",
            "primarySource": {
                "url": "https://lab.example/release",
                "name": "AI Lab",
                "firstHand": True,
            },
            "outlets": [
                {"url": "https://lab.example/release", "publishedAt": "2026-12-08T20:00:00Z"},
                {
                    "url": "https://editor.example/report",
                    "title": "A new model from AI Lab",
                    "publishedAt": "2026-12-09T02:00:00Z",
                },
                {"url": "https://third.example/undated"},
            ],
            "score": 72,
        }
        with patch("primary_feeds.get_json", return_value={"stories": [story]}) as request:
            records = fetch_source("opentrends", NOW, backfill=True)

        self.assertIn("window=7d", request.call_args.args[0])
        self.assertEqual(records[0]["url"], "https://lab.example/release")
        self.assertEqual(records[0]["published_at"], "2026-12-08T20:00:00+00:00")
        self.assertTrue(records[0]["is_primary"])
        self.assertEqual([item["url"] for item in records[0]["related_reports"]],
                         ["https://editor.example/report"])

    def test_opentrends_marks_first_seen_when_no_original_date_is_available(self):
        story = {
            "title": "AI topic",
            "summary": "",
            "firstSeenAt": "2026-12-09T06:00:00Z",
            "lastSeenAt": "2026-12-09T07:30:00Z",
            "primarySource": {"url": "https://publisher.example/ai"},
        }
        with patch("primary_feeds.get_json", return_value={"stories": [story]}):
            [record] = fetch_source("opentrends", NOW)

        self.assertEqual(record["time_basis"], "observed")
        self.assertEqual(record["published_at"], "2026-12-09T06:00:00+00:00")

    def test_opentrends_uses_a_dated_original_link_if_primary_is_unusable(self):
        story = {
            "title": "AI topic",
            "firstSeenAt": "2026-12-09T06:00:00Z",
            "primarySource": {"url": "http://publisher.example/ai", "firstHand": True},
            "outlets": [{"url": "https://reporter.example/news", "publishedAt": "2026-12-09T04:00:00Z"}],
        }
        with patch("primary_feeds.get_json", return_value={"stories": [story]}):
            [record] = fetch_source("opentrends", NOW)

        self.assertEqual(record["url"], "https://reporter.example/news")
        self.assertEqual(record["published_at"], "2026-12-09T04:00:00+00:00")
        self.assertFalse(record["is_primary"])

    def test_official_feed_fetches_openai_announcements_without_github_changelogs(self):
        rss = b'''<rss version="2.0"><channel><item><title>Introducing Example 3.2</title>
          <link>https://openai.com/index/introducing-example-3-2/</link>
          <pubDate>Tue, 08 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>'''
        with patch("primary_feeds.download", return_value=rss) as download:
            records = fetch_source("releases", NOW)

        download.assert_called_once_with("https://openai.com/news/rss.xml", timeout=6)
        [record] = records
        self.assertEqual(record["title"], "Introducing Example 3.2")
        self.assertEqual(record["source_id"], "releases")
        self.assertTrue(record["is_primary"])

    def test_release_feeds_retain_success_when_another_feed_fails(self):
        atom = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Introducing Tool 1.2.3</title><link rel="alternate" href="https://lab.example/news/tool-1-2-3"/>
          <published>2026-12-08T12:00:00Z</published><updated>2026-12-09T04:00:00Z</updated>
        </entry></feed>'''
        rss = b'''<rss version="2.0"><channel><item><title>Lab news</title>
          <link>https://lab.example/news</link><pubDate>Tue, 08 Dec 2026 10:00:00 GMT</pubDate>
          </item></channel></rss>'''
        urls = {"Tool": "https://lab.example/news.atom", "Unavailable": "https://lab.example/down",
                "AI Lab": "https://lab.example/rss.xml"}

        def download(url, *, timeout):
            if url.endswith("down"):
                raise TimeoutError("request timed out")
            return atom if url.endswith(".atom") else rss

        with patch("primary_feeds.RELEASE_FEEDS", urls), patch("primary_feeds.download", side_effect=download):
            with self.assertRaises(PartialFeedError) as caught:
                fetch_source("releases", NOW)

        self.assertEqual([item["title"] for item in caught.exception.items], ["Introducing Tool 1.2.3", "Lab news"])
        self.assertEqual(caught.exception.items[0]["published_at"], "2026-12-08T12:00:00+00:00")
        self.assertTrue(all(item["is_primary"] for item in caught.exception.items))
