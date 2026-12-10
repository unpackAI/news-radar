"""Group coverage by event and rank the past day by independent evidence."""

import re
import unicodedata
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from event_coverage import product_plan_key


TRACKING_PARAMETERS = {"fbclid", "gclid", "mc_cid", "mc_eid"}
TITLE_WORDS = re.compile(r"[a-z]+(?:\d+(?:\.\d+)*)?|\d+(?:\.\d+)*|[\u3400-\u9fff]+")
VERSIONED_PRODUCT = re.compile(r"(?<![a-z0-9])([a-z]{3,})(?:[ -]+v?)?(\d+(?:\.\d+)*)(?![a-z0-9])")
LAUNCH_VERB = re.compile(r"\b(?:launch(?:es|ed)?|releas(?:es?|ed)|introduces?|unveils?|announces?)\b|发布|推出")
SECONDARY_USE = re.compile(r"\b(?:built on|powered by|based on|using|integrat\w+|support for)\b|基于|搭载|接入")
CHANGELOG_PATH = re.compile(r"(?:^|/)(?:changelog|release-notes|whats-new)(?:[./-]|$)")
IPO_COMPANY = re.compile(
    r"^(?:(?:sources?|report):\s*)?([a-z][a-z0-9.-]{2,})"
    r"(?=\s+(?:is|plans?|aims?|targets?|seeks?|expects?|intends?|will|reportedly)\b"
    r"|\s*(?:计划|被曝|预计|拟|将|寻求))", re.I,
)
IPO_MENTION = re.compile(r"(?<![a-z])ipo(?![a-z])|首次公开募股|上市", re.I)
IPO_REVERSAL = re.compile(
    r"\b(?:denies|denied|cancel\w*|withdraw\w*|shelv\w*)\b"
    r"|\b(?:not|never)\s+(?:planning|expected|likely|going)\s+to\s+file\b"
    r"|否认|取消|撤回|搁置|无意|不会|不计划", re.I,
)
FILING_IN_ENGLISH = re.compile(r"\b(?:to|will)\s+file\b", re.I)
FILING_IN_CHINESE = re.compile(r"(?:计划|预计|拟|将)[^，。；：]{0,45}?(?:提交|递交)\s*(?:ipo|上市)", re.I)
COMPLETED_FILING = re.compile(
    r"\b(?:files|filed|submits|submitted)\b[^,.;:]{0,45}(?<![a-z])ipo(?![a-z])"
    r"|已(?:经)?\s*(?:提交|递交)\s*(?:ipo|上市)", re.I,
)
MONTHS = {month: number for number, month in enumerate((
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
), start=1)}
FILING_DATE_IN_ENGLISH = re.compile(
    r"^[^,.;:]{0,50}?\b(?:by|before|on|in)\s+(?:(?P<part>early|mid|late)[ -]+)?"
    rf"(?P<month>{'|'.join(MONTHS)})\b(?:\s+(?P<day>[0-9]{{1,2}})\b)?"
    r"(?:,?\s+(?P<year>20[0-9]{2})\b)?", re.I,
)
FILING_DATE_IN_CHINESE = re.compile(
    r"(?P<year>今年|明年|20[0-9]{2}\s*年)?\s*(?P<month>[0-9]{1,2})\s*月\s*"
    r"(?:(?P<day>[0-9]{1,2})\s*[日号]|(?P<part>初|上旬|中旬|末|底|下旬))?\s*"
    r"(?:前|之前)?\s*(?=提交|递交)",
)
USD_AMOUNT = re.compile(
    r"(?:\$\s*([0-9]+(?:\.[0-9]+)?)\s*(trillion|billion|million|[tbm])\b"
    r"|([0-9]+(?:\.[0-9]+)?)\s*(万亿|亿|万)\s*美元)", re.I,
)
USD_UNITS = {"trillion": 12, "t": 12, "billion": 9, "b": 9, "million": 6, "m": 6,
             "万亿": 12, "亿": 8, "万": 4}
