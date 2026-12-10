import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from discovery_feeds import fetch_newsnow_channel, fetch_source
from feeds import PartialFeedError


NOW = datetime(2026, 12, 9, 9, tzinfo=timezone.utc)


class DiscoveryFeedTests(unittest.TestCase):
    def test_upcurrent_distinguishes_trends_and_dated_changes_with_credit(self):
        snapshot = {
            "about": {"updated": "2026-12-09T08:00:00Z"},
            "rising": [
                {"name": "New tool", "score": 82, "url": "https://github.com/org/tool"},
                {"name": "Older project", "at": "2026-11-20T09:00:00Z", "url": "https://github.com/org/older"},
            ],
            "headlines": [{"t": "Qwen releases a model", "at": "2026-12-09T05:00:00Z", "url": "https://example.org/launch"}],
            "freeChanges": {"events": [
                {"name": "New model", "type": "added", "prov": "OpenRouter", "at": "2026-12-08T20:00:00Z", "url": "https://openrouter.ai/org/model:free"},
                {"name": "Undated listing", "type": "added", "url": "https://example.org/undated"},
            ]},
        }
        with patch("discovery_feeds.get_json", return_value=snapshot):
            records = fetch_source("upcurrent", NOW)

        rows = {row["url"]: row for row in records}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["https://github.com/org/tool"]["time_basis"], "observed")
        self.assertEqual(rows["https://github.com/org/tool"]["published_at"], "2026-12-09T08:00:00+00:00")
        self.assertEqual(rows["https://example.org/launch"]["kind"], "article")
        self.assertEqual(rows["https://openrouter.ai/org/model:free"]["title"], "New model added to OpenRouter’s free catalog")
        self.assertEqual(rows["https://github.com/org/tool"]["credit"]["url"], "https://upcurrent.dev/")

    def test_upcurrent_uses_measured_github_growth_without_discarding_publication_details(self):
        snapshot = {
            "about": {"updated": "2026-12-09T08:00:00Z"},
            "rising": [
                {"name": "New tool", "at": "2026-12-09T05:00:00Z",
                 "url": "https://www.github.com/org/tool/?utm_source=example"},
                {"name": "Another title", "url": "https://github.com/org/announcement"},
                {"name": "Popular tool", "url": "https://github.com/org/estimated"},
                {"name": "Losing stars", "url": "https://github.com/org/negative"},
                {"name": "Older tool", "at": "2026-11-21T05:00:00Z",
                 "url": "https://github.com/org/older"},
            ],
            "headlines": [
                {"t": "Organization announces a tool", "at": "2026-12-09T07:00:00Z",
                 "url": "https://github.com/ORG/announcement", "src": "Organization"},
                {"t": "Organization releases a new version", "at": "2026-12-09T07:30:00Z",
                 "url": "https://github.com/Org/Tool/releases/tag/v1", "src": "Organization"},
            ],
            "github": [
                {"repo": "Org/Tool", "stars": 540, "d24": 120, "est": False},
                {"repo": "Org/Announcement", "stars": 70, "d24": 35, "est": False},
                {"repo": "Org/Estimated", "stars": 900, "d24": 500, "est": True},
                {"repo": "Org/Negative", "stars": 900, "d24": -5, "est": False},
                {"repo": "Org/Older", "stars": 500, "d24": 100, "est": False},
                {"repo": "Org/Trending", "stars": 320, "d24": 180, "est": False, "desc": "A trending repository"},
                {"repo": "Org/MissingEstimateFlag", "stars": 170, "d24": 100},
                {"repo": "Org/Boolean", "stars": True, "d24": 100, "est": False},
                {"repo": "Org/InvalidDelta", "stars": 100, "d24": "100", "est": False},
                {"repo": "Org/..", "stars": 200, "d24": 100, "est": False},
                {"repo": "https://example.org/Org/OutsideGithub", "stars": 200, "d24": 100, "est": False},
                "ignored",
            ],
        }
        with patch("discovery_feeds.get_json", return_value=snapshot) as fetch:
            records = fetch_source("upcurrent", NOW)

        fetch.assert_called_once()
        rows = {row["url"]: row for row in records}
        self.assertEqual(len(rows), len(records))
        self.assertEqual(set(rows), {
            "https://github.com/Org/Tool", "https://github.com/Org/Announcement",
            "https://github.com/Org/Estimated", "https://github.com/Org/Negative",
            "https://github.com/Org/Trending", "https://github.com/Org/Tool/releases/tag/v1",
        })
        tool = rows["https://github.com/Org/Tool"]
        self.assertEqual(tool["published_at"], "2026-12-09T05:00:00+00:00")
        self.assertEqual(tool["github_repo"], "Org/Tool")
        self.assertEqual(tool["github_stars"], 540)
        self.assertEqual(tool["github_stars_gained_24h"], 120)
        self.assertEqual(tool["github_stars_checked_at"], "2026-12-09T08:00:00+00:00")
        announcement = rows["https://github.com/Org/Announcement"]
        self.assertEqual(announcement["kind"], "article")
        self.assertEqual(announcement["title"], "Organization announces a tool")
        self.assertEqual(announcement["github_stars_gained_24h"], 35)
        self.assertNotIn("github_repo", rows["https://github.com/Org/Tool/releases/tag/v1"])
        for repo in ("Estimated", "Negative"):
            row = rows[f"https://github.com/Org/{repo}"]
            self.assertEqual(row["github_stars"], 900)
            self.assertNotIn("github_stars_gained_24h", row)
        trend = rows["https://github.com/Org/Trending"]
        self.assertEqual(trend["kind"], "trend")
        self.assertEqual(trend["time_basis"], "observed")
        self.assertEqual(trend["published_at"], "2026-12-09T08:00:00+00:00")
        self.assertEqual(trend["github_stars_gained_24h"], 180)
        self.assertEqual(trend["credit"]["license"], "CC BY 4.0")

    def test_upcurrent_ignores_github_growth_without_a_valid_snapshot_date(self):
        with patch("discovery_feeds.get_json", return_value={
            "about": {"updated": "2026-12-09T10:00:00Z"},
            "rising": [
                {"name": "New tool", "at": "2026-12-09T05:00:00Z", "url": "https://github.com/org/tool"},
            ],
            "github": [
                {"repo": "org/tool", "stars": 540, "d24": 120, "est": False},
                {"repo": "org/other", "stars": 180, "d24": 100, "est": False},
            ],
        }):
            row, = fetch_source("upcurrent", NOW)

        self.assertNotIn("github_stars", row)

    def test_newsnow_filters_unrelated_titles_and_reports_channel_failures(self):
        def get_channel(url, **kwargs):
            identifier = parse_qs(urlsplit(url).query)["id"][0]
            if identifier != "ithome":
                raise TimeoutError("channel unavailable")
            return {"status": "cache", "updatedTime": 1796803200000, "items": [
                {"title": "豆包推出新模型", "url": "https://www.ithome.com/1/039/240.htm", "pubDate": 1796802600000},
                {"title": "AI芯片发布", "url": "https://www.ithome.com/1/039/241.htm"},
                {"title": "Railway tickets", "url": "https://www.ithome.com/1/039/242.htm"},
                {"title": "ChatGPT update", "url": "https://invalid.test/story"},
            ]}

        with patch("discovery_feeds.get_json", side_effect=get_channel) as fetch:
            with self.assertRaises(PartialFeedError) as caught:
                fetch_source("newsnow", NOW)

        self.assertCountEqual([call.args[0] for call in fetch.call_args_list], [
            "http://127.0.0.1:4444/api/s?id=ithome",
            "http://127.0.0.1:4444/api/s?id=thepaper",
            "http://127.0.0.1:4444/api/s?id=wallstreetcn-quick",
        ])
        self.assertEqual([row["title"] for row in caught.exception.items], ["豆包推出新模型", "AI芯片发布"])
        first, second = caught.exception.items
        self.assertNotIn("time_basis", first)
        self.assertEqual(second["time_basis"], "observed")
        self.assertEqual(first["publisher"], "IT Home")

    def test_ainews_reads_dated_issue_and_keeps_discovery_links_separate(self):
        rss = '''<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>
            <title>AI News on Tuesday</title><link>https://latent.space/p/ai-news/</link>
            <pubDate>Tue, 08 Dec 2026 10:30:00 GMT</pubDate>
            <description>Daily briefing.</description>
            <content:encoded><![CDATA[<p><a href="https://github.com/repo/project/releases/tag/v1">Project release</a>
            <a href="https://latent.space/subscribe/">Subscribe</a>
            <a href="https://x.com/example/status/123">Original X announcement</a>
            <a href="https://arxiv.org/abs/2612.00123">Research paper</a>
            <a href="https://arxiv.org/abs/2612.00123">Same paper</a></p>]]></content:encoded>
            </item></channel></rss>'''
        with patch("discovery_feeds.download", return_value=rss.encode()):
            records = fetch_source("ainews", NOW)

        self.assertEqual(len(records), 1)
        issue = records[0]
        self.assertEqual(issue["kind"], "digest")
        self.assertEqual(issue["published_at"], "2026-12-08T10:30:00+00:00")
        self.assertEqual([r["url"] for r in issue["discovery_links"]], [
            "https://github.com/repo/project/releases/tag/v1",
            "https://x.com/example/status/123",
            "https://arxiv.org/abs/2612.00123",
        ])
        self.assertNotIn("related_reports", issue)
        self.assertTrue(all("published_at" not in link for link in issue["discovery_links"]))

    def test_newsnow_uses_wallstreetcn_publication_time_from_extra(self):
        def get_channel(url, **kwargs):
            identifier = parse_qs(urlsplit(url).query)["id"][0]
            entries = [] if identifier != "wallstreetcn-quick" else [{
                "title": "英伟达推出 AI 芯片",
                "url": "https://wallstreetcn.com/livenews/123",
                "extra": {"date": 1796802600000},
            }]
            return {"status": "success", "updatedTime": 1796803200000, "items": entries}

        with patch("discovery_feeds.get_json", side_effect=get_channel):
            row, = fetch_source("newsnow", NOW)

        self.assertEqual(row["published_at"], "2026-12-09T07:50:00+00:00")
        self.assertEqual(row["kind"], "article")

    def test_newsnow_can_keep_the_slower_wallstreetcn_response(self):
        timeouts = {}

        def get_channel(url, *, timeout):
            channel = parse_qs(urlsplit(url).query)["id"][0]
            timeouts[channel] = timeout
            entries = []
            if channel == "wallstreetcn-quick":
                if timeout < 10.5:
                    raise TimeoutError("NewsNow has not returned WallStreetCN yet")
                entries = [{"title": "AI芯片发布", "url": "https://wallstreetcn.com/livenews/123",
                            "extra": {"date": 1796802600000}}]
            return {"status": "success", "items": entries}

        with patch("discovery_feeds.get_json", side_effect=get_channel):
            row, = fetch_source("newsnow", NOW)

        self.assertEqual(row["publisher"], "WallStreetCN")
        self.assertEqual(timeouts, {"ithome": 6, "thepaper": 6, "wallstreetcn-quick": 12})

    def test_newsnow_reads_it_home_publication_time_in_shanghai(self):
        payload = {"status": "success", "items": [{
            "title": "AI芯片发布",
            "url": "https://www.ithome.com/1/039/241.htm",
            "pubDate": "2026-12-09 15:57:55",
        }]}
        with patch("discovery_feeds.get_json", return_value=payload):
            row, = fetch_newsnow_channel(("ithome", "IT Home", "ithome.com"), NOW)

        self.assertEqual(row["published_at"], "2026-12-09T07:57:55+00:00")
        self.assertEqual(row["kind"], "article")
        self.assertNotIn("time_basis", row)

    def test_newsnow_uses_refresh_time_only_for_a_later_observation(self):
        payload = {"status": "success", "updatedTime": int(NOW.timestamp() * 1000) + 165, "items": [
            {"title": "AI芯片发布", "url": "https://www.ithome.com/1/039/241.htm"},
            {"title": "AI新功能预告", "url": "https://www.ithome.com/1/039/242.htm",
             "pubDate": "2026-12-09T17:00:00.165+08:00"},
        ]}
        with patch("discovery_feeds.get_json", return_value=payload):
            row, = fetch_newsnow_channel(("ithome", "IT Home", "ithome.com"), NOW)

        self.assertEqual(row["url"], "https://www.ithome.com/1/039/241.htm")
        self.assertEqual(row["published_at"], NOW.isoformat())
        self.assertEqual(row["time_basis"], "observed")


if __name__ == "__main__":
    unittest.main()
