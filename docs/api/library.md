## GET /library

Lists the authenticated user's unified library — a fixed "liked songs"
entry, the user's own playlists, and their saved albums, playlists and artists — in
one cursor-paginated list. See the Pagination section of
`conventions.md` for the shared `limit`/`cursor` query params and the
`data.items`/`data.page` shape; this endpoint departs from that section
in one way, noted below.

| Case | Status | Body |
|---|---|---|
| Library has entries | 200 | `ok: true`, `data.items`, `data.page` |
| Library is empty | 200 | `ok: true`, `data.items: [<liked entry>]`, `data.page.has_more: false`, `data.page.next_cursor: null`, `data.page.total: 0` |
| Invalid `limit` | 422 | `ok: false`, `reason: "invalid_request"` |
| Filtered by `kind`, nothing of that kind | 200 | `ok: true`, `data.items: []`, `data.page.has_more: false`, `data.page.next_cursor: null`, `data.page.total: 0` |
| Invalid `kind` (not `album`/`playlist`/`artist`, empty, or repeated) | 422 | `ok: false`, `reason: "invalid_request"` |
| Invalid or expired `cursor` | 422 | `ok: false`, `reason: "invalid_cursor"` |
| `cursor` emitted under another `kind` filter, or without one | 422 | `ok: false`, `reason: "invalid_cursor"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| Database failed | 502 | `ok: false`, `reason: "upstream_error"` |
| Database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

The optional query param `kind` (`album`, `playlist` or `artist`) narrows
the list to that kind; without it, all of them come back, artists mixed in
by date. `kind=playlist` includes the user's own playlists (`source:
"user"`) and the saved ones. With a `kind` the fixed "liked songs" entry
does not appear, not even with `kind=playlist`, so a filtered list with
nothing in it is the general empty shape (`data.items: []`,
`data.page.total: 0`), not the exception described below. The filter means "the items of this
kind stored in the library": the liked entry is virtual, not a row of
`library_items`, and a filtered page is meant to feed one section of the
client (for example Artists). A client that wants "liked songs" in its
Playlists section adds the entry itself. Decided in #219. `data.page.total`
counts only that kind. It takes a single value: an empty or repeated `kind`
is 422. The `cursor` is tied to the filter it was emitted under: used with
another `kind`, or with none, it is 422 `invalid_cursor`, and the other way
round. A `cursor` emitted without a filter before #219 stays valid without
one.

Order is fixed: newest entry first, by the entry's own date
(`playlists.created_at` for an own playlist, `library_items.added_at`
for a saved item), mixed across both sources — an own playlist can sit
between two saved items, or the other way around.

The first page (no cursor) always starts with a fixed entry:

    {"kind": "playlist", "id": "liked", "title": "liked",
     "thumbnail_url": null, "subtitle": null, "source": "liked",
     "thumbnail_urls": [], "cover": null, "image": null, "mosaic": []}

It is the same "liked songs" playlist `GET /playlists/liked` opens, it
always exists — even with zero likes and an otherwise empty library —
and it does not count against `limit` or `data.page.total`: the first
page can carry up to `limit + 1` items (the fixed entry plus up to
`limit` rows from the rest of the library), and `data.page.total` counts
only the user's own playlists plus their saved items, never the fixed
entry. It never appears on a page reached through `cursor`. An empty
`cursor` (`?cursor=`) is the absent cursor, as on every paginated
endpoint: it gets the first page, fixed entry included. Because of it,
an empty library is not `data.items: []` as the Pagination section
of `conventions.md` describes for every other endpoint — it is
`data.items: [<the fixed entry above>]`.

Each entry has `kind` (`"album"`, `"playlist"` or `"artist"`), `id`, `title`,
`thumbnail_url`, `subtitle`, `source` and `thumbnail_urls`. `kind`, `id`
and `title` are never null; `thumbnail_url` and `subtitle` can be.
`thumbnail_urls` is always present and never null. Next to them, `image`
(nullable, `null` when `thumbnail_url` is) and `mosaic` (the same length and
order as `thumbnail_urls`, `[]` when it is) carry the 192 / 600 / 1320 tiers,
see [Image tiers](conventions.md#image-tiers). `cover` is always present:
`{"family": ..., "hue": ...}` (the same shape as on `POST /playlists`) on an
own playlist made by an AI, and `null` on everything else (an own user
playlist, a saved item, the fixed entry). Its source is the playlist's own
`source` (`"ai"`), which is not the entry's `source` below: the entry's
`source` keeps saying own versus saved, and an AI playlist is `"user"` here
like any other own playlist. `source` says where
the entry came from and, together with `id`, where it opens:

| `source` | Opens at | `id` is | `thumbnail_urls` |
|---|---|---|---|
| `liked` | `GET /playlists/liked` | always `"liked"` | always `[]` |
| `user` | `GET /playlists/{id}` | the playlist's own uuid | up to 4 URLs of the mosaic; `[]` if the playlist is empty or its first 4 tracks have no thumbnail |
| `genre`, `replay`, `presenting`, `external` | same as before this change | the saved item's external id | always `[]` |

Entries with `source: "genre"` carry no mosaic on purpose: it is not
verified that their `id` is always a uuid of `genre_playlists`, and an id
that is not one would make the RPC fail and take down the whole
`GET /library` with a 502. Decided in #160; a follow-up is possible.

`[]` does not tell "own playlist without covers" apart from "entry that
never has a mosaic": the client decides by `source`. Albums and artists
are always `[]` too. A saved artist has `source: "external"` and a
`subtitle` of `null`: the client does not send `artist` for an artist.

`thumbnail_url` for an own playlist (`source: "user"`) is the thumbnail
of the first track, in playlist order, that has one; `null` if the
playlist is empty or no track in it has a thumbnail. Every `thumbnail_url`
and every element of `thumbnail_urls` is returned at 544 x 544 with smart
crop, see [Image size](conventions.md#image-size). `subtitle` is the
artist for a saved album (also with `source: "genre"`), the creator for a
saved playlist except `source: "genre"`, and always `"Beatly"` for a saved
playlist with `source: "genre"`: a fixed value set by the backend, not a
stored one. Whatever was saved in `artist` through `POST /library` is
ignored for those, and the client can show `"Beatly"` as is. It is always
`null` for an own playlist and for the fixed entry — both are the
caller's own, the same reasoning that already keeps liked songs without
one. Before #164 a saved genre playlist carried its stored `artist`,
usually `null`. No internal row id is exposed.

`thumbnail_url` and `thumbnail_urls` use different criteria:
`thumbnail_url` is the first track with an image in the whole playlist,
while `thumbnail_urls` takes the first 4 tracks and drops the ones
without an image afterwards. An own playlist can therefore have a
`thumbnail_url` and `thumbnail_urls: []`. Known, see `035`.

An own playlist is never a saved item: there is nothing to save about
your own, so this endpoint assumes `POST /library` never receives one
and does not deduplicate the two branches of the view against each
other. A playlist saved that way would appear twice, once as `source:
"user"` and once as a saved item. Decided in #153, not an oversight.

**Breaking change:** `data` used to be `{"items": [...]}` and an empty
result used to be `ok: false, reason: "no_library_items"`. Both are gone:
an empty result is now a normal empty first page (`ok: true`), per the
Pagination section of `conventions.md`. `no_library_items` is deprecated
and no longer returned by this endpoint.

**Breaking change (#153):** this endpoint now unifies own playlists and
the fixed "liked songs" entry into what used to be only saved
albums/playlists, with effects on every part of the response:

- Item shape: an item was `kind`, `external_id`, `title`,
  `thumbnail_url`, `artist`, `artist_id`, `album_id`, `album_name`,
  `source`, `added_at`, `updated_at`. It is now `kind`, `id`, `title`,
  `thumbnail_url`, `subtitle`, `source`. `external_id`, `artist`,
  `artist_id`, `album_id`, `album_name`, `added_at` and `updated_at` are
  gone; `id` and `subtitle` are new. `source` gains two new values,
  `"liked"` and `"user"`. A `thumbnail_url` that used to come back as
  `""` for a saved item now comes back `null`.
- `sort` and `order` query params are gone. A client that still sends
  them gets the fixed order above instead of a 422: FastAPI ignores
  unknown query params by default, so neither is rejected anymore.
- A `cursor` emitted under the removed `sort=title` or `order=asc` is
  now 422 `invalid_cursor` — that ordering no longer exists. A `cursor`
  emitted under the previous default (`added_at` descending) still
  decodes, because the sort key's tag did not change, and continues
  from the same position over the unified list — but that continuation
  never includes the fixed entry or any own playlist newer than the
  cursor's position, because neither existed in the list it was
  originally paginating over. A client that wants to see the whole
  library goes back to the first page instead.
- The fixed "liked songs" entry, described above.
- The empty-library body, described above (`data.items: [<liked
  entry>]`, not `[]`).

## POST /library

Adds an item to the authenticated user's library. Idempotent: adding
an item that already exists (same user, `kind`, `external_id`) updates
its stored metadata in place rather than returning a conflict.

| Case | Status | Body |
|---|---|---|
| Item added or updated | 200 | `ok: true`, `data` |
| Invalid input | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| Database failed | 502 | `ok: false`, `reason: "upstream_error"` |
| Database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

Required fields: `kind` (`album`, `playlist` or `artist`), `external_id`,
`title`, `source`. Optional: `thumbnail_url`, `artist`, `artist_id`,
`album_id`, `album_name`. `added_at`/`updated_at` are server-managed
and cannot be set by the client. The item is always scoped to the
caller's user id from the auth token — there is no `user_id` field to
set, and any `user_id` sent in the body is ignored.

To save an artist, send `kind: "artist"`, `title` (the artist's name),
`thumbnail_url` (the photo, in any size that `GET /artist/{id}` or
`GET /search` give: it comes back at 544 with tiers) and `source:
"external"`. The album and artist optionals (`artist`, `artist_id`,
`album_id`, `album_name`) are not sent for an artist. The server validates
none of this beyond the types: not the `source`, not the format of
`external_id`, and it does not reject those optionals if they arrive.

`source` is one of `genre`, `replay`, `presenting` or `external` (the same
values as in the table of `GET /library`); any other value is 422
`invalid_request` before reaching the database. An optional field omitted or
sent as `null` is stored empty and comes back as `null`, in this response and
in `GET /library`.

In a re-POST, each optional sent with a value replaces the stored one, and
one omitted or `null` leaves the stored one as it was: this endpoint does not
clear a field. `title` and `source` are always replaced (they are required).

The `thumbnail_url` in the response is returned at 544 x 544 with smart
crop, like in `GET /library` (see
[Image size](conventions.md#image-size)); the database keeps the URL as
the client sent it. An empty `thumbnail_url` comes back `null`, never `""`.
The response also carries `image` (nullable), the tiers of that picture, see
[Image tiers](conventions.md#image-tiers); it is never stored.

## GET /library/{kind}/{external_id}

Says whether an item is saved in the authenticated user's library, for the
save button on the album, genre playlist and artist screens.

| Case | Status | Body |
|---|---|---|
| Item saved | 200 | `ok: true`, `data.saved: true` |
| Item not saved | 200 | `ok: true`, `data.saved: false` |
| Invalid `kind` | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| Database failed | 502 | `ok: false`, `reason: "upstream_error"` |
| Database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

`kind` must be `album`, `playlist` or `artist`; any other value is rejected before
the database is queried, as in `DELETE`. An item that is not saved is a 200
with `saved: false`, never a 404.

The read is scoped to the user id from the token: an item saved by another
user reads `false`. An own playlist or `liked` always reads `false` because
they are never saved (#153); they are not validated separately.

This state is not part of `GET /album/{album_id}` on purpose: that response
is cached on the server with a shared `max-age`, and a per-user field would
leak one user's state to another.

## DELETE /library/{kind}/{external_id}

Removes an item from the authenticated user's library.

| Case | Status | Body |
|---|---|---|
| Item removed | 200 | `ok: true` |
| Item does not exist | 404 | `ok: false`, `reason: "library_item_not_found"` |
| Invalid `kind` | 422 | `ok: false`, `reason: "invalid_request"` |
| Not authenticated | 401 | `ok: false`, `reason: "unauthorized"` |
| Database failed | 502 | `ok: false`, `reason: "upstream_error"` |
| Database timed out | 504 | `ok: false`, `reason: "upstream_timeout"` |

`kind` must be `album`, `playlist` or `artist`; any other value is rejected
before the database is queried. Removal is scoped to the caller's user
id, so a user can only remove items from their own library.

## Database access

Every query on this page runs on `get_user_db` (`core/auth.py`): the
caller's own JWT, not the service-role client.

`GET /library` reads `public.library_entries` (`035`), a view created
with `security_invoker = true` so that RLS on `playlists`,
`library_items`, `playlist_tracks` and `tracks` applies as the caller,
not as the view's owner. For the `library_items` side this is a real
second barrier behind the explicit `.eq("user_id", ...)` filter already
in `services/library_service.py`. For the `playlists` side it is not:
Supabase RLS on `playlists` also allows any *public* playlist regardless
of owner, so the `.eq("user_id", ...)` filter is what limits that branch
to the caller's own playlists — RLS alone would also let public
playlists from other users through.

`GET /library` also calls the RPC `get_user_playlist_thumbnails`, once
per page, with the caller's client and only the ids of the `source:
"user"` rows.

`POST /library`, `GET /library/{kind}/{external_id}` and
`DELETE /library/{kind}/{external_id}` query `library_items` directly,
with Supabase RLS as a second barrier behind the explicit
`.eq("user_id", ...)` filters in `services/library_service.py` — neither
replaces the other.

## Image color

`GET /library` and `POST /library` carry `color` in each image: a lowercase `"#rrggbb"` or `null`. `color` is in every `image` and in every element of `mosaic`.
It is `null` until the server has computed it (the first time it sees the
picture), and a later request carries it; the computation happens after the
response is sent, so it never delays it. The color is adjusted to the dark
theme. See [Image tiers](conventions.md#image-tiers) and
[Color](conventions.md#color).

Reading the stored image colors never fails the request: on a database
failure `color` is `null` and the status and the rest of the body are the
same as without the failure.
