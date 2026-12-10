"""Public GitHub activity and observed star counts for watched AI teams."""

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from feeds import FeedError, PartialFeedError, news_item, parse_time


GITHUB_OWNERS = (
    "QwenLM", "deepseek-ai", "zai-org", "MoonshotAI", "MiniMax-AI", "Tencent-Hunyuan",
    "ByteDance-Seed", "XiaomiMiMo", "openai", "anthropics", "google-deepmind",
    "facebookresearch", "mistralai", "NVIDIA", "huggingface", "vllm-project",
)
OWNERS = {owner.lower(): owner for owner in GITHUB_OWNERS}
SOURCE_ID = "github_activity"
LOOKBACK = timedelta(days=7)
OBSERVATION_TOLERANCE = timedelta(minutes=5)
REST_LIMITS = {"core": (48, 3600), "search": (8, 60)}
EXTRA_CORE_REQUESTS = 8
CORE_PER_POLL = len(GITHUB_OWNERS) + EXTRA_CORE_REQUESTS
ORG_REPOSITORY_PAGE_SIZE = 30
EXTRA_RELEASE_FEEDS = 8
REPOSITORY = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+")
API_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2026-03-10",
    "User-Agent": "unpackAI-News-Radar/1.0",
}
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def repository_slug(value, owner=None):
    if not isinstance(value, str) or not REPOSITORY.fullmatch(value):
        return None
    found_owner, repo = value.split("/")
    canonical_owner = OWNERS.get(found_owner.lower())
    if canonical_owner is None or (owner is not None and canonical_owner != owner) or repo in {".", ".."}:
        return None
    return f"{canonical_owner}/{repo}"


def repository_url(value, slug, *, release=False):
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 or char == "\\" for char in value):
        return None
    try:
        address = urlsplit(value)
    except ValueError:
        return None
    if (address.scheme, address.netloc.lower(), address.query, address.fragment) != ("https", "github.com", "", ""):
        return None
    parts = address.path.split("/", 3)
    if len(parts) < 3 or "/".join(parts[1:3]).lower() != slug.lower():
        return None
    if not release and len(parts) == 3:
        return f"https://github.com/{slug}"
    if release and len(parts) == 4 and re.fullmatch(r"releases/tag/.+", parts[3]):
        return f"https://github.com/{slug}/{parts[3]}"
    return None


def github_article(now, slug, *, url, title, summary, published, kind="article"):
    item = news_item(SOURCE_ID, now, url=url, title=title, summary=summary,
                     published=published, publisher=slug.split("/")[0])
    if item:
        item.update(kind=kind, is_primary=True, github_repo=slug)
    return item


