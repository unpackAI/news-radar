from datetime import datetime, timezone
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from github_release_feeds import fetch_github_release_feeds, read_github_release_feed


NOW = datetime(2026, 12, 10, 14, tzinfo=timezone.utc)
REPO = "XiaomiMiMo/MiMo-Code"
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom">
    <entry><title>v1.4</title><updated>2026-12-10T12:00:00Z</updated>
    <link href="https://github.com/XiaomiMiMo/MiMo-Code/releases/tag/v1.4" /></entry>
    <entry><title>v1.4</title><updated>2026-12-10T12:00:00Z</updated>
    <link href="https://github.com/other/MiMo-Code/releases/tag/v1.4" /></entry>
    <entry><title>v1.5-alpha</title><updated>2026-12-10T12:00:00Z</updated>
    <link href="https://github.com/XiaomiMiMo/MiMo-Code/releases/tag/v1.5-alpha" /></entry>
    </feed>"""


class GitHubReleaseFeedTests(TestCase):
    def test_reads_canonical_release_and_reuses_etag(self):
        response = BytesIO(ATOM)
        response.geturl = lambda: f"https://github.com/{REPO}/releases.atom"
        response.headers = {"ETag": '"releases-v1"'}
        unchanged = HTTPError(response.geturl(), 304, "Not modified", {}, BytesIO())
        with patch("github_release_feeds.urlopen", side_effect=[response, unchanged]) as get:
            items, etag = read_github_release_feed(REPO, None, NOW)
            self.assertEqual(read_github_release_feed(REPO, etag, NOW), ([], '"releases-v1"'))

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["github_repo"], REPO)
        self.assertEqual(items[0]["source_id"], "github_activity")
        self.assertTrue(items[0]["url"].endswith("/releases/tag/v1.4"))
        self.assertEqual(get.call_args.args[0].get_header("If-none-match"), '"releases-v1"')

    def test_limits_extra_repos_and_keeps_etag_after_failure(self):
        def read(repo, etag, now):
            if repo == REPO:
                raise TimeoutError("deadline exceeded")
            return [repo], '"current"'

        extras = ["openai/codex", "example/..", REPO.lower(), *(f"example/project-{n}" for n in range(10))]
        with patch("github_release_feeds.GITHUB_RELEASE_REPOS", (REPO,)), patch("github_release_feeds.read_github_release_feed", read):
            items, failures, etags = fetch_github_release_feeds(NOW, extras, {REPO.lower(): '"previous"'})

        self.assertEqual(items, [f"example/project-{n}" for n in range(8)])
        self.assertEqual(failures, [f"{REPO} releases: deadline exceeded"])
        self.assertEqual(etags[REPO.lower()], '"previous"')
