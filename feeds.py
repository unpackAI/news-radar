"""Read the public feeds and normalize their source links and UTC dates."""

import gzip
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree


SOURCES = {"learnprompt": "LearnPrompt", "horizon": "Horizon", "aihot": "AIHOT"}
LEARNPROMPT_DATA = "https://raw.githubusercontent.com/LearnPrompt/ai-news-radar/master/data/"
HORIZON_FEED = "https://thysrael.github.io/Horizon/feed.xml"
AIHOT_ITEMS = "https://aihot.news/api/v1/items"
FEED_BYTES = 8 * 1024 * 1024
ARCHIVE_BYTES = 64 * 1024 * 1024
AIHOT_PAGE_LIMIT = 20
HORIZON_STORY_TIME = re.compile(r"(?:^|\s·\s)(\d{1,2})月(\d{1,2})日\s+(\d{1,2}):(\d\d)(?:\s·|$)")
HORIZON_SCORE = re.compile(r"(\d+(?:\.\d+)?)\s*/\s*10\s*$")


class FeedError(RuntimeError):
    """A feed could not be read or its public format changed."""


class PartialFeedError(FeedError):
    """A multi-request feed failed after returning some usable data."""

    def __init__(self, message, items):
        super().__init__(message)
        self.items = items


def download(url, *, max_bytes=FEED_BYTES, timeout=8):
    request = Request(url, headers={
        "User-Agent": "unpackAI-News-Radar/1.0",
        "Accept-Encoding": "gzip",
        "Cache-Control": "no-cache",
    })
    with urlopen(request, timeout=timeout) as response:
        encoding = response.headers.get("Content-Encoding", "").lower()
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=response) as decoded:
                data = decoded.read(max_bytes + 1)
        elif encoding in ("", "identity"):
            data = response.read(max_bytes + 1)
        else:
            raise FeedError("Unsupported response encoding")

    if len(data) > max_bytes:
        raise FeedError("Response exceeded the feed size limit")
    return data


def get_json(url, **download_options):
    return json.loads(download(url, **download_options))


def clean_text(value, limit):
    if not isinstance(value, str):
        return ""
    text = " ".join(unescape(value).split())
    if len(text) > limit:
        return text[:limit - 1].rstrip() + "…"
    return text


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def original_host(url):
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
        return None
    try:
        address = urlsplit(url)
        if address.username is None and address.password is None:
            return address.hostname
    except ValueError:
        return None
    return None


def news_item(source_id, now, *, url, title, summary, published, publisher="", score=None):
    if published is None or not now - timedelta(days=7) <= published <= now:
        return None
    host = original_host(url)
    headline = clean_text(title, 320)
    if not host or not headline:
        return None
    item = {
        "source_id": source_id,
        "url": url,
        "title": headline,
        "summary": clean_text(summary, 340),
        "published_at": published.isoformat(),
        "publisher": clean_text(publisher, 120) or host.removeprefix("www."),
    }
    if type(score) in (int, float) and 0 <= score <= 100:
        item["score"] = score
    return item


