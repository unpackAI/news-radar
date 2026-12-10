import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from feeds import PartialFeedError, fetch_source


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)


class FeedTests(unittest.TestCase):
    def test_learnprompt_uses_publication_time_and_original_links(self):
        valid = {
            "title": "源标题",
            "title_en": "Original English headline",
            "source": "Original publisher",
            "url": "https://example.org/story",
            "published_at": "2026-12-08T17:02:00+08:00",
            "en": {"reason": " News  worth  reading. "},
        }
        with patch("feeds.get_json", return_value={"items": [
            valid,
            {**valid, "url": "javascript:file()"},
            {**valid, "published_at": None, "first_seen_at": NOW.isoformat()},
            {**valid, "published_at": "2026-11-30T17:02:00+08:00"},
        ]}):
            records = fetch_source("learnprompt", NOW)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Original English headline")
        self.assertEqual(records[0]["summary"], "News worth reading.")
        self.assertEqual(records[0]["published_at"], "2026-12-08T09:02:00+00:00")
        self.assertEqual(records[0]["publisher"], "Original publisher")
        self.assertEqual(records[0]["url"], "https://example.org/story")

    def test_aihot_keeps_first_page_when_later_page_is_unavailable(self):
        page = {
            "items": [{
                "title": "Canonical article",
                "summary": "A selected story.",
                "links": {"original": "https://example.org/one", "aihot": "https://aihot.news/en/items/a"},
                "source": {"name": "Source News"},
                "publishedAt": "2026-12-08T03:00:00Z",
                "score": 82,
            }],
            "page": {"hasMore": True, "nextCursor": "cursor/1"},
        }
        with patch("feeds.get_json", side_effect=[page, TimeoutError()]) as request:
            with self.assertRaises(PartialFeedError) as result:
                fetch_source("aihot", NOW)

        self.assertIn("cursor=cursor%2F1", request.call_args.args[0])
        self.assertEqual(result.exception.items[0]["score"], 82)
        self.assertEqual(result.exception.items[0]["url"], "https://example.org/one")

    def test_learnprompt_backfill_keeps_snapshot_when_archive_is_unavailable(self):
        snapshot = {"items": [{
            "title": "New model",
            "url": "https://example.org/latest",
            "published_at": "2026-12-09T01:30:00Z",
        }]}
        with patch("feeds.get_json", side_effect=[TimeoutError(), snapshot]) as request:
            with self.assertRaises(PartialFeedError) as result:
                fetch_source("learnprompt", NOW, backfill=True)

        self.assertTrue(request.call_args_list[0].args[0].endswith("archive.json"))
        self.assertEqual(result.exception.items[0]["title"], "New model")

    def test_learnprompt_backfill_only_uses_official_ai_archive_entries(self):
        article = {
            "title": "Lab release",
            "url": "https://example.org/launch",
            "published_at": "2026-12-05T01:30:00Z",
        }
        archive = {"items": [
            {**article, "site_id": "official_ai"},
            {**article, "site_id": "techurls", "title": "General news"},
        ]}
        with patch("feeds.get_json", side_effect=[archive, {"items": []}]):
            records = fetch_source("learnprompt", NOW, backfill=True)

        self.assertEqual([record["title"] for record in records], ["Lab release"])

    def test_horizon_extracts_article_and_excludes_navigation_and_references(self):
        atom = '''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
            <published>2026-12-09T00:00:00Z</published><content type="html"><![CDATA[
            <ol><li><a href="#article-1">One article</a></li></ol>
            <h3><a href="https://example.org/one">One <em>article</em></a> ⭐️ 8.5/10</h3>
            <p>First <strong>story</strong> summary.</p>
            <p>rss · Author · 12月8日 23:10</p>
            <details><ul><li><a href="https://example.org/ref">Reference</a></li></ul></details>
            <h3><a href="https://example.org/two">Another article</a> ⭐️ 5/10</h3>
            <p>A second story with only a digest date.</p>
            ]]></content></entry></feed>'''
        with patch("feeds.download", return_value=atom.encode()):
            records = fetch_source("horizon", NOW)

        self.assertEqual([item["url"] for item in records], [
            "https://example.org/one", "https://example.org/two",
        ])
        self.assertEqual(records[0]["title"], "One article")
        self.assertEqual(records[0]["summary"], "First story summary.")
        self.assertEqual(records[0]["score"], 8.5)
        self.assertEqual(records[0]["published_at"], "2026-12-08T23:10:00+00:00")
        self.assertEqual(records[0]["time_precision"], "minute")
        self.assertEqual(records[1]["time_precision"], "day")


if __name__ == "__main__":
    unittest.main()
