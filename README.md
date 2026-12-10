# unpackAI News Radar

[![An illustration of signals converging on the unpackAI News Radar](docs/media/radar_banner.svg)](https://news.unpackai.org/)

**See what moved in AI, then go straight to the source.**

unpackAI News Radar brings together lab announcements, software releases, research papers, and stories found by independent news trackers. When several outlets cover the same event, the Radar groups their coverage so you can scan the story once and follow the original reporting.

[**Open the live Radar**](https://news.unpackai.org/) · [Try the JSON feed](https://news.unpackai.org/api/v1/feed) · [See where stories come from](#where-the-stories-come-from)

[![The live Radar with its title in the top bar, the ten-language flag menu open, and Connect App and GitHub beside the feed](docs/media/radar_dashboard.webp)](https://news.unpackai.org/)

## Follow the signal

- **Latest** is the chronological feed. **Top stories (24h)** is the daily shortlist. **Top Weekly News** is the seven-day view.
- Choose English, Simplified Chinese, Russian, Spanish, French, German, Arabic, Hindi, Bengali, or Portuguese. The dashboard loads saved translations. The original text is visible while a new translation is being prepared. Story links open the original publications.
- Select **Connect App** beside the feed to get the [API guide](docs/feed_api.md) for newsletters, bots, and dashboards.

## How the Radar works

```mermaid
flowchart TB
    Official["Official releases and papers"] --> Collect["Scheduled feed adapters"]
    Discovery["News trackers and publishers"] --> Collect
    GitHub["GitHub repositories, releases, and star counts"] --> Collect
    Collect --> Merge["Group coverage and keep original links"]
    Merge --> Store[("Publish a seven-day snapshot")]
    Store --> JSON["JSON feed for apps and bots"]
    Store --> Translate["Prepare translations in the background"]
    Translate --> Languages[("Save 10 language versions")]
    Store --> Read["Dashboard with daily and weekly rankings"]
    Languages --> Read
```

The Radar checks due sources in parallel at startup, then waits five minutes after each round. It checks AIHOT at most every 15 minutes, Upcurrent, NewsNow, and GitHub Projects every 30 minutes, and LearnPrompt, Horizon, and Latent Space AINews hourly. [AIHOT limits](https://aihot.news/en/agent?tab=api) · [Upcurrent update schedule](https://upcurrent.dev/data.html) · [LearnPrompt workflow](https://github.com/LearnPrompt/ai-news-radar/blob/master/.github/workflows/update-news.yml)

The dashboard shows saved stories as soon as the snapshot arrives and checks for a newer version about every 30 seconds while the tab is open. A background worker prepares headlines first, then summaries and related report titles. It saves the results on disk for reuse across visitors and server restarts.

The Radar groups related articles using original links and details that identify the same event. It can match cross-language coverage of IPO filings, TIME's Person of the Year, and plans for mobile AI devices with the same credited original publisher. It favors firsthand links when choosing a representative story and ranks the daily and weekly views using independent coverage, firsthand evidence, and recency. Expand a story's related reports for the other publishers' links.

### GitHub Projects

Select **GitHub Projects** to see releases and new repositories from [16 watched AI teams](github_activity.py), including [Xiaomi MiMo](https://github.com/XiaomiMiMo). Each check uses [repository search](https://docs.github.com/en/rest/search/search#search-repositories), [public organization events](https://docs.github.com/en/rest/activity/events#list-public-organization-events), and [direct release feeds](github_release_feeds.py) for key projects. GitHub can publish organization events after the corresponding release appears. When Search is unavailable, the Radar checks [the organizations’ repository lists](https://docs.github.com/en/rest/repos/repos#list-organization-repositories), keeps checking direct release feeds for every team, and rotates broader event checks to stay within GitHub’s quota.

The Radar saves star counts on disk. Measured changes over 24 hours or seven days give a project a bounded boost in the matching ranking. The daily view can also use measured growth from [Upcurrent](https://upcurrent.dev/data.html).

### When a source goes quiet

The dashboard and API read the saved snapshot while refreshes run in the background. A failed source keeps its previously collected stories in the feed until they age out. Individual delays are shown alongside the source. The dashboard displays a notice when all it can show are saved stories or when the feed is unavailable. The API reports source health in a stable status field.

```mermaid
flowchart TB
    Read["Read the saved snapshot"] --> FullCheck{"All sources OK?"}
    FullCheck -->|Yes| Full["200 · ok"]
    FullCheck -->|No| SomeCheck{"Some coverage?"}
    SomeCheck -->|Yes| Partial["200 · partial"]
    SomeCheck -->|No| Saved{"Stories saved?"}
    Saved -->|Yes| Cached["200 · cached"]
    Saved -->|No| Missing["503 · unavailable"]
```

## Where the stories come from

Official release feeds and research listings provide firsthand material. Independent trackers and newsrooms broaden discovery. Open a story to read the underlying article, release notes, or paper.

| Feed | What it contributes |
| --- | --- |
| **Official releases** | Firsthand updates from [OpenAI News](https://openai.com/news/) and the official release feeds for [Codex](https://github.com/openai/codex/releases), [Claude Code](https://github.com/anthropics/claude-code/releases), [Qwen Code](https://github.com/QwenLM/qwen-code/releases), [vLLM](https://github.com/vllm-project/vllm/releases), and [llama.cpp](https://github.com/ggml-org/llama.cpp/releases). |
| [**GitHub Projects**](github_activity.py) | New public repositories and published release notes from watched teams, with star growth when measured. |
| [**Hugging Face Daily Papers**](https://huggingface.co/papers) | A research discovery feed with links to the original arXiv papers. |
| [**LearnPrompt AI News Radar**](https://github.com/LearnPrompt/ai-news-radar), [**Horizon**](https://github.com/thysrael/Horizon), [**AIHOT**](https://aihot.news/agent) | Independent AI news discovery and links to the underlying stories. |
| [**OpenTrends**](https://opentrends.io/), [**Upcurrent**](https://upcurrent.dev/) | Trending stories, projects, and research. The feed includes [Upcurrent credit under CC BY 4.0](https://upcurrent.dev/terms/). |
| [**Latent Space AINews**](https://latent.space/news/) | Newsletter stories and links surfaced through its [RSS feed](https://latent.space/feeds/news.xml). |
| [**NewsNow**](https://github.com/newsnext/newsnow) | An upstream aggregator that connects the Radar to [IT Home](https://www.ithome.com/), [The Paper](https://www.thepaper.cn/), and [WallStreetCN](https://wallstreetcn.com/). |

## Connect an app

```sh
curl -fsS https://news.unpackai.org/api/v1/feed
```

Each entry includes an article ID, headline, original link, publisher, timestamp, and source IDs. Use the article ID to recognize repeat deliveries. The [feed contract](docs/feed_api.md) covers response fields, source attribution, and what to do when coverage is delayed.

The footer links to the [feed usage policy](docs/third_party.md#feed-data) and credits Upcurrent under CC BY 4.0.

[![The live Radar footer with the Usage policy link and Upcurrent credit under CC BY 4.0](docs/media/radar_footer.webp)](https://news.unpackai.org/)

## Run it locally

Use Python 3.11 or newer and an internet connection. The dashboard is served directly from `public/`.

```sh
git clone https://github.com/unpackAI/news-radar.git
cd news-radar
python3 server.py
```

Open [localhost:8801](http://127.0.0.1:8801/). On the first run, stories appear as the initial check finishes.

For the NewsNow adapter, run `docker compose -f newsnow_compose.yml up -d` with Docker Compose. For story translation, install Node.js 22 or newer and npm, then run `python3 install_translation_models.py`. This downloads the Bergamot engine and Mozilla model packs for the ten supported languages to the ignored `.local/` folder. The server runs translations locally and can translate via English.

Run the tests with `python3 -B -m unittest discover`. See [Contributing](CONTRIBUTING.md) for adapter changes and [third-party notices](docs/third_party.md) for bundled assets and dependencies.
