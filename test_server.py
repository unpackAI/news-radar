"""Exercise the feed and translation routes through the loopback HTTP server."""

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path
from sqlite3 import OperationalError
from time import monotonic, sleep
from unittest.mock import patch

import server
from news_store import NewsStore


def article(source, title, now):
    return {"source_id": source, "title": title, "url": f"https://example.com/{title}",
            "published_at": now.isoformat(), "publisher": "Example"}


class RadarRouteTests(unittest.TestCase):
    def setUp(self):
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        self.cache = Path(temporary_dir.name) / "feed.json"
        self.httpd = server.create_server(0, self.cache, refresh_interval=None)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)

    def post(self, payload, **headers):
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            connection.request(
                "POST", "/api/translate", None if payload is None else json.dumps(payload).encode(),
                {"Content-Type": "application/json", **headers},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def get_partner_feed(self):
        return self.get("/api/v1/feed")

    def get(self, path):
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_static_assets_are_cached_and_app_files_revalidate_after_same_second_updates(self):
        public = self.cache.parent / "public"
        assets = public / "assets"
        assets.mkdir(parents=True)
        (assets / "logo.svg").write_text("<svg/>")
        script = public / "app.js"
        script.write_text("initial script")
        original = script.stat()

        def request(path, method="GET", **headers):
            with self.subTest(path=path, method=method):
                connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
                try:
                    connection.request(method, path, headers=headers)
                    response = connection.getresponse()
                    return response.status, response.getheader("Cache-Control"), response.getheader("ETag"), response.read()
                finally:
                    connection.close()

        with patch.object(server, "ROOT", self.cache.parent):
            self.assertEqual(request("/assets/logo.svg", "HEAD")[:2], (200, "public, max-age=3600"))
            old = request("/app.js")
            self.assertEqual(old[:2], (200, "no-cache"))
            self.assertTrue(old[2])
            self.assertEqual(request("/app.js", **{"If-None-Match": old[2]})[0], 304)
            script.write_text("updated script")
            os.utime(script, ns=(original.st_atime_ns, original.st_mtime_ns))
            updated = request("/app.js", **{"If-None-Match": old[2]})
        self.assertEqual((updated[0], updated[3]), (200, b"updated script"))
        self.assertNotEqual(updated[2], old[2])

    def test_dashboard_reads_saved_news_without_initiating_refresh(self):
        with patch.object(server.NewsStore, "refresh", return_value={"items": []}) as refresh:
            status, result = self.get("/api/feed")
        refresh.assert_not_called()
        self.assertEqual(status, 503)
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["refreshing"])
        self.assertEqual(result["top_stories"], [])
        self.assertEqual(result["top_weekly_stories"], [])

    def test_partner_feed_reads_saved_news_without_waiting_for_refresh(self):
        now = datetime.now(timezone.utc)
        previous = (now - timedelta(hours=1)).isoformat()
        article = {
            "source_id": "learnprompt", "url": "https://example.com/story?utm_source=news",
            "title": "A new model", "publisher": "Example", "published_at": previous,
            "summary": "Not part of the integration payload",
        }
        entries = {key: {"last_attempt": now.isoformat(), "last_success": now.isoformat(),
                         "status": "ok"} for key in server.ADAPTERS}
        entries["learnprompt"].update(status="error", last_success=previous,
                                      message="Internal upstream details")
        self.cache.write_text(json.dumps({"items": [article], "sources": entries}))

        with patch.object(server.NewsStore, "refresh") as refresh:
            status, result = self.get_partner_feed()
            refresh.assert_not_called()

        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["checked_at"], now.isoformat())
        self.assertEqual(result["items"][0]["id"], "https://example.com/story")
        self.assertEqual(result["items"][0]["source_ids"], ["learnprompt"])
        self.assertNotIn("summary", result["items"][0])
        source = next(entry for entry in result["sources"] if entry["id"] == "learnprompt")
        self.assertEqual(source["last_success"], previous)
        self.assertNotIn("message", source)

        for entry in entries.values():
            entry["status"] = "error"
        self.cache.write_text(json.dumps({"items": [article], "sources": entries}))
        status, result = self.get_partner_feed()
        self.assertEqual((status, result["status"], len(result["items"])), (200, "cached", 1))

    def test_partner_feed_returns_a_clear_unavailable_response_without_a_snapshot(self):
        for cached_data in (None, "broken JSON", json.dumps({"items": [], "sources": {}})):
            with self.subTest(cached_data=cached_data):
                if cached_data is not None:
                    self.cache.write_text(cached_data)
                status, result = self.get_partner_feed()
                self.assertEqual((status, result["status"], result["items"]), (503, "unavailable", []))

    def test_saved_github_version_notes_are_hidden_from_every_feed_view(self):
        now = datetime.now(timezone.utc)
        release_urls = [
            "https://github.com/huggingface/lerobot/releases/tag/v0.7.1",
            "https://github.com/openai/codex/releases/tag/rust-v0.176.0",
            "https://www.github.com/Team/Model/Releases/latest?utm_source=radar",
        ]
        releases = [
            {**article(source, f"Technical build {index}", now), "url": url}
            for index, (source, url) in enumerate(zip(("github_activity", "releases", "upcurrent"), release_urls))
        ]
        repo = {**article("github_activity", "A new public AI project", now), "url": "https://github.com/QwenLM/Qwen-SVG"}
        announcement = {
            **article("releases", "Introducing a new model for robotics", now),
            "url": "https://openai.com/index/new-robotics-model/", "kind": "release",
            "related_reports": [releases[1]],
        }
        self.cache.write_text(json.dumps({"items": [*releases, repo, announcement], "sources": {}}))

        code, dashboard = self.get("/api/feed")
        self.assertEqual(code, 200)
        code, partner = self.get_partner_feed()
        self.assertEqual(code, 200)
        expected = {repo["url"], announcement["url"]}
        for name in ("items", "top_stories", "top_weekly_stories"):
            self.assertEqual({item["url"] for item in dashboard[name]}, expected)
        self.assertEqual({item["url"] for item in partner["items"]}, expected)
        self.assertNotIn(releases[1]["url"], json.dumps(dashboard))
        self.assertEqual(len(json.loads(self.cache.read_text())["items"]), 5)

    def test_returns_translations_in_input_order(self):
        items = [
            {"text": "A new model", "published_at": "2026-12-09T04:00:00+00:00"},
            {"text": "A new benchmark", "published_at": "2026-12-09T04:00:00Z"},
        ]
        with patch.object(server.SavedTranslations, "read_items", return_value=(["Новая модель", None], 1)) as read:
            status, result = self.post(
                {"language": "ru", "items": items},
                Origin=f"http://127.0.0.1:{self.httpd.server_port}",
            )
        self.assertEqual(status, 200)
        self.assertEqual(result, {"translations": ["Новая модель", None], "failed": 1})
        read.assert_called_once_with("ru", items)

    def test_rejects_cross_origin_translation_requests(self):
        with patch.object(server.SavedTranslations, "read_items") as read:
            status, _ = self.post({"language": "zh", "items": []}, Origin="http://example.com")
        self.assertEqual(status, 403)
        read.assert_not_called()

    def test_rejects_unsupported_languages_and_oversized_batches(self):
        with patch.object(server.SavedTranslations, "read_items") as read:
            self.assertEqual(self.post({"language": "it", "items": []})[0], 400)
            self.assertEqual(self.post({"language": "en", "items": [{}] * 101})[0], 400)
            oversized = {"Content-Length": str(server.MAX_TRANSLATION_BODY + 1)}
            self.assertEqual(self.post(None, **oversized)[0], 413)
        read.assert_not_called()

    def test_reports_unavailable_saved_translations_to_legacy_client(self):
        items = [{"text": "A new model", "published_at": "2026-12-09T04:00:00Z"}]
        with patch.object(server.SavedTranslations, "read_items", side_effect=OperationalError("busy")):
            status, result = self.post({"language": "zh", "items": items})
        self.assertEqual(status, 503)
        self.assertIn("error", result)


