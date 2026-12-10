"""Merge feed snapshots into a bounded local history."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
from stories import GITHUB_STAR_FIELDS, GITHUB_STAR_FRESHNESS, canonical_url, group_stories, read_timestamp


WINDOW_DAYS = 7
SOURCE_MIN_INTERVALS = {
    # A full AIHOT check can request 20 pages. Leave headroom under 150 requests/hour.
    "aihot": timedelta(minutes=15),
    "upcurrent": timedelta(minutes=30),
    "github_activity": timedelta(minutes=30),
    "newsnow": timedelta(minutes=30),
    "learnprompt": timedelta(hours=1),
    "horizon": timedelta(hours=1),
    "ainews": timedelta(hours=1),
}


def file_revision(stat):
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


def snapshot_expiry(saved, now):
    # Scores have a continuous recency term. Match the dashboard's minute-level
    # validation of scores, but honor membership and source expiry exactly.
    expires = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
    tick = timedelta(microseconds=1)

    def consider(value, windows):
        nonlocal expires
        stamp = read_timestamp(value)
        if stamp is None:
            return
        if stamp > now:
            expires = min(expires, stamp)
        else:
            for window in windows:
                valid_for = stamp - (now - window) + tick
                if timedelta(0) < valid_for < expires - now:
                    expires = now + valid_for

    week = timedelta(days=WINDOW_DAYS)
    day = timedelta(days=1)
    for item in saved["items"]:
        consider(item.get("published_at"), (day, week))
        consider(item.get("github_stars_checked_at"), (GITHUB_STAR_FRESHNESS,))
        related = item.get("related_reports", ())
        if isinstance(related, (list, tuple)):
            for report in related:
                if isinstance(report, dict):
                    consider(report.get("published_at"), (day, week))
    for entry in saved["sources"].values():
        if isinstance(entry, dict) and entry.get("status") == "ok":
            consider(entry.get("last_success"), (week,))
    return expires


def usable_record(item, source):
    return (isinstance(item, dict) and item.get("source_id") == source
            and isinstance(item.get("title"), str) and bool(item["title"].strip())
            and canonical_url(item.get("url")) is not None and read_timestamp(item.get("published_at")) is not None
            and isinstance(item.get("kind", ""), str)
            and (item.get("time_basis") is None or isinstance(item["time_basis"], str))
            and isinstance(item.get("related_reports", ()), (list, tuple)))


class NewsStore:
    def __init__(self, path, sources, fetch, partial_error=()):
        self.path = Path(path)
        self.sources = sources
        self.fetch = fetch
        self.partial_error = partial_error
        self.lock = Lock()
        self.read_lock = Lock()
        self.saved_snapshot = None
        self.finished = 0
        self.result = None

    def refresh(self, now=None):
        entered = monotonic()
        with self.lock:
            if self.finished > entered:
                return self.result
            self.result = self._refresh(now or datetime.now(timezone.utc))
            self.finished = monotonic()
            return self.result

    def read_snapshot(self, now):
        snapshot, _ = self.read_snapshot_with_revision(now)
        return snapshot

    def read_snapshot_with_revision(self, now):
        with self.read_lock:
            try:
                revision = file_revision(self.path.stat())
            except FileNotFoundError:
                revision = None
            if self.saved_snapshot is not None:
                saved_revision, prepared_at, expires_at, snapshot = self.saved_snapshot
                if revision == saved_revision and prepared_at <= now < expires_at:
                    cutoff = now - timedelta(days=WINDOW_DAYS)
                    return {**snapshot, "cutoff": cutoff.isoformat()}, (saved_revision, prepared_at)

            saved, revision = self._read()
            snapshot = self._make_saved_snapshot(saved, now)
            self.saved_snapshot = revision, now, snapshot_expiry(saved, now), snapshot
            return snapshot, (revision, now)

    def _make_saved_snapshot(self, saved, now):
        cutoff = now - timedelta(days=WINDOW_DAYS)
        records = {}
        self._merge(records, saved["items"], now, cutoff)
        refreshed_at = read_timestamp(saved.get("refreshed_at"))
        if refreshed_at is None:
            attempts = (read_timestamp(entry.get("last_attempt")) for entry in saved["sources"].values())
            refreshed_at = max((attempt for attempt in attempts if attempt), default=None)
        return self._snapshot(records, saved["sources"], now, refreshed_at)

    def _read(self):
        try:
            with self.path.open(encoding="utf-8") as source:
                revision = file_revision(os.fstat(source.fileno()))
                return json.load(source), revision
        except FileNotFoundError:
            return {"items": [], "sources": {}}, None

    def _merge(self, records, incoming, now, cutoff):
        accepted = 0
        for item in incoming:
            source = item["source_id"]
            stamp = read_timestamp(item["published_at"])
            url = canonical_url(item["url"])
            if source not in self.sources or not url or not stamp or not cutoff <= stamp <= now:
                continue
            previous = records.get((source, url), {})
            if item.get("time_basis") == "observed" and previous:
                stamp = read_timestamp(previous["published_at"])
            report_links = {}
            for report in [*previous.get("related_reports", ()), *item.get("related_reports", ())]:
                if not isinstance(report, dict) or not isinstance(report.get("title"), str):
                    continue
                report_time = read_timestamp(report.get("published_at"))
                report_url = canonical_url(report.get("url"))
                if report_url and report_time and cutoff <= report_time <= now and report.get("title"):
                    report_links[report_url] = {**report, "published_at": report_time.isoformat()}
            stored = {**item, "published_at": stamp.isoformat()}
            if item.get("time_basis") == "observed" and previous.get("time_basis") != "observed" and previous:
                stored["time_basis"] = previous.get("time_basis")
                stored["time_precision"] = previous.get("time_precision")
                if (source == "upcurrent" and item.get("kind") == "trend"
                        and item.get("github_repo") and previous.get("kind") == "article"):
                    stored = {key: value for key, value in previous.items() if key not in GITHUB_STAR_FIELDS}
                    stored.update((key, value) for key, value in item.items() if key in GITHUB_STAR_FIELDS)
            if report_links:
                stored["related_reports"] = list(report_links.values())
            else:
                stored.pop("related_reports", None)
            records[(source, url)] = stored
            accepted += 1
        return accepted

    def _refresh(self, now):
        cutoff = now - timedelta(days=WINDOW_DAYS)
        old, _ = self._read()
        records = {}
        status = {}
        self._merge(records, old["items"], now, cutoff)
        with ThreadPoolExecutor(max_workers=len(self.sources)) as pool:
            pending = {}
            for source in self.sources:
                previous = old["sources"].get(source, {})
                last_attempt = read_timestamp(previous.get("last_attempt"))
                interval = SOURCE_MIN_INTERVALS.get(source)
                if interval and last_attempt and now - last_attempt < interval:
                    status[source] = previous
                    continue
                last_success = read_timestamp(previous.get("last_success"))
                backfill = last_success is None or now - last_success >= timedelta(hours=23)
                pending[source] = pool.submit(self.fetch, source, now, backfill=backfill)

            for source, future in pending.items():
                previous = old["sources"].get(source, {})
                entry = {"id": source, "name": self.sources[source],
                         "last_success": previous.get("last_success"), "last_usable": previous.get("last_usable"),
                         "last_attempt": now.isoformat()}
                status[source] = entry
                try:
                    incoming = future.result()
                except self.partial_error as error:
                    incoming = error.items
                    entry.update(status="partial", message=str(error))
                except Exception as error:
                    entry.update(status="error", message=str(error))
                    continue
                else:
                    entry["status"] = "ok"

                if not isinstance(incoming, list):
                    entry.update(status="error", message="Expected a list of feed records")
                    continue
                valid = [item for item in incoming if usable_record(item, source)]
                if len(valid) != len(incoming):
                    entry.update(status="partial" if valid else "error", message="Malformed feed records")
                if self._merge(records, valid, now, cutoff):
                    entry["last_usable"] = now.isoformat()
                if entry["status"] == "ok":
                    entry["last_success"] = now.isoformat()

        snapshot = self._snapshot(records, status, now, now)
        self._write({"items": list(records.values()), "sources": status, "refreshed_at": now.isoformat()})
        return snapshot

    def _snapshot(self, records, status, now, refreshed_at):
        window = timedelta(days=WINDOW_DAYS)
        cutoff = now - window
        items, top_stories, top_weekly_stories = group_stories(records, self.sources, now, window)
        counts = dict.fromkeys(self.sources, 0)
        for item in items:
            for source in item["source_ids"]:
                counts[source] += 1
        sources = []
        for source, name in self.sources.items():
            saved = status.get(source, {})
            success = read_timestamp(saved.get("last_success"))
            usable = read_timestamp(saved.get("last_usable"))
            state = saved.get("status")
            if state not in ("ok", "partial", "error") or (state == "ok" and not (success and cutoff <= success <= now)):
                state = "unknown"
            sources.append({"id": source, "name": name, "status": state,
                            "last_success": success.isoformat() if success else None,
                            "last_usable": usable.isoformat() if usable else None,
                            "count": counts[source]})

        states = {entry["status"] for entry in sources}
        if states == {"ok"}:
            health = "ok"
        elif "ok" in states or (items and "partial" in states):
            health = "partial"
        else:
            health = "cached" if items else "unavailable"
        return {
            "items": items,
            "top_stories": top_stories,
            "top_weekly_stories": top_weekly_stories,
            "sources": sources,
            "status": health,
            "refreshed_at": refreshed_at.isoformat() if refreshed_at else None,
            "cutoff": cutoff.isoformat(),
            "window_days": WINDOW_DAYS,
        }

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.path.parent, encoding="utf-8", mode="w", delete=False) as output:
            staged = Path(output.name)
            try:
                json.dump(data, output, ensure_ascii=False, separators=(",", ":"))
                output.close()
                os.replace(staged, self.path)
            finally:
                staged.unlink(missing_ok=True)
