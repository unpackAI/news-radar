"""Public research, ranked news, and official release feeds for the radar."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode
from xml.etree import ElementTree

from feeds import FeedError, PartialFeedError, clean_text, download, get_json, news_item, original_host, parse_time


SOURCES = {
    "huggingface": "Hugging Face Papers",
    "opentrends": "OpenTrends",
    "releases": "Official Releases",
}
DAILY_PAPERS = "https://huggingface.co/api/daily_papers"
OPEN_TRENDS = "https://api.opentrends.io/api/stories/top"
RELEASE_FEEDS = {
    "OpenAI": "https://openai.com/news/rss.xml",
    "OpenAI Codex": "https://github.com/openai/codex/releases.atom",
    "Claude Code": "https://github.com/anthropics/claude-code/releases.atom",
    "Qwen Code": "https://github.com/QwenLM/qwen-code/releases.atom",
    "vLLM": "https://github.com/vllm-project/vllm/releases.atom",
    "llama.cpp": "https://github.com/ggml-org/llama.cpp/releases.atom",
}
ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?")


def collect_feeds(sources, read):
    records = []
    failures = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        requests = [(name, pool.submit(read, name, url)) for name, url in sources.items()]
        for name, request in requests:
            try:
                records.extend(request.result())
            except (OSError, ValueError, FeedError, ElementTree.ParseError) as error:
                failures.append(f"{name}: {error}")
    if failures:
        message = "; ".join(failures)
        if records:
            raise PartialFeedError(message, records)
        raise FeedError(message)
    return records


def read_papers(url, now):
    payload = get_json(url, timeout=6)
    if not isinstance(payload, list):
        raise FeedError("Expected Hugging Face's daily papers list")
    records = []
    for entry in payload:
        paper = entry.get("paper") if isinstance(entry, dict) else None
        if not isinstance(paper, dict):
            continue
        paper_id = paper.get("id")
        if not isinstance(paper_id, str) or not ARXIV_ID.fullmatch(paper_id):
            continue
        stamp = parse_time(paper.get("publishedAt"))
        votes = paper.get("upvotes")
        if type(votes) in (int, float) and votes > 100:
            votes = 100
        item = news_item(
            "huggingface", now, url=f"https://arxiv.org/abs/{paper_id}",
            title=paper.get("title") or entry.get("title"),
            summary=paper.get("ai_summary") or entry.get("summary") or paper.get("summary"),
            publisher="arXiv", published=stamp or parse_time(paper.get("submittedOnDailyAt")),
            score=votes,
        )
        if item:
            item.update(kind="paper", is_primary=True)
            if stamp is None:
                item["time_basis"] = "observed"
            records.append(item)
    return records


def fetch_papers(now, backfill):
    sources = {"Current": DAILY_PAPERS}
    if backfill:
        # At most two calendar-week requests cover the rolling seven-day window.
        for day in (now, now - timedelta(days=7)):
            week = day.strftime("%G-W%V")
            query = urlencode({"week": week, "limit": 100, "sort": "publishedAt"})
            sources[week] = f"{DAILY_PAPERS}?{query}"
    return collect_feeds(sources, lambda _, url: read_papers(url, now))


def fetch_opentrends(now, backfill):
    query = urlencode({"topics": "ai", "window": "7d" if backfill else "24h", "limit": 50})
    payload = get_json(f"{OPEN_TRENDS}?{query}", timeout=6)
    if not isinstance(payload, dict) or not isinstance(payload.get("stories"), list):
        raise FeedError("Expected OpenTrends' ranked stories list")

    records = []
    for story in payload["stories"]:
        if not isinstance(story, dict) or not isinstance(story.get("primarySource"), dict):
            continue
        primary = story["primarySource"]
        raw_outlets = story.get("outlets")
        outlets = [o for o in raw_outlets if isinstance(o, dict)] if isinstance(raw_outlets, list) else []
        if not original_host(primary.get("url")):
            primary = next((outlet for outlet in outlets
                            if original_host(outlet.get("url")) and parse_time(outlet.get("publishedAt"))), {})
        url = primary.get("url")
        stamp = parse_time(primary.get("publishedAt"))
        if stamp is None:
            stamp = next((parse_time(outlet.get("publishedAt"))
                          for outlet in outlets if outlet.get("url") == url), None)
        item = news_item(
            "opentrends", now, url=url, title=story.get("title"),
            summary=story.get("summary"), published=stamp or parse_time(story.get("firstSeenAt")),
            publisher=primary.get("name") or primary.get("sourceName"), score=story.get("score"),
        )
        if not item:
            continue
        item.update(kind="article", is_primary=primary.get("firstHand") is True,
                    title_basis="cluster", related_reports=[])
        if stamp is None:
            item["time_basis"] = "observed"
        for outlet in outlets[:20]:
            if outlet.get("url") == url:
                continue
            report = news_item(
                "opentrends", now, url=outlet.get("url"),
                title=outlet.get("title") or story.get("title"), summary="",
                publisher=outlet.get("name") or outlet.get("sourceName"),
                published=parse_time(outlet.get("publishedAt")),
            )
            if report:
                item["related_reports"].append({
                    key: report[key] for key in ("url", "title", "published_at", "publisher")
                })
        records.append(item)
    return records


def parse_rss_date(value):
    if not value:
        return None
    try:
        stamp = parsedate_to_datetime(value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def read_release_feed(publisher, feed_url, now):
    return parse_release_feed(publisher, download(feed_url, timeout=6), now)


def parse_release_feed(publisher, raw, now):
    raw = raw.decode("utf-8")
    if "<!DOCTYPE" in raw.upper():
        raise FeedError("Unexpected document declaration in release feed")
    feed = ElementTree.fromstring(raw)
    if feed.tag == "{http://www.w3.org/2005/Atom}feed":
        entries = feed.findall("{*}entry")
    elif feed.tag == "rss":
        entries = feed.findall("./channel/item")
    else:
        raise FeedError("Expected an official Atom or RSS feed")

    records = []
    for entry in entries:
        title = clean_text(entry.findtext("{*}title"), 260)
        url = entry.findtext("link")
        if not url:
            url = next((link.get("href") for link in entry.findall("{*}link")
                        if link.get("rel") in (None, "alternate")), None)
        release_version = "/releases/tag/" in (url or "")
        if release_version and re.search(r"(?:nightly|-alpha\b|-beta\b|-rc\b)", title, re.I):
            continue
        if release_version and title and publisher.casefold() not in title.casefold():
            title = f"{publisher} {title}"
        published = (parse_time(entry.findtext("{*}published"))
                     or parse_rss_date(entry.findtext("pubDate"))
                     or parse_time(entry.findtext("{*}date")))
        observed = parse_time(entry.findtext("{*}updated"))
        item = news_item("releases", now, url=url, title=title, summary="",
                         published=published or observed, publisher=publisher)
        if item:
            item.update(kind="release", is_primary=True)
            if published is None:
                item["time_basis"] = "observed"
            records.append(item)
            if len(records) == 12:
                break
    return records


def fetch_source(source_id, now, *, backfill=False):
    if source_id == "huggingface":
        return fetch_papers(now, backfill)
    if source_id == "opentrends":
        return fetch_opentrends(now, backfill)
    if source_id == "releases":
        return collect_feeds(RELEASE_FEEDS, lambda name, url: read_release_feed(name, url, now))
    raise ValueError(f"Unknown primary feed: {source_id}")
