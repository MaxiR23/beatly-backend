## POST /errors/playback

Records an error the app hit while resolving or playing a track. Requires
a token; any authenticated user can report. The report is telemetry: the
client sends it best-effort and does not retry on a failure.

| Case | Status | Body |
|---|---|---|
| Recorded | 200 | `ok: true`, `data: null` |
| Duplicate within 5 seconds | 200 | `ok: true`, `data: null` (nothing is stored) |
| Invalid input | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| Too many reports | 429 | `ok: false`, `reason: "rate_limited"` |
| Database failed (the report or recording the track) | 502 | `ok: false`, `reason: "upstream_error"` |
| Database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

Body fields. Lengths are measured after control characters are removed
and the text is trimmed.

| Field | Type | Required | Limits |
|---|---|---|---|
| `track_id` | string | yes | 1-64 characters |
| `platform` | string | yes | `ios` or `android` |
| `os_version` | string | yes | 1-32 characters |
| `app_version` | string | yes | 1-32 characters |
| `stage` | string | yes | `resolve` or `playback` |
| `error_code` | string | yes | 1-64 characters |
| `error_message` | string | yes | 1-1000 characters |
| `http_status` | integer | no | 100-599; stored as `null` when omitted |
| `unplayable_reason` | string | no | `login_required`, `not_playable` or `no_format`; stored in `playability_status`, `null` when omitted |

`platform`, `stage` and `unplayable_reason` are exact: `IOS` or ` ios` is a 422. Any other
field is a 422 too, including `user_id`: the user is always the
authenticated one, taken from the token, never from the body.

Dedup: a report from the same user for the same `track_id` and `stage`
within 5 seconds of the last stored one answers 200 and stores nothing.
It does not count toward the cap.

Cap: a user can have 20 stored reports in any 10 minute window. The 21st
answers 429 `rate_limited` and stores nothing. Under concurrent requests
the cap can be exceeded by a few rows.

The 5 second and 10 minute windows, and the stored `created_at`, are
computed from the API server's clock (UTC), not from the database `now()`.
The dedup and cap queries compare against the same instant that is written
as `created_at`, so the windows are consistent with the rows they count.
See `docs/adr/013-errors-domain-uses-the-service-role-client.md`.

The checks run in this order: validation, dedup, cap, store, record. The
`track_id` is not looked up in the catalog, so an unknown id is accepted
and there is never a 404.

### Unplayable tracks

A report with `stage: "resolve"` and `unplayable_reason: "login_required"`
also blocks the track for everybody (not per user): one row per track in
`unplayable_tracks`, and each report that is stored raises its
`report_count` and `last_seen_at`. Any other report, `not_playable` and
`no_format` included, or the same reason on `stage: "playback"`, is only
stored: those can be transient. A report without the field works as it did
before. The dedup and the cap run first, so a report they drop (200 without a
write, or 429) does not count.

The track is then left out of these lists, whoever asks:

- `GET /search`: `data.songs`.
- `GET /tracks/{track_id}/upnext`: every item after the first (the requested
  track always stays).
- `GET /tracks/{track_id}/related`: `data.songs`.
- `POST /ai/resolve-tracks`: the blocked song is skipped and the next song of
  the same search that matches is used; the item counts in `not_found` only
  when none of them can be served.

If reading the blocked tracks fails, the list goes out unfiltered and, on
`/search`, `/tracks/{track_id}/upnext` and `/tracks/{track_id}/related`, with
`Cache-Control: no-store` instead of its `max-age`, so nobody keeps it.

`GET /recommendations` returns no songs, so it has nothing to hide. User
playlists, likes, the library, album and artist track lists are not
filtered. A track is unblocked by hand in SQL; there is no endpoint. See
`docs/adr/031-unplayable-tracks-are-global-and-hidden-after-the-cache.md`.

If recording the track fails, the answer is 502 `upstream_error` or 504
`upstream_timeout`, and the report was already stored in `error_logs`.

Text is stored without control characters (line breaks included, they are
removed, not replaced) and trimmed. The response never repeats a value
the client sent. Every response carries `Cache-Control: no-store`.
