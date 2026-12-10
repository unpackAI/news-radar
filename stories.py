"""Group coverage by event and rank the past day by independent evidence."""

import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


TRACKING_PARAMETERS = {"fbclid", "gclid", "mc_cid", "mc_eid"}
TITLE_WORDS = re.compile(r"[a-z]+(?:\d+(?:\.\d+)*)?|\d+(?:\.\d+)*|[\u3400-\u9fff]+")
VERSIONED_PRODUCT = re.compile(r"(?<![a-z0-9])([a-z]{3,})(?:[ -]+v?)?(\d+(?:\.\d+)*)(?![a-z0-9])")
LAUNCH_VERB = re.compile(r"\b(?:launch(?:es|ed)?|releas(?:es?|ed)|introduces?|unveils?|announces?)\b|发布|推出")
SECONDARY_USE = re.compile(r"\b(?:built on|powered by|based on|using|integrat\w+|support for)\b|基于|搭载|接入")
CHANGELOG_PATH = re.compile(r"(?:^|/)(?:changelog|release-notes|whats-new)(?:[./-]|$)")
COMMON_WORDS = set("a an ai and as at by for from in into is it its of on the to with launches "
                   "launch released releases introduces announces new 最新 发布 正式".split())
PRIMARY_HOSTS = {
    "anthropic.com", "platform.claude.com", "openai.com", "developers.openai.com",
    "blog.google", "deepmind.google", "api-docs.deepseek.com", "qwen.ai", "kimi.com",
}


