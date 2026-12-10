# Feed API

**`GET https://news.unpackai.org/api/v1/feed`** returns the saved seven-day story feed as JSON. Calls read a snapshot without triggering checks at upstream publishers. The public endpoint requires no API key. Use it from a backend or scheduled job. The API does not advertise cross-origin browser access.

## Snapshot fields

| Field | Meaning |
| --- | --- |
| `status` | Feed health. Use it alongside the HTTP status and timestamp. |
| `checked_at` | UTC time of the most recent recorded refresh attempt, or `null` before one completes. It can advance during an outage. |
| `items` | Stories sorted by timestamp, newest first. Each entry includes `id`, `title`, `url`, `publisher`, `published_at`, `time_basis`, and `source_ids`. |
| `sources` | Adapter health and attribution. `last_success` tracks the last successful check. `last_usable` tracks the last check that returned usable stories within the retention window. For sources such as Upcurrent, preserve the supplied `credit` when displaying derived entries. |

The `id` is based on the canonical article URL. Use it to deduplicate repeated deliveries of that article. As new coverage arrives, the Radar can choose a different article to represent the same story. A `time_basis` of `observed` means `published_at` records when the Radar saw the article. Publisher and timestamp metadata depend on what upstream provides.

## Handling interruptions

| HTTP | `status` | What callers should do |
| --- | --- | --- |
| 200 | `ok` | All adapters reported success. Process the returned stories. |
| 200 | `partial` | Some adapters succeeded or provided usable results. Continue using the feed and check `sources` for coverage. |
| 200 | `cached` | No upstream currently provides usable coverage, but saved stories remain in the seven-day window. Continue serving them with a freshness indicator. |
| 503 | `unavailable` | The Radar has no usable snapshot. Keep your last successful result and retry with backoff. |

The same contract is available locally at `http://127.0.0.1:8801/api/v1/feed`.
