"""Serve the unpackAI news radar on this computer."""

import argparse
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from math import isfinite
from pathlib import Path
from sqlite3 import Error as TranslationStorageError
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit

import discovery_feeds
import feeds
import primary_feeds
from dashboard_wire import compact_dashboard
from github_activity import GitHubActivity
from news_store import WINDOW_DAYS, NewsStore, file_revision
from saved_translations import SavedTranslations, TranslationRefresher
from stories import canonical_url, read_timestamp
from translation import LANGUAGES


ROOT = Path(__file__).resolve().parent
MAX_TRANSLATION_BODY = 256 * 1024
MAX_TRANSLATION_ITEMS = 100
MAX_TRANSLATION_TEXT = 800
DEFAULT_REFRESH_INTERVAL = 300
DASHBOARD_FEED_PATH = "/api/feed"
PARTNER_FEED_PATH = "/api/v1/feed"
CACHE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError)
TRANSLATION_READ_ERRORS = (OSError, TranslationStorageError)
REVALIDATED_STATIC_SUFFIXES = {".html", ".js", ".css"}
CACHED_ASSET_SUFFIXES = {".avif", ".gif", ".ico", ".jpg", ".jpeg", ".png", ".svg", ".webp", ".woff2"}
DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HTTPS_DNS_ORIGIN = re.compile(rf"https://(?=.{{1,253}}\Z)(?:{DNS_LABEL}\.)+[a-z](?:[a-z0-9-]{{0,61}}[a-z0-9])?")
logger = logging.getLogger(__name__)
ADAPTERS = {
    source: (name, module.fetch_source)
    for module in (feeds, primary_feeds, discovery_feeds)
    for source, name in module.SOURCES.items()
}
ADAPTERS["github_activity"] = ("GitHub Projects", GitHubActivity)


class FeedRefresher:
    def __init__(self, refresh, interval):
        self.refresh = refresh
        self.interval = interval
        self.running = Event()
        self.stopped = Event()
        if interval is not None:
            self.running.set()
        self.thread = Thread(target=self._run, name="radar-refresh", daemon=True)

    def is_refreshing(self):
        return self.running.is_set()

    def close(self):
        self.stopped.set()
        self.thread.join()
        self.running.clear()

    def _run(self):
        if self.interval is None:
            return
        while not self.stopped.is_set():
            self.running.set()
            try:
                self.refresh()
            except Exception:
                logger.exception("Could not refresh the Radar snapshot")
            finally:
                self.running.clear()
            if self.stopped.wait(self.interval):
                return


