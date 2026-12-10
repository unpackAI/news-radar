import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from news_store import NewsStore
from stories import group_stories


NOW = datetime(2026, 12, 9, 8, tzinfo=timezone.utc)
SOURCES = {"learnprompt": "LearnPrompt", "horizon": "Horizon", "aihot": "AIHOT"}


def article(source, slug, age, *, query="", precision="minute"):
    return {
        "source_id": source,
        "url": f"https://example.com/{slug}{query}",
        "title": slug,
        "summary": "",
        "publisher": "Example",
        "published_at": (NOW - age).isoformat(),
        "time_precision": precision,
    }


class NewsStoreTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / "feed.json"

    def test_read_reuses_ranking_until_the_exact_retention_boundary(self):
        oldest = article("learnprompt", "expiring-story", timedelta(days=7, seconds=-10))
        recent = article("horizon", "current-story", timedelta(hours=1))
        self.cache.write_text(json.dumps({"items": [oldest, recent], "sources": {}}))
        store = NewsStore(self.cache, SOURCES, lambda *_: [])
        boundary = NOW + timedelta(seconds=10)
        with (patch("news_store.group_stories", wraps=group_stories) as rank,
              patch.object(store, "_read", wraps=store._read) as read):
            first = store.read_snapshot(NOW)
            unchanged = store.read_snapshot(boundary)
            self.assertEqual(rank.call_count, 1)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(unchanged["items"], first["items"])
            self.assertEqual(unchanged["cutoff"], (boundary - timedelta(days=7)).isoformat())
            expired = store.read_snapshot(boundary + timedelta(microseconds=1))
        self.assertEqual([item["title"] for item in expired["items"]], ["current-story"])
        self.assertEqual(rank.call_count, 2)

    def test_read_reloads_an_atomic_replacement_with_the_same_modification_time(self):
        first = article("learnprompt", "first", timedelta(minutes=5))
        other = article("learnprompt", "other", timedelta(minutes=5))
        self.cache.write_text(json.dumps({"items": [first], "sources": {}}))
        store = NewsStore(self.cache, SOURCES, lambda *_: [])
        self.assertEqual(store.read_snapshot(NOW)["items"][0]["title"], "first")
        original_stat = self.cache.stat()
        replacement = self.cache.with_name("replacement.json")
        replacement.write_text(json.dumps({"items": [other], "sources": {}}))
        os.utime(replacement, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        replacement.replace(self.cache)
        self.assertEqual(store.read_snapshot(NOW)["items"][0]["title"], "other")

    def test_read_expires_daily_evidence_inside_the_same_minute(self):
        story = article("learnprompt", "a-new-release", timedelta(hours=24, seconds=-10))
        self.cache.write_text(json.dumps({"items": [story], "sources": {}}))
        store = NewsStore(self.cache, SOURCES, lambda *_: [])
        self.assertEqual(len(store.read_snapshot(NOW)["top_stories"]), 1)
        expired = store.read_snapshot(NOW + timedelta(seconds=11))
        self.assertEqual(expired["top_stories"], [])
        self.assertEqual(len(expired["top_weekly_stories"]), 1)

    def test_refresh_deletes_old_news_and_resorts_each_source(self):
        first = {
            "learnprompt": [article("learnprompt", "about_to_expire", timedelta(days=6, hours=23))],
            "horizon": [article("horizon", "middle", timedelta(hours=3))],
            "aihot": [],
        }
        store = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: first[source])
        store.refresh(NOW)

        def next_fetch(source, now, *, backfill):
            self.assertFalse(backfill)
            if source == "learnprompt":
                raise TimeoutError("upstream timed out")
            if source == "aihot":
                return [
                    article(source, "expired", timedelta(days=9)),
                    article(source, "fresh", -timedelta(hours=1)),
                ]
            return []

        store = NewsStore(self.cache, SOURCES, next_fetch)
        result = store.refresh(NOW + timedelta(hours=2))
        self.assertEqual([item["title"] for item in result["items"]], ["fresh", "middle"])
        self.assertEqual(result["sources"][0]["status"], "error")
        self.assertEqual(result["sources"][0]["last_success"], NOW.isoformat())
        persisted = json.loads(self.cache.read_text())
        self.assertEqual({item["title"] for item in persisted["items"]}, {"fresh", "middle"})

    def test_malformed_adapter_output_preserves_other_sources_and_last_usable_times(self):
        earlier_articles = {source: [article(source, source, timedelta(hours=1))] for source in SOURCES}
        store = NewsStore(self.cache, SOURCES, lambda source, *args, **kwargs: earlier_articles[source])
        store.refresh(NOW)

        later = NOW + timedelta(hours=1)
        incoming = {"learnprompt": [{"source_id": "learnprompt"}], "horizon": [],
                    "aihot": [article("aihot", "new", timedelta(minutes=5))]}
        store.fetch = lambda source, *args, **kwargs: incoming[source]
        snapshot = store.refresh(later)
        states = {source["id"]: source for source in snapshot["sources"]}

        self.assertEqual(snapshot["status"], "partial")
        self.assertEqual({item["title"] for item in snapshot["items"]}, {*SOURCES, "new"})
        self.assertEqual(states["learnprompt"]["status"], "error")
        self.assertEqual(states["learnprompt"]["last_usable"], NOW.isoformat())
        self.assertEqual(states["horizon"]["last_success"], later.isoformat())
        self.assertEqual(states["horizon"]["last_usable"], NOW.isoformat())
        self.assertEqual(states["aihot"]["last_usable"], later.isoformat())

    def test_duplicate_original_urls_keep_all_sources_and_exact_time(self):
        table = {
            "learnprompt": [article("learnprompt", "same", timedelta(hours=1), query="?utm_source=lp")],
            "horizon": [{
                **article("horizon", "same", timedelta(minutes=5)),
                "time_basis": "horizon_source",
            }],
            "aihot": [
                article("aihot", "newer", timedelta(minutes=30)),
                article("aihot", "past_cutoff", timedelta(days=7)),
                article("aihot", "future", -timedelta(days=1)),
            ],
        }
        store = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source])
        items = store.refresh(NOW)["items"]
        self.assertEqual([item["title"] for item in items], ["newer", "same", "past_cutoff"])
        self.assertEqual(items[1]["source_ids"], ["learnprompt", "horizon"])
        self.assertEqual(items[1]["published_at"], (NOW - timedelta(hours=1)).isoformat())
        self.assertEqual(items[1]["url"], "https://example.com/same?utm_source=lp")

    def test_scheduled_checks_respect_source_intervals_across_restarts(self):
        calls = []

        def fetch(source, now, *, backfill):
            calls.append((source, now))
            return [article(source, source, timedelta(hours=1))]

        sources = {**SOURCES, "upcurrent": "Upcurrent", "releases": "Official Releases", "github_activity": "GitHub Projects",
                   "newsnow": "NewsNow", "ainews": "Latent Space AINews"}
        store = NewsStore(self.cache, sources, fetch)
        store.refresh(NOW)
        store = NewsStore(self.cache, sources, fetch)
        for minutes in range(5, 61, 5):
            snapshot = store.refresh(NOW + timedelta(minutes=minutes))
            self.assertEqual(snapshot["status"], "ok")
            self.assertEqual(len(snapshot["items"]), len(sources))

        for source, interval in {"releases": 5, "aihot": 15, "upcurrent": 30, "newsnow": 30, "github_activity": 30,
                                 "learnprompt": 60, "horizon": 60, "ainews": 60}.items():
            with self.subTest(source=source):
                self.assertEqual([stamp for fetched, stamp in calls if fetched == source],
                                 [NOW + timedelta(minutes=minutes) for minutes in range(0, 61, interval)])

    def test_upcurrent_growth_observation_preserves_existing_dated_article(self):
        base = {**article("upcurrent", "Editorial headline", timedelta(hours=1)),
                "url": "https://github.com/official/project", "kind": "article", "time_basis": "published",
                "github_repo": "official/project", "github_stars_gained_24h": 25}
        incoming = [base]
        store = NewsStore(self.cache, {"upcurrent": "Upcurrent"}, lambda *_args, **_options: incoming)
        store.refresh(NOW)
        later = NOW + timedelta(minutes=30)
        incoming[:] = [{**base, "title": "Trending owner/project", "kind": "trend", "time_basis": "observed",
                        "published_at": later.isoformat(), "github_stars": 200, "github_stars_checked_at": later.isoformat()}]
        incoming[0].pop("github_stars_gained_24h")
        result = store.refresh(later)["top_stories"][0]
        self.assertEqual((result["title"], result["published_at"]), (base["title"], base["published_at"]))
        self.assertEqual(result["github_stars"], 200)
        self.assertNotIn("github_stars_gained_24h", result)

    def test_related_coverage_groups_story_and_counts_independent_publishers(self):
        first = {
            **article("learnprompt", "model", timedelta(hours=2)),
            "title": "Google launches Nano Banana 3 with new image editing tools",
            "url": "https://blog.google/nano-banana-3",
            "publisher": "Google",
        }
        second = {
            **article("aihot", "editor", timedelta(hours=1)),
            "title": "Google releases Nano Banana 3 with new image editing tools",
            "url": "https://example.org/story",
            "publisher": "Example News",
            "related_reports": [{
                "url": first["url"], "title": first["title"], "publisher": first["publisher"],
                "published_at": first["published_at"],
            }],
        }
        stale = article("horizon", "old", timedelta(days=8))
        second["related_reports"].append(stale)
        extra = {
            **article("horizon", "model", timedelta(hours=2), query="?utm_medium=test"),
            "title": first["title"], "url": first["url"] + "?utm_medium=test",
            "publisher": "Google Blog",
        }
        table = {"learnprompt": [first], "horizon": [extra], "aihot": [second]}
        result = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual(len(result["items"]), 1)
        story = result["items"][0]
        self.assertEqual(story["source_ids"], ["learnprompt", "horizon", "aihot"])
        self.assertEqual(story["publisher_count"], 2)
        self.assertEqual(story["report_count"], 2)
        self.assertEqual({report["publisher"] for report in story["reports"]}, {"Google", "Example News"})
        self.assertNotIn(stale["url"], self.cache.read_text())

    def test_similar_recent_headlines_merge_but_other_model_versions_do_not(self):
        table = {
            "learnprompt": [{
                **article("learnprompt", "release", timedelta(hours=1)),
                "title": "Google launches Nano Banana 3 with layered image editing and transparent backgrounds",
            }, {
                **article("learnprompt", "preview", timedelta(hours=2)),
                "title": "Google launches Nano Banana 2 with layered image editing and transparent backgrounds",
            }],
            "horizon": [{
                **article("horizon", "edition", timedelta(hours=3)),
                "title": "Google releases Nano Banana 3 with layered image editing and transparent backgrounds",
            }],
            "aihot": [],
        }
        result = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["report_count"], 2)
        self.assertEqual(result["items"][1]["report_count"], 1)

    def test_short_matching_submission_links_to_its_original_article(self):
        original = {
            **article("learnprompt", "annual-report", timedelta(hours=1)),
            "title": "State of AI, 2026",
            "url": "https://openrouter.ai/state-of-ai/2026",
            "publisher": "OpenRouter",
        }
        discussion = {**original, "url": "https://news.ycombinator.com/item?id=50810899",
                      "publisher": "Hacker News"}
        unrelated = {**original, "url": "https://example.org/annual-report",
                     "published_at": (NOW - timedelta(hours=1, minutes=1)).isoformat()}
        result = NewsStore(self.cache, {"learnprompt": "LearnPrompt"},
                           lambda *args, **kwargs: [original, discussion, unrelated]).refresh(NOW)
        self.assertEqual(len(result["items"]), 2)
        story = result["items"][0]
        self.assertEqual(story["url"], original["url"])
        self.assertEqual(story["publisher_count"], 1)
        self.assertEqual({report["url"] for report in story["reports"]}, {original["url"], discussion["url"]})

    def test_cross_language_time_award_coverage_groups_three_reports(self):
        sources = {"opentrends": "OpenTrends", "upcurrent": "Upcurrent", "newsnow": "NewsNow"}
        techmeme = {
            **article("opentrends", "award", timedelta(minutes=24)),
            "title": "Time names Dario Amodei as its Person of the Year, citing Anthropic's role in AI and $1.5T IPO, "
                     'and calls him a "perplexing paradox" and "reluctant businessman" (Billy Perrigo/Time)',
            "url": "https://www.techmeme.com/261210/p22#a261210p22",
            "publisher": "Techmeme",
        }
        ithome = {
            **article("newsnow", "award", timedelta(minutes=18)),
            "title": "Anthropic CEO 达里奥 · 阿莫代伊当选《时代》2026 年度人物",
            "url": "https://www.ithome.com/1/040/150.htm",
            "publisher": "IT Home",
        }
        wallstreet = {
            **article("newsnow", "award", timedelta(minutes=1)),
            "title": "Anthropic首席执行官达里奥·阿莫代伊当选《时代》2026年度人物",
            "url": "https://wallstreetcn.com/livenews/3213482",
            "publisher": "WallStreetCN",
        }
        table = {"opentrends": [techmeme], "upcurrent": [{**techmeme, "source_id": "upcurrent"}],
                 "newsnow": [wallstreet, ithome]}
        result = NewsStore(self.cache, sources, lambda source, now, **_: table[source]).refresh(NOW)
        self.assertEqual(len(result["items"]), 1)
        story = result["items"][0]
        self.assertEqual(story["source_ids"], list(sources))
        self.assertEqual(story["publisher_count"], 3)
        self.assertEqual(story["report_count"], 3)
        self.assertEqual(story["url"], techmeme["url"])
        self.assertIn("Dario Amodei", story["title"])
        self.assertEqual({report["url"] for report in story["reports"]},
                         {techmeme["url"], ithome["url"], wallstreet["url"]})
        self.assertEqual(result["top_stories"][0]["reports"], story["reports"])
        self.assertEqual(result["top_weekly_stories"][0]["reports"], story["reports"])

    def test_time_award_requires_same_winner_award_and_edition(self):
        winner = "Alex Taylor was named TIME’s 2026 Person of the Year"
        primary = {
            **article("learnprompt", "original", timedelta(hours=3)),
            "title": winner, "url": "https://time.com/example-person-of-the-year/", "publisher": "TIME",
        }
        coverage = {
            **article("learnprompt", "coverage", timedelta(hours=1)),
            "title": "TIME selects Alex Taylor as its 2026 Person of the Year, marking the end of a long campaign",
        }
        conflicts = [
            winner.replace("2026", "2025"),
            winner.replace("Alex", "Jamie"),
            winner.replace("Person", "Businessperson"),
            winner + " finalist",
            winner.replace("was named", "could be named"),
            winner.replace("was named", "was not named"),
            winner.replace("TIME’s", "Fortune’s"),
        ]
        for index, conflict in enumerate(conflicts):
            with self.subTest(conflict=conflict), TemporaryDirectory() as directory:
                unrelated = {**article("learnprompt", "unrelated", timedelta(minutes=30 + index)), "title": conflict}
                result = NewsStore(Path(directory) / "feed.json", {"learnprompt": "LearnPrompt"},
                                   lambda *_args, **_kwargs: [primary, coverage, unrelated]).refresh(NOW)
                self.assertEqual(len(result["items"]), 2)
                grouped = next(item for item in result["items"] if item["report_count"] == 2)
                self.assertEqual(grouped["url"], primary["url"])
                self.assertEqual({report["url"] for report in grouped["reports"]}, {primary["url"], coverage["url"]})

    def test_groups_a_bilingual_product_plan_with_shared_attribution(self):
        sources = {"upcurrent": "Upcurrent", "opentrends": "OpenTrends", "newsnow": "NewsNow"}
        english = {
            **article("upcurrent", "amazon-plan", timedelta(minutes=15)),
            "title": 'Amazon SVP Panos Panay says the company plans "a whole slew of new devices" over the coming '
                     'years, including a push into mobile AI gadgets "for sure" in 2027',
            "url": "https://www.techmeme.com/261210/p16#a261210p16",
        }
        credited = {**english, "source_id": "opentrends", "title": english["title"] + " (Mark Gurman/Bloomberg)"}
        chinese = {
            **article("newsnow", "amazon-plan", timedelta(hours=1)),
            "title": "亚马逊计划从2027年开始推出“一系列”移动Alexa AI设备。（彭博）",
            "url": "https://wallstreetcn.com/livenews/3213418",
        }
        later_plan = {**chinese, "title": chinese["title"].replace("2027", "2028"),
                      "url": "https://wallstreetcn.com/livenews/3213500"}
        table = {"upcurrent": [english], "opentrends": [credited], "newsnow": [chinese, later_plan]}
        result = NewsStore(self.cache, sources, lambda source, now, **_: table[source]).refresh(NOW)

        self.assertEqual(len(result["items"]), 2)
        grouped = next(item for item in result["items"] if item["report_count"] == 2)
        self.assertEqual(grouped["source_ids"], list(sources))
        self.assertEqual(grouped["publisher_count"], 1)
        self.assertEqual({report["url"] for report in grouped["reports"]}, {credited["url"], chinese["url"]})
        self.assertIn(later_plan["url"], {item["url"] for item in result["items"]})

    def test_discussion_link_stays_separate_if_original_cannot_be_identified(self):
        shared = {**article("learnprompt", "annual-report", timedelta(hours=1)), "title": "State of AI, 2026"}
        urls = ["https://news.ycombinator.com/item?id=50810899", "https://openrouter.ai/state-of-ai/2026",
                "https://example.org/annual-report"]
        result = NewsStore(self.cache, {"learnprompt": "LearnPrompt"}, lambda *args, **kwargs: [
            {**shared, "url": url} for url in urls
        ]).refresh(NOW)
        self.assertEqual({item["url"] for item in result["items"]}, set(urls))

    def test_groups_cross_language_ipo_filing_reports_and_preserves_their_links(self):
        sources = {"opentrends": "OpenTrends", "newsnow": "NewsNow"}
        reuters = {
            **article("opentrends", "target", timedelta(minutes=14)),
            "title": "Sources: DeepSeek is targeting a $250B valuation for its upcoming Shanghai IPO, "
                     "aiming to file documents by February 6, 2027, ahead of a mid-2027 debut (Reuters)",
            "url": "https://www.techmeme.com/261210/p9#a261210p9",
            "publisher": "Techmeme",
        }
        wallstreet = {
            **article("newsnow", "target", timedelta(minutes=12)),
            "title": "DeepSeek计划在明年2月初前提交IPO文件",
            "url": "https://wallstreetcn.com/livenews/3213347",
            "publisher": "WallStreetCN",
        }
        ithome = {
            **article("newsnow", "target", timedelta(minutes=7)),
            "title": "DeepSeek 被曝正寻求 2500 亿美元 IPO 估值：计划春节前递交上市申请，2027 年冲刺科创板",
            "url": "https://www.ithome.com/1/040/041.htm",
            "publisher": "IT Home",
        }
        table = {"opentrends": [reuters], "newsnow": [wallstreet, ithome]}
        result = NewsStore(self.cache, sources, lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual(len(result["items"]), 1)
        story = result["items"][0]
        self.assertEqual(story["source_ids"], list(sources))
        self.assertEqual(story["publisher_count"], 3)
        self.assertEqual({report["url"] for report in story["reports"]},
                         {item["url"] for item in (reuters, wallstreet, ithome)})
        self.assertEqual(result["top_stories"][0]["reports"], story["reports"])
        self.assertEqual(result["top_weekly_stories"][0]["reports"], story["reports"])

    def test_ipo_filing_coverage_with_conflicting_signals_stays_separate(self):
        headlines = {
            "primary": "Anthropic plans to file IPO documents by February 6, 2027 at a $125B valuation",
            "other_issuer": "OpenAI计划在明年2月初前提交IPO文件",
            "later_filing": "Anthropic计划在明年2月下旬提交IPO文件",
            "next_year": "Anthropic计划在2028年2月初前提交IPO文件",
            "different_valuation": "Anthropic计划在明年2月初前提交IPO文件，估值 2000 亿美元",
            "completed": "Anthropic files IPO documents at a $125B valuation",
        }
        table = {"learnprompt": [
            {**article("learnprompt", slug, timedelta(minutes=10 + index)), "title": title}
            for index, (slug, title) in enumerate(headlines.items())
        ]}
        result = NewsStore(self.cache, {"learnprompt": "LearnPrompt"},
                           lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual({item["title"] for item in result["items"]}, set(headlines.values()))

    def test_similar_ipo_headlines_do_not_override_conflicting_filing_dates(self):
        titles = [f"Anthropic plans to file IPO documents by {part} February 2027 for a US market debut"
                  for part in ("early", "late")]
        items = [{**article("learnprompt", str(index), timedelta(minutes=10 + index)), "title": title}
                 for index, title in enumerate(titles)]
        result = NewsStore(self.cache, {"learnprompt": "LearnPrompt"},
                           lambda source, now, **kwargs: items).refresh(NOW)
        self.assertEqual({item["title"] for item in result["items"]}, set(titles))

    def test_keeps_ipo_report_separate_when_multiple_events_match(self):
        titles = [
            "Anthropic plans to file IPO documents by February 6, 2027, at a $125B valuation",
            "Anthropic plans to file IPO documents by February 6, 2027, at a $200B valuation",
            "Anthropic计划在明年2月初前提交IPO文件",
        ]
        items = [{**article("learnprompt", str(index), timedelta(minutes=10 + index)), "title": title}
                 for index, title in enumerate(titles)]
        result = NewsStore(self.cache, {"learnprompt": "LearnPrompt"},
                           lambda source, now, **kwargs: items).refresh(NOW)
        self.assertEqual({item["title"] for item in result["items"]}, set(titles))

    def test_ipo_reversal_and_completed_filing_do_not_merge_with_the_plan(self):
        subject = "DeepSeek"
        details = "Shanghai IPO documents by February 6, 2027 at a $250B valuation, sources say"
        plan = f"{subject} plans to file {details}"
        sources = {"learnprompt": "LearnPrompt"}
        for alternative in (f"{subject} denies plans to file {details}", f"{subject} files {details}"):
            for ordered in ((plan, alternative), (alternative, plan)):
                with self.subTest(ordered=ordered), TemporaryDirectory() as directory:
                    items = [
                        {**article("learnprompt", str(index), timedelta(minutes=10 + index)), "title": title}
                        for index, title in enumerate(ordered)
                    ]
                    result = NewsStore(Path(directory) / "feed.json", sources,
                                       lambda *args, **kwargs: items).refresh(NOW)
                    self.assertEqual({item["title"] for item in result["items"]}, set(ordered))

    def test_top_stories_use_recent_corroboration_and_skip_observed_items(self):
        launch = {
            **article("learnprompt", "launch", timedelta(hours=4)),
            "url": "https://company.example/release", "is_primary": True,
            "related_reports": [{
                **article("learnprompt", "coverage", timedelta(hours=3)),
                "url": "https://news.example/story",
            }],
        }
        fresh = article("horizon", "single", timedelta(minutes=20))
        yesterday = article("horizon", "yesterday", timedelta(hours=25))
        trend = {
            **article("aihot", "popular", timedelta(minutes=5)),
            "time_basis": "observed", "kind": "trend",
        }
        table = {"learnprompt": [launch], "horizon": [fresh, yesterday], "aihot": [trend]}
        result = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual([item["title"] for item in result["items"]], ["popular", "single", "launch", "yesterday"])
        self.assertEqual([item["title"] for item in result["top_stories"]], ["launch", "single"])
        self.assertGreater(result["top_stories"][0]["rank_score"], result["top_stories"][1]["rank_score"])

    def test_weekly_stories_rank_evidence_from_a_rolling_seven_days(self):
        launch = {
            **article("learnprompt", "launch", timedelta(hours=4)),
            "related_reports": [{
                **article("learnprompt", "announcement", timedelta(days=4)),
                "url": "https://company.example/announcement",
                "is_primary": True,
            }],
        }
        table = {
            "learnprompt": [launch],
            "horizon": [
                article("horizon", "single", timedelta(minutes=20)),
                article("horizon", "archive_a", timedelta(hours=25)),
                article("horizon", "archive_z", timedelta(hours=25)),
                article("horizon", "cutoff", timedelta(days=7)),
                article("horizon", "expired", timedelta(days=7, seconds=1)),
                article("horizon", "date_only", timedelta(days=2), precision="day"),
            ],
            "aihot": [
                {**article("aihot", "digest", timedelta(hours=1)), "kind": "digest"},
                {**article("aihot", "trend", timedelta(hours=1)), "kind": "trend"},
                {**article("aihot", "observed", timedelta(hours=1)), "time_basis": "observed"},
            ],
        }
        store = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source])
        result = store.refresh(NOW)

        daily = result["top_stories"]
        weekly = result.get("top_weekly_stories", [])
        self.assertEqual([item["title"] for item in daily], ["single", "launch"])
        self.assertEqual([item["title"] for item in weekly], ["launch", "single", "archive_z", "archive_a", "cutoff"])
        latest_launch = next(item for item in result["items"] if item["title"] == "launch")
        self.assertGreater(weekly[0]["rank_score"], daily[1]["rank_score"])
        self.assertEqual(latest_launch["rank_score"], daily[1]["rank_score"])
        self.assertEqual(weekly[0]["reports"], latest_launch["reports"])
        self.assertNotIn("expired", self.cache.read_text())

        later = store.refresh(NOW + timedelta(seconds=1))
        self.assertNotIn("cutoff", [item["title"] for item in later["top_weekly_stories"]])
        self.assertNotIn("cutoff", self.cache.read_text())

    def test_github_growth_ranks_each_period_independently_of_total_stars(self):
        def release(repo, title, stars, day, week):
            return {
                **article("github_activity", repo, timedelta(hours=1)),
                "title": title, "url": f"https://github.com/example/{repo}/releases/tag/v1",
                "is_primary": True, "kind": "article", "github_repo": f"example/{repo}",
                "github_stars": stars, "github_stars_checked_at": NOW.isoformat(),
                "github_stars_gained_24h": day, "github_stars_gained_7d": week,
            }

        items = [
            release("mature", "Established parsing library", 90000, 0, 0),
            release("today", "Dataset explorer", 300, 300, 300),
            release("this-week", "Inference toolkit", 1000, 40, 600),
        ]
        result = NewsStore(self.cache, {"github_activity": "GitHub Releases"},
                           lambda *_args, **_kwargs: items).refresh(NOW)
        self.assertEqual([item["title"] for item in result["top_stories"]],
                         ["Dataset explorer", "Inference toolkit", "Established parsing library"])
        self.assertEqual([item["title"] for item in result["top_weekly_stories"]],
                         ["Inference toolkit", "Dataset explorer", "Established parsing library"])

    def test_github_growth_follows_grouped_release_without_overriding_corroboration(self):
        sources = {"github_activity": "GitHub Releases", "upcurrent": "Upcurrent", "horizon": "Horizon"}
        age = timedelta(hours=1)
        repo_url = "https://github.com/Team/New-Toolkit"
        release_url = repo_url + "/releases/tag/v1"
        table = {
            "github_activity": [{
                **article("github_activity", "Unicode toolkit", age), "url": release_url,
                "kind": "article", "is_primary": True,
            }],
            "upcurrent": [{
                **article("upcurrent", "Developer tools chart", age), "url": repo_url,
                "kind": "trend", "time_basis": "observed", "github_repo": "team/new-toolkit",
                "github_stars": 9000, "github_stars_gained_24h": 5000,
                "github_stars_checked_at": NOW.isoformat(),
            }],
            "horizon": [{
                **article("horizon", "Unicode toolkit", age), "url": release_url + "?utm_source=horizon",
            }, {
                **article("horizon", "Computer vision paper", age),
                "url": "https://openai.com/vision", "related_reports": [{
                    **article("horizon", "Computer vision paper coverage", age), "url": "https://news.example/vision",
                }],
            }],
        }
        result = NewsStore(self.cache, sources, lambda source, *_args, **_kwargs: table[source]).refresh(NOW)
        daily = result["top_stories"]
        weekly = result["top_weekly_stories"]
        self.assertEqual([item["title"] for item in daily], ["Computer vision paper", "Unicode toolkit"])
        self.assertEqual([item["title"] for item in weekly], ["Computer vision paper", "Unicode toolkit"])
        self.assertEqual(daily[1]["rank_score"], 8.917)
        self.assertEqual(weekly[1]["rank_score"], 6.988)
        self.assertEqual(daily[1]["url"], release_url)
        self.assertEqual(daily[1]["reports"][0]["source_ids"], ["github_activity", "horizon"])
        self.assertEqual(daily[1]["github_stars_gained_24h"], 5000)
        self.assertNotIn("github_stars_gained_7d", daily[1])

    def test_github_growth_survives_another_preferred_report_and_newer_total(self):
        release_url = "https://github.com/team/agent-sdk/releases/tag/v1"
        launch_url = "https://openai.com/index/agent-sdk/"
        measured_at = (NOW - timedelta(minutes=20)).isoformat()
        release = {
            **article("github_activity", "Agent SDK enters general availability", timedelta(minutes=40)),
            "url": release_url, "kind": "article", "is_primary": True,
            "github_repo": "team/agent-sdk", "github_stars": 5000,
            "github_stars_checked_at": measured_at, "github_stars_gained_24h": 800, "github_stars_gained_7d": 1600,
        }
        table = {
            "github_activity": [release],
            "upcurrent": [{
                **article("upcurrent", "Agent SDK", timedelta(minutes=10)),
                "url": "https://github.com/team/agent-sdk", "kind": "trend", "time_basis": "observed",
                "github_repo": "team/agent-sdk", "github_stars": 6100, "github_stars_checked_at": NOW.isoformat(),
            }],
            "horizon": [{
                **article("horizon", "Agent SDK is now generally available", timedelta(minutes=30)),
                "url": launch_url, "is_primary": True, "related_reports": [release],
            }],
        }
        sources = {"github_activity": "GitHub Releases", "upcurrent": "Upcurrent", "horizon": "Horizon"}
        result = NewsStore(self.cache, sources, lambda source, *_args, **_kwargs: table[source]).refresh(NOW)
        self.assertEqual(len(result["top_stories"]), 1)
        story = result["top_stories"][0]
        self.assertEqual(story["url"], launch_url)
        self.assertEqual({report["url"] for report in story["reports"]}, {launch_url, release_url})
        self.assertEqual(story["github_stars"], 5000)
        self.assertEqual(story["github_stars_gained_24h"], 800)
        self.assertEqual(story["github_stars_gained_7d"], 1600)
        self.assertEqual(story["github_stars_checked_at"], measured_at)

    def test_github_growth_ignores_untrusted_invalid_and_expired_metrics(self):
        sources = {"github_activity": "GitHub Releases", "horizon": "Horizon"}
        age = timedelta(hours=1)
        variants = [
            ("horizon", "Untrusted source", {"github_stars_gained_24h": 500}),
            ("github_activity", "Mismatched project", {"github_repo": "team/unrelated"}),
            ("github_activity", "Future metrics", {"github_stars_checked_at": (NOW + age).isoformat()}),
            ("github_activity", "Expired metrics", {"github_stars_checked_at": (NOW - 3 * age).isoformat()}),
            ("github_activity", "Invalid count", {"github_stars": True}),
            ("github_activity", "Invalid gains", {"github_stars_gained_24h": True, "github_stars_gained_7d": 501}),
        ]
        items = [{
            **article(source, title, age), "url": f"https://github.com/team/project-{index}",
            "is_primary": True, "github_repo": f"team/project-{index}", "github_stars": 500,
            "github_stars_gained_24h": 300, "github_stars_checked_at": NOW.isoformat(), **changes,
        } for index, (source, title, changes) in enumerate(variants)]
        self.cache.write_text(json.dumps({"items": items, "sources": {}}))
        result = NewsStore(self.cache, sources, lambda *_: []).read_snapshot(NOW)
        self.assertEqual({item["rank_score"] for item in result["top_stories"]}, {6.917})
        self.assertEqual({item["rank_score"] for item in result["top_weekly_stories"]}, {6.988})
        for item in result["items"]:
            self.assertNotIn("github_stars_gained_24h", item)
            self.assertNotIn("github_stars_gained_7d", item)

    def test_github_growth_expires_from_saved_snapshot(self):
        item = {
            **article("github_activity", "New compiler", timedelta(hours=1)),
            "url": "https://github.com/team/compiler", "is_primary": True,
            "github_repo": "team/compiler", "github_stars": 1000, "github_stars_gained_24h": 1000,
            "github_stars_checked_at": (NOW - timedelta(hours=2, seconds=-10)).isoformat(),
        }
        self.cache.write_text(json.dumps({"items": [item], "sources": {}}))
        store = NewsStore(self.cache, {"github_activity": "GitHub Releases"}, lambda *_: [])
        self.assertEqual(store.read_snapshot(NOW)["top_stories"][0]["rank_score"], 8.917)
        expired = store.read_snapshot(NOW + timedelta(seconds=11))["top_stories"][0]
        self.assertEqual(expired["rank_score"], 6.916)
        self.assertNotIn("github_stars_gained_24h", expired)

    def test_seen_again_without_a_publication_time_does_not_become_newer(self):
        def fetch(source, now, **kwargs):
            item = article(source, "trend", timedelta())
            return [{**item, "published_at": now.isoformat(), "time_basis": "observed"}] if source == "horizon" else []

        store = NewsStore(self.cache, SOURCES, fetch)
        store.refresh(NOW)
        result = store.refresh(NOW + timedelta(hours=1))
        self.assertEqual(result["items"][0]["published_at"], NOW.isoformat())

    def test_models_linked_in_different_languages_group_as_same_release(self):
        def model(source, title, url):
            return {**article(source, "model", timedelta(hours=2)), "title": title, "url": url}

        table = {
            "learnprompt": [
                model("learnprompt", "Google launches image model Nano Banana3 with layer separation",
                      "https://example.com/launch"),
                model("learnprompt", "Notebook launches comics built on Nano Banana 3",
                      "https://example.com/notebook"),
            ],
            "horizon": [model("horizon", "谷歌发布 Nano Banana 3：支持对象编辑与透明背景",
                              "https://blog.google/model")],
            "aihot": [model("aihot", "Nano Banana 3 launches on Krea", "https://example.org/krea")],
        }
        result = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual(len(result["items"]), 3)
        launches = [item for item in result["items"] if item["report_count"] == 2]
        self.assertEqual(len(launches), 1)
        self.assertEqual(launches[0]["source_ids"], ["learnprompt", "horizon"])

    def test_distinct_changelog_fragments_stay_separate(self):
        link = "https://ai.google.dev/gemini-api/docs/changelog"
        table = {
            "learnprompt": [
                {**article("learnprompt", "one", timedelta(days=2)), "url": link + "#12-07-2026"},
                {**article("learnprompt", "two", timedelta(days=1)), "url": link + "#12-08-2026"},
            ],
            "horizon": [], "aihot": [],
        }
        result = NewsStore(self.cache, SOURCES, lambda source, now, **kwargs: table[source]).refresh(NOW)
        self.assertEqual(len(result["items"]), 2)
