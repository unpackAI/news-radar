"""Check official GitHub release feeds alongside the organization event stream."""

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from feeds import FeedError
from primary_feeds import RELEASE_FEEDS, parse_release_feed


GITHUB_RELEASE_REPOS = (
    "QwenLM/Qwen-Agent", "deepseek-ai/DeepSeek-V3", "zai-org/GLM-4.5", "MoonshotAI/Kimi-K2",
    "MiniMax-AI/MiniMax-M2", "Tencent-Hunyuan/Hunyuan3D-2.1", "ByteDance-Seed/Seed-OSS", "XiaomiMiMo/MiMo-Code",
    "openai/openai-python", "anthropics/anthropic-sdk-python", "google-deepmind/open_spiel", "facebookresearch/faiss",
    "mistralai/mistral-inference", "NVIDIA/TensorRT-LLM", "huggingface/transformers", "vllm-project/llm-compressor",
)
REPO_SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}")
MAX_EXTRA_REPOS = 8
MAX_RELEASE_BYTES = 4 * 1024 * 1024
EXISTING_RELEASE_FEEDS = {url.casefold() for url in RELEASE_FEEDS.values()}


def read_github_release_feed(repo, etag, now):
    url = f"https://github.com/{repo}/releases.atom"
    headers = {"User-Agent": "unpackAI-News-Radar/1.0", "Accept": "application/atom+xml"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with urlopen(Request(url, headers=headers), timeout=6) as response:
            if response.geturl().casefold() != url.casefold():
                raise FeedError("Release feed changed repositories")
            raw = response.read(MAX_RELEASE_BYTES + 1)
            etag = response.headers.get("ETag")
    except HTTPError as error:
        error.close()
        if error.code == 304:
            return [], etag
        raise
    if len(raw) > MAX_RELEASE_BYTES:
        raise FeedError("Release feed exceeded the size limit")

    records = []
    path_prefix = f"/{repo}/releases/tag/".casefold()
    for item in parse_release_feed(repo.split("/", 1)[1], raw, now):
        address = urlsplit(item["url"])
        if address.netloc.casefold() == "github.com" and address.path.casefold().startswith(path_prefix):
            records.append({**item, "source_id": "github_activity", "github_repo": repo})
    return records, etag


def fetch_github_release_feeds(now, extra_repos, etags):
    repos = {repo.casefold(): repo for repo in GITHUB_RELEASE_REPOS}
    extras = {
        repo.casefold(): repo for repo in extra_repos
        if REPO_SLUG.fullmatch(repo) and repo.rsplit("/", 1)[1] not in (".", "..")
        and repo.casefold() not in repos and f"https://github.com/{repo.casefold()}/releases.atom" not in EXISTING_RELEASE_FEEDS
    }
    repos.update(list(extras.items())[:MAX_EXTRA_REPOS])
    records, failures, updated_etags = [], [], {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        reads = {key: pool.submit(read_github_release_feed, repo, etags.get(key), now) for key, repo in repos.items()}
        for key, read in reads.items():
            try:
                items, etag = read.result()
            except (OSError, ValueError, FeedError, ElementTree.ParseError) as error:
                failures.append(f"{repos[key]} releases: {error}")
                etag = etags.get(key)
            else:
                records.extend(items)
            if etag:
                updated_etags[key] = etag
    return records, failures, updated_etags