def canonical_url(url):
    if not isinstance(url, str):
        return None
    try:
        link = urlsplit(url)
        if link.scheme != "https" or not link.hostname or link.username or link.password:
            return None
    except (TypeError, ValueError):
        return None
    query = [
        (key, value)
        for key, value in parse_qsl(link.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMETERS
    ]
    host = link.netloc.lower().removeprefix("www.")
    if host in {"twitter.com", "mobile.twitter.com"}:
        host = "x.com"
    path = link.path.rstrip("/") or "/"
    if host == "arxiv.org":
        paper = re.fullmatch(r"/(?:pdf|abs)/(.+?)(?:v\d+)?(?:\.pdf)?", path)
        if paper:
            path = "/abs/" + paper.group(1)
    if host == "huggingface.co":
        paper = re.fullmatch(r"/papers/(\d{4}\.\d{4,5})(?:v\d+)?", path)
        if paper:
            host = "arxiv.org"
            path = "/abs/" + paper.group(1)
    fragment = link.fragment
    if not CHANGELOG_PATH.search(path.casefold()) or fragment.startswith(":~:text="):
        fragment = ""
    return urlunsplit(("https", host, path, urlencode(query), fragment))


def read_timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def report_quality(report):
    basis = report.get("time_basis")
    return (
        basis not in {"observed", "horizon_issue"},
        report.get("time_precision") != "day",
        basis != "horizon_source",
        report.get("title_basis") != "cluster",
        bool(report.get("is_primary")),
        report["published_at"],
    )


def title_signature(title):
    text = unicodedata.normalize("NFKC", title).casefold()
    terms, numbers = set(), set()
    for token in TITLE_WORDS.findall(text):
        if token.isascii():
            if any(char.isdigit() for char in token):
                numbers.add(token)
            if token not in COMMON_WORDS:
                terms.add(token)
        else:
            terms.update(token[i:i + 2] for i in range(len(token) - 1))
    return terms, numbers


def similar_titles(left, right):
    words, numbers = left
    other_words, other_numbers = right
    if numbers and other_numbers and numbers != other_numbers:
        return False
    common = len(words & other_words)
    return common >= 5 and common / max(len(words), len(other_words)) >= 0.8


def launch_keys(title):
    text = unicodedata.normalize("NFKC", title).casefold()
    if not LAUNCH_VERB.search(text):
        return set()
    keys = set()
    for match in VERSIONED_PRODUCT.finditer(text):
        model, version = match.groups()
        before = text[max(0, match.start() - 42):match.start()]
        after = text[match.end():].lstrip()
        if model in {"model", "version", "release"} or re.match(r"(?:on|in|via|for)\b|登陆|接入", after):
            continue
        actions = list(LAUNCH_VERB.finditer(before))
        if actions and not SECONDARY_USE.search(before[actions[-1].end():]):
            keys.add((model, version))
    return keys


def publisher_identity(report):
    # Distinguish authors on platforms from publishers on their own sites.
    parts = urlsplit(canonical_url(report["url"]))
    host = parts.hostname
    segments = parts.path.strip("/").split("/")
    if host == "x.com" and len(segments) > 1 and segments[1] == "status":
        return "x.com/" + segments[0].casefold()
    if host == "github.com" and len(segments) >= 2:
        return "github.com/" + segments[0].casefold()
    return {"blog.google": "google", "deepmind.google": "google",
            "platform.claude.com": "anthropic.com", "developers.openai.com": "openai.com"}.get(host, host)


def first_hand(report):
    return bool(report.get("is_primary")) or urlsplit(report["url"]).hostname in PRIMARY_HOSTS


def score_story(evidence, now, window):
    cutoff = now - window
    recent = [(stamp, report) for stamp, report in evidence if cutoff <= stamp <= now]
    if not recent:
        return None

    publishers = {publisher_identity(report) for _, report in recent}
    original = any(first_hand(report) for _, report in recent)
    age = now - max(stamp for stamp, _ in recent)
    score = 3 * min(len(publishers), 5) + 2 * original + 2 * (1 - age / window)
    return round(score, 3)


def group_stories(records, source_order, now, weekly_window):
    by_url = defaultdict(list)
    original_items = defaultdict(list)
    links = defaultdict(set)
    context = defaultdict(list)
    for (source, key), item in records.items():
        by_url[key].append(item)
        original_items[key].append(item)
        for evidence in item.get("related_reports", ()):
            related = {**evidence, "source_id": source}
            if item.get("kind") == "digest":
                context[key].append(related)
                continue
            ref = canonical_url(related["url"])
            by_url[ref].append(related)
            links[key].add(ref)
            links[ref].add(key)

    best_by_url = {key: max(reports, key=report_quality) for key, reports in by_url.items()}
    best_original = {key: max(items, key=report_quality) for key, items in original_items.items()}
    components = []
    visited = set()
    for key in by_url:
        if key in visited:
            continue
        component, queue = set(), [key]
        while queue:
            current = queue.pop()
            if current not in visited:
                visited.add(current)
                component.add(current)
                queue.extend(links[current] - visited)
        main = sorted(component & best_original.keys())
        representative = max((best_original[url] for url in main), key=report_quality)
        components.append((representative, component))

    # Upstream links give explicit event groups. Close headline matches combine
    # reports with separate URLs within a short window.
    events = []
    term_index = defaultdict(set)
    launch_index = defaultdict(set)
    for item, component in sorted(components, key=lambda pair: pair[0]["published_at"], reverse=True):
        signature = title_signature(item["title"])
        timestamp = read_timestamp(item["published_at"])
        eligible = item.get("kind") not in {"digest", "trend"}
        launches = set()
        if eligible:
            for key in component:
                for report in by_url[key]:
                    launches.update(launch_keys(report["title"]))
        match = None
        if eligible:
            same_launch = set().union(*(launch_index[key] for key in launches))
            candidates = same_launch.union(*(term_index[word] for word in signature[0]))
            match = next(
                (events[i] for i in sorted(candidates)
                 if abs(events[i]["time"] - timestamp) <= timedelta(hours=36)
                 and (i in same_launch or similar_titles(events[i]["signature"], signature))),
                None,
            )
        if match is not None:
            match["urls"].update(component)
        else:
            if eligible:
                for word in signature[0]:
                    term_index[word].add(len(events))
                for key in launches:
                    launch_index[key].add(len(events))
            events.append({"urls": component, "time": timestamp, "signature": signature})

    stories = []
    top_stories = []
    top_weekly_stories = []
    daily_window = timedelta(hours=24)
    for event in events:
        keys = sorted(event["urls"])
        primary = [best_original[key] for key in keys if key in best_original]
        best = max(primary, key=lambda report: (
            report_quality(report)[:3],
            first_hand(report),
            bool(launch_keys(report["title"])),
            report_quality(report)[3:],
        ))
        present = {report["source_id"] for key in keys for report in by_url[key]}
        source_ids = [source for source in source_order if source in present]
        reports = []
        for key in keys:
            report = best_by_url[key]
            providers = {entry["source_id"] for entry in by_url[key]}
            reports.append({**report, "source_ids": [source for source in source_order if source in providers]})
        evidence = [report for report in reports if report.get("time_basis") != "observed"]
        newest = max(evidence or reports, key=lambda report: report["published_at"])
        publishers = {publisher_identity(report) for report in reports}
        item = {
            **best,
            "published_at": newest["published_at"],
            "time_precision": newest.get("time_precision"),
            "time_basis": newest.get("time_basis"),
            "source_ids": source_ids,
            "reports": [
                {k: v for k, v in report.items() if k in ("url", "title", "publisher", "published_at", "source_ids")}
                for report in [*reports, *(r for key in keys for r in context[key])]
            ],
            "report_count": len(reports),
            "publisher_count": len(publishers),
        }
        item.pop("related_reports", None)
        if item.get("kind") not in {"digest", "trend"}:
            timed_evidence = [
                (read_timestamp(report["published_at"]), report)
                for report in evidence if report.get("time_precision") != "day"
            ]
            daily_score = score_story(timed_evidence, now, daily_window)
            weekly_score = score_story(timed_evidence, now, weekly_window)
            if daily_score is not None:
                item["rank_score"] = daily_score
                top_stories.append(item)
            if weekly_score is not None:
                top_weekly_stories.append({**item, "rank_score": weekly_score})
        stories.append(item)
    stories.sort(key=lambda item: item["published_at"], reverse=True)
    top_stories.sort(key=lambda item: (item["rank_score"], item["published_at"]), reverse=True)
    top_weekly_stories.sort(key=lambda item: (item["rank_score"], item["published_at"], item["url"]), reverse=True)
    return stories, top_stories, top_weekly_stories
