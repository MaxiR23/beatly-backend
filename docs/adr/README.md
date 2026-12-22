# docs/adr

Architecture decision records for Beatly. A record explains why a
non-obvious piece of the design is the way it is: the alternatives
considered and why they were rejected. Before this directory
existed, that reasoning lived in pull request descriptions, which
is where nobody looks for it six months later, once the PR that
carried it has scrolled off the first page.

## File name

    NNN-title-in-kebab-case.md

Three-digit number, zero-padded, followed by a hyphen and a
kebab-case title. The next record takes the next free number.

## Sections

Every record has the same three sections, in this order:

    ## Context
    ## Decision
    ## Consequences

## Immutability

A record, once written, is never edited. It is a record of a
decision made at a point in time, not a living document.

## Supersession

A decision that changes is documented as a new record, which
states explicitly which earlier number it supersedes. The earlier
record is left as it was written.

## Corrections

A record is never edited, so a statement in one that has since
become wrong is corrected here, in this README, not in the record
itself. That covers both sources of obsolescence: a later record
that replaced the decision, and the code moving on from what the
record described.

- `007-playlist-tracks-order-key-design.md`, "Consequences": the
  last bullet says correcting the stale "ACTIVE" note about
  `trg_playlist_tracks_reorder` in `db/migrations/README.md` "is
  left to a future record or fix — out of scope for #133". #135
  made that fix (`db/migrations/README.md`, finding 3's
  `CORRECTED 2026-09-23` addition). The "Decision" section's
  paragraph on the covering index says stage 2 is "the issue that
  makes `add_playlist_track`, `remove_playlist_track` and
  `move_playlist_track` ... maintain `order_key` themselves — the
  same issue that starts reading it as a cursor". #135 is that
  stage 2, and it does neither of those two things for
  `remove_playlist_track` (a delete does not need a key) nor for
  reading `order_key` as a pagination cursor (out of scope, see
  `008-order-key-write-path.md`, "Context"): #135 only makes
  `add_playlist_track` and `move_playlist_track` write the key,
  and `add_playlist_tracks_bulk` write it for every inserted row.
  `008-order-key-write-path.md` supersedes this part of 007's
  scoping of stage 2.