VALUATION = re.compile(r"\b(?:valuation|market value)\b|估值", re.I)
TIME_ENGLISH = r"time(?: magazine)?"
TIME_AUTHOR_CREDIT = re.compile(rf"\([^()/]+/\s*{TIME_ENGLISH}\)\s*$", re.I)
TIME_DISTINCTION_ENGLISH = (
    r"(?:(?P<year>20[0-9]{2})\s+)?person of the year\b"
    r"(?:\s+(?:for\s+)?(?P<year_after>20[0-9]{2})\b)?"
)
TIME_AWARD_ANNOUNCEMENTS = (
    re.compile(rf"^(?:in (?P<year_before>20[0-9]{{2}}),? )?{TIME_ENGLISH} "
               rf"(?:names?|named|selects?|selected|chooses?|chose) (?P<recipient>[^,;:]+?) "
               rf"(?:as )?(?:its |the )?{TIME_DISTINCTION_ENGLISH}"),
    re.compile(rf"^(?P<recipient>[^,;:]+?) (?:(?:is|was|has been) )?"
               rf"(?:(?:named|chosen|elected|selected)(?: as)?|wins|won) (?:the )?"
               rf"{TIME_ENGLISH}(?:'s)? {TIME_DISTINCTION_ENGLISH}"),
    re.compile(r"^(?P<recipient>[^，。；：]+?)\s*(?:当选|获选|获评|被评为|被选为)\s*"
               r"(?:《\s*时代(?:周刊)?\s*》|时代周刊)\s*(?:的\s*)?"
               r"(?:(?P<year>20[0-9]{2})\s*年?\s*)?年度人物"),
)
UNCONFIRMED_AWARD = re.compile(
    r"\b(?:candidate|contender|finalist|nominee|nominated|shortlist(?:ed)?|odds|prediction|"
    r"could|might|expected|likely|would|will|denies|not|never)\b|提名|候选|入围|可能|预计|有望|无缘|否认|未当选"
)
EXECUTIVE_ROLE = re.compile(r"\b(?:ceo|chief executive(?: officer)?|co-founder)\b|首席执行官|联合创始人")
PERSON_RECIPIENT = re.compile(r"[a-z]{2,}(?:['-][a-z]{2,})?(?: [a-z]{1,}(?:['-][a-z]{2,})?){1,4}|[\u3400-\u9fff]{2,16}")
PERSON_NAME_ALIASES = {"达里奥阿莫代伊": "dario amodei"}
COMMON_WORDS = set("a an ai and as at by for from in into is it its of on the to with launches "
                   "launch released releases introduces announces new 最新 发布 正式".split())
PRIMARY_HOSTS = {
    "anthropic.com", "platform.claude.com", "openai.com", "developers.openai.com",
    "blog.google", "deepmind.google", "api-docs.deepseek.com", "qwen.ai", "kimi.com",
}
GITHUB_STAR_FRESHNESS = timedelta(hours=2)
GITHUB_REPOSITORY_PATH = re.compile(r"/([a-z0-9-]+/[a-z0-9_.-]+)", re.I | re.ASCII)
GITHUB_RELEASE_PATH = re.compile(r"/[^/]+/[^/]+/releases(?:/|\.atom$|$)", re.I | re.ASCII)
GITHUB_STAR_SOURCES = {"github_activity", "upcurrent"}
GITHUB_STAR_GAINS = ("github_stars_gained_24h", "github_stars_gained_7d")
GITHUB_STAR_FIELDS = {"github_repo", "github_stars", "github_stars_checked_at", *GITHUB_STAR_GAINS}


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


@dataclass(frozen=True)
class IPOFiling:
    company: str
    reported_at: datetime
    dates: tuple[date, date] | None
    valuation: Decimal | None


def filing_dates(match, reported_at):
    if not match:
        return None
    month_text = match["month"].casefold()
    month = MONTHS[month_text] if month_text in MONTHS else int(month_text)
    if not 1 <= month <= 12:
        return None
    day = match["day"]
    part = (match["part"] or "").casefold()
    if not (day or part):
        return None
    year_text = match["year"]
    if year_text and year_text not in {"今年", "明年"}:
        year = int(year_text.removesuffix("年").strip())
    else:
        year = reported_at.year + (year_text == "明年" or year_text is None and month < reported_at.month)
    last_day = monthrange(year, month)[1]
    if day:
        start = end = int(day)
        if not 1 <= start <= last_day:
            return None
    elif part in {"early", "初", "上旬"}:
        start, end = 1, 10
    elif part in {"mid", "中旬"}:
        start, end = 11, 20
    else:
        start, end = 21, last_day
    return date(year, month, start), date(year, month, end)


