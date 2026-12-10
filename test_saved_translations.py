from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase

from saved_translations import SavedTranslations, TranslationRefresher
from translation import LANGUAGES


def make_story(title, *, summary="", age=timedelta(hours=1), reports=None):
    return {
        "title": title,
        "summary": summary,
        "url": "https://example.org/story",
        "published_at": (datetime.now(timezone.utc) - age).isoformat(),
        "reports": reports or [],
    }


def snapshot(*stories):
    items = list(stories)
    return {"items": items, "top_stories": items, "top_weekly_stories": items}


def translate(language, items):
    return [f"{language} {item['text']}" for item in items], 0


class SavedTranslationTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "feed.translations.sqlite3"

    def test_prepares_all_languages_and_localizes_views_after_reopening(self):
        story = make_story("AI model released", summary="A local model.")
        story["reports"] = [make_story("独立报道")]
        raw = snapshot(story)
        saved = SavedTranslations(self.path, translate)
        self.assertEqual(saved.localize(raw, "es"), (raw, 0))
        self.assertFalse(self.path.exists())
        saved.prepare(raw)
        reopened = SavedTranslations(self.path, lambda *_: self.fail("a read invoked the model"))

        for language in LANGUAGES:
            with self.subTest(language=language):
                localized, version = reopened.localize(raw, language)
                result = localized["items"][0]
                prefix = "" if language == "en" else f"{language} "
                self.assertEqual(result["title"], f"{prefix}AI model released")
                self.assertEqual(result["summary"], f"{prefix}A local model.")
                report_prefix = "" if language == "zh" else f"{language} "
                self.assertEqual(result["reports"][0]["title"], f"{report_prefix}独立报道")
                self.assertEqual(version, reopened.revision(language))
                self.assertGreater(version, 0)
                self.assertEqual(localized["top_stories"], [result])
                self.assertEqual(localized["top_weekly_stories"], [result])
                self.assertEqual(result["url"], story["url"])
        self.assertEqual(raw["items"][0]["title"], "AI model released")
        self.assertEqual(raw["items"][0]["reports"][0]["title"], "独立报道")

    def test_missing_or_edited_fields_fall_back_and_cache_hits_do_not_repeat_inference(self):
        calls = []

        def record(language, items):
            calls.append((language, [item["text"] for item in items]))
            return translate(language, items)

        original = make_story("English title", summary="English summary")
        saved = SavedTranslations(self.path, record)
        saved.prepare(snapshot(original))
        before = list(calls)
        version = saved.revision("es")
        saved.prepare(snapshot(original))
        self.assertEqual(before, calls)
        self.assertEqual(version, saved.revision("es"))
        changed = {**original, "title": "Updated title"}
        result, _ = saved.localize(snapshot(changed), "es")
        self.assertEqual(result["items"][0]["title"], "Updated title")
        self.assertEqual(result["items"][0]["summary"], "es English summary")
        items = [{"text": story["title"], "published_at": story["published_at"]}
                 for story in (original, changed)]
        self.assertEqual(saved.read_items("es", items), (["es English title", None], 1))

    def test_digest_links_without_a_time_inherit_the_story_time(self):
        story = make_story("Weekly digest")
        story["discovery_links"] = [{"title": "Independent report", "url": "https://example.org/report"}]
        raw = snapshot(story)
        saved = SavedTranslations(self.path, translate)
        saved.prepare(raw)
        self.assertEqual(saved.localize(raw, "es")[0]["items"][0]["discovery_links"],
                         [{**story["discovery_links"][0], "title": "es Independent report"}])

    def test_old_rows_expire_without_expiring_a_title_still_used_in_a_new_story(self):
        original = make_story("Repeat title", summary="Old description", age=timedelta(days=6, hours=23))
        saved = SavedTranslations(self.path, translate)
        saved.prepare(snapshot(original))
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        updated = make_story("Repeat title")
        raw = snapshot(updated)
        before = saved.revision("fr")
        saved.prepare(raw, now=tomorrow)
        self.assertEqual(saved.localize(raw, "fr")[0]["items"][0]["title"], "fr Repeat title")
        localized, after = saved.localize(snapshot(original), "fr")
        self.assertEqual(localized["items"][0]["summary"], "Old description")
        self.assertGreater(after, before)

    def test_failed_language_keeps_original_and_retries_on_next_pass(self):
        calls = []

        def record(language, items):
            calls.append((language, [item["text"] for item in items]))
            if language == "es" and sum(target == "es" for target, _ in calls) == 1:
                raise RuntimeError("offline model unavailable")
            return translate(language, items)

        raw = snapshot(make_story("Current title", summary="Current description"))
        saved = SavedTranslations(self.path, record)
        saved.prepare(raw)
        expected = [(target, ["Current title"]) for target in sorted(LANGUAGES - {"en"})]
        self.assertEqual(calls[:len(expected)], expected)
        self.assertEqual(saved.localize(raw, "es"), (raw, 0))
        self.assertEqual(saved.localize(raw, "fr")[0]["items"][0]["summary"], "fr Current description")
        saved.prepare(raw)
        self.assertEqual(saved.localize(raw, "es")[0]["items"][0]["summary"], "es Current description")

    def test_background_start_and_wake_do_not_block_reads_during_translation(self):
        entered, released, translated_again = Event(), Event(), Event()
        current = snapshot(make_story("First title"))

        def slow_translate(language, items):
            if not entered.is_set():
                entered.set()
                if not released.wait(2):
                    raise RuntimeError("timed out waiting for the test")
            if items[0]["text"] == "New title":
                translated_again.set()
            return translate(language, items)

        saved = SavedTranslations(self.path, slow_translate)
        refresher = TranslationRefresher(lambda: current, saved)
        refresher.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(saved.localize(current, "fr"), (current, 0))
            current = snapshot(make_story("New title", age=timedelta(minutes=10)))
            refresher.wake()
            released.set()
            self.assertTrue(translated_again.wait(2))
        finally:
            released.set()
            refresher.close()
