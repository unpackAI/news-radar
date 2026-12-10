"""Read and normalize the public discovery feeds."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from feeds import FeedError, PartialFeedError, clean_text, download, get_json, news_item, original_host, parse_time


SOURCES = {"upcurrent": "Upcurrent", "newsnow": "NewsNow", "ainews": "Latent Space AINews"}
UPCURRENT_URL = "https://upcurrent.dev/data/api/today.json"
UPCURRENT_CREDIT = {"name": "Upcurrent", "url": "https://upcurrent.dev/", "license": "CC BY 4.0"}
NEWSNOW_URL = "http://127.0.0.1:4444/api/s"
NEWSNOW_LOCAL_TIME = ZoneInfo("Asia/Shanghai")
# Leave time for NewsNow to return a result after its own 10-second upstream wait.
NEWSNOW_CHANNEL_TIMEOUTS = {"wallstreetcn-quick": 12}
NEWSNOW_CHANNELS = (
    ("ithome", "IT Home", "ithome.com"),
    ("thepaper", "The Paper", "thepaper.cn"),
    ("wallstreetcn-quick", "WallStreetCN", "wallstreetcn.com"),
)
AINEWS_URL = "https://latent.space/feeds/news.xml"
AI_TITLE = re.compile(
    r"(?<![a-z0-9_])(?:ai|llms?|gpt(?:-\d+)?|openai|anthropic|gemini|claude|chatgpt|deepseek|"
    r"qwen|copilot|chatbots?|llama|grok|codex|machine learning)(?![a-z0-9_])|"
    r"人工智能|大语言模型|大模型|智能体|生成式|通义千问|智谱|豆包|深度求索|机器学习|端侧模型",
    re.IGNORECASE,
)


def dictionaries(value):
    return [entry for entry in value if isinstance(entry, dict)] if isinstance(value, list) else []


def fetch_upcurrent(now):
    data = get_json(UPCURRENT_URL, timeout=7)
    if not isinstance(data, dict) or not isinstance(data.get("rising"), list):
        raise FeedError("Expected the Upcurrent rising list")
    about = data.get("about") or {}
    snapshot = parse_time(about.get("updated")) if isinstance(about, dict) else None
    records = []

    def add(entry, title, kind, *, publisher="", summary="", observed=None):
        explicit_date = parse_time(entry.get("at"))
        item = news_item(
            "upcurrent", now, title=title, url=entry.get("url"), summary=summary,
            published=explicit_date or observed, publisher=publisher, score=entry.get("score"),
        )
        if item is not None:
            item.update(kind=kind, credit=UPCURRENT_CREDIT)
            if explicit_date is None:
                item["time_basis"] = "observed"
            records.append(item)

    changes = data.get("freeChanges")
    if isinstance(changes, dict):
        for entry in dictionaries(changes.get("events")):
            name = clean_text(entry.get("name"), 160)
            provider = clean_text(entry.get("prov"), 100)
            change = entry.get("type")
            if name and provider and change in ("added", "removed"):
                direction = "added to" if change == "added" else "removed from"
                add(entry, f"{name} {direction} {provider}’s free catalog", "trend", publisher=provider)

    for entry in dictionaries(data.get("headlines")):
        add(entry, entry.get("t"), "article", publisher=entry.get("src"))
    for entry in dictionaries(data["rising"]):
        add(entry, entry.get("name"), "trend", summary=entry.get("desc"), observed=snapshot)
    return records


def newsnow_date(value):
    if type(value) in (int, float):
        # NewsNow uses milliseconds since epoch for numeric timestamps.
        try:
            return datetime.fromtimestamp(value / 1_000, timezone.utc)
        except (OSError, ValueError, OverflowError):
            return None
    timestamp = parse_time(value)
    if timestamp is not None or not isinstance(value, str):
        return timestamp
    # The Chinese publisher channels can return local publication times.
    try:
        local_time = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return local_time.replace(tzinfo=NEWSNOW_LOCAL_TIME).astimezone(timezone.utc)


def fetch_newsnow_channel(channel, now):
    identifier, publisher, domain = channel
    timeout = NEWSNOW_CHANNEL_TIMEOUTS.get(identifier, 6)
    data = get_json(f"{NEWSNOW_URL}?{urlencode({'id': identifier})}", timeout=timeout)
    if not isinstance(data, dict) or data.get("status") not in ("success", "cache") or not isinstance(data.get("items"), list):
        raise FeedError("Invalid NewsNow response")
    snapshot = newsnow_date(data.get("updatedTime"))
    if snapshot is not None:
        snapshot = min(snapshot, now)
    records = []
    for entry in dictionaries(data["items"]):
        url = entry.get("url")
        host = original_host(url)
        title = clean_text(entry.get("title"), 320)
        if not host or (host != domain and not host.endswith(f".{domain}")) or not AI_TITLE.search(title):
            continue
        extra = entry.get("extra")
        explicit_date = newsnow_date(entry.get("pubDate"))
        if explicit_date is None and isinstance(extra, dict):
            explicit_date = newsnow_date(extra.get("date"))
        item = news_item("newsnow", now, url=url, title=title, summary="",
                         published=explicit_date or snapshot, publisher=publisher)
        if item is not None:
            item["kind"] = "article" if explicit_date else "trend"
            if explicit_date is None:
                item["time_basis"] = "observed"
            records.append(item)
    return records


def fetch_newsnow(now):
    records, failures = [], []
    with ThreadPoolExecutor(max_workers=len(NEWSNOW_CHANNELS)) as pool:
        jobs = [(channel, pool.submit(fetch_newsnow_channel, channel, now)) for channel in NEWSNOW_CHANNELS]
        for channel, task in jobs:
            try:
                records.extend(task.result())
            except (OSError, ValueError, FeedError) as error:
                failures.append(f"{channel[1]}: {error}")
    if failures:
        if len(failures) < len(NEWSNOW_CHANNELS):
            raise PartialFeedError("; ".join(failures), records)
        raise FeedError("; ".join(failures))
    return records


def is_discovery_link(host, path):
    if host == "arxiv.org":
        return path.startswith(("/abs/", "/html/", "/pdf/"))
    if host == "github.com":
        return len(path.strip("/").split("/")) >= 2 and not path.startswith(("/topics/", "/orgs/", "/sponsors/"))
    if host == "huggingface.co":
        return len(path.strip("/").split("/")) >= 2
    if host in {"x.com", "twitter.com"}:
        return re.match(r"^/[^/]+/status/\d+", path) is not None
    return host in {"openai.com", "anthropic.com", "deepmind.google", "blog.google", "qwen.ai"} and path not in {"", "/"}


class DigestLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.seen = [], set()
        self.current = None

    def handle_starttag(self, tag, attrs):
        if tag != "a" or len(self.links) >= 8:
            return
        url = dict(attrs).get("href")
        host = (original_host(url) or "").removeprefix("www.")
        if host and url not in self.seen and is_discovery_link(host, urlsplit(url).path):
            self.current = (url, host, [])

    def handle_data(self, data):
        if self.current is not None:
            self.current[2].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.current is not None:
            url, host, parts = self.current
            title = clean_text("".join(parts), 130) or host
            self.links.append({"url": url, "title": title, "publisher": host})
            self.seen.add(url)
            self.current = None


def rss_date(value):
    try:
        date = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return parse_time(value)
    return date.astimezone(timezone.utc) if date.tzinfo else None


def fetch_ainews(now):
    xml = download(AINEWS_URL, timeout=8)
    if b"<!DOCTYPE" in xml.upper():
        raise FeedError("Unexpected document declaration in AINews")
    try:
        channel = ElementTree.fromstring(xml).find("{*}channel")
    except ElementTree.ParseError as error:
        raise FeedError("Invalid AINews RSS feed") from error
    if channel is None:
        raise FeedError("Expected an AINews RSS channel")
    records = []
    for issue in channel.findall("{*}item"):
        url = issue.findtext("{*}link")
        if original_host(url) not in {"latent.space", "www.latent.space"}:
            continue
        description = issue.findtext("{*}description", "")
        item = news_item(
            "ainews", now, url=url, title=issue.findtext("{*}title"),
            summary=re.sub(r"<[^>]+>", " ", description),
            published=rss_date(issue.findtext("{*}pubDate", "")), publisher="Latent Space",
        )
        if item is not None:
            parser = DigestLinks()
            parser.feed(issue.findtext("{http://purl.org/rss/1.0/modules/content/}encoded", description))
            parser.close()
            item.update(kind="digest", discovery_links=parser.links)
            records.append(item)
    return records


def fetch_source(source_id, now, *, backfill=False):
    fetch = {"upcurrent": fetch_upcurrent, "newsnow": fetch_newsnow, "ainews": fetch_ainews}
    return fetch[source_id](now)
