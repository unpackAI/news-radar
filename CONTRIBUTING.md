# Contributing to News Radar

Open a pull request from a branch or a fork. Run `sh setup.sh` once after cloning to catch accidental pushes to the default branch.

For a feed adapter, link to the upstream documentation or published feed, describe what it contributes, and include any required attribution. Keep network failures local to the adapter and cover a malformed or failed response with a deterministic test. Use short synthetic payloads in tests so the repository does not rely on live network access or republish source content.

Run `python3 -B -m unittest discover` before opening the pull request. If you change the dashboard, open the local Radar at desktop and phone widths. If you change a public response field, check the [feed contract](docs/feed_api.md) and update it with your change.
