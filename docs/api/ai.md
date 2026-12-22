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
  row that passes artist and title, in the provider's order, is the answer (unless it is
  blocked, see below); none is not found.
- `found` keeps the order of the request and has no repeated `track_id`: if
  two items resolve to the same song, the first one stays and the second
  counts nowhere. `not_found` counts every item that did not resolve,
  repeated items included, and every item that resolved to a song recorded
  as unplayable and has no other candidate that serves (next rule).
- A song recorded as unplayable (see
  [Unplayable tracks](errors.md#unplayable-tracks)) is not returned. If the
  first song that matches is blocked, the next one that matches in the same
  search is used (the same three conditions, no extra search); the item counts
  in `not_found` only when none of its candidates can be served, also when two
  items end on the same blocked song. Every song that matches is kept, with no cap.
  The answer cached by item keeps those candidates raw, so a
  block or an unblock shows without waiting for the cache. The blocked
  tracks of every candidate are read per request, in queries of at most 400 ids
  (one query unless the request has more than 400 distinct candidates); if any fails,
  `found` holds the first candidate of each item, with the same status. `found`
  can be empty (200).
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

Image colors: the request never waits for one. The color of the first match of
each item is computed while the other searches run, so a response can already
carry some of them; the rest are `null`. After the response the color of every
song of `found` is computed, with no per-response cap, and the other
candidates are never read or computed. A client gets the missing ones with
[`POST /images/colors`](images.md). A failure of a color never changes the
status or the songs.

Every response carries `Cache-Control: no-store`.

## POST /ai/feedback

Stores what the user thinks of an AI result: a playlist an AI made (`kind:
"playlist"`, with a vote and optionally a reason) or a whole session (`kind:
"session"`, with a mood). Requires a token. It is telemetry for the beta: the
team reads the table in Supabase and there is no endpoint to read it back.

| Case | Status | Body |
|---|---|---|
| Stored | 200 | `ok: true`, `data: null` |
| `playlist_id` is not a playlist of the caller | 404 | `ok: false`, `reason: "playlist_not_found"` |
| Invalid input | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| 30 feedbacks already stored in the last hour | 429 | `ok: false`, `reason: "rate_limited"` |
| Database failed | 502 | `ok: false`, `reason: "upstream_error"` |
| Database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

Body fields. Unknown fields are a 422, `user_id` included: the user is always
the authenticated one, taken from the token.

| Field | Type | Required | Limits |
|---|---|---|---|
| `kind` | string | yes | `playlist` or `session` |
| `vote` | string | with `kind: "playlist"` | `up` or `down` |
| `reason` | string | no | `not_what_i_asked`, `missing_songs`, `wrong_songs` or `other` |
| `mood` | string | with `kind: "session"` | `good`, `meh` or `bad` |
| `comment` | string | no | up to 500 characters |
| `prompt` | string | no | up to 500 characters |
| `provider` | string | yes | `claude`, `openai` or `gemini` |
| `model` | string | yes | 1-100 characters, a single line |
| `tracks_requested` | integer | no | 0 or more |
| `tracks_found` | integer | no | 0 or more, and not above `tracks_requested` when both are sent |
| `playlist_id` | uuid | no | a playlist of the caller |

Text is rejected, not cleaned: `comment` and `prompt` accept line breaks and
tabs but no other control character; `model` accepts none. A `vote` sent with
`kind: "session"` (or a `mood` with `kind: "playlist"`) is accepted and
stored.

Rules.

- With `playlist_id`, the playlist must exist and be the caller's; a playlist
  of someone else is indistinguishable from one that does not exist (404).
  Without it nothing is checked. If the playlist is deleted later the
  feedback stays, with `playlist_id` null.
- The prompt is stored during the beta so the team can read what was asked
  (ADR 030). It is never written to the server log and never returned.
- Limit: 30 stored feedbacks per user in the last hour (a rolling window
  counted on the stored rows). The request that passes it answers 429
  `rate_limited` and nothing is stored.
- Nothing of the body comes back: `data` is `null`.

The checks run in this order: token, body validation, limit, playlist, insert.
A 422 does not use up the allowance. Every response carries `Cache-Control:
no-store`.