- `007-playlist-tracks-order-key-design.md`, "Decision" and
  "Consequences": `db/backfills/playlist_tracks_order_key.sql`,
  `scripts/generate_playlist_tracks_order_key_backfill.py` and the
  sections of `db/backfills/README.md` this record cites no longer
  exist since `029` (#137), in git history at `2bec7e9`. The
  decision this record makes — that a regenerable backfill lives in
  `db/backfills/`, not `db/migrations/` — still stands.
- `008-order-key-write-path.md`, "Consequences": the first bullet
  says `position` "is still returned in the response body and
  still assigned by the same logic as before" — since `029` (#137)
  its second half no longer holds: `position` is still returned,
  but as a computed index, not assigned by that logic (see
  `009-drop-playlist-tracks-position.md`). The last bullet, "Stage
  3 ... is still pending", is resolved by `029`/that same record.
  The bolded paragraph under "Decision" that fixes the order
  between applying `028` and changing the code applies only to
  `028`; for `029` it is enough that the PR for #137 is merged
  before the file is applied (`009-drop-playlist-tracks-position.md`).
  That same paragraph's accepted sequence names re-running the
  backfill before `028` is applied — that backfill no longer exists
  since `029` (#137), in git history at `2bec7e9`.
- `009-drop-playlist-tracks-position.md`, "Decision" and
  "Consequences": since #139, four things this record says no
  longer hold.
  (a) `position` is no longer "the 1-based index of the returned
  list" — it is the 1-based index across the **whole playlist**, in
  `order_key` order, whether or not that whole playlist made it into
  one response. The repo owner's reason for keeping it global rather
  than resetting per page: the user sees a numbered list ("the 47th
  of 300"), and a client walking a paginated endpoint by cursor alone
  cannot compute that number itself.
  (b) `GET /playlists/{id}` no longer returns tracks at all, so it no
  longer computes `position` with `enumerate(ordered_ids, start=1)`
  over a list it read whole. Tracks move to the paginated
  `GET /playlists/{id}/tracks`, which computes `position` as a count
  of the rows at or before the page's cursor (`preceding`, `0` on the
  first page) plus the row's 1-based index within the page —
  `preceding + index`, not `enumerate` over anything. `GET
  /public/playlists/{id}` is unchanged and still uses `enumerate`
  over the whole list it reads, and reports the same number
  `GET /playlists/{id}/tracks` would for the same track, because that
  list always starts at the first track (`preceding` would be `0`
  there too).
  (c) "still consecutive within the returned order" (Consequences)
  now reads "consecutive across pages when nothing is written to the
  playlist between them" — pagination introduces a page boundary this
  record's single-response world did not have, and a page's own
  `position` values are not read in the same transaction as the count
  they are offset by, so a concurrent write landing between the two
  can shift them by one; accepted, not fixed by an RPC.
  (d) The preceding-rows count this adds is one query per cursored
  page of `GET /playlists/{id}/tracks`. `GET /playlists/{id}` still
  pays a `count="exact"` on every request, but a smaller one: before
  #139 that count came attached to a read of up to 1000 track rows
  (`_list_playlist_tracks`); since #139 it is a count-only query
  (`_count_playlist_tracks`, `.limit(1)`) that reads no tracks. Its
  real cost against production data was not measured before
  implementing (the repo owner's call: measure after shipping, in
  `db/migrations/README.md` or a follow-up issue, not before); if it
  turns out expensive, that is a separate issue, not a reason to
  revert this one.
  `009` is not edited; `position`'s type, its default of `1`, and
  everything else the record's "Files" entry points to are unchanged.
- `008-order-key-write-path.md`, "Context" and "Consequences": since
  #139, `order_key` is no longer the sort key of `GET /playlists/{id}`,
  which returns no tracks at all any more; it is the sort key of the
  paginated `GET /playlists/{id}/tracks`, with the `playlist_tracks`
  row's id as tiebreaker. `GET /public/playlists/{id}` still orders by
  it, unchanged. The "Context" paragraph calling `core/pagination.py`'s
  cursor support over `order_key` "a separate, unstarted change", and
  the "Consequences" bullet saying reading `order_key` as a
  `core/pagination.py` cursor remains out of scope because "nothing
  paginates playlist tracks today", no longer hold: #139 is that change,
  and `GET /playlists/{id}/tracks` reads `order_key` as its keyset
  cursor. The same bullet's other half — `remove_playlist_track` does
  not write or maintain a key — still stands.
- `010-user-scoped-database-client.md`, "Decision": "Ownership now
  lives in two layers: the Python-side filters this backend already
  wrote, and the 32 `017` policies, which enforce the same scoping
  independently, at the database". Since #153 that does not hold for
  the playlists branch of the `library_entries` view (`035`): the
  policy `playlists readable by owner or public` also lets the caller
  see every other user's public playlist through that view, so RLS is
  not a second, independent barrier there — it only keeps out other
  users' private playlists. The only thing that scopes that branch to
  the caller's own playlists is the `.eq("user_id", ...)` that
  `services/library_service.py` adds on top of the view. The
  `library_items` branch keeps both layers. See `035`'s header and its
  entry in `db/migrations/README.md`.
- `005-provider-cache-lives-in-the-services.md`, "Decision": the
  paragraph on `cache_get` running outside `translate_upstream_errors()`
  says `ValidationError` has a single meaning inside that block, and that
  a second one "would make the two indistinguishable". Since #182,
  `services/search_service.py` gives it a second one inside the block of
  `GET /search`: a row the model rejects is skipped and logged, not a 502
  (a 502 only when every row of the songs or of the albums list was
  dropped). It is an exception scoped to that service and to the per-row
  catch in `_build`; the meaning in `core/upstream.py` is unchanged, and
  the cache read still sits outside the block for the reason the record
  gives. See `012-search-validates-each-row-on-its-own.md`.
- `003-nonexistent-track-id-maps-to-track-not-found.md`, "Context" and
  "Consequences": `track_not_found` is no longer only "the id does not
  exist at the provider", and "a 404 on a valid one" is no longer
  impossible. Since the track artists rule (`015`),
  `GET /public/tracks/{id}` and the first item of
  `GET /tracks/{id}/upnext` also answer 404 `track_not_found` for a
  track that exists but has no artists or whose first artist has no id.
  It is deliberate: the requested song cannot be served as the API
  promises it. It is not cached. The `== "ERROR"` probe rule of the "Decision" is
  unchanged.
- `012-search-validates-each-row-on-its-own.md`, "Decision": "Rows came
  back and none survived: 502, nothing cached" holds only when every
  dropped row fell for format. Since the track artists rule (`015`), if
  at least one song row was left out by the artists rule, alone or next to
  rows dropped for format (the mixed case), `songs` is `[]` in a 200 and
  it is cached. A 502 for songs needs rows and no row left out by the
  rule. Albums are unchanged.

- `010-user-scoped-database-client.md`, "Decision": since #203, two
  statements no longer hold. (a) "A `Client` owns its own `httpx.Client`":
  that `httpx.Client` is built by `_create_user_client` and injected with
  `ClientOptions(httpx_client=...)`, HTTP/1.1, still one per cached
  client, so the reasoning for caching stands. (b) "`auth`, `storage` and
  `functions` sub-clients are lazily constructed": `auth` is not,
  `Client.__init__` always builds it (`supabase/_sync/client.py`); before
  #203 it built a second `httpx.Client` of its own that eviction never
  closed, harmless because it never opened a socket; since #203 it holds
  the same injected `httpx.Client`, so `evicted.postgrest.aclose()` closes
  it too. "None of them ever opens a socket" still holds, and so does the
  rejected alternative of closing the sub-clients separately. See
  `017-user-client-talks-http-1-1.md`.

- `017-user-client-talks-http-1-1.md`, "Decision" and "Consequences":
  since #205, three statements no longer hold. (a) "Timeout and redirects
  are the ones postgrest uses on its own (120 s)... The behavior is fixed,
  with no environment variable": the timeouts are now the four of
  `Settings` (`SUPABASE_CONNECT_TIMEOUT`, `SUPABASE_READ_TIMEOUT`,
  `SUPABASE_WRITE_TIMEOUT`, `SUPABASE_POOL_TIMEOUT`, with defaults), set
  by environment. (b) "No retries on `httpx.ReadError`": a GET is retried
  once on it by the transport of `018`. (c) "`get_db` stays as it is": it
  stays on HTTP/2 but now receives an injected `httpx.Client` with the
  same transport, timeouts and retry. The protocol of both clients is
  unchanged. See `018-supabase-requests-are-bounded-and-gets-retry-once.md`.

- `019-image-tiers-are-derived-when-serialized.md`, "Decision": "nothing
  new is stored" and the image tiers as purely derived fields no longer
  hold for `ImageTiers` since the `color` issue. `small`, `medium` and
  `large` are still derived when serialized and never stored, but `color`
  is read per request from `public.image_colors` and is `null` until it has
  been computed; the computed fields still do no I/O because the read
  happens once, before the serialization. See
  `021-image-colors-are-read-per-request-and-computed-after-the-response.md`.
- `010-user-scoped-database-client.md`, "Decision": the six user-data
  domains query as the caller. Since the `color` issue, the routes of those
  domains that return an image (and the provider and public ones) also read
  `public.image_colors` with the service-role client, through
  `get_image_color_db`: the table is not user data and `anon` and
  `authenticated` have no access to it. Ownership of user rows is
  unaffected. See `021-image-colors-are-read-per-request-and-computed-after-the-response.md`.
- `021-image-colors-are-read-per-request-and-computed-after-the-response.md`,
  "Decision" and "Consequences": since #213, the paragraph "Computed in a
  background task" no longer holds on the semaphore (`image_color_max_concurrency`,
  2 computations at once), on a task that finds no slot giving up, and on one
  write at the end of the batch; and the Consequences bullets "A response a
  client holds under `Cache-Control: max-age` can keep `null` until it
  expires" and "The background task uses the request threadpool; the
  semaphore (2)...", the sentence "A key claimed by a request that died in
  the middle waits for the whole window." and the Consequences bullet "A key
  whose claimer died in the middle waits the whole 24 h window...". See
  `022-image-colors-are-computed-in-parallel-and-shorten-the-cache.md`.
- `021-image-colors-are-read-per-request-and-computed-after-the-response.md`,
  "Decision": since #215, the paragraph "The color is adjusted to the dark
  theme" no longer holds on "Only the lightness changes (hue and saturation
  stay)" (HLS) nor on "the hue drifted at most 3.43 degrees (rounding to 8
  bits) for saturations above 0.05" over 20 000 colors: the adjustment moves
  the OKLCH lightness keeping chroma and hue, and the figure is 1.84 degrees
  for chroma above 0.05. Black `#323232`, white `#767676`, pure red `#ee0000`
  and the 2.0/`#454545` example still hold. And "The key is the image, not
  the URL": the image key is still that, but the key stored in `image_colors`
  carries the algorithm version prefix (`v2:`) since #215. See
  `023-image-color-adjustment-keeps-chroma-and-the-key-carries-the-algorithm-version.md`.

- `018-supabase-requests-are-bounded-and-gets-retry-once.md`,
  "Consequences": the line "Out of scope and still open: the music
  provider's own timeout (`timeout=30` in its client) and the threadpool
  queue" no longer holds for the first half. Since #217 every call to the
  external provider is bounded per call and per request. The threadpool
  queue is still open. See
  `024-provider-requests-are-bounded-per-call-and-per-request.md`.
- `014-bug-report-cursor-is-bound-to-the-status-filter.md`, "A repeated
  `status` is a 422, here only": since #219 the sentence "This is local to
  `GET /bug-reports` and is not a general rule" no longer holds on its first
  half. `GET /library` rejects a repeated `kind` with 422 `invalid_request`
  in the same way (`_kind_filter` in `routes/library.py`), for the same
  reason: its cursor is bound to the filter through `SortKey.scope`. It is
  still not a general rule: other repeated query parameters keep FastAPI's
  last-value behavior and `docs/api/conventions.md` does not change; the
  behavior is documented in `docs/api/library.md`.
- `025-recommendations-are-generated-inside-the-request-in-parallel.md`,
  "Context" and "Decision": since #227 the numbers "about 23 calls", "15
  similar artists" and the worst case of "7 batches (2 + 4 + 1)" no longer
  hold. A generation chooses up to 19 similar artists (3 for each of the first
  three seeds plus 10 recommended) and makes 5 + 19 + 3 = 27 calls with 5
  artist seeds and 3 album seeds, in 8 batches (2 + 5 + 1) of 4; the worst
  case is 6.5 s and the typical total 2.5 s. The "~23 provider calls" of the
  entry of that record in "Files" is corrected the same way. The rest of 025
  stands. See `026-recommendations-are-split-into-sections-without-repeats.md`.
- `026-recommendations-are-split-into-sections-without-repeats.md`,
  "Decision" and "Consequences": since #229, two things no longer hold or
  are missing. (a) The edition keys add the owner of the page for an album of
  an artist page "because that shelf may carry no linked artist": the album
  mapping now puts the owner as the artist of an album that carries none, so
  that is no longer the reason. The owner is still added, for two others: an
  album of that page can carry artists that do not include it, and a page
  cached before #229 (12 h) can carry none. (b) A new rule the record does
  not state: an album that an album seed recommends with no artist at all is
  not a candidate (`from_albums` keeps only refs with `artists`), because it
  cannot be given an edition key; measured, 2 of 290 such albums carried no
  artist. The line "the lists too, also because editions and soundtracks are
  skipped" also covers these albums. See
  `027-album-ref-mapping-is-shared-in-core-with-an-artist-fallback.md`.

- `026-recommendations-are-split-into-sections-without-repeats.md`,
  "Decision", "Alternatives rejected" and "Consequences": since #231 the
  deprecated top-level `artists` and `albums` are gone from the response,
  so "`artists` and `albums` stay, deprecated", "a later issue removes
  them", "Removing `artists` and `albums` now" and "the response carries
  every item twice ... until those are removed" no longer hold: every item
  travels once, in its list. The `artists` of each album stays. A set stored
  before the sections still counts as expired and `GET` still returns it
  with the four lists empty and its timestamps. The "why `artists` and
  `albums` stay deprecated" of the entry of that record in "Files" is
  corrected the same way. The rest of 026 stands.
- `026-recommendations-are-split-into-sections-without-repeats.md`,
  "Decision" and "Consequences": since #233 the paragraph "A set without
  sections is an expired set" no longer holds, nor the two bullets of
  "Consequences" that follow from it (a `POST` of the old version during a
  deploy that "the next `POST` regenerates ... without an error", and the
  user with a valid set of the old format who "sees empty sections in
  `GET`"). No row without `section` remains in the database, and one is
  again what `StoredPlacement` says: a row that does not fit, so `GET` and
  `POST` answer 502 `upstream_error` and `POST` writes nothing; a stored set
  expires only by `valid_until`. The sentence "A set stored before the
  sections still counts as expired and `GET` still returns it with the four
  lists empty and its timestamps" of the #231 correction above no longer
  holds for the same reason. The "why a set stored without sections counts
  as expired" of the entry of that record in "Files" is corrected the same
  way. The rest of 026 stands. A row without `section` leaves that user on
  502 in `GET` and `POST` and is not repaired by itself; it is recovered by
  deleting that user's rows in `user_recommendations` by hand (the repo
  owner applies it), after which the next `POST` generates a fresh set.
- `025-recommendations-are-generated-inside-the-request-in-parallel.md`,
  "Consequences": since #235 the last bullet's "the other four reads of the
  generation are functions too" no longer holds: with `get_played_albums`
  (migration 051) they are five. The rest of 025 stands.
- `026-recommendations-are-split-into-sections-without-repeats.md`,
  "Decision": since #235 the set of taken album ids and edition keys also
  holds every album the user played in the exclusion window
  (`recommendations_exclude_window_days`) and its other editions, which the
  record does not mention. The rule: the album id of each played album is
  taken, and so is the edition key `(artist, base title)` for every title
  seen in its plays crossed with every artist id credited in them, read in
  one function of the database (`get_played_albums`) that returns the union
  of titles and of artist ids per album. The union is a decision, not an
  exact match: it is the only way to key an edition from play metadata that
  carries no title-artist pairing. Its gap: a play whose tracks credit only
  guests gives guest ids and not the owner of the album, so an edition of
  that album is not detected; the other way round, a track of Z with the
  guest X on the album "Y" takes the key (X, "y"), so an album "Y" of X's
  own is left out too. A play without an album title excludes only by album
  id. The read is capped at 1000 albums (PostgREST's `max_rows`, an explicit
  cap and not pagination), ordered by plays: past it the least played albums
  of the window can be recommended, which is accepted. The rest of 026
  stands.

- `015-song-artists-rule.md`, "Context" and "Consequences": "the genre
  script lives outside this repo" and "Until genre playlists are rebuilt, the
  genre script fails on any track whose first artist has no id" no longer
  hold. Since the genre ingest (`028`, migration `052`), the genre playlists
  are filled by `POST /ingest/genres`, fed by the collector in
  `ingest/device/` (`docs/ingest.md`), which applies the rule before sending
  and replaces the rows of each genre on its first ingest, so the rows that
  break the `041` CHECK disappear genre by genre. `VALIDATE CONSTRAINT` is
  still pending until none are left. `015` is not edited.
- `025-recommendations-are-generated-inside-the-request-in-parallel.md`:
  since #250 `core/parallel.py` exists (`run_parallel`) and
  `POST /ai/resolve-tracks` uses it. The copies of the helper in
  `recommendations_service` and `onboarding_service` are still there, and
  unifying them is still pending. The rest of 025 stands.
- `006-redis-failure-costs-two-timeouts-per-request.md`: `POST /ai/resolve-tracks` can pay up
  to three Redis timeouts per request (limit, read, write), one more than 006
  accepts; `030-ai-runs-on-the-device-and-the-back-only-resolves-songs-and-stores-feedback.md`
  records that exception. The rest of 006 stands.
- `021-image-colors-are-read-per-request-and-computed-after-the-response.md`:
  since #254 the colors of `POST /ai/resolve-tracks` can start before the
  response is sent, and a failed read of the colors does fail
  `POST /images/colors` (502 or 504). See
  `032-ai-image-colors-start-during-the-searches.md`.
- `022-image-colors-are-computed-in-parallel-and-shorten-the-cache.md`: the
  default of `IMAGE_COLOR_MAX_PARALLEL_FETCHES` is 8 and not 4, and on
  `POST /ai/resolve-tracks` and `POST /images/colors` every pending image is
  computed, not only the main ones past the limit (`032`).
- `017-user-client-talks-http-1-1.md` and
  `021-image-colors-are-read-per-request-and-computed-after-the-response.md`:
  `get_db` stays on HTTP/2, and so does the read of the stored colors through
  `get_image_color_db`. Since #254 the claims and writes of the color jobs
  leave through a service-role client of their own over HTTP/1.1
  (`get_image_color_jobs_client`). See
  `032-ai-image-colors-start-during-the-searches.md`.

## Files

- `001-provider-errors-import-direction.md` — why
  `core/upstream.py` imports `PROVIDER_ERRORS` from the provider
  module instead of the other way around.
- `002-nonexistent-album-id-maps-to-upstream-error.md` — why a
  well-formed but nonexistent `album_id` on `GET /album/{album_id}`
  responds 502, not 404.
- `003-nonexistent-track-id-maps-to-track-not-found.md` — why a
  nonexistent `track_id` on `/tracks/*` responds 404, unlike `/album`
  and `/artist`.
- `004-missing-credits-dialog-is-an-expected-empty.md` — why a
  navigation failure on `/tracks/{track_id}/credits` becomes a 200
  with empty credits when the ADR 003 probe confirms the track
  exists.
- `005-provider-cache-lives-in-the-services.md` — why the Redis cache
  for the external provider's responses is wired into each service
  function instead of `core/search_provider.py`, why every 200
  (including the documented empty ones) is cached and no domain
  exception ever is, and where the eight cached operations come from.
- `006-redis-failure-costs-two-timeouts-per-request.md` — what a hung
  Redis costs per request, measured, and why no circuit breaker is
  added.
- `007-playlist-tracks-order-key-design.md` — why `playlist_tracks` gets
  a fractional-indexing `order_key` instead of a cursor built on
  `position`, why it is base62 text under `COLLATE "C"`, why its index
  is not unique yet, and why its backfill lives outside
  `db/migrations/` and re-applies instead of running once.
- `008-order-key-write-path.md` — why `order_key` is computed in Python
  outside the RPC's lock instead of in plpgsql, why each RPC
  re-validates it under the lock with the same `order_key_conflict`
  error a real index violation would raise, why a collision gets 3
  attempts with no backoff before a 409, why the three RPCs are
  `DROP` + `CREATE` with `move_playlist_track`'s `REVOKE`s repeated,
  and why the deploy is coupled to `028` in a fixed order.
- `009-drop-playlist-tracks-position.md` — why `position`,
  `trg_playlist_tracks_reorder` and `playlist_tracks_reorder()` are
  dropped together rather than one at a time, why `move_playlist_track`
  moves from a two-`UPDATE` renumber over the whole playlist to a
  single-row `UPDATE`, why `position` keeps being returned in the API but
  as an index computed on read instead of a stored value, why the three
  writers use `CREATE OR REPLACE` this time, and why applying this file
  only has to come after the PR for #137 is merged, with no fixed order
  beyond that.
- `010-user-scoped-database-client.md` — why the six user-data domains
  switch from the service-role Supabase client to one authenticated as
  the caller's own JWT, why the playlist catalog upsert stays on the
  service-role client, why the per-user client is a hand-rolled LRU
  cache keyed by JWT rather than built per request or via a new
  dependency, the cache size and the known risk of closing a client
  still in use, and why `cleanup_library_on_playlist_delete()` becomes
  `SECURITY DEFINER` in `031` to keep its pre-`#143` reach.
- `010-user-scoped-database-client.md`, "Decision" and
  "Consequences": since #176, two statements no longer hold. (a) "`add_track`
  and `add_tracks` are the only two service functions with two client
  parameters": `like_track(db, catalog_db, ...)` in
  `services/likes_service.py` is a third. `POST /likes` upserts the
  track into `public.tracks` on the service-role client (`catalog_db`,
  `Depends(get_db)`) for the same reason `add_track` does, and writes
  `user_likes` on the caller's client. (b) Likes is not entirely on the
  user's client: `POST /likes` writes the `tracks` catalog on the
  service-role client. `GET /likes` and `GET /likes/sync` still run on
  the caller's client.
- `011-likes-checkpoint-travels-in-the-cursor.md` — why the likes sync
  checkpoint rides inside the pagination cursor as an optional claim
  declared per `SortKey`, instead of an extra query parameter, a value
  returned only on the first page, or legacy cursors accepted with a
  fresh checkpoint, and what that costs in-flight cursors at deploy.
- `012-search-validates-each-row-on-its-own.md` — why `GET /search`
  skips and logs a row with a missing or wrong-typed field instead of
  failing the search, why a list that came back with rows and none
  survived is a 502 that is never cached, why `playlist_id` left the
  album item, and the alternatives rejected.
- `013-errors-domain-uses-the-service-role-client.md` — why
  `POST /errors/playback` stores a per-user row through the
  service-role client, against the criterion of ADR 010, why every
  query is filtered by the token's user id, and why the dedup and cap
  windows use the Python clock instead of the database `now()`.
- `014-bug-report-cursor-is-bound-to-the-status-filter.md` — why the
  `GET /bug-reports` cursor is bound to the `status` filter through an
  optional `SortKey.scope` that enters the tag only when set, instead of
  a new payload claim or validation in the domain, what that leaves
  untouched in issued cursors, and why the 422 on a repeated `status` is
  not a general rule (since #219 `GET /library` does the same for `kind`,
  see Corrections).
- `015-song-artists-rule.md` — why every song carries artists with an id on
  the first one, as one leaf type with `PydanticCustomError` errors; what
  each kind of endpoint does with a song that breaks it (422 on writes,
  left out of provider lists, 404 for a single requested song, 502 on
  database reads, no `042`); why album artists keep the old rule; and why
  the `041` CHECK is `NOT VALID`.
- `016-upnext-cache-stays-raw-and-the-album-source-reads-no-album.md` —
  why `/tracks/{id}/upnext` caches the raw shared queue and filters it
  per caller afterwards, why the `album` source compares `album_id`
  instead of asking the provider for the album (a nonexistent album would
  be a 502 and the source must be ignored), what that costs, and why the
  header is `private, max-age` and not `no-cache`.
- `017-user-client-talks-http-1-1.md` — why the per-user Supabase client
  injects its own HTTP/1.1 `httpx.Client` instead of postgrest's HTTP/2
  one, the measurement behind it, why timeout and redirects are pinned
  to postgrest's own, and why `get_db` stays on HTTP/2.
- `018-supabase-requests-are-bounded-and-gets-retry-once.md` — why both
  Supabase clients share one transport with per-phase timeouts from
  `Settings`, one retry of a failed GET within a request budget (second
  attempt scaled proportionally, not per phase), the body read inside the
  attempt, why the eight read RPCs moved to GET with an array literal, the
  slow log, and the residual risks.
- `019-image-tiers-are-derived-when-serialized.md` — why `image` and
  `mosaic` are pydantic computed fields derived from the rewritten
  thumbnail URL (first use in the repo), the new `models/` to
  `core/thumbnails.py` import direction with a leaf `models/images.py`,
  why not in the services, why a model written to the database never
  carries one, and how recents derive `metadata.image` on read.
- `020-gzip-sits-inside-default-cache-control.md` — why the gzip
  middleware is registered before `default_cache_control` so it sits
  inside it, why no `BaseHTTPMiddleware` can go inside the gzip, the
  `minimum_size` of 1024 and the `compresslevel` of 6 with the numbers
  behind them, and why the unhandled 500 is never compressed.
- `021-image-colors-are-read-per-request-and-computed-after-the-response.md`
  — why the color of an image is a table keyed by the image and not a
  column, why it is read with one RPC by POST per request into a
  `ContextVar` opened by the first `async def` dependency of the repo, the
  explicit exception that a failed read gives `color: null` and a warning,
  the claim with a 24 h retry window, the background task with a
  semaphore, the download guard (hosts, no redirects, byte and pixel
  caps), the dominant color algorithm and the dark theme adjustment with
  its limits.
- `022-image-colors-are-computed-in-parallel-and-shorten-the-cache.md` —
  why `-p` keeps an allow list of options (`l<n>`, `rj`, `rw`) so every tier
  loads, why the main image is computed first and never cut by the limit, why
  the computation is an `async` task over a pool of its own with one write
  per image and no semaphore, and why a plain `max-age` drops to a few
  seconds while a color is pending or being computed by another request (not
  `/upnext`), and why a claim not finished after 30 seconds is taken as
  abandoned and claimed again.
- `023-image-color-adjustment-keeps-chroma-and-the-key-carries-the-algorithm-version.md`
  — why the adjustment to the dark theme works in OKLCH and keeps chroma and
  hue (the HLS saturation turned pastels into saturated colors), why the
  gamut is mapped by lowering the chroma at fixed lightness and hue, why the
  contrast of white text is still measured on the pure color, and why the key
  stored in `image_colors` carries the algorithm version, only at the storage
  edge of the service, so a new algorithm recomputes without touching the RPC.
- `024-provider-requests-are-bounded-per-call-and-per-request.md` — why the
  external provider client gets a session of our own with a (connect, read)
  timeout on every request, why all the provider calls of one incoming
  request share a 12 s budget (under the app's 15 s) kept in a `ContextVar`
  by a middleware, why the budget clips the two phases so their sum fits, why
  it ends with the last body, the client's disconnect or the end of the
  request so background tasks start without it, why a response that arrives
  slowly is a documented residual risk and not cut, the slow request log, and
  the worst case per endpoint with the measured latencies.
- `025-recommendations-are-generated-inside-the-request-in-parallel.md` — why
  `POST /recommendations/generate` makes its ~23 provider calls inside the
  request, in three parallel stages of 4 workers sharing the 12 s budget
  (each task in its own copy of the request's context), instead of in the
  background with a state; the measurement behind it (5.4 s in series, 2.1 s
  with 4, 1.5 s with 8); why the workers detach the image color scope; why
  one executor per generation and not one per process; why a seed the
  provider confirms is gone is skipped with a probe of the raw page (no
  `contents` and `noindex`), measured, only after a `KeyError`, while
  `/artist` and `/album` stay 502 (ADR 002); and the consequences.
- `026-recommendations-are-split-into-sections-without-repeats.md` — why the
  personalized set is split into albums for you, up to three sections tied to
  the first three artist seeds, recommended albums and recommended artists,
  with an order of assignment and one shared set of taken ids so no artist or
  album repeats, no two editions of an album and no soundtracks; why the section of each row lives in the `payload` with no
  migration (a bucket per section would need a new function, a column adds
  nothing); why a set stored without sections counts as expired; why
  `artists` and `albums` stay deprecated; and the measurement of the 27
  provider calls (2.5 s typical with 4 workers, 6.5 s worst case) that
  supersedes the numbers of 025.
- `027-album-ref-mapping-is-shared-in-core-with-an-artist-fallback.md` — why
  `map_album_ref` lives in `core/album_ref.py` instead of one copy per
  service, why the artist of the page is a keyword-only `fallback_artist`
  used only by the artist page and not a `model_copy` afterwards, why the
  other mapping helpers (`_artist_refs`, `_thumbnail_url`) stay private to
  each service, and the filter that follows for albums recommended without
  artists.
- `028-genre-ingest-runs-on-a-phone-and-posts-to-an-internal-endpoint.md` —
  why the collector runs on the owner's phone and not in a cloud job (the home
  IP), why the back only validates and writes through one atomic RPC, why the
  internal endpoint uses a static token compared in constant time and not a
  JWT or a role, and why the token is checked before the body (the body is
  read in a dependency and declared for OpenAPI with `openapi_extra`).
- `029-new-releases-are-replaced-per-source-and-read-paginated.md` — why the
  new releases have their own table with a `source` column, why the ingest
  replaces only its source under a lock and the read is paginated with the
  shared helper, why the collector parses the raw page instead of the library
  parsers, and the abort rule (no cards, none passing, more than the back's
  limit, or fewer than half passing: `MIN_KEPT_RATIO = 0.5`).
- `030-ai-runs-on-the-device-and-the-back-only-resolves-songs-and-stores-feedback.md` —
  why the AI and its keys stay on the device and the back only looks songs up
  (one songs search per item, audio only, matching artist and title), the bounded
  exception that a failed search counts as not found and when it is a total
  failure (502/504), the per-search timeout that shortens and never extends the
  budget of 024, the per-user limits (a fixed window in Redis that fails open
  for resolve, a count of rows for feedback), the batch cache, AI playlists
  with an immutable `source` and cover and the compensation when one is created
  with tracks, and why the feedback keeps the prompt during the beta.
- `031-unplayable-tracks-are-global-and-hidden-after-the-cache.md` —
  why only a `login_required` report on `resolve` blocks a track, for every
  user, why the record is one atomic SQL call written after the `error_logs`
  row, why the four lists hide it after the shared cache and never before,
  the head of up next that stays, AI resolve trying the next candidate of the
  search, the bounded exception that a failed lookup logs and serves the list
  unfiltered with `no-store`, why the lookup has its own dependency and one
  lookup in batches of 400 ids, and the lists that are not filtered.
- `032-ai-image-colors-start-during-the-searches.md` — why the colors of AI
  resolve start as each search ends and nothing waits for them, why it has no
  per-response cap and ignores the other candidates, why the pool has 8
  threads, and `POST /images/colors` for the colors that did not arrive.