class _GitHubRequests:
    """Pace anonymous REST requests across polls and process restarts."""

    def __init__(self, state, now, open_url):
        self.state = state
        self.timestamp = now.timestamp()
        self.open_url = open_url
        self.lock = Lock()

    def _reserve(self, bucket):
        limit, window = REST_LIMITS[bucket]
        with self.lock:
            if self.state["retry"].get(bucket, 0) > self.timestamp:
                raise FeedError("GitHub API is waiting for its rate limit to reset")
            calls = self.state["calls"].setdefault(bucket, [])
            calls[:] = [call for call in calls if call > self.timestamp - window]
            if len(calls) >= limit:
                raise FeedError("GitHub API poll budget reached")
            calls.append(self.timestamp)

    def _lock_until(self, bucket, headers, *, fallback=False, secondary=False):
        retry = headers.get("Retry-After", "")
        try:
            retry_at = self.timestamp + int(retry)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry).timestamp() if retry else 0
            except (ValueError, OverflowError):
                retry_at = 0
        if headers.get("X-RateLimit-Remaining") == "0":
            try:
                retry_at = max(retry_at, int(headers.get("X-RateLimit-Reset", "0")))
            except ValueError:
                pass
        if fallback and retry_at <= self.timestamp:
            retry_at = self.timestamp + (1800 if bucket == "core" else 60)
        if retry_at > self.timestamp:
            with self.lock:
                for resource in REST_LIMITS if secondary else (bucket,):
                    self.state["retry"][resource] = max(self.state["retry"].get(resource, 0), retry_at)

    def get(self, path, *, bucket="core", conditional=False):
        self._reserve(bucket)
        headers = dict(API_HEADERS)
        etag = self.state["etags"].get(path) if conditional else None
        if etag:
            headers["If-None-Match"] = etag
        request = Request(f"https://api.github.com{path}", headers=headers)
        try:
            with self.open_url(request, timeout=6) as response:
                self._lock_until(bucket, response.headers)
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise FeedError("GitHub response exceeded the size limit")
                payload = json.loads(body)
                if conditional:
                    if not isinstance(payload, list):
                        raise FeedError("GitHub events response was not a list")
                    if etag := response.headers.get("ETag"):
                        self.state["etags"][path] = etag
                    else:
                        self.state["etags"].pop(path, None)
                return payload
        except HTTPError as error:
            with error:
                if error.code == 304 and conditional:
                    self._lock_until(bucket, error.headers)
                    return None
                message = error.read(4096).lower() if error.code in (403, 429) else b""
                exhausted = error.headers.get("X-RateLimit-Remaining") == "0"
                secondary = b"secondary rate limit" in message or (
                    not exhausted and bool(error.headers.get("Retry-After"))
                )
                limited = error.code == 429 or exhausted or b"rate limit" in message or secondary
                if error.code in (403, 429) and limited:
                    self._lock_until(bucket, error.headers, fallback=True, secondary=secondary)
                    raise FeedError("GitHub API rate limit reached") from error
                raise FeedError(f"GitHub API returned HTTP {error.code}") from error
        except (HTTPException, OSError, ValueError) as error:
            raise FeedError(f"GitHub API unavailable ({type(error).__name__})") from error