def ipo_filing(report):
    text = unicodedata.normalize("NFKC", report["title"])
    company = IPO_COMPANY.match(text)
    if not company or not IPO_MENTION.search(text) or IPO_REVERSAL.search(text):
        return None
    english = FILING_IN_ENGLISH.search(text)
    chinese = FILING_IN_CHINESE.search(text)
    if not english and not chinese:
        return None
    reported_at = read_timestamp(report["published_at"])
    date_match = (FILING_DATE_IN_ENGLISH.search(text[english.end():]) if english
                  else FILING_DATE_IN_CHINESE.search(chinese[0]))
    dates = filing_dates(date_match, reported_at)
    values = set()
    for amount in USD_AMOUNT.finditer(text):
        if VALUATION.search(text[max(0, amount.start() - 22):amount.end() + 22]):
            value, unit, chinese_value, chinese_unit = amount.groups()
            values.add(Decimal(value or chinese_value).scaleb(USD_UNITS[(unit or chinese_unit).casefold()]))
    valuation = next(iter(values)) if len(values) == 1 else None
    if dates or valuation is not None:
        return IPOFiling(company[1].casefold(), reported_at, dates, valuation)
    return None


def filing_matches(filing, earlier):
    related = False
    for other in earlier:
        if abs(filing.reported_at - other.reported_at) > timedelta(hours=36):
            return False
        if filing.dates and other.dates:
            if max(filing.dates[0], other.dates[0]) > min(filing.dates[1], other.dates[1]):
                return False
            related = True
        if filing.valuation is not None and other.valuation is not None:
            if filing.valuation != other.valuation:
                return False
            related = True
    return related


def merge_ipo_coverage(components):
    by_company = defaultdict(list)
    grouped = []
    for report, urls in components:
        filing = ipo_filing(report) if report.get("kind") not in {"digest", "trend"} else None
        if filing:
            by_company[filing.company].append((filing, report, urls))
        else:
            grouped.append((report, urls, False))

    for coverage in by_company.values():
        # A report with both facts can tie a brief about the date to one about
        # the valuation, without assuming any IPO mention is the same event.
        coverage.sort(key=lambda entry: (bool(entry[0].dates and entry[0].valuation), entry[0].reported_at),
                      reverse=True)
        filings = []
        for filing, report, urls in coverage:
            matches = [(evidence, known_urls) for evidence, known_urls in filings
                       if filing_matches(filing, evidence)]
            if len(matches) == 1:
                evidence, known_urls = matches[0]
                evidence.append(filing)
                known_urls.update(urls)
            else:
                filings.append(([filing], urls))
                grouped.append((report, urls, True))
    return grouped


def ipo_stage(title):
    text = unicodedata.normalize("NFKC", title)
    if not IPO_MENTION.search(text):
        return None
    if IPO_REVERSAL.search(text):
        return "reversed"
    if COMPLETED_FILING.search(text):
        return "filed"
    if FILING_IN_ENGLISH.search(text) or FILING_IN_CHINESE.search(text):
        return "planned"
    return None


def time_award_key(report):
    """Read the winner and edition from a confirmed TIME Person of the Year headline."""
    title = report["title"]
    if not ("person of the year" in title.casefold() or "年度人物" in title):
        return None
    text = " ".join(unicodedata.normalize("NFKC", title).casefold().replace("’", "'").split())
    for pattern in TIME_AWARD_ANNOUNCEMENTS:
        match = pattern.match(text)
        if match:
            break
    else:
        return None
    # A grammatical match may end right before a word like “finalist”.
    continuation = re.split(r"[,;:.，。；：]", text[match.end():], maxsplit=1)[0]
    if UNCONFIRMED_AWARD.search(text[:match.end()] + continuation):
        return None
    recipient = EXECUTIVE_ROLE.split(match["recipient"], maxsplit=1)[-1].strip()
    if re.fullmatch(r"[\u3400-\u9fff\s·・•]+", recipient):
        recipient = re.sub(r"[\s·・•]", "", recipient)
    if not PERSON_RECIPIENT.fullmatch(recipient):
        return None
    recipient = PERSON_NAME_ALIASES.get(recipient, recipient)

    years = {value for name, value in match.groupdict().items() if name.startswith("year") and value}
    if len(years) > 1:
        return None
    if years:
        edition = int(years.pop())
    else:
        # TIME covers this annual announcement in December. Other dates need an explicit edition.
        stamp = read_timestamp(report["published_at"])
        if report.get("time_basis") == "observed" or not stamp or stamp.month != 12:
            return None
        edition = stamp.year
    return "time.com", "person of the year", recipient, edition


