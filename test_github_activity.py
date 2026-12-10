import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from http.client import HTTPMessage
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from feeds import PartialFeedError
from github_activity import GITHUB_OWNERS, GitHubActivity


NOW = datetime(2026, 12, 10, 8, tzinfo=timezone.utc)


def response(payload, **headers):
    body = io.BytesIO(json.dumps(payload).encode())
    body.headers = HTTPMessage()
    for name, value in headers.items():
        body.headers[name.replace("_", "-")] = value
    return body


def repository(name, stars=34, **fields):
    return {
        "full_name": name,
        "html_url": f"https://github.com/{name}",
        "description": "GitHub project",
        "created_at": (NOW - timedelta(hours=2)).isoformat(),
        "stargazers_count": stars,
        "fork": False,
        "archived": False,
        "private": False,
        **fields,
    }


def release(name, tag, **fields):
    return {
        "type": "ReleaseEvent",
        "public": True,
        "created_at": (NOW - timedelta(hours=1)).isoformat(),
        "repo": {"name": name},
        "payload": {"action": "published", "release": {
            "html_url": f"https://github.com/{name}/releases/tag/{tag}",
            "name": tag,
            "tag_name": tag,
            "draft": False,
            "prerelease": False,
            **fields,
        }},
    }


def repository_event(name, event_type="PublicEvent", **fields):
    return {
        "type": event_type, "public": True, "created_at": (NOW - timedelta(minutes=22)).isoformat(),
        "repo": {"name": name}, "payload": {"ref_type": "repository"}, **fields,
    }


class GitHubActivityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "github.json"
        self.calls = []
        self.repos = [repository("QwenLM/Qwen-SVG"), repository("XiaomiMiMo/MiMo-Research")]
        self.events = {}
        self.counts = {}
        self.creation_dates = {}
        self.search_failure = False
        self.search_primary_limit = False
        self.search_incomplete = False

    def open(self, request, timeout):
        address = urlsplit(request.full_url)
        self.calls.append((address.path, parse_qs(address.query), dict(request.header_items())))
        parts = address.path.strip("/").split("/")
        if parts[0] == "orgs":
            if parts[2] == "repos":
                return response([repo for repo in self.repos if repo["full_name"].startswith(parts[1] + "/")])
            page = parse_qs(address.query).get("page", ["1"])[0]
            if page != "1":
                return response(self.events.get((parts[1], page), []), ETag='"same"')
            return response(self.events.get(parts[1], []), ETag='"same"')
        if parts[0] == "repos":
            slug = "/".join(parts[1:])
            created_at = self.creation_dates.get(slug, NOW - timedelta(days=10))
            return response(repository(slug, self.counts.get(slug, 10),
                                       created_at=created_at.isoformat()))
        if self.search_primary_limit:
            headers = HTTPMessage()
            headers["X-RateLimit-Remaining"] = "0"
            headers["X-RateLimit-Reset"] = str(int(NOW.timestamp()) + 4000)
            raise HTTPError(request.full_url, 403, "Limited", headers, io.BytesIO())
        if self.search_failure:
            headers = HTTPMessage()
            headers["Retry-After"] = "4000"
            raise HTTPError(request.full_url, 429, "Limited", headers, io.BytesIO())
        query = parse_qs(address.query)["q"][0]
        items = [repo for repo in self.repos if f"org:{repo['full_name'].split('/')[0]}" in query]
        return response({"items": items, "total_count": len(items),
                         "incomplete_results": self.search_incomplete})

    def adapter(self):
        return GitHubActivity(self.state, open_url=self.open)

    def test_first_poll_covers_all_teams_without_publishing_release_events(self):
        self.repos.extend([
            repository("QwenLM/a-fork", fork=True),
            repository("QwenLM/archived", archived=True),
            repository("XiaomiMiMo/offsite", html_url="https://invalid.example/XiaomiMiMo/offsite"),
        ])
        self.events["XiaomiMiMo"] = [
            release("XiaomiMiMo/MiMo-Research", "v1"),
            release("XiaomiMiMo/MiMo-Research", "preview", prerelease=True),
            release("XiaomiMiMo/MiMo-Research", "draft", draft=True),
            release("OtherTeam/unknown", "v2"),
            repository_event("XiaomiMiMo/older", "CreateEvent", payload={"ref_type": "tag"}),
        ]
        items = {item["url"]: item for item in self.adapter().fetch(NOW)}
        self.assertEqual(set(items), {
            "https://github.com/QwenLM/Qwen-SVG",
            "https://github.com/XiaomiMiMo/MiMo-Research",
        })
        self.assertEqual(items["https://github.com/QwenLM/Qwen-SVG"]["github_stars"], 34)
        self.assertEqual(items["https://github.com/XiaomiMiMo/MiMo-Research"]["publisher"], "XiaomiMiMo")
        orgs = [path.split("/")[2] for path, _, _ in self.calls if path.startswith("/orgs")]
        self.assertCountEqual(orgs, GITHUB_OWNERS)
        self.assertEqual(len([path for path, _, _ in self.calls if path == "/search/repositories"]), 4)
        self.assertFalse(any(path == "/repos/XiaomiMiMo/older" for path, _, _ in self.calls))

    def test_measured_gain_survives_restart_and_missing_search_does_not_refresh_star_timestamp(self):
        self.repos = []
        self.events["QwenLM"] = [repository_event("QwenLM/older")]
        first = self.adapter().fetch(NOW)[0]
        self.assertNotIn("github_stars_gained_24h", first)
        self.events = {}
        self.counts["QwenLM/older"] = 69
        measured = self.adapter().fetch(NOW + timedelta(hours=24))[0]
        self.assertEqual(measured["github_stars_gained_24h"], 59)
        self.assertNotIn("github_stars_gained_7d", measured)
        self.assertEqual(measured["github_stars_checked_at"], (NOW + timedelta(hours=24)).isoformat())
        event_requests = [headers for path, _, headers in self.calls if path.startswith("/orgs")]
        self.assertTrue(any(headers.get("If-none-match") == '"same"' for headers in event_requests))

    def test_rate_limit_preserves_cached_repositories_and_survives_restart(self):
        self.adapter().fetch(NOW)
        self.search_failure = True
        for minute in (30, 60):
            with self.assertRaises(PartialFeedError) as raised:
                self.adapter().fetch(NOW + timedelta(minutes=minute))
            self.assertEqual(len(raised.exception.items), 2)
            self.assertEqual(raised.exception.items[0]["github_stars_checked_at"], NOW.isoformat())
        searches = [path for path, _, _ in self.calls if path == "/search/repositories"]
        self.assertEqual(len(searches), 5)

    def test_search_limit_uses_all_org_repo_lists_and_rotates_events_within_core_budget(self):
        self.search_primary_limit = True
        self.repos.append(repository("QwenLM/old", created_at=(NOW - timedelta(days=31)).isoformat()))
        for minutes in (0, 30):
            offset = len(self.calls)
            items = self.adapter().fetch(NOW + timedelta(minutes=minutes))
            self.assertEqual({item["github_repo"] for item in items},
                             {"QwenLM/Qwen-SVG", "XiaomiMiMo/MiMo-Research"})
            core = [path for path, _, _ in self.calls[offset:] if path.startswith(("/orgs/", "/repos/"))]
            self.assertEqual(len(core), 24)
            self.assertCountEqual([path.split("/")[2] for path in core if path.endswith("/repos")],
                                  GITHUB_OWNERS)
        event_paths = [path for path, _, _ in self.calls if path.endswith("/events")]
        self.assertCountEqual(event_paths, [f"/orgs/{owner}/events" for owner in GITHUB_OWNERS])
        saved_repos = json.loads(self.state.read_text())["repos"]
        self.assertNotIn("qwenlm/old", saved_repos)

    def test_core_request_limit_with_a_busy_organization_round(self):
        self.repos = []
        self.events["QwenLM"] = [repository_event(f"QwenLM/repo-{i}") for i in range(20)]
        for minutes in (0, 30):
            self.adapter().fetch(NOW + timedelta(minutes=minutes))
        core = [path for path, _, _ in self.calls if path.startswith(("/orgs", "/repos"))]
        self.assertEqual(len(core), 48)
        measured = [path for path in core if path.startswith("/repos/")]
        self.assertEqual(len(set(measured)), 16)

    def test_restart_preserves_project_history_but_prunes_cached_release_records(self):
        self.adapter().fetch(NOW)
        state = json.loads(self.state.read_text())
        self.repos = []
        project = state["items"]["https://github.com/qwenlm/qwen-svg"]
        old_releases = {
            f"{project['url']}/releases/tag/{tag}": dict(project, kind=kind)
            for tag, kind in (("v1", "release"), ("v2", "article"))
        }
        state["items"].update({key.lower(): dict(item, url=key) for key, item in old_releases.items()})
        state["atom_etags"] = {"legacy-source": '"legacy"'}
        self.state.write_text(json.dumps(state))

        items = self.adapter().fetch(NOW + timedelta(minutes=30))
        self.assertEqual({item["url"] for item in items},
                         {project["url"], "https://github.com/XiaomiMiMo/MiMo-Research"})
        saved = json.loads(self.state.read_text())
        self.assertNotIn("atom_etags", saved)
        self.assertEqual(saved["repos"]["qwenlm/qwen-svg"]["samples"][0],
                         [NOW.timestamp(), 34])

    def test_private_to_public_activation_uses_event_date_for_older_repo(self):
        self.repos = []
        published = NOW - timedelta(minutes=22)
        self.events["XiaomiMiMo"] = [
            repository_event("XiaomiMiMo/from-private", created_at=published.isoformat())
        ]
        item, = self.adapter().fetch(NOW)
        self.assertEqual(item["published_at"], published.isoformat())
        self.assertIn("is now public", item["title"])
        self.assertNotIn("github_stars_gained_24h", item)

    def test_create_event_finds_repository_missing_from_search(self):
        self.repos = []
        slug = "XiaomiMiMo/new-model"
        published = NOW - timedelta(minutes=22)
        self.events["XiaomiMiMo"] = [repository_event(slug, "CreateEvent")]
        self.creation_dates[slug] = published
        item, = self.adapter().fetch(NOW)
        self.assertEqual(item["url"], f"https://github.com/{slug}")
        self.assertEqual(item["published_at"], published.isoformat())
        self.assertEqual(item["github_stars_gained_24h"], 10)

    def test_busy_organization_checks_another_page_during_ordinary_poll(self):
        self.repos = []
        previous = {"id": "123", "type": "PushEvent"}
        self.events["QwenLM"] = [previous]
        self.assertEqual(self.adapter().fetch(NOW), [])

        self.events["QwenLM"] = [
            {"id": str(1000 + i), "type": "PushEvent"} for i in range(100)
        ]
        self.events["QwenLM", "2"] = [repository_event("QwenLM/older", id="999"), previous]
        item, = self.adapter().fetch(NOW + timedelta(minutes=30))
        self.assertEqual(item["url"], "https://github.com/QwenLM/older")
        self.adapter().fetch(NOW + timedelta(minutes=60))

        second_page = [path for path, query, _ in self.calls if query.get("page") == ["2"]]
        self.assertEqual(second_page, ["/orgs/QwenLM/events"])


if __name__ == "__main__":
    unittest.main()