def feed_items(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise FeedError("Expected an items list")
    return (entry for entry in payload["items"] if isinstance(entry, dict))


def learnprompt_items(payload, now, *, from_archive=False):
    for entry in feed_items(payload):
        # Unlike the live snapshot, the historical export is unfiltered.
        if from_archive and entry.get("site_id") != "official_ai":
            continue
        english = entry.get("en")
        if not isinstance(english, dict):
            english = {}
        item = news_item(
            "learnprompt", now,
            url=entry.get("primary_url") or entry.get("url"),
            title=english.get("title") or entry.get("title_en") or entry.get("title_original") or entry.get("title"),
            summary=english.get("summary") or english.get("reason") or entry.get("summary"),
            publisher=entry.get("source"),
            published=parse_time(entry.get("published_at")),
            score=entry.get("importance_score"),
        )
        if item:
            yield item


def fetch_learnprompt(now, backfill):
    snapshots = ["latest-24h.json"]
    if backfill:
        snapshots.insert(0, "archive.json")
    collected = []
    failures = []
    for snapshot in snapshots:
        try:
            from_archive = snapshot == "archive.json"
            options = {"max_bytes": ARCHIVE_BYTES, "timeout": 12} if from_archive else {}
            payload = get_json(LEARNPROMPT_DATA + snapshot, **options)
            collected.extend(learnprompt_items(payload, now, from_archive=from_archive))
        except (OSError, ValueError, FeedError) as error:
            failures.append(f"{snapshot}: {error}")
    if failures:
        message = "; ".join(failures)
        if collected:
            raise PartialFeedError(message, collected)
        raise FeedError(message)
    return collected


def fetch_aihot(now, backfill):
    parameters = {"window": "7d" if backfill else "24h", "by": "published", "limit": 100, "lang": "en"}
    collected = []
    cursors = set()
    try:
        for _ in range(AIHOT_PAGE_LIMIT):
            page = get_json(f"{AIHOT_ITEMS}?{urlencode(parameters)}")
            for entry in feed_items(page):
                links = entry.get("links")
                source = entry.get("source")
                item = news_item(
                    "aihot", now,
                    url=links.get("original") if isinstance(links, dict) else None,
                    title=entry.get("title"),
                    summary=entry.get("summary"),
                    publisher=source.get("name") if isinstance(source, dict) else "",
                    published=parse_time(entry.get("publishedAt")),
                    score=entry.get("score"),
                )
                if item:
                    collected.append(item)
            cursor_info = page.get("page")
            if not isinstance(cursor_info, dict):
                raise FeedError("Missing pagination information")
            if not cursor_info.get("hasMore"):
                return collected
            cursor = cursor_info.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise FeedError("Invalid cursor in AIHOT response")
            parameters["cursor"] = cursor
            cursors.add(cursor)
        raise FeedError("Reached the AIHOT page limit")
    except (OSError, ValueError, FeedError) as error:
        if collected:
            raise PartialFeedError(f"Remaining pages unavailable: {error}", collected) from error
        raise


class HorizonArticles(HTMLParser):
    """Read linked story headings and their immediate metadata in an issue."""

    def __init__(self):
        super().__init__()
        self.articles = []
        self.article = None
        self.heading = False
        self.link = False
        self.paragraph = None

    def handle_starttag(self, tag, attrs):
        if tag == "h3":
            self.heading = True
            self.article = {"url": None, "title": [], "heading": [], "summary": "", "timestamp": None}
        elif tag == "a" and self.heading and self.article["url"] is None:
            self.article["url"] = dict(attrs).get("href")
            self.link = True
        elif tag == "p" and self.article and not self.heading:
            self.paragraph = []

    def handle_data(self, data):
        if self.heading:
            self.article["heading"].append(data)
            if self.link:
                self.article["title"].append(data)
        elif self.paragraph is not None:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            self.link = False
        elif tag == "h3" and self.heading:
            self.heading = False
            self.articles.append(self.article)
        elif tag == "p" and self.paragraph is not None:
            value = "".join(self.paragraph).strip()
            self.paragraph = None
            if not value:
                return
            timestamp = HORIZON_STORY_TIME.search(value)
            if timestamp and self.article["timestamp"] is None:
                self.article["timestamp"] = tuple(map(int, timestamp.groups()))
            elif not self.article["summary"]:
                self.article["summary"] = value


def horizon_source_time(parts, issue_time):
    if not parts:
        return None
    month, day, hour, minute = parts
    year = issue_time.year - (month > issue_time.month)
    try:
        return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
    except ValueError:
        return None


def fetch_horizon(now):
    data = download(HORIZON_FEED).decode("utf-8")
    if "<!DOCTYPE" in data.upper():
        raise FeedError("Unexpected document declaration in Horizon’s Atom feed")
    feed = ElementTree.fromstring(data)
    if feed.tag != "{http://www.w3.org/2005/Atom}feed":
        raise FeedError("Expected Horizon’s Atom feed")
    collected = []
    for entry in feed.findall("{*}entry"):
        issue_time = parse_time(entry.findtext("{*}published"))
        if issue_time is None or not now - timedelta(days=7) <= issue_time <= now:
            continue
        parser = HorizonArticles()
        parser.feed(entry.findtext("{*}content", ""))
        parser.close()
        for article in parser.articles:
            source_time = horizon_source_time(article["timestamp"], issue_time)
            score = HORIZON_SCORE.search("".join(article["heading"]))
            item = news_item(
                "horizon", now,
                url=article["url"],
                title="".join(article["title"]),
                summary=article["summary"],
                published=source_time or issue_time,
                score=float(score.group(1)) if score else None,
            )
            if item:
                item["time_precision"] = "minute" if source_time else "day"
                item["time_basis"] = "horizon_source" if source_time else "horizon_issue"
                collected.append(item)
    return collected


def fetch_source(source_id, now, *, backfill=False):
    if source_id == "learnprompt":
        return fetch_learnprompt(now, backfill)
    if source_id == "aihot":
        return fetch_aihot(now, backfill)
    if source_id == "horizon":
        return fetch_horizon(now)
    raise ValueError(f"Unknown radar: {source_id}")