class GitHubActivity:
    def __init__(self, state_path, *, open_url=None, release_feeds=None):
        self.state_path = Path(state_path)
        self.open_url = open_url or urlopen
        self.release_feeds = release_feeds
        self.lock = Lock()

    def _load(self):
        try:
            return json.loads(self.state_path.read_text())
        except FileNotFoundError:
            return {key: {} for key in (
                "repos", "items", "activations", "creations", "etags", "atom_etags", "retry", "calls",
                "event_heads", "event_gaps",
            )}
        except (OSError, ValueError) as error:
            raise FeedError("GitHub activity state could not be read") from error

    def _save(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with NamedTemporaryFile(mode="w", dir=self.state_path.parent, delete=False) as temp:
                temporary_path = Path(temp.name)
                json.dump(state, temp, ensure_ascii=False, separators=(",", ":"))
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temporary_path, self.state_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _article(state, item):
        if item:
            base, separator, tag = item["url"].partition("/releases/tag/")
            key = base.lower() + separator + tag
            previous = state["items"].get(key)
            if not previous or (previous.get("time_basis") == "observed"
                                and item.get("time_basis") != "observed"):
                state["items"][key] = item

    @classmethod
    def _repo(cls, state, entry, now, *, expected=None, owner=None):
        if not isinstance(entry, dict):
            return
        slug = repository_slug(entry.get("full_name"), owner)
        if not slug or (expected and slug.lower() != expected.lower()):
            return
        url = repository_url(entry.get("html_url"), slug)
        if not url:
            return
        key = slug.lower()
        if any(entry.get(flag) for flag in ("fork", "archived", "private", "disabled")):
            state["repos"][key] = {"excluded": True, "observed_at": now.timestamp()}
            return
        data = state["repos"].get(key, {})
        if data.get("excluded"):
            data = {}
        created = parse_time(entry.get("created_at"))
        data["observed_at"] = now.timestamp()
        if created:
            data["created"] = created.timestamp()
        stars = entry.get("stargazers_count")
        if type(stars) is int and stars >= 0:
            samples = data.setdefault("samples", [])
            if samples and samples[-1][0] == now.timestamp():
                samples[-1][1] = stars
            else:
                samples.append([now.timestamp(), stars])
        state["repos"][key] = data

        activation = parse_time(state["activations"].get(key))
        published = max(filter(None, (created, activation)), default=None)
        adjective = "is now public on GitHub" if activation == published and activation else "is a new GitHub repository"
        cls._article(state, github_article(
            now, slug, url=url, title=f"{slug} {adjective}",
            summary=entry.get("description"), published=published,
        ))

    @classmethod
    def _events(cls, state, owner, events, now):
        if not isinstance(events, list):
            raise FeedError("GitHub events response was not a list")
        for event in events:
            if not isinstance(event, dict) or event.get("public") is False:
                continue
            repo = event.get("repo")
            payload = event.get("payload")
            slug = repository_slug(repo.get("name"), owner) if isinstance(repo, dict) else None
            if not slug:
                continue
            kind = event.get("type")
            happened = parse_time(event.get("created_at"))
            if happened and now - LOOKBACK <= happened <= now:
                if kind == "PublicEvent":
                    state["activations"].setdefault(slug.lower(), happened.isoformat())
                elif kind == "CreateEvent" and isinstance(payload, dict) and payload.get("ref_type") == "repository":
                    state["creations"].setdefault(slug.lower(), happened.isoformat())
            if kind != "ReleaseEvent" or not isinstance(payload, dict) or payload.get("action") != "published":
                continue
            release = payload.get("release")
            if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
                continue
            url = repository_url(release.get("html_url"), slug, release=True)
            if not url:
                continue
            name = release.get("name") or release.get("tag_name")
            if not isinstance(name, str) or not name.strip():
                continue
            cls._article(state, github_article(
                now, slug, url=url, title=f"{slug}: {name}", summary=release.get("body"),
                published=parse_time(release.get("published_at")) or happened, kind="release",
            ))

    @staticmethod
    def _prune(state, now):
        cutoff = now - LOOKBACK
        state["items"] = {url: item for url, item in state["items"].items()
                          if cutoff <= parse_time(item["published_at"]) <= now}
        for key in ("activations", "creations"):
            state[key] = {slug: published for slug, published in state.get(key, {}).items()
                          if cutoff <= parse_time(published) <= now}
        sample_cutoff = (cutoff - OBSERVATION_TOLERANCE).timestamp()
        state["repos"] = {slug: data for slug, data in state["repos"].items()
                          if data["observed_at"] >= sample_cutoff}
        for data in state["repos"].values():
            if "samples" in data:
                data["samples"] = [sample for sample in data["samples"] if sample[0] >= sample_cutoff]

    @staticmethod
    def _record_items(state, now):
        items = []
        for item in state["items"].values():
            repo = state["repos"].get(item["github_repo"].lower(), {})
            if repo.get("excluded"):
                continue
            result = dict(item)
            if samples := repo.get("samples"):
                checked, stars = samples[-1]
                result["github_stars"] = stars
                result["github_stars_checked_at"] = datetime.fromtimestamp(checked, timezone.utc).isoformat()
                if now.timestamp() - checked <= timedelta(hours=1).total_seconds():
                    for days, label in ((1, "24h"), (7, "7d")):
                        target = checked - timedelta(days=days).total_seconds()
                        baseline_time, baseline = min(samples, key=lambda sample: abs(sample[0] - target))
                        if repo.get("created", 0) > target:
                            result[f"github_stars_gained_{label}"] = stars
                        elif abs(baseline_time - target) <= OBSERVATION_TOLERANCE.total_seconds():
                            result[f"github_stars_gained_{label}"] = max(0, stars - baseline)
            items.append(result)
        return sorted(items, key=lambda item: (item["published_at"], item["url"]), reverse=True)

    @staticmethod
    def _search_pages(now):
        for offset in range(0, len(GITHUB_OWNERS), 4):
            group = GITHUB_OWNERS[offset:offset + 4]
            qualifiers = " ".join(f"org:{owner}" for owner in group)
            start = (now - LOOKBACK).date().isoformat()
            query = urlencode({"q": f"{qualifiers} created:>={start} fork:false archived:false",
                               "sort": "created", "order": "desc", "per_page": 100})
            yield group, "/search/repositories?" + query

    def _discover_repositories(self, state, now, requests):
        fallback = {}
        failures = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            searches = [(group, path, pool.submit(requests.get, path, bucket="search"))
                        for group, path in self._search_pages(now)]
            for group, path, future in searches:
                try:
                    count, total = self._search_results(state, future.result(), now)
                    if total > count:
                        second_count, _ = self._search_results(
                            state, requests.get(path + "&page=2", bucket="search"), now,
                        )
                        if total > count + second_count:
                            raise FeedError("GitHub repository search exceeded the page budget")
                except FeedError as error:
                    fallback.update(dict.fromkeys(group, error))

            query = urlencode({"type": "sources", "sort": "created", "direction": "desc",
                               "per_page": ORG_REPOSITORY_PAGE_SIZE})
            listings = {owner: pool.submit(requests.get, f"/orgs/{owner}/repos?{query}")
                        for owner in fallback}
            active = {item["github_repo"].lower() for item in state["items"].values()}
            active.update(state["activations"])
            active.update(state["creations"])
            for owner, future in listings.items():
                try:
                    self._repository_listing(state, owner, future.result(), now, active)
                except FeedError as error:
                    failures.append(f"{owner} repositories: {error} (search: {fallback[owner]})")
        return failures, len(fallback)

    @classmethod
    def _repository_listing(cls, state, owner, entries, now, active):
        if not isinstance(entries, list):
            raise FeedError("GitHub organization repositories response was not a list")
        cutoff = now - LOOKBACK
        created_dates = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            slug = repository_slug(entry.get("full_name"), owner)
            created = parse_time(entry.get("created_at"))
            if created:
                created_dates.append(created)
            if slug and ((created and cutoff <= created <= now) or slug.lower() in active):
                cls._repo(state, entry, now, owner=owner)
        if len(entries) >= ORG_REPOSITORY_PAGE_SIZE and (not created_dates or min(created_dates) >= cutoff):
            raise FeedError("GitHub organization repositories exceeded the page budget")

    def _discovery(self, state, now, requests, *, backfill):
        failures, core_used = self._discover_repositories(state, now, requests)
        heads = state.setdefault("event_heads", {})
        gaps = state.setdefault("event_gaps", {})
        # Organization repository listings share the core quota with Events.
        # During Search limits, check listings for every affected team and
        # rotate Events. Official release feeds still run for all teams.
        start = state.get("event_rotation", 0)
        owners = GITHUB_OWNERS[start:] + GITHUB_OWNERS[:start]
        owners = owners[:CORE_PER_POLL - core_used]
        state["event_rotation"] = (start + len(owners)) % len(GITHUB_OWNERS)
        core_used += len(owners)
        with ThreadPoolExecutor(max_workers=4) as pool:
            organizations = {owner: pool.submit(requests.get, f"/orgs/{owner}/events?per_page=100",
                                               conditional=True) for owner in owners}
            for owner, future in organizations.items():
                try:
                    events = future.result()
                    if events is not None:
                        self._events(state, owner, events, now)
                        identifiers = [str(event["id"]) for event in events
                                       if isinstance(event, dict) and type(event.get("id")) in (int, str)]
                        if len(events) == 100 and (backfill or not set(heads.get(owner, ())).intersection(identifiers)):
                            gaps.setdefault(owner, True)
                        heads[owner] = identifiers[:8]
                except FeedError as error:
                    failures.append(f"{owner} events: {error}")

        # A full page with no overlap can hide releases under unrelated activity.
        # Defer overflow in arrival order and rotate failed reads behind it.
        with ThreadPoolExecutor(max_workers=4) as pool:
            continuation_budget = min(4, CORE_PER_POLL - core_used)
            continuations = {owner: pool.submit(requests.get, f"/orgs/{owner}/events?per_page=100&page=2",
                                                conditional=True) for owner in list(gaps)[:continuation_budget]}
            for owner, future in continuations.items():
                gaps.pop(owner)
                try:
                    events = future.result()
                    if events is not None:
                        self._events(state, owner, events, now)
                except FeedError as error:
                    failures.append(f"{owner} older events: {error}")
                    gaps[owner] = True
        return failures, CORE_PER_POLL - core_used - len(continuations)

    @classmethod
    def _search_results(cls, state, page, now):
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            raise FeedError("GitHub repository search response was not a list")
        for entry in page["items"]:
            cls._repo(state, entry, now)
        if page.get("incomplete_results"):
            raise FeedError("GitHub returned incomplete repository search results")
        total = page.get("total_count")
        if type(total) is not int or total < 0:
            raise FeedError("GitHub repository search returned an invalid result count")
        return len(page["items"]), total

    def _release_articles(self, state, now):
        fetch = self.release_feeds
        if fetch is None:
            from github_release_feeds import fetch_github_release_feeds
            fetch = fetch_github_release_feeds
        recent = sorted(state["items"].values(), key=lambda item: item["published_at"], reverse=True)
        repos = list(dict.fromkeys(item["github_repo"] for item in recent if "/releases/tag/" not in item["url"]))
        if repos:
            offset = (int(now.timestamp() // 1800) * EXTRA_RELEASE_FEEDS) % len(repos)
            repos = (repos[offset:] + repos[:offset])[:EXTRA_RELEASE_FEEDS]
        items, failures, etags = fetch(now, repos, state["atom_etags"])
        state["atom_etags"] = etags
        for item in items:
            slug = repository_slug(item.get("github_repo"))
            url = repository_url(item.get("url"), slug, release=True) if slug else None
            if url:
                self._article(state, {**item, "url": url, "github_repo": slug,
                                      "publisher": slug.split("/")[0]})
        return list(failures)

    def _measure_repos(self, state, now, requests, limit):
        candidates = {item["github_repo"].lower(): item["github_repo"] for item in state["items"].values()}
        for key in state["activations"].keys() | state["creations"].keys():
            candidates.setdefault(key, repository_slug(key))
        stale = [(state["repos"].get(key, {}).get("observed_at", 0), slug)
                 for key, slug in candidates.items()
                 if slug and state["repos"].get(key, {}).get("observed_at") != now.timestamp()
                 and not state["repos"].get(key, {}).get("excluded")]
        failures = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            observations = {slug: pool.submit(requests.get, f"/repos/{slug}")
                            for _, slug in sorted(stale)[:limit]}
            for slug, future in observations.items():
                try:
                    self._repo(state, future.result(), now, expected=slug)
                except FeedError as error:
                    failures.append(f"{slug} stars: {error}")
        return failures

    def fetch(self, now, *, backfill=False):
        now = now.astimezone(timezone.utc)
        with self.lock:
            state = self._load()
            self._prune(state, now)
            requests = _GitHubRequests(state, now, self.open_url)
            failures, remaining_core = self._discovery(state, now, requests, backfill=backfill)
            failures.extend(self._release_articles(state, now))
            failures.extend(self._measure_repos(state, now, requests, remaining_core))
            self._save(state)
            items = self._record_items(state, now)
        if failures:
            message = "; ".join(dict.fromkeys(failures))
            if items:
                raise PartialFeedError(message, items)
            raise FeedError(message)
        return items
