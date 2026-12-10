import unittest

from dashboard_wire import compact_dashboard


class CompactDashboardTests(unittest.TestCase):
    def test_ranks_share_latest_articles_and_keep_their_own_scores(self):
        items = [
            {"url": "https://example.org/a", "title": "One", "rank_score": 2},
            {"url": "https://example.org/b", "title": "Two"},
        ]
        snapshot = {
            "items": items,
            "top_stories": [items[0]],
            "top_weekly_stories": [{**items[1], "rank_score": 3}, {**items[0], "rank_score": 1}],
            "status": "ok",
        }

        compact = compact_dashboard(snapshot)

        self.assertIs(compact["items"], items)
        self.assertEqual(compact["top_stories"], [[0, 2]])
        self.assertEqual(compact["top_weekly_stories"], [[1, 3], [0, 1]])
        self.assertEqual(compact["status"], "ok")
        self.assertEqual(snapshot["top_stories"], [items[0]])

    def test_unmatched_ranked_articles_keep_their_full_fields(self):
        story = {"url": "https://example.org/a", "title": "One", "rank_score": 2}
        ranked = [
            {**story, "title": "Other title"},
            {**story, "url": "https://example.org/b"},
            {"url": story["url"], "title": story["title"]},
        ]
        snapshot = {"items": [story], "top_stories": ranked, "top_weekly_stories": []}

        self.assertEqual(compact_dashboard(snapshot)["top_stories"], ranked)