def contextual_event_key(report):
    if report.get("kind") in {"digest", "trend"}:
        return None
    if award := time_award_key(report):
        return ("award", *award)
    if plan := product_plan_key(report):
        return ("product_plan", *plan)
    return None


def hacker_news_discussion(url):
    return (url.startswith("https://news.ycombinator.com/item?")
            and re.search(r"[?&]id=[0-9]+(?:&|$)", url) is not None)


def link_hacker_news_discussions(original_items, links):
    articles, discussions = defaultdict(set), defaultdict(set)
    for url, reports in original_items.items():
        index = discussions if hacker_news_discussion(url) else articles
        for report in reports:
            if (report.get("kind") in {"digest", "trend"} or report.get("time_basis") == "observed"
                    or report.get("time_precision") == "day"):
                continue
            title = " ".join(unicodedata.normalize("NFKC", report["title"]).casefold().split())
            index[report["source_id"], title, report["published_at"]].add(url)

    for submission, threads in discussions.items():
        originals = articles.get(submission, ())
        if len(originals) == 1:
            original = next(iter(originals))
            links[original].update(threads)
            for thread in threads:
                links[thread].add(original)


def publisher_identity(report):
    # Distinguish authors on platforms from publishers on their own sites.
    if report.get("credited_publisher"):
        return report["credited_publisher"]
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


def github_repository(url):
    if not url.startswith("https://github.com/"):
        return None
    match = GITHUB_REPOSITORY_PATH.fullmatch(urlsplit(url).path)
    return match.group(1).casefold() if match else None


def github_release_page(url):
    if not url or not url.startswith("https://github.com/"):
        return False
    return GITHUB_RELEASE_PATH.match(unquote(urlsplit(url).path)) is not None


def collect_github_stars(records, now):
    observations = {}
    earliest = now - GITHUB_STAR_FRESHNESS
    for (source, key), report in records.items():
        if source not in GITHUB_STAR_SOURCES or "github_stars_checked_at" not in report:
            continue
        observed_at = read_timestamp(report["github_stars_checked_at"])
        stars = report.get("github_stars")
        repo = report.get("github_repo")
        if (observed_at is None or not earliest <= observed_at <= now or type(stars) is not int
                or stars < 0 or not isinstance(repo, str) or repo.casefold() != github_repository(key)):
            continue
        gains = {field: count for field in GITHUB_STAR_GAINS
                 if type(count := report.get(field)) is int and 0 <= count <= stars}
        # Prefer measured windows while keeping the totals and gains from one observation.
        quality = (len(gains), observed_at, source == "github_activity")
        repo_key = repo.casefold()
        previous = observations.get(repo_key)
        if previous is None or quality > previous[0]:
            observations[repo_key] = quality, {
                "github_repo": repo, "github_stars": stars,
                "github_stars_checked_at": observed_at.isoformat(), **gains,
            }
    return {repo: observation for repo, (_, observation) in observations.items()}


def score_story(evidence, now, window, github_gain=0):
    cutoff = now - window
    recent = [(stamp, report) for stamp, report in evidence if cutoff <= stamp <= now]
    if not recent:
        return None

    publishers = {publisher_identity(report) for _, report in recent}
    original = any(first_hand(report) for _, report in recent)
    age = now - max(stamp for stamp, _ in recent)
    # Even the fastest growing project earns less than one independent publisher.
    growth = 2 * min(github_gain, 1000) / 1000
    score = 3 * min(len(publishers), 5) + 2 * original + 2 * (1 - age / window) + growth
    return round(score, 3)


