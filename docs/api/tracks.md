## GET /tracks/{track_id}/upnext

Looks up the watch-next queue the external provider builds for a track
and returns up to 50 tracks, left without what the caller already
heard. Authenticated: requires a Supabase JWT like the rest of the API.

Optional query params, which come as a pair:

| Param | Values |
|---|---|
| `source_kind` | `album`, `playlist` (one of the caller's own), `genre_playlist`, `liked` |
| `source_id` | for `album`, an id starting with `MPRE` (case sensitive); for `playlist` and `genre_playlist`, a uuid; for `liked`, the literal `liked` |

An empty `source_kind` or `source_id` counts as absent, so
`?source_kind=&source_id=` is a request with no source (200), and
`?source_kind=&source_id=X` is one param without the other (422).

| Case | Status | Body |
|---|---|---|
| Track found | 200 | `ok: true`, `data.tracks` with up to 50 tracks |
| Track found, provider queue has no playable entries | 200 | `ok: true`, `data.tracks: []` |
| No `track_id` matches on the external provider | 404 | `ok: false`, `reason: "track_not_found"` |
| The requested track (the first item of the queue) does not meet the [track artists rule](conventions.md#track-artists) | 404 | `ok: false`, `reason: "track_not_found"` |
| Every track after the first is filtered out | 200 | `ok: true`, `data.tracks` is `[the requested track]` |
| `source_kind` with a value outside the four, one of the two params without the other, or a `source_id` malformed for its `source_kind` | 422 | `ok: false`, `reason: "invalid_request"`; neither the provider nor the database is touched |
| A well-formed `source_id` that does not exist, or a playlist that belongs to another user | 200 | `ok: true`; the source is ignored and only the played tracks are filtered |
| Missing or invalid token | 401 | `ok: false`, `reason: "unauthorized"` |
| The external provider failed, including a response whose layout could not be parsed, or reading the caller's plays or the source from the database failed | 502 | `ok: false`, `reason: "upstream_error"` |
| The external provider or the database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |
| `GET /tracks//upnext` with no id | 404 | `ok: false`, `reason: "not_found"` — no route matches |

The **first** element of `data.tracks` is the requested track itself
(the queue always starts with what is currently playing). In practice
that item arrives populated, with `artists` (carrying an id) and, for an
audio track, `album`/`album_id`; `album` and `album_id` are `null` on a
music video (`videoType: "MUSIC_VIDEO_TYPE_OMV"`). If that item does not
meet the [track artists rule](conventions.md#track-artists) (no artists,
or the first artist has no `id`), the answer is 404 `track_not_found`
and nothing is cached. Any other item of the queue that does not meet
the rule is left out of `data.tracks` and a warning is logged with the
reason; a secondary artist with `id: null` is returned whole. A queue
with no entries is still 200 with `data.tracks: []`.

**What is filtered.** The requested track always stays first, played or
not. From the rest, in the provider's order and without reordering, these
leave:

- Tracks the caller played in the last 24 hours (the `track_id` recorded
  by `POST /plays`), reading at most the 500 most recent plays. The user
  is always the token's.
- The tracks of the source. For `album`, the items whose `album_id`
  equals `source_id`; the album is not read and the provider is not
  called, and an item without `album_id` (a music video) is not left out
  by it. For `playlist`, `genre_playlist` and `liked`, the tracks of that
  playlist or of the caller's likes, reading at most 1000 tracks of the
  source (past that the filter is partial).
- Tracks recorded as unplayable (see
  [Unplayable tracks](errors.md#unplayable-tracks)), for every user. One
  query reads them for the rest of the queue; the requested track is never
  looked up, so it stays first even when it is blocked. If reading them
  fails, the queue is returned without this filter, with the same status and
  `Cache-Control: no-store` instead of `private, max-age`.

The queue may come out shorter than 50: no more tracks are requested
from the provider to make up for it.

Limits of the played filter: it compares the exact `track_id`, the same
id the queue returns and the client records. A music video of the queue
has no album and is not recorded as a play, so it is never left out as
played; and the same song heard under another id (for example the video
id from an album's own list) is not left out either.

The cache keeps the raw queue, shared between users; the filter runs
after it, per caller, so two users on the same cached queue get different
lists. For that reason the response carries `Cache-Control: private,
max-age=<seconds left>` and not `no-cache`: the front pins the
suggestions per source, and with `no-cache` it could ask for them again
in the middle of a source and the list would change (what front #84
fixed). A client that keeps the response for N seconds will not see a
play recorded in between, nor a track blocked in between.

## GET /tracks/{track_id}/lyrics

Looks up the lyrics of a track. Authenticated: requires a Supabase JWT
like the rest of the API.

| Case | Status | Body |
|---|---|---|
| Track found, lyrics available | 200 | `ok: true`, `data.lyrics` populated |
| Track found, provider has no lyrics tab for it | 200 | `ok: true`, `data.lyrics: null` |
| Track found, provider has a lyrics tab but returns no content | 200 | `ok: true`, `data.lyrics: null` |
| No `track_id` matches on the external provider | 404 | `ok: false`, `reason: "track_not_found"` |
| Missing or invalid token | 401 | `ok: false`, `reason: "unauthorized"` |
| The external provider failed, including a response whose layout could not be parsed | 502 | `ok: false`, `reason: "upstream_error"` |
| The external provider timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |
| `GET /tracks//lyrics` with no id | 404 | `ok: false`, `reason: "not_found"` — no route matches |

`data.lyrics: null` is **never** a 404: it is the expected shape for a
track that has no lyrics on the provider (most commonly an
instrumental). The 404 `track_not_found` above is reserved for a
`track_id` that does not exist at all.

`data.lyrics` shape, when not `null`:

- `has_timestamps`: the only field the client needs to branch on.
- `source`: nullable, the provider's attribution string.
- `lines`: a list of `{text, start_ms, end_ms}`. When `has_timestamps`
  is `false`, `start_ms` and `end_ms` are `null` **explicitly on every
  line, never absent**. When `has_timestamps` is `true`, both are
  present and in milliseconds.

## GET /tracks/{track_id}/related

Looks up content related to a track and returns it split into songs,
artists and albums. Authenticated: requires a Supabase JWT like the
rest of the API.

| Case | Status | Body |
|---|---|---|
| Track found, related content available | 200 | `ok: true`, `data` with `songs`, `artists`, `albums` |
| Track found, provider has no related tab for it | 200 | `ok: true`, all three lists `[]` |
| Track found, related tab has no item that survives the song filter (including the [track artists rule](conventions.md#track-artists)) | 200 | `ok: true`, `data.songs: []`, the other two populated as usual |
| No `track_id` matches on the external provider | 404 | `ok: false`, `reason: "track_not_found"` |
| Missing or invalid token | 401 | `ok: false`, `reason: "unauthorized"` |
| The external provider failed, including a response whose layout could not be parsed | 502 | `ok: false`, `reason: "upstream_error"` |
| The external provider timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |
| `GET /tracks//related` with no id | 404 | `ok: false`, `reason: "not_found"` — no route matches |

Only items whose `videoType` is `MUSIC_VIDEO_TYPE_ATV` enter
`data.songs`; this is the same rule already applied everywhere else in
this system. A song that does not meet the
[track artists rule](conventions.md#track-artists) is left out of
`data.songs` and a warning with the reason is logged. Sections are identified by the **shape of their items**
(the discriminating key — `videoId`, `audioPlaylistId` or
`subscribers` — tested by presence, not by truth), **never by title**
(the provider localizes it) **and never by order** (the provider
changes it without notice). Recommended playlists, the artist's
biography section and any non-ATV item are excluded from the
response.

`videoType` is only ever set by the branch of the provider's parser
that produces the shape this endpoint reads (`parse_song_flat`); a
song item that reached the response through the other song-parsing
branch would carry no `videoType` and would not enter `data.songs`.
This is conservative and correct — only confirmed ATV items enter —
but worth knowing if `data.songs` ever looks shorter than expected.

A song recorded as unplayable (see
[Unplayable tracks](errors.md#unplayable-tracks)) is left out of `data.songs`,
after the server cache (which keeps the raw songs), so a new block shows
without waiting for the TTL; a client that already holds the response sees it
when its `max-age` ends. `data.songs` can come out empty (200). If reading the blocked
tracks fails, the songs are returned unfiltered with the same status and
`Cache-Control: no-store` instead of the `max-age`, so no client or proxy keeps
the unfiltered list; the server cache is not touched and keeps the raw result
with its TTL.
`data.artists` and `data.albums` are not filtered. See
`docs/adr/031-unplayable-tracks-are-global-and-hidden-after-the-cache.md`.

`data.songs` **can include alternate official versions of the same
track** (remasters, live versions, official instrumentals): these are
not duplicates, they enter because they are ATV, which is the explicit
filter this endpoint applies.

## GET /tracks/{track_id}/credits

Looks up who performed, wrote, produced and provided the music metadata
for a track. Authenticated: requires a Supabase JWT like the rest of
the API.

| Case | Status | Body |
|---|---|---|
| Track found, credits available | 200 | `ok: true`, `data` with the typed sections the provider sent plus `other_sections` |
| Track found, provider has no credits for it, or the credits page layout could not be navigated on a track the ADR 003 probe confirms exists (the two are indistinguishable by design, see ADR 004) | 200 | `ok: true`, `data.performed_by`, `data.written_by`, `data.produced_by`, `data.music_metadata_provided_by` all `null`, `data.other_sections: []` |
| No `track_id` matches on the external provider | 404 | `ok: false`, `reason: "track_not_found"` |
| Missing or invalid token | 401 | `ok: false`, `reason: "unauthorized"` |
| The external provider returned an HTTP error, or a 200 body that could not be parsed at all (`ValueError`) | 502 | `ok: false`, `reason: "upstream_error"` |
| The external provider timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |
| `GET /tracks//credits` with no id | 404 | `ok: false`, `reason: "not_found"` — no route matches |

Unlike `/upnext`, `/lyrics` and `/related`, `/credits` does not go
through `get_watch_playlist`: it builds the provider's browse id
directly as the literal prefix `MPTC` followed by `track_id`, with no
call to `get_album` and no query against our own database. This only
resolves to the right page when `track_id` is the id of the **audio
track**, not the id of a music video of the same song, and the
provider's own validation of the browse id does not enforce that: it
only checks for the `MPTC` prefix, which `"MPTC" + track_id` always
has regardless of what `track_id` actually points to.

Not every source of `track_id` in this system guarantees the audio-id
condition. `search(filter="songs")` (measured 20/20 ATV), `data.songs`
from `/related` (filtered explicitly on
`videoType == "MUSIC_VIDEO_TYPE_ATV"`, see above), and
`data.tracks[].track_id` from `/album/{album_id}` do, only when the
album has an audio playlist id and every track is available: `/album` applies no `videoType` filter
either, but it takes its ids from the album's audio playlist, a source
where the condition holds from the provider's side (measured: 389 of 389
sampled items were audio-track ids); otherwise it serves the album's own
track list, where ids can be music-video ids — see `docs/api/album.md`.
That branch of `/album` (an album with at least one unavailable track,
or with no audio playlist id) is a third unfiltered source, alongside `data.tracks` from `/upnext` and
`data.songs` from `/artist/{artist_id}`, which apply no `videoType`
filter at all. Calling `/credits` with a `track_id` sourced from one of
those unfiltered places builds a browse id that points at a
different page: navigation fails and the response is a 200 with the
four typed sections `null` and `other_sections: []`, exactly like a
track that genuinely has no credits — never a 5xx and never a 404. See
`docs/adr/004-missing-credits-dialog-is-an-expected-empty.md` for the
full limit.

A `data` with the four typed sections `null` and `other_sections: []`
is a 200, **never** a 404 and never a 502: it means the provider did
not deliver a navigable credits dialog for this track. See
`docs/adr/004-missing-credits-dialog-is-an-expected-empty.md`: this
shape does not distinguish a track that genuinely has no credits from
one whose credits page layout could not be navigated, the same
"expected empty, not a swallowed failure" rule the rest of this file
applies.
`localized_title` comes localized by the provider and is for display
only, never for the client to branch on. A section the provider sends
that is not one of the four recognized ones is not discarded: it lands
in `data.other_sections`. `/credits` makes a **single** call to the
provider on the happy path — unlike `/lyrics` and `/related`, which
each make two — and only makes a second call, to the same probe ADR
003 already uses, on the failure/empty path. See
`docs/adr/004-missing-credits-dialog-is-an-expected-empty.md` for why
a navigation failure on this endpoint becomes a 200 with empty credits
instead of always being a 502.

## Common to all four

A successful response from any of the four may be served from a
server-side Redis cache and be stale relative to the external provider
by up to its own operation's TTL: **6 hours** on `/upnext`, **24 hours**
on `/lyrics`, **12 hours** on `/related`, **24 hours** on `/credits`. The
cache never changes any response's shape, status or reason, and a Redis
failure is invisible to the client: each endpoint responds with the same
body, status and reason as it would with no cache at all. See
`docs/adr/005-provider-cache-lives-in-the-services.md` for why `/upnext`
carries a shorter TTL than the other three, and for the full list of
cached provider operations.

The successful response carries `Cache-Control: max-age=<seconds left>`
(`private, max-age=<seconds left>` on `/upnext`, whose body depends on the
caller), at most the operation's own TTL (the one above); see
[Caching headers](conventions.md#caching-headers). On `/related` it is
`min(N, IMAGE_COLOR_PENDING_MAX_AGE)` while an image color is pending (see
[Color](conventions.md#color)); `/upnext` keeps its `private, max-age`. When reading the blocked tracks fails (see [Unplayable tracks](errors.md#unplayable-tracks)) `/upnext` and `/related` go out as `no-store`. A `404 track_not_found` carries `no-store`.

See `docs/adr/003-nonexistent-track-id-maps-to-track-not-found.md` for
why a nonexistent `track_id` on `/tracks/*` responds 404, unlike
`/album/{album_id}` and `/artist/{artist_id}`
(`docs/adr/002-nonexistent-album-id-maps-to-upstream-error.md`): here
the provider exposes the distinction in a separate, structured field
(`get_song(track_id).playabilityStatus.status`), which those two
domains do not have an equivalent of.

A track that exists but cannot currently be played (`UNPLAYABLE`: a
livestream no longer available, a video still processing) responds
**200 normally**, not 404. A reason of its own for "exists but is not
playable" belongs to the audio/streaming domain and does not exist
today.

None of `data.tracks`, `data.lyrics.lines`, `data.songs`,
`data.artists`, `data.albums` or `data.other_sections` is wrapped in
the `Paginated[T]` envelope, with the same reasoning
`docs/api/search.md`, `docs/api/album.md` and `docs/api/artists.md`
document: each is the whole payload the provider's single response
carries for this track, not a growable collection of our own, and
there is no cursor to emit over it.

An empty list or a `lyrics: null` means the provider has nothing of
that kind for this track — it is never an error being swallowed. Any
real failure to reach or parse the provider's response on `/upnext`,
`/lyrics` and `/related` is always 502 or 504, and so is a failure to read
the caller's plays or the source from the database on `/upnext`.

The four `null` typed credit sections with `other_sections: []` on
`/credits` are the one exception to that last sentence: on a track the
ADR 003 probe confirms exists, a navigation failure while parsing the
credits dialog is reported as this same 200 empty, not a 502. See
`docs/adr/004-missing-credits-dialog-is-an-expected-empty.md`.

`data.tracks[].duration_seconds` (on `/upnext`) and
`data.songs[].duration_seconds` (on `/related`) are both nullable. On
`/upnext` the value comes from the provider's numeric field when
present, and otherwise from parsing its text duration (`"3:07"`); a
value that cannot be parsed returns `null` rather than an error.

`/lyrics` and `/related` each make **two** chained calls to the
provider by design: the browse id for the second call comes out of the
first (the watch playlist). `/credits` makes a single call, building
its own browse id instead of getting it from a chained call. None of
the four routes makes a call per item.

Fields:

- `/upnext` `data`: `tracks`, each element `track_id`, `title`,
  `artists` (the [track artists rule](conventions.md#track-artists):
  never empty, first artist with an `id`, others may have `id: null`),
  `album` (nullable), `album_id` (nullable),
  `duration_seconds` (nullable), `thumbnail_url` (nullable; 544 x 544,
  smart crop; see [Image size](conventions.md#image-size)), `image` (nullable;
  the 192 / 600 / 1320 tiers, see [Image tiers](conventions.md#image-tiers)).
- `/lyrics` `data`: `lyrics` (nullable), an object with
  `has_timestamps`, `source` (nullable), `lines` (each element `text`,
  `start_ms` nullable, `end_ms` nullable).
- `/related` `data`: `songs` (same shape as `/upnext` tracks),
  `artists` (each element `id`, `name`, `thumbnail_url` nullable; 544 x
  544, smart crop; `image` nullable, the tiers, see [Image tiers](conventions.md#image-tiers)),
  `albums` (each element `id`, `title`, `artists`, `year` nullable,
  `audio_playlist_id` nullable, `thumbnail_url` nullable, 544 x 544 with
  smart crop, and `image`, the tiers, see [Image tiers](conventions.md#image-tiers) — the same
  `AlbumRef` shape `docs/api/album.md` documents).
- `/credits` `data`: `performed_by`, `written_by`, `produced_by`,
  `music_metadata_provided_by` (each nullable, an object with
  `localized_title` and `names`), `other_sections` (a list of the same
  object shape, never `null`).

## Image color

`GET /tracks/{track_id}/upnext` and `GET /tracks/{track_id}/related` carry `color` in each image: a lowercase `"#rrggbb"` or `null`. `color` is in the `image` of every track, artist and album in the response.
It is `null` until the server has computed it (the first time it sees the
picture), and a later request carries it; the computation happens after the
response is sent, so it never delays it. The color is adjusted to the dark
theme. See [Image tiers](conventions.md#image-tiers) and
[Color](conventions.md#color).

Reading the stored image colors never fails the request: on a database
failure `color` is `null` and the status and the rest of the body are the
same as without the failure.
