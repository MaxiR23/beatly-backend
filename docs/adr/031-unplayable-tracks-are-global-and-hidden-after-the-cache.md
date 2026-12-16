# 031. Unplayable tracks are global and hidden after the cache

What the back does when a client reports that a track cannot be played, and
how the lists it picks stop offering it (issue 252). It builds on 006 (the
cache), 013 (error reports), 021 (the color read that degrades), 029 and 030
(one narrow table, one narrow endpoint).

## Context

A track the external provider asks a login for cannot be played by the app,
and it keeps coming back in the lists the back picks: AI resolve, up next,
related and the songs of a search. The app already reports playback errors
to `POST /errors/playback`. Other failures of the same report (a track not
playable, a missing format) can be transient, so only one reason is a safe
signal to block on.

## Decision

**The report carries an optional reason.** `PlaybackErrorRequest` gains
`unplayable_reason` (`login_required`, `not_playable`, `no_format` or
`null`), stored in the existing `error_logs.playability_status` column. A
report without it inserts the same row as before: the key is left out of the
insert, it is not sent as `null`.

**Blocking is global, and only one reason blocks.** A report with
`stage = resolve` and `unplayable_reason = login_required` records the
track in `unplayable_tracks` for every user, not per user. The other reasons
and stages are only stored in `error_logs`: they can be transient. The dedup
and the cap run first and are not touched, so a report they drop (200 without
a write, or 429) never reaches the blocked list.

**The record is written after the log row, by one atomic call.**
`record_unplayable_track(p_track_id, p_reason)` is a SQL function with one
`INSERT ... ON CONFLICT DO UPDATE` that bumps `last_seen_at` and
`report_count`, so two reports at the same time both count. If the call
fails, the answer is the normal 502/504 and the `error_logs` row stays
written: the client does not retry a report. The returned count is checked
like `ingest_releases()` checks its own (a boolean or a number below 1 is a
502).

**The lists hide the blocked tracks after the shared cache, never before.**
Search, related, up next and AI resolve keep caching the raw provider answer
shared by everybody (006). The blocked ids are read once per request, with one
`.in_()` query (in batches only in the extreme case below), and removed from the output on a new model, never written back
to the cache. A new block or an unblock is seen on the next request without
waiting for the TTL of the server cache (a client that already has the
response sees it when its `max-age` ends). 016 does the same with the played
filter of up next.

**Details per list.** In up next the requested track, the first item, always
stays, even when blocked: it is the track the client asked for and the one
the API already promises to keep first, so it is a decision of this record to
keep it, not to check the served track. Only the ids of the rest are
read. In AI resolve a blocked first candidate gives way to the next
candidate of the same search that matches (the same three conditions as
before, and no new search): the item counts in `not_found` only when none of
its candidates can be served, and two items that end on the same blocked track
count twice. For that the cache keeps every matching candidate of the search per item, in
order, raw, with no cap. An entry written in the old shape (`{"track": ...}`) fails the
validation of the new model and reads as a miss, which is searched again and
rewritten: it is never read as "not found" nor as an error. In search and related only `songs` is filtered; artists and
albums are not.

**A failed read does not block the response (a bounded exception).** If the
lookup fails (an already translated `UpstreamError` or `UpstreamTimeout`), a
warning with the count of ids and the class name of the cause (never the
text, never the ids) is logged and the list is served as it was before the
blocked list existed. This is a deliberate exception to "no `except` that
returns an empty value", asked for by the issue, narrow (only those two
classes; any other error escapes) and visible. It is the fifth degradation
of this kind, after 006, 012, 021 and 030, and the same form as the color read
of 021.

**A list served unfiltered is not cached by the client.** The service
reports the failed lookup as data (`BlockedTracks.failed`, returned to the
route as a last value), and the router answers `/search`, `/tracks/{id}/upnext`
and `/tracks/{id}/related` with `no-store` instead of their `max-age`, only in
that case. The server cache is not touched: it keeps the raw result with its
TTL. Without it, a client could hold an unfiltered list, with the blocked
tracks, for the whole `max-age`, which is what the owner did not accept. The
color cap (`cap_max_age`) only rewrites a plain `max-age`, so `no-store` is
never raised again. `/ai/resolve-tracks` is `no-store` already. The failure
changes only the header: the body, status and reason are the ones of an
unfiltered list.

**The lookup, in batches of 400 ids.** The largest of search, related and up
next is up next: 50 requested and about 25 more per continuation, so at most about 75 ids
of about 11 characters (the model allows 64): one query. AI resolve asks about
every candidate of every item, up to 50 items times the rows of a search (about
20), so up to about 1000 ids. `in_()` goes into the query string and the
gateway rejects a long one. Measured against the local stack with ids of 11
characters: 500 ids are answered and 600 are rejected with 414. The lookup
therefore sends the distinct ids in batches of 400 (`_BLOCKED_BATCH_SIZE`): about
14 characters each once quoted, a filter of about 5.6 KB, the size of the one
the repo already sends with 150 uuids (`playlist_service.py`, about 5.9 KB).
Up to 400 distinct ids is one query, which is every list but the extreme case
of AI resolve. That case makes more than one, and it is a bounded deviation
from "one query per request", written in the code too. If any batch fails the
whole lookup is failed, with no ids and one warning: never a partial filter.
The limit of the remote gateway was not measured.

**The client of the lookup is its own dependency.** `get_unplayable_db()`
returns the service-role client (the table is only readable by
`service_role`). It is a function of its own, like `get_image_color_db()`, so
the mock tests replace it with an empty fake and none of them can reach a real
database (adding `get_db` to the four routes would have made every existing mock test
of those routes build the real client, and a failed lookup does not fail the
response).
A wiring test pins exactly which routes depend on it.

**What is not filtered.** User playlists, likes, the library, album and artist
track lists, `/public/*` and `get_track()`. `GET /recommendations` returns
albums and artists only, no tracks, so there is nothing to filter there.
Unblocking a track is a `DELETE` by hand in SQL: there is no endpoint.

## Alternatives rejected

- **A select and then an insert or an update from Python.** It loses an
  increment when two reports race.
- **Filter before writing to the cache.** A block would stick for the TTL of
  the cache (up to 12 hours for related) and an unblock too.
- **`get_db` in the four routes.** See above: every existing mock test of the
  four routes would build the real client and pass degraded.
- **A 502 when the lookup fails.** The lists worked before this table; a
  failure of a filter must not take them down.
- **Keep the `max-age` of an unfiltered list.** Decided before and reversed by
  the owner: a client could hold the blocked tracks for the full `max-age`.
- **A cap on the candidates kept per item.** An item whose first candidates
  are blocked and a later one is valid would count in `not_found`, against the
  rule that an item is not found only when no candidate serves.
- **Keep one candidate in the cache and search again when it is blocked.**
  That is an extra provider call per blocked item.
- **Block per user.** The signal is a property of the track, not of the user.
- **Block on every reason.** `not_playable` and `no_format` can be transient.