def translation_request(body):
    data = json.loads(body.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Expected a translation request object.")
    language = data.get("language")
    items = data.get("items")
    if not isinstance(language, str) or language not in LANGUAGES:
        raise ValueError("Unsupported translation language.")
    if not isinstance(items, list) or len(items) > MAX_TRANSLATION_ITEMS:
        raise ValueError(f"Expected up to {MAX_TRANSLATION_ITEMS} text items.")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Expected text and a timestamp for each item.")
        value = item.get("text")
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_TRANSLATION_TEXT:
            raise ValueError(f"Expected nonempty text up to {MAX_TRANSLATION_TEXT} characters.")
        value.encode("utf-8")
        published_at = item.get("published_at")
        if (not isinstance(published_at, str) or len(published_at) > 40
                or read_timestamp(published_at) is None):
            raise ValueError("Expected a publication timestamp with a time zone.")
    return language, items


def partner_feed(snapshot):
    sources = []
    for source in snapshot["sources"]:
        entry = {key: value for key, value in source.items() if key != "count"}
        if entry["id"] == "upcurrent":
            entry["credit"] = discovery_feeds.UPCURRENT_CREDIT
        sources.append(entry)

    return {
        "status": snapshot["status"],
        "checked_at": snapshot["refreshed_at"],
        "items": [{
            "id": canonical_url(item["url"]), "title": item["title"], "url": item["url"],
            "publisher": item.get("publisher"), "published_at": item["published_at"],
            "time_basis": item.get("time_basis"), "source_ids": item["source_ids"],
        } for item in snapshot["items"]],
        "sources": sources,
    }


def validate_public_origin(origin):
    if not isinstance(origin, str) or not HTTPS_DNS_ORIGIN.fullmatch(origin):
        raise ValueError("Expected an HTTPS origin with a lowercase DNS host and no port or path.")
    return origin


def create_server(port, cache_path, *, refresh_interval=DEFAULT_REFRESH_INTERVAL, public_origin=None):
    if refresh_interval is not None and (not isfinite(refresh_interval) or refresh_interval <= 0):
        raise ValueError("The refresh interval must be a positive number of seconds.")
    public_host = validate_public_origin(public_origin).removeprefix("https://") if public_origin is not None else None
    adapters = ADAPTERS.copy()
    github_name, github_adapter = adapters.get("github_activity", (None, None))
    if github_adapter is GitHubActivity:
        activity = GitHubActivity(Path(cache_path).with_suffix(".github_activity.json"))
        adapters["github_activity"] = (github_name, lambda _source, now, **options: activity.fetch(now, **options))

    def fetch_source(source, now, *, backfill):
        return adapters[source][1](source, now, backfill=backfill)

    sources = {source: name for source, (name, _) in adapters.items()}
    store = NewsStore(cache_path, sources, fetch_source, partial_error=feeds.PartialFeedError)
    translations = SavedTranslations(Path(cache_path).with_suffix(".translations.sqlite3"))
    translator = TranslationRefresher(lambda: store.read_snapshot(datetime.now(timezone.utc)), translations)

    def refresh():
        store.refresh()
        translator.wake()

    refresher = FeedRefresher(refresh, refresh_interval)

    class RadarHTTPServer(ThreadingHTTPServer):
        def serve_forever(self, poll_interval=0.5):
            refresher.thread.start()
            if refresh_interval is not None:
                translator.start()
            try:
                super().serve_forever(poll_interval=poll_interval)
            finally:
                refresher.close()
                if refresh_interval is not None:
                    translator.close()

    class Handler(SimpleHTTPRequestHandler):
        cache_control = "no-store"

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=ROOT / "public", **kwargs)

        def end_headers(self):
            self.send_header("Cache-Control", self.cache_control)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'",
            )
            super().end_headers()

        def _not_modified(self, etag):
            wanted = etag.removeprefix("W/")
            return any(candidate.strip().removeprefix("W/") in ("*", wanted)
                       for header in self.headers.get_all("If-None-Match", ())
                       for candidate in header.split(","))

        def send_head(self):
            url_path = urlsplit(self.path).path
            if url_path != "/" and url_path.endswith("/"):
                return super().send_head()
            file_path = Path(self.translate_path(self.path))
            if url_path == "/":
                file_path /= "index.html"
            suffix = file_path.suffix.lower()
            cache_control = "no-cache"
            if url_path.startswith("/assets/") and suffix in CACHED_ASSET_SUFFIXES:
                cache_control = "public, max-age=3600"
            elif suffix not in REVALIDATED_STATIC_SUFFIXES:
                return super().send_head()

            try:
                source = file_path.open("rb")
            except OSError:
                return super().send_head()
            stat = os.fstat(source.fileno())
            revision = "-".join(f"{part:x}" for part in file_revision(stat))
            etag = f'W/"{revision}"'
            self.cache_control = cache_control
            if self._not_modified(etag):
                source.close()
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.send_header("ETag", etag)
                self.end_headers()
                return None
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", self.guess_type(str(file_path)))
            self.send_header("Content-Length", str(stat.st_size))
            self.send_header("Last-Modified", self.date_time_string(stat.st_mtime))
            self.send_header("ETag", etag)
            self.end_headers()
            return source

        def _expected_origin(self):
            hosts = self.headers.get_all("Host", ())
            if len(hosts) != 1:
                return None
            host = hosts[0]
            if host == public_host:
                return public_origin
            port = self.server.server_port
            if host in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                return f"http://{host}"
            return None

        def _json(self, data, code=HTTPStatus.OK, *, etag=None):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if etag is not None:
                self.send_header("ETag", etag)
            self.end_headers()
            if self.command == "HEAD":
                return
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_POST(self):
            expected = self._expected_origin()
            origins = self.headers.get_all("Origin", ())
            origin_matches = origins == [expected] if origins else expected != public_origin
            if expected is None or not origin_matches or self.headers.get("Sec-Fetch-Site") == "cross-site":
                self._json({"error": "This request must come from the Radar’s origin."},
                           HTTPStatus.FORBIDDEN)
                return
            if urlsplit(self.path).path != "/api/translate":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if self.headers.get_content_type() != "application/json":
                self._json({"error": "Expected application/json."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length > MAX_TRANSLATION_BODY:
                self._json({"error": "The translation request is too large."},
                           HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return
            try:
                language, items = translation_request(self.rfile.read(max(0, length)))
            except (ValueError, RecursionError):
                self._json({"error": "Invalid translation request."}, HTTPStatus.BAD_REQUEST)
                return
            try:
                values, failed = translations.read_items(language, items)
            except TRANSLATION_READ_ERRORS as error:
                self.log_error("Could not read saved translations: %s", error)
                self._json({"error": "Saved translations are temporarily unavailable."},
                           HTTPStatus.SERVICE_UNAVAILABLE)
                return
            self._json({"translations": values, "failed": failed})

        def do_GET(self):
            if self._expected_origin() is None:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            target = urlsplit(self.path)
            path = target.path
            if path not in (DASHBOARD_FEED_PATH, PARTNER_FEED_PATH):
                super().do_GET()
                return
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            dashboard = path == DASHBOARD_FEED_PATH
            query = parse_qs(target.query, keep_blank_values=True) if dashboard else {}
            compact = query.get("compact") == ["1"]
            languages = query.get("lang", [])
            if languages and (len(languages) != 1 or languages[0] not in LANGUAGES):
                self._json({"error": "Unsupported dashboard language."}, HTTPStatus.BAD_REQUEST)
                return
            language = languages[0] if languages else None
            now = datetime.now(timezone.utc)
            refreshing = refresher.is_refreshing()
            generation = None
            try:
                result, generation = store.read_snapshot_with_revision(now)
            except CACHE_ERRORS as error:
                self.log_error("Could not read saved feed: %s", error)
                result = {"status": "unavailable", "refreshed_at": None, "sources": [], "items": [],
                          "top_stories": [], "top_weekly_stories": [], "window_days": WINDOW_DAYS,
                          "cutoff": (now - timedelta(days=WINDOW_DAYS)).isoformat()}
            code = HTTPStatus.SERVICE_UNAVAILABLE if result["status"] == "unavailable" else HTTPStatus.OK
            etag = None
            if dashboard and code == HTTPStatus.OK and generation is not None:
                revision, prepared_at = generation
                revision = "-".join(f"{part:x}" for part in revision)
                tag_base = f"{revision}-{prepared_at.isoformat()}-{int(refreshing)}-{int(compact)}"
                locale_revision = 0
                if language:
                    try:
                        locale_revision = translations.revision(language)
                    except TRANSLATION_READ_ERRORS as error:
                        self.log_error("Could not read saved translation revision: %s", error)
                        locale_revision = "unavailable"
                etag = f'W/"{tag_base}-{language or "original"}-{locale_revision}"'
                if self._not_modified(etag):
                    self.send_response(HTTPStatus.NOT_MODIFIED)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                if language and locale_revision != "unavailable":
                    try:
                        result, locale_revision = translations.localize(result, language)
                    except TRANSLATION_READ_ERRORS as error:
                        self.log_error("Could not read saved translations: %s", error)
                        locale_revision = "unavailable"
                    etag = f'W/"{tag_base}-{language}-{locale_revision}"'
            if path == PARTNER_FEED_PATH:
                body = partner_feed(result)
            else:
                body = {**result, "refreshing": refreshing}
                if compact:
                    body = compact_dashboard(body)
            self._json(body, code, etag=etag)

        def do_HEAD(self):
            if urlsplit(self.path).path in (DASHBOARD_FEED_PATH, PARTNER_FEED_PATH):
                self.do_GET()
                return
            if self._expected_origin() is None:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            super().do_HEAD()

        def list_directory(self, path):
            self.send_error(HTTPStatus.NOT_FOUND)
            return None

    return RadarHTTPServer(("127.0.0.1", port), Handler)


def serve(port, cache_path, refresh_interval=DEFAULT_REFRESH_INTERVAL, *, public_origin=None):
    with create_server(port, cache_path, refresh_interval=refresh_interval, public_origin=public_origin) as server:
        print(f"unpackAI News Radar — http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8801)
    parser.add_argument("--cache", type=Path, default=ROOT / ".local" / "feed.json")
    parser.add_argument("--refresh-interval", type=float, default=DEFAULT_REFRESH_INTERVAL,
                        help="Seconds between background feed refreshes (default: %(default)g).")
    parser.add_argument("--public-origin", type=validate_public_origin,
                        help="Public HTTPS origin forwarded by the reverse proxy (without a port or path).")
    args = parser.parse_args()
    if not isfinite(args.refresh_interval) or args.refresh_interval <= 0:
        parser.error("--refresh-interval must be a positive number of seconds")
    try:
        serve(args.port, args.cache, args.refresh_interval, public_origin=args.public_origin)
    except KeyboardInterrupt:
        pass
