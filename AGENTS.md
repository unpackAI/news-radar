# Working on unpackAI News Radar

Read the [README](README.md) and [contribution guide](CONTRIBUTING.md) first.

- The service uses Python's standard library and a static HTML, CSS, and JavaScript dashboard. `server.py` serves the API and schedules refreshes. `news_store.py` owns the cache and source health, `stories.py` groups and ranks coverage, and `public/` renders the dashboard.
- Keep publisher links and adapter attribution intact. Changes to the partner feed need to preserve the [v1 contract](docs/feed_api.md).
- Run `python3 -B -m unittest discover` for every behavior change and exercise the affected dashboard or API path. Prefer existing deterministic fixtures for outages.
- Keep caches, downloaded models, and deployment secrets outside Git. Submit changes through pull requests.
