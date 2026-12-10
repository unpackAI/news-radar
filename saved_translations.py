"""Prepare and read the Radar's saved translations."""

import logging
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread

from stories import read_timestamp
from translation import LANGUAGES, RETENTION, source_language, translate_items


logger = logging.getLogger(__name__)
STORY_LISTS = ("items", "top_stories", "top_weekly_stories")
REPORT_LISTS = ("reports", "discovery_links")
LANGUAGE_ORDER = ("en", *sorted(LANGUAGES - {"en"}))
BATCH_SIZE = 20
MAX_TEXT_LENGTH = 800


def translatable_fields(snapshot, cutoff, now):
    titles = {}
    details = {}

    def add(fields, item, key, fallback=None):
        text = item.get(key)
        stamp = read_timestamp(item.get("published_at")) or fallback
        if isinstance(text, str) and 0 < len(text) <= MAX_TEXT_LENGTH and text.strip() and stamp and cutoff <= stamp <= now:
            fields[text] = max(stamp, fields.get(text, stamp))

    for view in STORY_LISTS:
        for story in snapshot.get(view, ()):
            add(titles, story, "title")
            add(details, story, "summary")
            for links in REPORT_LISTS:
                if isinstance(story.get(links), (list, tuple)):
                    for report in story[links]:
                        if isinstance(report, dict):
                            add(details, report, "title", read_timestamp(story.get("published_at")))
    for text in titles.keys() & details.keys():
        titles[text] = max(titles[text], details.pop(text))
    return titles, details


def translated_record(record, translations, fields):
    replacements = {key: translations[text] for key in fields if isinstance(text := record.get(key), str)
                    and text in translations}
    return {**record, **replacements} if replacements else record


def translated_story(story, translations):
    localized = translated_record(story, translations, ("title", "summary"))
    for links in REPORT_LISTS:
        items = story.get(links)
        if isinstance(items, list):
            reports = [translated_record(report, translations, ("title",)) if isinstance(report, dict) else report
                       for report in items]
            if reports != items:
                localized = {**localized, links: reports}
    return localized