class ScheduledRefreshTests(unittest.TestCase):
    sources = {"one": "Source One", "two": "Source Two"}

    def setUp(self):
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        self.cache = Path(temporary_dir.name) / "feed.json"

    def seed_cache(self):
        store = NewsStore(self.cache, self.sources, lambda source, now, **_: [article(source, f"saved-{source}", now)])
        store.refresh(datetime.now(timezone.utc) - timedelta(hours=1))

    def serve(self, fetch, interval, **options):
        adapters = {source: (name, fetch) for source, name in self.sources.items()}
        with patch.object(server, "ADAPTERS", adapters):
            self.httpd = server.create_server(0, self.cache, refresh_interval=interval, **options)
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.httpd.shutdown)

    def request(self, path, method="GET", *, body=None, **headers):
        conn = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=1)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            content = response.read()
            content_type = response.getheader("Content-Type", "")
            payload = json.loads(content) if content and content_type.startswith("application/json") else content
            return response.status, payload, response.getheader("ETag")
        finally:
            conn.close()

    def wait_for_status(self, state):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            code, snapshot, _ = self.request("/api/feed")
            if snapshot["status"] == state and not snapshot["refreshing"]:
                return code, snapshot
            sleep(0.02)
        self.fail(f"The background refresh did not finish with status {state}.")

    def test_dashboard_etag_does_not_hide_the_last_story_expiring_inside_a_minute(self):
        class Clock(datetime):
            sample = datetime(2026, 12, 10, 10, 0, 10, tzinfo=timezone.utc)

            @classmethod
            def now(cls, tz=None):
                return cls.sample

        row = article("one", "last-story", Clock.sample - timedelta(days=7))
        self.cache.write_text(json.dumps({"items": [row], "sources": {}}))
        self.serve(lambda *_: [], None)
        with patch.object(server, "datetime", Clock):
            status, payload, etag = self.request("/api/feed")
            self.assertEqual((status, len(payload["items"])), (200, 1))
            Clock.sample += timedelta(microseconds=1)
            status, payload, new_etag = self.request("/api/feed", **{"If-None-Match": etag})
        self.assertEqual(status, 503)
        self.assertEqual((payload["items"], new_etag), ([], None))

    def test_compact_dashboard_has_its_own_etag_and_preserves_regular_dashboard_shape(self):
        self.seed_cache()
        self.serve(lambda *_: [], None)
        status, regular, regular_etag = self.request("/api/feed")
        self.assertEqual(status, 200)
        self.assertIsInstance(regular["top_stories"][0], dict)
        status, compact, compact_etag = self.request("/api/feed?compact=1", **{"If-None-Match": regular_etag})
        self.assertEqual(status, 200)
        index, score = compact["top_stories"][0]
        self.assertEqual({**compact["items"][index], "rank_score": score}, regular["top_stories"][0])
        self.assertNotEqual(compact_etag, regular_etag)
        self.assertEqual(self.request("/api/feed?compact=1", **{"If-None-Match": compact_etag})[0], 304)

    def test_dashboard_language_variants_have_distinct_validators_and_original_fallback(self):
        self.seed_cache()
        self.serve(lambda *_: [], None)
        status, original, original_etag = self.request("/api/feed?compact=1")
        self.assertEqual(status, 200)
        status, arabic, arabic_etag = self.request(
            "/api/feed?compact=1&lang=ar", **{"If-None-Match": original_etag})
        self.assertEqual(status, 200)
        self.assertEqual(arabic["items"], original["items"])
        self.assertNotEqual(arabic_etag, original_etag)
        self.assertEqual(self.request("/api/feed?compact=1&lang=ar", **{"If-None-Match": arabic_etag})[0], 304)
        self.assertEqual(self.request("/api/feed?compact=1&lang=it")[0], 400)
        self.assertEqual(self.request("/api/v1/feed?lang=it")[0], 200)

    def test_saved_translation_arrives_even_if_the_news_snapshot_did_not_change(self):
        self.seed_cache()
        self.serve(lambda *_: [], None)
        route = "/api/feed?compact=1&lang=es"
        with (patch.object(server.SavedTranslations, "revision", return_value=0) as revision,
              patch.object(server.SavedTranslations, "localize") as localize):
            def ready(snapshot, language):
                self.assertEqual(language, "es")
                if revision.return_value == 0:
                    return snapshot, 0
                localized = {key: [dict(item, title="Historia guardada") for item in snapshot[key]]
                             for key in ("items", "top_stories", "top_weekly_stories")}
                return {**snapshot, **localized}, 1

            localize.side_effect = ready
            status, original, old_etag = self.request(route)
            self.assertEqual(status, 200)
            localize.reset_mock()
            self.assertEqual(self.request(route, **{"If-None-Match": old_etag})[0], 304)
            localize.assert_not_called()

            revision.return_value = 1
            status, localized, etag = self.request(route, **{"If-None-Match": old_etag})
            self.assertEqual(status, 200)
            self.assertNotEqual(etag, old_etag)
            self.assertEqual(localized["refreshed_at"], original["refreshed_at"])
            self.assertEqual(localized["items"][0]["title"], "Historia guardada")
            self.assertIsInstance(localized["top_stories"][0], list)
            self.assertEqual(self.request(route, **{"If-None-Match": etag})[0], 304)

    def test_https_proxy_routes_keep_public_origin_and_loopback_access(self):
        self.seed_cache()
        public_host = "radar.example.com"
        public_origin = f"https://{public_host}"
        self.serve(lambda source, now, **_: [article(source, source, now)], None, public_origin=public_origin)
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/", Host=public_host)[0], 200)
        self.assertEqual(self.request("/api/feed", Host=public_host)[0], 200)
        self.assertEqual(self.request("/api/v1/feed", "HEAD", Host=public_host)[0], 200)
        self.assertEqual(self.request("/api/v1/feed")[0], 200)
        with patch.object(server.SavedTranslations, "read_items", return_value=([], 0)) as read:
            code, _, _ = self.request("/api/translate", "POST", body='{"language":"zh","items":[]}',
                                      Host=public_host, Origin=public_origin,
                                      **{"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"})
            self.assertEqual(code, 200)
            read.assert_called_once_with("zh", [])

    def test_https_proxy_rejects_mismatched_hosts_origins_and_forwarded_values(self):
        public_host = "radar.example.com"
        public_origin = f"https://{public_host}"
        self.serve(lambda *args, **kwargs: [], None, public_origin=public_origin)
        forwarded = {"X-Forwarded-Host": public_host, "X-Forwarded-Proto": "https"}
        for headers in (
            {"Host": public_host},
            {"Host": public_host, "Origin": "null"},
            {"Host": public_host, "Origin": f"http://{public_host}", **forwarded},
            {"Host": public_host, "Origin": "https://other.example.com"},
            {"Host": "other.example.com", "Origin": public_origin, **forwarded},
            {"Host": public_host, "Origin": public_origin, "Sec-Fetch-Site": "cross-site"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/api/translate", "POST", **headers)[0], 403)
        self.assertEqual(self.request("/", Host="other.example.com", **forwarded)[0], 403)

    def test_public_origin_requires_a_canonical_https_host(self):
        for origin in ("", "radar.example.com", "http://radar.example.com", "https://radar.example.com/",
                       "https://radar.example.com:443", "https://user@radar.example.com", "https://radar.example.com?",
                       "https://radar.example.com#foo", "https://radar.\nexample.com", "https://radar..example.com"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                server.create_server(0, self.cache, public_origin=origin)

    def test_warm_snapshot_is_immediate_during_partial_outage(self):
        start = threading.Event()
        release = threading.Event()
        extra_refresh = threading.Event()
        calls = []

        def fetch(source, now, **_):
            calls.append(source)
            if source == "one":
                if calls.count("one") > 1:
                    extra_refresh.set()
                start.set()
                release.wait(4)
                raise TimeoutError("Internal upstream details")
            return [article(source, "fresh-two", now)]

        self.seed_cache()
        self.serve(fetch, 30)
        self.addCleanup(release.set)
        self.assertTrue(start.wait(1))
        code, saved, etag = self.request("/api/feed")
        self.assertEqual((code, saved["status"], saved["refreshing"]), (200, "ok", True))
        self.assertEqual({item["title"] for item in saved["items"]}, {"saved-one", "saved-two"})
        self.assertEqual(self.request("/api/v1/feed")[0], 200)
        cache_check = self.request("/api/feed", **{"If-None-Match": etag})
        if cache_check[0] == 200:
            # The conditional request can cross the minute boundary used by rolling rankings.
            cache_check = self.request("/api/feed", **{"If-None-Match": cache_check[2]})
        self.assertEqual(cache_check[0], 304)
        self.assertEqual(self.request("/api/feed/refresh", "POST")[0], 404)
        release.set()

        code, dashboard = self.wait_for_status("partial")
        self.assertEqual(code, 200)
        self.assertEqual({item["title"] for item in dashboard["items"]}, {"saved-one", "saved-two", "fresh-two"})
        self.assertEqual({item["title"] for item in dashboard["top_stories"]},
                         {"saved-one", "saved-two", "fresh-two"})
        self.assertFalse(extra_refresh.wait(0.1))
        self.assertEqual(sorted(calls), ["one", "two"])
        code, partner, _ = self.request("/api/v1/feed")
        self.assertEqual((code, partner["status"]), (200, "partial"))
        for payload in (dashboard, partner):
            self.assertNotIn("Internal upstream details", json.dumps(payload))
            sources = {source["id"]: source for source in payload["sources"]}
            self.assertEqual(sources["one"]["status"], "error")
            self.assertEqual(sources["two"]["status"], "ok")

    def test_retired_refresh_route_cannot_queue_work_or_change_the_saved_snapshot(self):
        fetch_called = threading.Event()

        def fetch(source, now, **_):
            fetch_called.set()
            return [article(source, source, now)]

        self.seed_cache()
        self.serve(fetch, None, public_origin="https://radar.example.com")
        before = self.cache.read_bytes()
        modified = self.cache.stat().st_mtime_ns
        for headers in ({}, {"Host": "radar.example.com", "Origin": "https://radar.example.com"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/api/feed/refresh", "POST", **headers)[0], 404)
        self.assertFalse(fetch_called.wait(0.1))
        code, snapshot, _ = self.request("/api/feed")
        self.assertEqual((code, snapshot["refreshing"]), (200, False))
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertEqual(self.cache.stat().st_mtime_ns, modified)

    def test_scheduled_refresh_waits_the_interval_after_the_previous_completion(self):
        interval = 0.1
        first_started = threading.Event()
        release_first = threading.Event()
        second_started = threading.Event()
        times = []

        def fetch(source, now, **_):
            if source == "one":
                if not first_started.is_set():
                    first_started.set()
                    release_first.wait(2)
                    times.append(monotonic())
                elif not second_started.is_set():
                    times.append(monotonic())
                    second_started.set()
            return []

        self.serve(fetch, interval)
        self.addCleanup(release_first.set)
        self.assertTrue(first_started.wait(1))
        self.assertFalse(second_started.wait(interval * 2))
        release_first.set()
        self.assertTrue(second_started.wait(1))
        self.assertGreaterEqual(times[1] - times[0], interval)

    def test_both_routes_serve_saved_stories_when_all_adapters_fail(self):
        def offline(*args, **kwargs):
            raise TimeoutError("Offline")

        self.seed_cache()
        self.serve(offline, 30)
        code, snapshot = self.wait_for_status("cached")
        self.assertEqual(code, 200)
        partner_code, partner, _ = self.request("/api/v1/feed")
        self.assertEqual((partner_code, partner["status"]), (200, "cached"))
        for payload in (snapshot, partner):
            self.assertEqual({item["title"] for item in payload["items"]}, {"saved-one", "saved-two"})
            self.assertEqual({source["status"] for source in payload["sources"]}, {"error"})

    def test_cold_all_source_failure_returns_503_then_automatic_refresh_recovers(self):
        scheduled = threading.Event()
        recovered = threading.Event()
        one_attempts = 0

        def fetch(source, now, **_):
            nonlocal one_attempts
            if source == "one":
                one_attempts += 1
                if one_attempts == 2:
                    scheduled.set()
            if not recovered.is_set():
                raise TimeoutError("Offline")
            return [article(source, f"recovered-{source}", now)]

        self.serve(fetch, 0.1)
        self.assertTrue(scheduled.wait(3), "A second fetch should run even without API requests")
        for path in ("/api/feed", "/api/v1/feed"):
            code, payload, _ = self.request(path)
            self.assertEqual((code, payload["status"], payload["items"]), (503, "unavailable", []))
        recovered.set()
        code, dashboard = self.wait_for_status("ok")
        self.assertEqual(code, 200)
        partner_code, partner, _ = self.request("/api/v1/feed")
        self.assertEqual((partner_code, partner["status"]), (200, "ok"))
        for payload in (dashboard, partner):
            self.assertEqual({item["title"] for item in payload["items"]}, {"recovered-one", "recovered-two"})


if __name__ == "__main__":
    unittest.main()
