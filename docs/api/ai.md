## POST /ai/resolve-tracks

Turns the songs an AI model suggested on the device (artist and title) into
songs of the external provider's catalog, in the same shape as a song of
`GET /search`. Requires a token. The request is only a lookup: nothing is
stored.

| Case | Status | Body |
|---|---|---|
| Songs found | 200 | `ok: true`, `data: {found: [song, ...], not_found: N}` |
| Nothing found | 200 | `ok: true`, `data: {found: [], not_found: N}` |
| Invalid input | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| More than 20 requests in the hour | 429 | `ok: false`, `reason: "rate_limited"` |
| Every search failed | 502 | `ok: false`, `reason: "upstream_error"` |
| Every search timed out, or the time budget ran out before any answered | 504 | `ok: false`, `reason: "upstream_timeout"` |

Body fields.

| Field | Type | Required | Limits |
|---|---|---|---|
| `tracks` | array | yes | 1-50 items |
| `tracks[].artist` | string | yes | 1-200 characters after trimming, no control characters |
| `tracks[].title` | string | yes | 1-200 characters after trimming, no control characters |

Text is rejected, not cleaned: a control character (a line break or a tab
included) is a 422. The user is always the authenticated one, taken from the
token. The length is measured after trimming the spaces at both ends, so
a text of only spaces is a 422, and the trimmed text is the one used.

Response. Each element of `found` is a song exactly as `GET /search`
returns it (`track_id`, `title`, `artists`, `album`, `album_id`,
`duration_seconds`, `thumbnail_url` and `image` with its `small`, `medium`,
`large` and `color`). `not_found` is the number of items that did not
resolve.

Rules.

- One songs search per distinct item, with the text `"{artist} {title}"`.
  Items that are equal once case, accents and spacing are ignored are
  searched once.
- Only the audio of a song enters `found`: a video of it (an official
  video, an upload) is skipped, and so is a song of another artist, or of
  the same artist with another title.
- The artist matches when, ignoring case and accents, it equals one of the
  artists of the result, or when one part of the requested credit (split by
  `,`, `&`, `feat.`, `ft.`, `featuring`, `with` or `x`) does. Never by
  substring: `Beyonce` does not match `Beyonce Knowles`. Known limit: the
  parts of the credit are matched alone, so a request for `Earth, Wind & Fire`
  can be answered by a song whose artist is `Fire`; the title, which must
  match too, keeps the risk low.
- The title matches when it is equal to the result's after removing what is
  between parentheses or brackets and what follows a ` - ` (`(Remastered
  2011)`, `[Live]`, ` - Remastered`), ignoring case and accents, and treating
  every character that is not a letter or a digit as a space (a curly and a
  straight apostrophe are the same). If removing the suffixes leaves a side
  empty, that side is compared whole. Never by substring. The first audio
  row that passes artist and title, in the provider's order, is the answer;
  none is not found.
- `found` keeps the order of the request and has no repeated `track_id`: if
  two items resolve to the same song, the first one stays and the second
  counts nowhere. `not_found` counts every item that did not resolve,
  repeated items included.
- Nothing found is a 200 with `found: []`, never a 404.
- A search that fails (a provider error or a timeout) counts as not found
  and is logged with counters and the class names of the causes only (never
  the artist, the title or the error text). When no search answered at all, the
  request fails instead: 504 if every failure was a timeout, 502 otherwise.
  An answer from the cache counts as an answer.
- Each item's answer is cached for 1 hour by its normalized artist and
  title, the legitimate "not found" included; a failed search is never
  cached. A Redis outage only means no cache.
- Limit: 20 requests per user per fixed window of 1 hour. The request that
  passes it answers 429 `rate_limited` and also counts. With Redis down the
  limit is not applied.

The checks run in this order: token, body validation, limit, cache,
provider. A 422 does not use up the allowance.

Time: up to 5 searches at a time, each bounded to 4 s and all of them under
the request's 12 s budget (see [conventions](conventions.md#time-limits)). An
item whose search the budget cut counts as not found.

Image colors work as in [search](search.md). Every response carries
`Cache-Control: no-store`.