class SavedTranslations:
    def __init__(self, path, translate=translate_items):
        self.path = Path(path).absolute()
        self.read_uri = f"{self.path.as_uri()}?mode=ro"
        self.translate = translate

    @staticmethod
    def _revision(db, language):
        row = db.execute("SELECT revision FROM revisions WHERE language = ?", (language,)).fetchone()
        return row[0] if row else 0

    def revision(self, language):
        if self.path.is_file():
            try:
                with closing(sqlite3.connect(self.read_uri, uri=True, timeout=0)) as db:
                    return self._revision(db, language)
            except sqlite3.Error:
                pass
        return 0

    def _read(self, language):
        if not self.path.is_file():
            return {}, 0
        try:
            with closing(sqlite3.connect(self.read_uri, uri=True, timeout=0)) as db:
                db.execute("BEGIN")
                revision = self._revision(db, language)
                rows = dict(db.execute("SELECT original, translated FROM translations WHERE language = ?", (language,)))
                return rows, revision
        except sqlite3.Error:
            return {}, 0

    def read_items(self, language, items):
        """Answer compatibility reads using only the existing translations."""
        ready, _ = self._read(language)
        now = datetime.now(timezone.utc)
        results = []
        for item in items:
            stamp = read_timestamp(item.get("published_at"))
            text = item["text"].strip()
            result = None
            if stamp and now - RETENTION <= stamp <= now:
                result = item["text"] if source_language(text) == language else ready.get(item["text"])
            results.append(result)
        return results, results.count(None)

    def localize(self, snapshot, language):
        """Return localized text and its revision from the same read transaction."""
        ready, revision = self._read(language)
        if not ready:
            return snapshot, revision
        return {
            **snapshot,
            **{view: [translated_story(story, ready) for story in snapshot[view]]
               for view in STORY_LISTS if view in snapshot},
        }, revision

    @staticmethod
    def _initialize(db):
        db.execute("PRAGMA journal_mode=WAL").fetchone()
        db.executescript("""
            CREATE TABLE IF NOT EXISTS translations (
                language TEXT NOT NULL,
                original TEXT NOT NULL,
                translated TEXT NOT NULL,
                published_at REAL NOT NULL,
                PRIMARY KEY (language, original)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS translation_age ON translations(published_at);
            CREATE TABLE IF NOT EXISTS revisions (
                language TEXT PRIMARY KEY,
                revision INTEGER NOT NULL
            ) WITHOUT ROWID;
        """)

    @staticmethod
    def _advance(db, language):
        db.execute("""
            INSERT INTO revisions VALUES (?, 1)
            ON CONFLICT(language) DO UPDATE SET revision = revision + 1
        """, (language,))

    def _prune(self, db, fields, cutoff):
        with db:
            removed = set()
            expired = db.execute(
                "SELECT language, original FROM translations WHERE published_at < ?",
                (cutoff.timestamp(),),
            ).fetchall()
            for language, original in expired:
                current_stamp = fields.get(original)
                if current_stamp:
                    db.execute(
                        "UPDATE translations SET published_at = ? WHERE language = ? AND original = ?",
                        (current_stamp.timestamp(), language, original),
                    )
                else:
                    db.execute("DELETE FROM translations WHERE language = ? AND original = ?", (language, original))
                    removed.add(language)
            for language in removed:
                self._advance(db, language)

    def _save(self, db, language, batch, results):
        rows = [(language, text, translated, stamp.timestamp())
                for (text, stamp), translated in zip(batch, results) if translated]
        if rows:
            with db:
                cursor = db.executemany("INSERT OR IGNORE INTO translations VALUES (?, ?, ?, ?)", rows)
                if cursor.rowcount:
                    self._advance(db, language)

    def prepare(self, snapshot, *, now=None, interrupted=lambda: False, pause=lambda: False):
        """Translate missing fields one model batch at a time, outside database transactions."""
        now = now or datetime.now(timezone.utc)
        cutoff = now - RETENTION
        titles, details = translatable_fields(snapshot, cutoff, now)
        fields = {**titles, **details}
        if not fields and not self.path.is_file():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            self._initialize(db)
            self._prune(db, fields, cutoff)
            existing = set(db.execute("SELECT language, original FROM translations"))
            native_languages = {text: source_language(text) for text in fields}
            failed_languages = set()
            for group in (titles, details):
                ordered = sorted(group.items(), key=lambda field: field[1], reverse=True)
                for offset in range(0, len(ordered), BATCH_SIZE):
                    for language in LANGUAGE_ORDER:
                        if interrupted():
                            return
                        if language in failed_languages:
                            continue
                        batch = [(text, stamp) for text, stamp in ordered[offset:offset + BATCH_SIZE]
                                 if native_languages[text] != language and (language, text) not in existing]
                        if not batch:
                            continue
                        items = [{"text": text, "published_at": stamp.isoformat()} for text, stamp in batch]
                        try:
                            results, _ = self.translate(language, items)
                        except RuntimeError:
                            logger.warning("Background translation for %s will retry on the next feed update", language)
                            failed_languages.add(language)
                        else:
                            self._save(db, language, batch, results)
                        if pause():
                            return


class TranslationRefresher:
    def __init__(self, lookup_snapshot, saved):
        self.lookup_snapshot = lookup_snapshot
        self.saved = saved
        self.requested = Event()
        self.stopped = Event()
        self.thread = Thread(target=self._run, name="radar-translations", daemon=True)

    def start(self):
        self.requested.set()
        self.thread.start()

    def wake(self):
        self.requested.set()

    def close(self):
        self.stopped.set()
        self.requested.set()
        self.thread.join()

    def _run(self):
        while not self.stopped.is_set():
            self.requested.wait()
            self.requested.clear()
            if self.stopped.is_set():
                return
            try:
                self.saved.prepare(
                    self.lookup_snapshot(),
                    interrupted=lambda: self.requested.is_set() or self.stopped.is_set(),
                    pause=lambda: self.requested.wait(0.1),
                )
            except Exception:
                logger.exception("Could not prepare Radar translations")