def group_stories(records, source_order, now, weekly_window):
    # Keep project launches and editorial coverage, including cached ones, while
    # excluding technical release pages before they contribute to counts or rank.
    records = {key: item for key, item in records.items() if not github_release_page(key[1])}
    by_url = defaultdict(list)
    original_items = defaultdict(list)
    links = defaultdict(set)
    context = defaultdict(list)
    for (source, key), item in records.items():
        by_url[key].append(item)
        original_items[key].append(item)
        for evidence in item.get("related_reports", ()):
            ref = canonical_url(evidence["url"])
            if github_release_page(ref):
                continue
            related = {**evidence, "source_id": source}
            if item.get("kind") == "digest":
                context[key].append(related)
                continue
            by_url[ref].append(related)
            links[key].add(ref)
            links[ref].add(key)

    link_hacker_news_discussions(original_items, links)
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

    # Recognized events need matching facts. Other reports can match by title.
    known_events = {url: {key for report in reports if (key := contextual_event_key(report))}
                    for url, reports in by_url.items()}
    events = []
    term_index = defaultdict(set)
    launch_index = defaultdict(set)
    event_index = defaultdict(set)
    components = sorted(merge_ipo_coverage(components), key=lambda entry: entry[0]["published_at"], reverse=True)
    for item, component, filing in components:
        signature = title_signature(item["title"])
        stage = ipo_stage(item["title"])
        timestamp = read_timestamp(item["published_at"])
        eligible = item.get("kind") not in {"digest", "trend"}
        component_keys = set().union(*(known_events[url] for url in component))
        event_key = next(iter(component_keys)) if eligible and len(component_keys) == 1 else None
        window = timedelta(hours=6 if event_key and event_key[0] == "product_plan" else 36)
        launches = set()
        if eligible:
            for key in component:
                for report in by_url[key]:
                    launches.update(launch_keys(report["title"]))
        match = None
        if eligible:
            same_launch = set().union(*(launch_index[key] for key in launches))
            candidates = (event_index[event_key] if event_key else
                          same_launch.union(*(term_index[word] for word in signature[0])))
            match = next(
                (events[i] for i in sorted(candidates)
                 if abs(events[i]["time"] - timestamp) <= window
                 and not (filing and events[i]["filing"])
                 and (not stage or not events[i]["stage"] or stage == events[i]["stage"])
                 and (event_key or i in same_launch or similar_titles(events[i]["signature"], signature))),
                None,
            )
        if match is not None:
            match["urls"].update(component)
            match["stage"] = match["stage"] or stage
            match["filing"] = match["filing"] or filing
        else:
            if event_key:
                event_index[event_key].add(len(events))
            elif eligible:
                for word in signature[0]:
                    term_index[word].add(len(events))
                for key in launches:
                    launch_index[key].add(len(events))
            events.append({"urls": component, "time": timestamp, "signature": signature,
                           "filing": filing, "stage": stage, "key": event_key})

    stories = []
    top_stories = []
    top_weekly_stories = []
    daily_window = timedelta(hours=24)
    github_stars = collect_github_stars(records, now)
    for event in events:
        keys = sorted(event["urls"])
        primary = [best_original[key] for key in keys if key in best_original]
        event_key = event["key"]
        if event_key:
            _, issuer, *_ = event_key
            preferred = [best_by_url[key] for key in keys if urlsplit(key).hostname == issuer
                         and event_key in known_events[key]]
            if not preferred and event_key[0] == "award":
                preferred = [report for key in keys for report in original_items.get(key, ())
                             if TIME_AUTHOR_CREDIT.search(report["title"]) and contextual_event_key(report) == event_key]
            primary = preferred or primary
        best = max(primary, key=lambda report: (
            report_quality(report)[:3],
            not hacker_news_discussion(canonical_url(report["url"])),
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
            if event_key and event_key[0] == "product_plan" and event_key in known_events[key]:
                report = {**report, "credited_publisher": event_key[1]}
            reports.append({**report, "source_ids": [source for source in source_order if source in providers]})
        editorial = [report for key, report in zip(keys, reports) if not hacker_news_discussion(key)] or reports
        evidence = [report for report in editorial if report.get("time_basis") != "observed"]
        newest = max(evidence or reports, key=lambda report: report["published_at"])
        publishers = {publisher_identity(report) for report in editorial}
        item = {
            **{field: value for field, value in best.items() if field not in GITHUB_STAR_FIELDS},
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
        if github_stars:
            repos = {repo for key in keys if (repo := github_repository(key))}
            if len(repos) == 1:
                item.update(github_stars.get(repos.pop(), {}))
        if item.get("kind") not in {"digest", "trend"}:
            timed_evidence = [
                (read_timestamp(report["published_at"]), report)
                for report in evidence if report.get("time_precision") != "day"
            ]
            daily_score = score_story(timed_evidence, now, daily_window, item.get("github_stars_gained_24h", 0))
            weekly_score = score_story(timed_evidence, now, weekly_window, item.get("github_stars_gained_7d", 0))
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
