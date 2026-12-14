# test/routes/test_library.py
#
# Tests for the library endpoints.
#
# Tested:
# - GET /library returns the user's unified library (own playlists and
#   saved items), cursor-paginated: data.items + data.page
# - The first page (no cursor) always starts with a fixed "liked songs"
#   entry, the same id/title as GET /playlists/liked; it never counts
#   against limit or total and never appears on a cursored page
# - A single fixed order over library_entries: added_at desc, row_id as
#   the tiebreaker, mixing own playlists and saved items
# - has_more/next_cursor derive from the limit+1 probe row, and total is
#   present (exact) only on the first page, null on a cursored one --
#   neither counts the fixed entry
# - Returns 200 ok:true with items == [liked entry] on an empty first
#   page -- not items: [] and not "no_library_items"
# - sort and order query params are ignored: an unknown value no longer
#   answers 422, and a valid-looking one does not change the order
# - An empty cursor (?cursor=) is the absent cursor: first page, with the
#   liked entry
# - A cursor with the pre-discriminator shape ({"k", "i"}) is 422
#   invalid_cursor, not a 500
# - A cursor emitted under a sort key this endpoint no longer has
#   (title) is 422 invalid_cursor
# - A garbage cursor is 422 invalid_cursor without reaching the database
# - Returns 422 invalid_request when limit is outside 1..100, without
#   reaching the database
# - Every list query is scoped to the authenticated user's id
# - Returns 502/504 when the list query fails or times out
# - Every entry carries thumbnail_urls, never null: only source "user"
#   playlists get their mosaic, from one get_user_playlist_thumbnails call
#   per page with just their ids; every other entry (and liked) is []
#   with no RPC, and an empty page or one without own playlists makes no
#   RPC call
# - A failure, timeout or malformed row from the thumbnails RPC is
#   502/504, never thumbnail_urls: []
# - Each view row maps to its LibraryEntry shape by kind/source: own
#   playlist (source "user", no subtitle), saved album (subtitle =
#   artist), saved playlist (subtitle = creator), saved genre playlist
#   (subtitle always "Beatly", even over a stored artist; a genre album
#   keeps its artist); row_id, user_id and
#   added_at never leak into a response item
# - A row that cannot build a LibraryEntry (e.g. a null title) is 502
#   upstream_error, never a null field in the response
# - POST /library adds an item via upsert, keyed on
#   (user_id, kind, external_id)
# - image / mosaic carry the 192 / 600 / 1320 tiers next to thumbnail_url /
#   thumbnail_urls on GET /library and POST /library (image null when there
#   is no thumbnail, mosaic [] when there is no mosaic), and POST /library
#   stores no image
# - POST /library returns thumbnail_url at 544 with smart crop and
#   stores it as the client sent it
# - Re-adding an existing item succeeds (upsert), not a 409 conflict
# - Returns 422 invalid_request when a required field is missing or kind
#   is not album/playlist/artist (exact match), without reaching the
#   database
# - A user_id in the request body is never forwarded to the database;
#   only the authenticated user's id is used
# - Returns 502/504 when the add query fails or times out
# - Returns 502 when the upsert returns no row
# - POST /library leaves null and omitted optional fields out of the
#   upsert, so the column default applies
# - POST /library returns null for the optional fields stored as ''
# - A row missing an optional column is 502 upstream_error
# - source is validated against the four values of
#   library_items_source_check: any other is 422 invalid_request without
#   reaching the database
# - A re-POST that omits an optional keeps the stored value: integration
#   only (test/integration/)
# - GET /library/{kind}/{external_id} answers saved true for a matching
#   item and saved false when no row matches (200, never 404)
# - The saved-state query is scoped to the token's user id, kind and
#   external_id
# - Returns 422 invalid_request on the saved-state route when kind is not
#   album/playlist/artist, without reaching the database
# - Returns 502/504 when the saved-state query fails or times out, and
#   401 when unauthenticated
# - The saved-state 200 sends private, no-cache
# - DELETE /library/{kind}/{external_id} removes a matching item
# - Returns 404 library_item_not_found when no item matches
# - Every delete query is scoped to the authenticated user's id
# - Returns 422 invalid_request when kind is not album/playlist/artist,
#   without reaching the database
# - Returns 502/504 when the delete query fails or times out
# - An unauthenticated request returns 401 unauthorized
# - Cache-Control: a 200 (also an empty first page) sends private,
#   no-cache and a 401 sends no-store
# - Thumbnails at 544 x 544 with smart crop, rewritten when read, on the
#   thumbnail_url of every entry with one and on the mosaic of own
#   playlists; the liked entry keeps thumbnail_url: null
# - Its Cache-Control is shortened to image_color_pending_max_age only while a
#   color is pending or the color read failed (ColorChecks.shortens_cache_control)
# - kind "artist" (#219): a saved artist maps to its LibraryEntry (no
#   subtitle, no mosaic, 544 smart crop, tiers), POST /library accepts it
#   (544 thumbnail, tiers, null image without a photo, idempotent upsert),
#   and the saved-state and delete routes take it in the path
# - GET /library?kind= narrows the list to one kind: no liked entry, total
#   counts only that kind, an empty page is the general empty shape; an
#   invalid, empty or repeated value is 422 invalid_request; the cursor is
#   tied to the filter (another filter, or none, is 422 invalid_cursor);
#   a cursor issued before the filter existed still decodes without it
# - 401 on POST, DELETE and the filtered list without a token
#
# What is covered:
# - Happy path with the fixed entry, pagination continuation and end of
#   collection, expected empty state, invalid input, upstream failure,
#   upstream timeout, user scoping, unauthenticated access, column
#   mapping by source
#
# Database access is overridden through get_user_db (core/auth.py).
#
# Run with: pytest test/routes/test_library.py -v
#
# SEE: routes/library.py, services/library_service.py,
# services/playlist_service.py, core/pagination.py,
# db/migrations/035_library_entries_view.sql

import base64
import json
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from app import app
from core.auth import get_current_user_id, get_user_db
from core.exceptions import InvalidRequest
from core.pagination import (
    SortKey,
    ValueType,
    decode_cursor,
    encode_cursor,
    keyset_filter,
)

client = TestClient(app, raise_server_exceptions=False)

_USER_ID = "11111111-1111-1111-1111-111111111111"

# Mirrors the sort key declared in services/library_service.py, used only
# to build and decode cursors for these tests -- never imported from the
# service, so the tests fail if the two drift apart.
_ENTRIES_SORT = SortKey(
    "added_at", ValueType.TIMESTAMP, id_column="row_id", id_type=ValueType.UUID
)

_ROW_ID_OWN = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_ROW_ID_ALBUM = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_ROW_ID_PLAYLIST = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_ROW_ID_ARTIST = "99999999-9999-9999-9999-999999999999"

_ID_ZETA = "cccccccc-cccc-cccc-cccc-cccccccccccc"

# A row from the playlists branch of the view: no subtitle ever, thumbnail
# derived by the view itself (not something this service computes).
_VIEW_OWN_PLAYLIST = {
    "row_id": _ROW_ID_OWN,
    "kind": "playlist",
    "source": "user",
    "id": _ROW_ID_OWN,
    "title": "My Mix",
    "thumbnail_url": None,
    "subtitle": None,
    "added_at": "2026-01-03T00:00:00Z",
}

# A row from the library_items branch: a saved album, subtitle is the
# artist.
_VIEW_SAVED_ALBUM = {
    "row_id": _ROW_ID_ALBUM,
    "kind": "album",
    "source": "spotify",
    "id": "album-1",
    "title": "Zeta Album",
    "thumbnail_url": "https://example.com/zeta.png",
    "subtitle": "Some Artist",
    "added_at": "2026-01-02T00:00:00Z",
}

# A row from the library_items branch: a saved playlist, subtitle is the
# creator.
_VIEW_SAVED_PLAYLIST = {
    "row_id": _ROW_ID_PLAYLIST,
    "kind": "playlist",
    "source": "external",
    "id": "playlist-ext-1",
    "title": "Friends Mix",
    "thumbnail_url": "https://example.com/friends.png",
    "subtitle": "Some Creator",
    "added_at": "2026-01-01T00:00:00Z",
}

# A saved artist: kind "artist", source "external", no subtitle (the client
# does not send `artist`), photo in a size the client saves.
_VIEW_SAVED_ARTIST = {
    "row_id": _ROW_ID_ARTIST,
    "kind": "artist",
    "source": "external",
    "id": "artist-ext-1",
    "title": "Some Singer",
    "thumbnail_url": "https://lh3.googleusercontent.com/abc=w1200-h1200-p-l90-rj",
    "subtitle": None,
    "added_at": "2026-01-01T18:00:00Z",
}

_ROW_ARTIST = {
    "id": "99999999-9999-9999-9999-999999999999",
    "kind": "artist",
    "external_id": "artist-ext-1",
    "title": "Some Singer",
    "thumbnail_url": "https://lh3.googleusercontent.com/abc=w1200-h1200-p-l90-rj",
    "artist": None,
    "artist_id": None,
    "album_id": None,
    "album_name": None,
    "source": "external",
    "added_at": "2026-01-01T18:00:00Z",
    "updated_at": "2026-01-01T18:00:00Z",
}

_ROW_ZETA = {
    "id": _ID_ZETA,
    "kind": "album",
    "external_id": "a1",
    "title": "Zeta Album",
    "thumbnail_url": "https://example.com/zeta.png",
    "artist": "Some Artist",
    "artist_id": "artist-1",
    "album_id": "album-1",
    "album_name": "Zeta Album",
    "source": "spotify",
    "added_at": "2026-01-02T00:00:00Z",
    "updated_at": "2026-01-02T00:00:00Z",
}

_ADD_BODY = {
    "kind": "album",
    "external_id": "a1",
    "title": "Zeta Album",
    "source": "external",
    "thumbnail_url": "https://example.com/zeta.png",
    "artist": "Some Artist",
    "artist_id": "artist-1",
    "album_id": "album-1",
    "album_name": "Zeta Album",
}

_LIKED_ENTRY = {
    "kind": "playlist",
    "id": "liked",
    "title": "liked",
    "thumbnail_url": None,
    "subtitle": None,
    "source": "liked",
    "thumbnail_urls": [],
    "cover": None,
    "image": None,
    "mosaic": [],
}

_ROW_ID_GENRE = "dddddddd-dddd-dddd-dddd-dddddddddddd"

# A saved genre playlist: its id is not verified as a playlists.id, so it
# must never reach the user RPC.
_VIEW_GENRE_PLAYLIST = {
    "row_id": _ROW_ID_GENRE,
    "kind": "playlist",
    "source": "genre",
    "id": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
    "title": "Genre Mix",
    "thumbnail_url": "https://example.com/genre.png",
    "subtitle": None,
    "added_at": "2026-01-01T12:00:00Z",
}

# Literal on purpose, not imported from the service: the tests fail if the
# two drift apart.
_BEATLY = "Beatly"

_MOSAIC = [f"https://example.com/m{i}.png" for i in range(1, 5)]


def _same_in_every_tier(url):
    # The fixture URLs carry no size suffix, so the three tiers are the URL.
    return {"small": url, "medium": url, "large": url, "color": None}


def _image(url):
    # image is null for a null or empty thumbnail_url.
    return _same_in_every_tier(url) if url else None


def _entry(row: dict, urls=()) -> dict:
    # A view row as it looks once it crosses into data.items: row_id and
    # added_at never leave the service, they only exist to drive the
    # cursor. thumbnail_urls is always present (#160).
    entry = {
        key: value
        for key, value in row.items()
        if key not in ("row_id", "added_at", "cover_family", "cover_hue")
    }
    family = row.get("cover_family")
    cover = None if family is None else {"family": family, "hue": row["cover_hue"]}
    return {
        **entry,
        "cover": cover,
        "thumbnail_urls": list(urls),
        "image": _image(entry["thumbnail_url"]),
        "mosaic": [_same_in_every_tier(url) for url in urls],
    }


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_user_db, None)
    app.dependency_overrides.pop(get_current_user_id, None)


def _use_auth(user_id=_USER_ID):
    app.dependency_overrides[get_current_user_id] = lambda: user_id


def _use_db(db):
    app.dependency_overrides[get_user_db] = lambda: db


def _chain(mock, *names):
    node = mock
    for name in names:
        node = getattr(node, name).return_value
    return node


def _fake_list_db(
    data=None,
    count=None,
    error=None,
    cursor=False,
    thumbnail_rows=None,
    thumbnails_error=None,
    kind=False,
):
    db = MagicMock()

    def rpc_side_effect(name, params=None, get=False):
        call = MagicMock()
        if name == "get_user_playlist_thumbnails":
            if thumbnails_error is not None:
                call.execute.side_effect = thumbnails_error
            else:
                call.execute.return_value = MagicMock(data=thumbnail_rows or [])
        return call

    db.rpc.side_effect = rpc_side_effect
    base = _chain(db, "table", "select", "eq")
    if kind:
        # The kind filter is a second .eq() after the user_id one.
        base = base.eq.return_value
    if cursor:
        leaf = _chain(base, "or_", "order", "order", "limit")
    else:
        leaf = _chain(base, "order", "order", "limit")

    if error is not None:
        leaf.execute.side_effect = error
    else:
        leaf.execute.return_value = MagicMock(data=data, count=count)
    return db


def _fake_add_db(data=None, error=None):
    db = MagicMock()
    query = db.table.return_value.upsert.return_value
    if error is not None:
        query.execute.side_effect = error
    else:
        query.execute.return_value = MagicMock(data=data)
    return db


def _fake_delete_db(data=None, error=None):
    db = MagicMock()
    query = db.table.return_value.delete.return_value.eq.return_value.eq.return_value.eq.return_value
    if error is not None:
        query.execute.side_effect = error
    else:
        query.execute.return_value = MagicMock(data=data)
    return db


def _fake_saved_db(data=None, error=None):
    db = MagicMock()
    query = _chain(db, "table", "select", "eq", "eq", "eq", "limit")
    if error is not None:
        query.execute.side_effect = error
    else:
        query.execute.return_value = MagicMock(data=data)
    return db


# --- GET /library ---------------------------------------------------------


def test_first_page_starts_with_the_liked_entry_then_view_rows():
    db = _fake_list_db(
        data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST], count=3
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == {
        "items": [
            _LIKED_ENTRY,
            _entry(_VIEW_OWN_PLAYLIST),
            _entry(_VIEW_SAVED_ALBUM),
            _entry(_VIEW_SAVED_PLAYLIST),
        ],
        "page": {
            "limit": 50,
            "next_cursor": None,
            "has_more": False,
            "total": 3,
        },
    }
    db.table.assert_called_once_with("library_entries")
    assert db.table.return_value.select.call_args.kwargs["count"] == "exact"
    query = _chain(db, "table", "select", "eq")
    query.order.assert_called_once_with("added_at", desc=True)
    query.order.return_value.order.assert_called_once_with("row_id", desc=True)
    query.order.return_value.order.return_value.limit.assert_called_once_with(51)


def test_empty_library_returns_only_the_liked_entry():
    _use_db(_fake_list_db(data=[], count=0))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "data": {
            "items": [_LIKED_ENTRY],
            "page": {
                "limit": 50,
                "next_cursor": None,
                "has_more": False,
                "total": 0,
            },
        },
    }


def test_liked_entry_does_not_count_against_limit_or_total():
    db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM], count=2)
    _use_db(db)
    _use_auth()

    response = client.get("/library", params={"limit": 1})

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [_LIKED_ENTRY, _entry(_VIEW_OWN_PLAYLIST)]
    assert body["page"]["has_more"] is True
    assert body["page"]["next_cursor"] is not None
    assert body["page"]["total"] == 2
    query = _chain(db, "table", "select", "eq")
    query.order.return_value.order.return_value.limit.assert_called_once_with(2)


def test_cursored_page_has_no_liked_entry_and_continues_the_walk():
    first_db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM], count=2)
    _use_db(first_db)
    _use_auth()
    first_response = client.get("/library", params={"limit": 1})
    next_cursor = first_response.json()["data"]["page"]["next_cursor"]

    second_db = _fake_list_db(data=[_VIEW_SAVED_PLAYLIST], count=None, cursor=True)
    _use_db(second_db)

    response = client.get("/library", params={"limit": 1, "cursor": next_cursor})

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [_entry(_VIEW_SAVED_PLAYLIST)]
    assert body["page"]["total"] is None
    assert body["page"]["has_more"] is False
    assert body["page"]["next_cursor"] is None

    base = _chain(second_db, "table", "select", "eq")
    expected_cursor = decode_cursor(next_cursor, _ENTRIES_SORT)
    base.or_.assert_called_once_with(keyset_filter(_ENTRIES_SORT, expected_cursor))
    assert second_db.table.return_value.select.call_args.kwargs["count"] is None


def test_cursored_page_with_more_rows_keeps_has_more():
    first_db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM], count=2)
    _use_db(first_db)
    _use_auth()
    first_response = client.get("/library", params={"limit": 1})
    next_cursor = first_response.json()["data"]["page"]["next_cursor"]

    second_db = _fake_list_db(
        data=[_VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST], count=None, cursor=True
    )
    _use_db(second_db)

    response = client.get("/library", params={"limit": 1, "cursor": next_cursor})

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [_entry(_VIEW_SAVED_ALBUM)]
    assert body["page"]["has_more"] is True
    assert body["page"]["next_cursor"] is not None
    assert body["page"]["total"] is None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM),
        (
            {**_VIEW_SAVED_ALBUM, "added_at": "2026-01-04T00:00:00Z"},
            _VIEW_OWN_PLAYLIST,
        ),
    ],
    ids=["own-playlist-newer", "saved-album-newer"],
)
def test_entries_keep_the_view_order_across_sources(first, second):
    db = _fake_list_db(data=[first, second], count=2)
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [_LIKED_ENTRY, _entry(first), _entry(second)]
    db.table.assert_called_once_with("library_entries")
    query = _chain(db, "table", "select", "eq")
    query.order.assert_called_once_with("added_at", desc=True)
    query.order.return_value.order.assert_called_once_with("row_id", desc=True)


def test_view_rows_map_to_library_entries():
    db = _fake_list_db(
        data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST], count=3
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    items = response.json()["data"]["items"]

    own_playlist, saved_album, saved_playlist = items[1], items[2], items[3]
    assert own_playlist == {
        "kind": "playlist",
        "id": _ROW_ID_OWN,
        "title": "My Mix",
        "thumbnail_url": None,
        "subtitle": None,
        "source": "user",
        "thumbnail_urls": [],
        "cover": None,
        "image": None,
        "mosaic": [],
    }
    assert saved_album == {
        "kind": "album",
        "id": "album-1",
        "title": "Zeta Album",
        "thumbnail_url": "https://example.com/zeta.png",
        "subtitle": "Some Artist",
        "source": "spotify",
        "thumbnail_urls": [],
        "cover": None,
        "image": _same_in_every_tier("https://example.com/zeta.png"),
        "mosaic": [],
    }
    assert saved_playlist == {
        "kind": "playlist",
        "id": "playlist-ext-1",
        "title": "Friends Mix",
        "thumbnail_url": "https://example.com/friends.png",
        "subtitle": "Some Creator",
        "source": "external",
        "thumbnail_urls": [],
        "cover": None,
        "image": _same_in_every_tier("https://example.com/friends.png"),
        "mosaic": [],
    }
    for item in items:
        assert "row_id" not in item
        assert "user_id" not in item
        assert "added_at" not in item


def test_saved_genre_playlist_subtitle_is_beatly():
    _use_db(_fake_list_db(data=[_VIEW_GENRE_PLAYLIST], count=1))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "data": {
            "items": [
                _LIKED_ENTRY,
                {
                    "kind": "playlist",
                    "id": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
                    "title": "Genre Mix",
                    "thumbnail_url": "https://example.com/genre.png",
                    "subtitle": "Beatly",
                    "source": "genre",
                    "thumbnail_urls": [],
                    "cover": None,
                    "image": _same_in_every_tier("https://example.com/genre.png"),
                    "mosaic": [],
                },
            ],
            "page": {"limit": 50, "next_cursor": None, "has_more": False, "total": 1},
        },
    }


def test_saved_genre_playlist_subtitle_overrides_the_stored_artist():
    row = {**_VIEW_GENRE_PLAYLIST, "subtitle": "Some Artist"}
    _use_db(_fake_list_db(data=[row], count=1))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    assert response.json()["data"]["items"][1]["subtitle"] == "Beatly"


def test_saved_genre_album_keeps_its_subtitle():
    row = {**_VIEW_SAVED_ALBUM, "source": "genre"}
    _use_db(_fake_list_db(data=[row], count=1))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    assert response.json()["data"]["items"][1] == {
        **_entry(_VIEW_SAVED_ALBUM),
        "source": "genre",
    }


@pytest.mark.parametrize("source", ["replay", "presenting", "external"])
def test_saved_playlist_of_another_source_keeps_its_subtitle(source):
    row = {**_VIEW_SAVED_PLAYLIST, "source": source}
    _use_db(_fake_list_db(data=[row], count=1))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    assert response.json()["data"]["items"][1]["subtitle"] == "Some Creator"


def test_saved_genre_playlist_subtitle_on_a_cursored_page():
    first_db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM], count=2)
    _use_db(first_db)
    _use_auth()
    first_response = client.get("/library", params={"limit": 1})
    next_cursor = first_response.json()["data"]["page"]["next_cursor"]

    _use_db(_fake_list_db(data=[_VIEW_GENRE_PLAYLIST], count=None, cursor=True))

    response = client.get("/library", params={"limit": 1, "cursor": next_cursor})

    assert response.status_code == 200
    assert response.json()["data"]["items"] == [
        {**_entry(_VIEW_GENRE_PLAYLIST), "subtitle": _BEATLY}
    ]


def test_genre_subtitle_does_not_change_pagination():
    _use_db(_fake_list_db(data=[_VIEW_GENRE_PLAYLIST, _VIEW_SAVED_ALBUM], count=2))
    _use_auth()

    response = client.get("/library", params={"limit": 1})

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [
        _LIKED_ENTRY,
        {**_entry(_VIEW_GENRE_PLAYLIST), "subtitle": _BEATLY},
    ]
    assert body["page"]["has_more"] is True
    assert body["page"]["total"] == 2
    assert body["page"]["limit"] == 1
    assert decode_cursor(body["page"]["next_cursor"], _ENTRIES_SORT).id == _ROW_ID_GENRE


def test_view_row_with_null_title_returns_upstream_error():
    row = {**_VIEW_OWN_PLAYLIST, "title": None}
    _use_db(_fake_list_db(data=[row], count=1))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_only_own_playlists_carry_a_mosaic():
    # A row of a playlist outside the page comes first and must be ignored.
    thumbnail_rows = [
        {
            "playlist_id": "ffffffff-ffff-ffff-ffff-ffffffffffff",
            "thumbnail_url": "https://example.com/x.png",
        },
        *[{"playlist_id": _ROW_ID_OWN, "thumbnail_url": url} for url in _MOSAIC],
    ]
    db = _fake_list_db(
        data=[
            _VIEW_OWN_PLAYLIST,
            _VIEW_SAVED_ALBUM,
            _VIEW_SAVED_PLAYLIST,
            _VIEW_GENRE_PLAYLIST,
        ],
        count=4,
        thumbnail_rows=thumbnail_rows,
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert items == [
        _LIKED_ENTRY,
        _entry(_VIEW_OWN_PLAYLIST, _MOSAIC),
        _entry(_VIEW_SAVED_ALBUM),
        _entry(_VIEW_SAVED_PLAYLIST),
        {**_entry(_VIEW_GENRE_PLAYLIST), "subtitle": _BEATLY},
    ]
    db.rpc.assert_called_once_with(
        "get_user_playlist_thumbnails",
        {"playlist_ids": "{" + _ROW_ID_OWN + "}", "limit_per_playlist": 4},
        get=True,
    )


def test_own_playlist_without_thumbnails_has_an_empty_mosaic():
    _use_db(_fake_list_db(data=[_VIEW_OWN_PLAYLIST], count=1, thumbnail_rows=[]))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    own = response.json()["data"]["items"][1]
    assert own["thumbnail_urls"] == []


def test_empty_library_never_calls_the_thumbnails_rpc():
    db = _fake_list_db(data=[], count=0)
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    db.rpc.assert_not_called()


def test_page_without_own_playlists_never_calls_the_thumbnails_rpc():
    db = _fake_list_db(
        data=[_VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST, _VIEW_GENRE_PLAYLIST], count=3
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    db.rpc.assert_not_called()


def test_thumbnails_rpc_failure_returns_upstream_error():
    _use_db(
        _fake_list_db(
            data=[_VIEW_OWN_PLAYLIST],
            count=1,
            thumbnails_error=APIError({"message": "connection refused"}),
        )
    )
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_thumbnails_rpc_timeout_returns_upstream_timeout():
    _use_db(
        _fake_list_db(
            data=[_VIEW_OWN_PLAYLIST],
            count=1,
            thumbnails_error=httpx.ReadTimeout("timed out"),
        )
    )
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


def test_thumbnails_rpc_malformed_row_returns_upstream_error():
    _use_db(
        _fake_list_db(
            data=[_VIEW_OWN_PLAYLIST],
            count=1,
            thumbnail_rows=[{"thumbnail_url": "https://example.com/m1.png"}],
        )
    )
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_sort_and_order_params_are_ignored():
    db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST], count=1)
    _use_db(db)
    _use_auth()

    response = client.get(
        "/library", params={"sort": "title", "order": "asc", "bogus": "x"}
    )

    assert response.status_code == 200
    query = _chain(db, "table", "select", "eq")
    query.order.assert_called_once_with("added_at", desc=True)


def test_empty_cursor_is_the_absent_cursor():
    db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST], count=1)
    _use_db(db)
    _use_auth()

    response = client.get("/library", params={"cursor": ""})

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [_LIKED_ENTRY, _entry(_VIEW_OWN_PLAYLIST)]
    assert body["page"]["total"] == 1
    assert db.table.return_value.select.call_args.kwargs["count"] == "exact"


def test_cursor_with_the_pre_discriminator_shape_is_invalid_cursor():
    db = MagicMock()
    _use_db(db)
    _use_auth()
    raw = json.dumps({"k": "2026-01-01T00:00:00+00:00", "i": _ROW_ID_OWN}).encode()
    cursor = base64.urlsafe_b64encode(raw).decode().rstrip("=")

    response = client.get("/library", params={"cursor": cursor})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_cursor"}
    db.table.assert_not_called()


def test_garbage_cursor_returns_invalid_cursor():
    db = MagicMock()
    _use_db(db)
    _use_auth()

    response = client.get("/library", params={"cursor": "???"})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_cursor"}
    db.table.assert_not_called()


def test_cursor_from_the_removed_title_sort_is_invalid_cursor():
    db = MagicMock()
    _use_db(db)
    _use_auth()
    removed_sort = SortKey("title", ValueType.TEXT, descending=False)
    cursor = encode_cursor("some-title", _ROW_ID_OWN, removed_sort)

    response = client.get("/library", params={"cursor": cursor})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_cursor"}
    db.table.assert_not_called()


@pytest.mark.parametrize("limit", [0, -5, 101, "abc"])
def test_invalid_limit_returns_invalid_request(limit):
    db = MagicMock()
    _use_db(db)
    _use_auth()

    response = client.get("/library", params={"limit": limit})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


def test_list_database_failure_returns_upstream_error():
    _use_db(_fake_list_db(error=APIError({"message": "connection refused"})))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_list_database_timeout_returns_upstream_timeout():
    _use_db(_fake_list_db(error=httpx.ReadTimeout("timed out")))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


def test_list_database_unreachable_returns_upstream_error():
    _use_db(_fake_list_db(error=httpx.ConnectError("connection refused")))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_list_scopes_query_to_authenticated_user():
    db = _fake_list_db(data=[_VIEW_SAVED_ALBUM], count=1)
    _use_db(db)
    _use_auth(user_id="other-user-id")

    response = client.get("/library")

    assert response.status_code == 200
    db.table.return_value.select.return_value.eq.assert_called_once_with(
        "user_id", "other-user-id"
    )


def test_unauthenticated_list_request_returns_unauthorized():
    response = client.get("/library")

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}


# --- POST /library ---------------------------------------------------------


def test_add_library_item_success():
    row = {
        **_ADD_BODY,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=_ADD_BODY)

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == {**row, "image": _same_in_every_tier(row["thumbnail_url"])}
    db.table.return_value.upsert.assert_called_once_with(
        {**_ADD_BODY, "user_id": _USER_ID}, on_conflict="user_id,kind,external_id"
    )


def test_add_library_item_returns_thumbnail_url_at_544_and_stores_it_as_sent():
    body = {**_ADD_BODY, "thumbnail_url": _URL_60}
    row = {
        **body,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=body)

    assert response.status_code == 200
    assert response.json()["data"]["thumbnail_url"] == _SQUARE
    db.table.return_value.upsert.assert_called_once_with(
        {**body, "user_id": _USER_ID}, on_conflict="user_id,kind,external_id"
    )


def test_add_library_item_returns_image_tiers_and_stores_no_image():
    body = {**_ADD_BODY, "thumbnail_url": _URL_60}
    row = {
        **body,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=body)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["thumbnail_url"] == _SQUARE
    assert data["image"] == _TIERS
    assert "image" not in db.table.return_value.upsert.call_args[0][0]


def test_add_library_item_reupsert_is_idempotent():
    row = {
        **_ADD_BODY,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    first = client.post("/library", json=_ADD_BODY)
    second = client.post("/library", json=_ADD_BODY)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["ok"] is True
    assert second.json()["ok"] is True
    assert db.table.return_value.upsert.call_count == 2


def test_add_library_item_omits_null_optional_fields_from_the_upsert():
    body = {k: _ADD_BODY[k] for k in ("kind", "external_id", "title", "source")}
    row = {
        **body,
        "thumbnail_url": "",
        "artist": "",
        "artist_id": "",
        "album_id": "",
        "album_name": "",
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=body)

    assert response.status_code == 200
    db.table.return_value.upsert.assert_called_once_with(
        {**body, "user_id": _USER_ID}, on_conflict="user_id,kind,external_id"
    )


def test_add_library_item_omits_an_explicit_null_optional_field():
    body = {**_ADD_BODY, "artist": None}
    row = {
        **_ADD_BODY,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=body)

    assert response.status_code == 200
    payload = db.table.return_value.upsert.call_args[0][0]
    assert "artist" not in payload
    for key in ("thumbnail_url", "artist_id", "album_id", "album_name"):
        assert payload[key] == _ADD_BODY[key]


def test_add_library_item_returns_null_for_empty_stored_fields():
    row = {
        **_ADD_BODY,
        "thumbnail_url": "",
        "artist": "",
        "artist_id": "",
        "album_id": "",
        "album_name": "",
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    _use_db(_fake_add_db(data=[row]))
    _use_auth()

    response = client.post("/library", json=_ADD_BODY)

    assert response.status_code == 200
    data = response.json()["data"]
    for key in ("thumbnail_url", "artist", "artist_id", "album_id", "album_name"):
        assert data[key] is None
    assert data["image"] is None


def test_add_library_item_row_without_an_optional_column_returns_upstream_error():
    row = {
        **{k: v for k, v in _ADD_BODY.items() if k != "album_name"},
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    _use_db(_fake_add_db(data=[row]))
    _use_auth()

    response = client.post("/library", json=_ADD_BODY)

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("source", ["spotify", "user", "liked", ""])
def test_add_library_item_invalid_source_returns_invalid_request(source):
    db = MagicMock()
    _use_db(db)
    _use_auth()

    response = client.post("/library", json={**_ADD_BODY, "source": source})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


@pytest.mark.parametrize("source", ["genre", "replay", "presenting", "external"])
def test_add_library_item_accepts_every_source_of_the_check(source):
    body = {**_ADD_BODY, "source": source}
    row = {
        **body,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=body)

    assert response.status_code == 200
    payload = db.table.return_value.upsert.call_args[0][0]
    assert payload["source"] == source


def test_add_library_item_missing_required_field_returns_invalid_request():
    db = MagicMock()
    _use_db(db)
    _use_auth()
    body = {k: v for k, v in _ADD_BODY.items() if k != "title"}

    response = client.post("/library", json=body)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


@pytest.mark.parametrize("kind", ["song", "Artist"])
def test_add_library_item_invalid_kind_returns_invalid_request(kind):
    db = MagicMock()
    _use_db(db)
    _use_auth()
    body = {**_ADD_BODY, "kind": kind}

    response = client.post("/library", json=body)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


def test_add_library_item_without_returned_row_returns_upstream_error():
    _use_db(_fake_add_db(data=[]))
    _use_auth()

    response = client.post("/library", json=_ADD_BODY)

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_add_library_item_upstream_failure_returns_upstream_error():
    _use_db(_fake_add_db(error=APIError({"message": "connection refused"})))
    _use_auth()

    response = client.post("/library", json=_ADD_BODY)

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_add_library_item_upstream_timeout_returns_upstream_timeout():
    _use_db(_fake_add_db(error=httpx.ReadTimeout("timed out")))
    _use_auth()

    response = client.post("/library", json=_ADD_BODY)

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


def test_add_library_item_does_not_accept_user_id_from_body():
    row = {
        **_ADD_BODY,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()
    body = {**_ADD_BODY, "user_id": "attacker-id"}

    response = client.post("/library", json=body)

    assert response.status_code == 200
    called_payload = db.table.return_value.upsert.call_args[0][0]
    assert called_payload["user_id"] == _USER_ID


# --- GET /library/{kind}/{external_id} -------------------------------------


@pytest.mark.parametrize("kind", ["album", "playlist", "artist"])
def test_library_item_saved_state_true_when_a_row_matches(kind):
    _use_db(_fake_saved_db(data=[{"id": "row-1"}]))
    _use_auth()

    response = client.get(f"/library/{kind}/a1")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"saved": True}}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_library_item_saved_state_false_when_no_row_matches(kind):
    db = _fake_saved_db(data=[])
    _use_db(db)
    _use_auth()

    response = client.get(f"/library/{kind}/a1")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"saved": False}}
    kind_eq = db.table.return_value.select.return_value.eq.return_value.eq
    kind_eq.assert_called_once_with("kind", kind)


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_library_item_saved_state_scopes_query_to_authenticated_user(kind):
    db = _fake_saved_db(data=[])
    _use_db(db)
    _use_auth(user_id="other-user-id")

    client.get(f"/library/{kind}/a1")

    select = db.table.return_value.select.return_value
    eq1 = select.eq
    eq2 = eq1.return_value.eq
    eq3 = eq2.return_value.eq
    eq1.assert_called_once_with("user_id", "other-user-id")
    eq2.assert_called_once_with("kind", kind)
    eq3.assert_called_once_with("external_id", "a1")
    eq3.return_value.limit.assert_called_once_with(1)


def test_library_item_saved_state_invalid_kind_returns_invalid_request():
    db = MagicMock()
    _use_db(db)
    _use_auth()

    response = client.get("/library/song/a1")

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_library_item_saved_state_database_failure_returns_upstream_error(kind):
    _use_db(_fake_saved_db(error=APIError({"message": "connection refused"})))
    _use_auth()

    response = client.get(f"/library/{kind}/a1")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_library_item_saved_state_database_timeout_returns_upstream_timeout(kind):
    _use_db(_fake_saved_db(error=httpx.ReadTimeout("timed out")))
    _use_auth()

    response = client.get(f"/library/{kind}/a1")

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_unauthenticated_library_item_saved_state_returns_unauthorized(kind):
    response = client.get(f"/library/{kind}/a1")

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}


# --- DELETE /library/{kind}/{external_id} -----------------------------------


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_remove_library_item_success(kind):
    _use_db(_fake_delete_db(data=[_ROW_ZETA]))
    _use_auth()

    response = client.delete(f"/library/{kind}/a1")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": None}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_remove_library_item_not_found_returns_library_item_not_found(kind):
    _use_db(_fake_delete_db(data=[]))
    _use_auth()

    response = client.delete(f"/library/{kind}/a1")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "library_item_not_found"}


def test_remove_library_item_invalid_kind_returns_invalid_request():
    db = MagicMock()
    _use_db(db)
    _use_auth()

    response = client.delete("/library/song/a1")

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_remove_library_item_upstream_failure_returns_upstream_error(kind):
    _use_db(_fake_delete_db(error=APIError({"message": "connection refused"})))
    _use_auth()

    response = client.delete(f"/library/{kind}/a1")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_remove_library_item_upstream_timeout_returns_upstream_timeout(kind):
    _use_db(_fake_delete_db(error=httpx.ReadTimeout("timed out")))
    _use_auth()

    response = client.delete(f"/library/{kind}/a1")

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


@pytest.mark.parametrize("kind", ["album", "artist"])
def test_remove_library_item_scopes_delete_to_authenticated_user(kind):
    db = _fake_delete_db(data=[_ROW_ZETA])
    _use_db(db)
    _use_auth(user_id="other-user-id")

    response = client.delete(f"/library/{kind}/a1")

    assert response.status_code == 200
    user_eq = db.table.return_value.delete.return_value.eq
    user_eq.assert_called_once_with("user_id", "other-user-id")
    user_eq.return_value.eq.assert_called_once_with("kind", kind)


# --- Cache-Control ---------------------------------------------------------


def test_list_library_sends_private_no_cache():
    _use_db(_fake_list_db(data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM], count=2))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    # The liked entry plus the two view rows.
    assert len(response.json()["data"]["items"]) == 3
    assert response.headers.get_list("cache-control") == ["private, no-cache"]


def test_empty_library_sends_private_no_cache():
    # An empty first page stays in the same category as a full one.
    _use_db(_fake_list_db(data=[], count=0))
    _use_auth()

    response = client.get("/library")

    assert response.json()["data"]["items"] == [_LIKED_ENTRY]
    assert response.headers.get_list("cache-control") == ["private, no-cache"]


def test_library_item_saved_state_sends_private_no_cache():
    _use_db(_fake_saved_db(data=[]))
    _use_auth()

    response = client.get("/library/album/a1")

    assert response.status_code == 200
    assert response.headers.get_list("cache-control") == ["private, no-cache"]


def test_list_library_unauthenticated_sends_no_store():
    response = client.get("/library")

    assert response.status_code == 401
    assert response.headers.get_list("cache-control") == ["no-store"]


# --- Thumbnails at 544 x 544, smart crop -----------------------------------

_SQUARE = "https://lh3.googleusercontent.com/abc=w544-h544-p-l90-rj"
_URL_60 = "https://lh3.googleusercontent.com/abc=w60-h60-l90-rj"
_URL_226 = "https://lh3.googleusercontent.com/abc=w226-h226-l90-rj"


_TIERS = {
    "small": "https://lh3.googleusercontent.com/abc=w192-h192-p-l90-rj",
    "medium": "https://lh3.googleusercontent.com/abc=w600-h600-p-l90-rj",
    "large": "https://lh3.googleusercontent.com/abc=w1320-h1320-p-l90-rj",
    "color": None,
}


def test_entries_carry_image_and_mosaic_tiers():
    own = {**_VIEW_OWN_PLAYLIST, "thumbnail_url": _URL_60}
    album = {**_VIEW_SAVED_ALBUM, "thumbnail_url": _URL_226}
    db = _fake_list_db(
        data=[own, album],
        count=2,
        thumbnail_rows=[
            {"playlist_id": _ROW_ID_OWN, "thumbnail_url": _URL_60},
            {"playlist_id": _ROW_ID_OWN, "thumbnail_url": _URL_226},
        ],
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert items[0]["image"] is None
    assert items[0]["mosaic"] == []
    assert items[1]["thumbnail_url"] == _SQUARE
    assert items[1]["image"] == _TIERS
    assert items[1]["thumbnail_urls"] == [_SQUARE, _SQUARE]
    assert items[1]["mosaic"] == [_TIERS, _TIERS]
    assert items[2]["image"] == _TIERS
    assert items[2]["mosaic"] == []


def test_entries_thumbnail_url_and_mosaic_at_544_smart_crop():
    own = {**_VIEW_OWN_PLAYLIST, "thumbnail_url": _URL_60}
    album = {**_VIEW_SAVED_ALBUM, "thumbnail_url": _URL_226}
    genre = {**_VIEW_GENRE_PLAYLIST, "thumbnail_url": _URL_226}
    db = _fake_list_db(
        data=[own, album, genre],
        count=3,
        thumbnail_rows=[
            {"playlist_id": _ROW_ID_OWN, "thumbnail_url": _URL_60},
            {"playlist_id": _ROW_ID_OWN, "thumbnail_url": _URL_226},
        ],
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert items[0] == _LIKED_ENTRY
    assert items[0]["thumbnail_url"] is None
    assert items[1]["thumbnail_url"] == _SQUARE
    assert items[1]["thumbnail_urls"] == [_SQUARE, _SQUARE]
    assert items[2]["thumbnail_url"] == _SQUARE
    assert items[3]["thumbnail_url"] == _SQUARE


# --- Image colors ----------------------------------------------------------


def _get_library(empty=False):
    if empty:
        db = _fake_list_db(data=[], count=0)
    else:
        own = {**_VIEW_OWN_PLAYLIST, "thumbnail_url": _URL_60}
        album = {**_VIEW_SAVED_ALBUM, "thumbnail_url": _URL_226}
        db = _fake_list_db(
            data=[own, album],
            count=2,
            thumbnail_rows=[
                {"playlist_id": _ROW_ID_OWN, "thumbnail_url": _URL_60},
                {"playlist_id": _ROW_ID_OWN, "thumbnail_url": _URL_226},
            ],
        )
    _use_db(db)
    _use_auth()
    return client.get("/library")


def _post_library_item(thumbnail_url=_URL_60):
    body = {**_ADD_BODY, "thumbnail_url": thumbnail_url}
    row = {
        **body,
        "added_at": "2026-01-02T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }
    _use_db(_fake_add_db(data=[row]))
    _use_auth()
    return client.post("/library", json=body)


def test_get_library_carries_the_stored_color(color_checks):
    color_checks.carries(_get_library)


def test_get_library_reads_no_colors_when_empty(color_checks):
    color_checks.reads_nothing(lambda: _get_library(empty=True))


def test_get_library_color_read_failure_keeps_the_body_with_null_color(color_checks):
    color_checks.survives_read_failure(_get_library)


def test_get_library_shortens_cache_control_only_while_a_color_is_pending(
    color_checks,
):
    color_checks.shortens_cache_control(_get_library)


def test_add_library_item_carries_the_stored_color(color_checks):
    color_checks.carries(_post_library_item)


def test_add_library_item_reads_no_colors_when_empty(color_checks):
    color_checks.reads_nothing(lambda: _post_library_item(None))


def test_add_library_item_color_read_failure_keeps_the_body_with_null_color(
    color_checks,
):
    color_checks.survives_read_failure(_post_library_item)


def test_add_library_item_shortens_cache_control_only_while_a_color_is_pending(
    color_checks,
):
    color_checks.shortens_cache_control(_post_library_item)


# --- Artists (#219) --------------------------------------------------------

_ARTIST_SQUARE = "https://lh3.googleusercontent.com/abc=w544-h544-p-l90-rj"


def test_get_library_includes_a_saved_artist_in_the_view_order():
    db = _fake_list_db(
        data=[_VIEW_SAVED_ALBUM, _VIEW_SAVED_ARTIST, _VIEW_SAVED_PLAYLIST], count=3
    )
    _use_db(db)
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert [item["id"] for item in items] == [
        "liked",
        "album-1",
        "artist-ext-1",
        "playlist-ext-1",
    ]
    assert items[2] == {
        "kind": "artist",
        "id": "artist-ext-1",
        "title": "Some Singer",
        "thumbnail_url": _ARTIST_SQUARE,
        "subtitle": None,
        "source": "external",
        "thumbnail_urls": [],
        "cover": None,
        "image": _TIERS,
        "mosaic": [],
    }
    db.rpc.assert_not_called()


def test_get_library_artist_without_thumbnail_has_null_image():
    artist = {**_VIEW_SAVED_ARTIST, "thumbnail_url": None}
    _use_db(_fake_list_db(data=[artist], count=1))
    _use_auth()

    response = client.get("/library")

    assert response.status_code == 200
    item = response.json()["data"]["items"][1]
    assert item["thumbnail_url"] is None
    assert item["image"] is None
    assert item["mosaic"] == []


# --- GET /library?kind= ----------------------------------------------------


def _kind_sort(kind):
    return SortKey(
        "added_at",
        ValueType.TIMESTAMP,
        id_column="row_id",
        id_type=ValueType.UUID,
        scope=f"kind={kind}",
    )


_KIND_ROWS = {
    "album": _VIEW_SAVED_ALBUM,
    "playlist": _VIEW_SAVED_PLAYLIST,
    "artist": _VIEW_SAVED_ARTIST,
}


@pytest.mark.parametrize("kind", ["album", "playlist", "artist"])
def test_list_filtered_by_kind_returns_only_that_kind_without_the_liked_entry(kind):
    row = _KIND_ROWS[kind]
    db = _fake_list_db(data=[row], count=7, kind=True)
    _use_db(db)
    _use_auth()

    response = client.get("/library", params={"kind": kind})

    assert response.status_code == 200
    data = response.json()["data"]
    assert [item["id"] for item in data["items"]] == [row["id"]]
    assert data["page"]["total"] == 7
    user_eq = db.table.return_value.select.return_value.eq
    user_eq.assert_called_once_with("user_id", _USER_ID)
    user_eq.return_value.eq.assert_called_once_with("kind", kind)


@pytest.mark.parametrize("kind", ["album", "playlist", "artist"])
def test_list_filtered_by_kind_empty_is_an_empty_first_page(kind):
    _use_db(_fake_list_db(data=[], count=0, kind=True))
    _use_auth()

    response = client.get("/library", params={"kind": kind})

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "data": {
            "items": [],
            "page": {
                "limit": 50,
                "next_cursor": None,
                "has_more": False,
                "total": 0,
            },
        },
    }


@pytest.mark.parametrize(
    "params",
    [
        [("kind", "song")],
        [("kind", "")],
        [("kind", "ARTIST")],
        [("kind", "artist"), ("kind", "album")],
        [("kind", "artist"), ("kind", "artist")],
    ],
)
def test_list_invalid_kind_filter_returns_invalid_request(params):
    db = MagicMock()
    _use_db(db)
    _use_auth()

    response = client.get("/library", params=params)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


@pytest.mark.parametrize("kind", ["album", "playlist", "artist"])
def test_list_filtered_next_cursor_is_tagged_with_its_kind(kind):
    _use_db(
        _fake_list_db(
            data=[_VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST], count=2, kind=True
        )
    )
    _use_auth()

    response = client.get("/library", params={"kind": kind, "limit": 1})

    cursor = response.json()["data"]["page"]["next_cursor"]
    assert cursor is not None
    assert decode_cursor(cursor, _kind_sort(kind)).id == _ROW_ID_ALBUM
    with pytest.raises(InvalidRequest):
        decode_cursor(cursor, _ENTRIES_SORT)


@pytest.mark.parametrize("kind", ["album", "playlist", "artist"])
def test_list_filtered_next_page_keeps_the_kind_filter(kind):
    first_db = _fake_list_db(
        data=[_VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST], count=2, kind=True
    )
    _use_db(first_db)
    _use_auth()
    first = client.get("/library", params={"kind": kind, "limit": 1})
    next_cursor = first.json()["data"]["page"]["next_cursor"]

    second_db = _fake_list_db(data=[_VIEW_SAVED_PLAYLIST], kind=True, cursor=True)
    _use_db(second_db)

    response = client.get(
        "/library", params={"kind": kind, "limit": 1, "cursor": next_cursor}
    )

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert [item["id"] for item in items] == ["playlist-ext-1"]
    sort = _kind_sort(kind)
    filtered = _chain(second_db, "table", "select", "eq", "eq")
    filtered_parent = _chain(second_db, "table", "select", "eq")
    filtered_parent.eq.assert_called_once_with("kind", kind)
    filtered.or_.assert_called_once_with(
        keyset_filter(sort, decode_cursor(next_cursor, sort))
    )


def test_list_cursor_from_another_kind_filter_returns_invalid_cursor():
    db = _fake_list_db(
        data=[_VIEW_SAVED_ALBUM, _VIEW_SAVED_PLAYLIST], count=2, kind=True
    )
    _use_db(db)
    _use_auth()
    first = client.get("/library", params={"kind": "artist", "limit": 1})
    artist_cursor = first.json()["data"]["page"]["next_cursor"]

    unfiltered_db = _fake_list_db(data=[_VIEW_OWN_PLAYLIST, _VIEW_SAVED_ALBUM], count=2)
    _use_db(unfiltered_db)
    unfiltered = client.get("/library", params={"limit": 1})
    plain_cursor = unfiltered.json()["data"]["page"]["next_cursor"]

    guard = MagicMock()
    _use_db(guard)
    for params in (
        {"kind": "album", "cursor": artist_cursor},
        {"cursor": artist_cursor},
        {"kind": "artist", "cursor": plain_cursor},
    ):
        response = client.get("/library", params=params)
        assert response.status_code == 422
        assert response.json() == {"ok": False, "reason": "invalid_cursor"}
    guard.table.assert_not_called()


def test_cursor_emitted_before_the_kind_filter_still_decodes():
    # Built by hand, not with encode_cursor: pins the bytes a client already
    # holds, not just the encode/decode round trip.
    raw = json.dumps(
        {"k": "2026-01-01T00:00:00+00:00", "i": _ROW_ID_OWN, "s": "added_at:desc"},
        separators=(",", ":"),
    ).encode()
    cursor = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    db = _fake_list_db(data=[_VIEW_SAVED_ALBUM], cursor=True)
    _use_db(db)
    _use_auth()

    response = client.get("/library", params={"cursor": cursor})

    assert response.status_code == 200
    base = _chain(db, "table", "select", "eq")
    base.or_.assert_called_once_with(
        keyset_filter(_ENTRIES_SORT, decode_cursor(cursor, _ENTRIES_SORT))
    )


def test_list_filtered_by_kind_database_failure_returns_upstream_error():
    _use_db(_fake_list_db(error=APIError({"message": "connection refused"}), kind=True))
    _use_auth()

    response = client.get("/library", params={"kind": "artist"})

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_list_filtered_by_kind_database_timeout_returns_upstream_timeout():
    _use_db(_fake_list_db(error=httpx.ReadTimeout("timed out"), kind=True))
    _use_auth()

    response = client.get("/library", params={"kind": "artist"})

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


def test_unauthenticated_filtered_list_request_returns_unauthorized():
    response = client.get("/library", params={"kind": "artist"})

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}


# --- POST /library with an artist ------------------------------------------

_ARTIST_BODY = {
    "kind": "artist",
    "external_id": "artist-ext-1",
    "title": "Some Singer",
    "source": "external",
    "thumbnail_url": "https://lh3.googleusercontent.com/abc=w1200-h1200-p-l90-rj",
}


def test_add_library_item_artist_returns_544_thumbnail_and_tiers():
    db = _fake_add_db(data=[_ROW_ARTIST])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=_ARTIST_BODY)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["kind"] == "artist"
    assert data["title"] == "Some Singer"
    assert data["thumbnail_url"] == _ARTIST_SQUARE
    assert data["image"] == _TIERS
    db.table.return_value.upsert.assert_called_once_with(
        {**_ARTIST_BODY, "user_id": _USER_ID}, on_conflict="user_id,kind,external_id"
    )


def test_add_library_item_artist_without_thumbnail_returns_null_image():
    body = {k: v for k, v in _ARTIST_BODY.items() if k != "thumbnail_url"}
    row = {**_ROW_ARTIST, "thumbnail_url": ""}
    db = _fake_add_db(data=[row])
    _use_db(db)
    _use_auth()

    response = client.post("/library", json=body)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["thumbnail_url"] is None
    assert data["image"] is None
    assert "thumbnail_url" not in db.table.return_value.upsert.call_args[0][0]


def test_add_library_item_artist_reupsert_is_idempotent():
    db = _fake_add_db(data=[_ROW_ARTIST])
    _use_db(db)
    _use_auth()

    first = client.post("/library", json=_ARTIST_BODY)
    second = client.post("/library", json=_ARTIST_BODY)

    assert first.status_code == 200
    assert second.status_code == 200
    assert db.table.return_value.upsert.call_count == 2
    for call in db.table.return_value.upsert.call_args_list:
        assert call.args[0]["kind"] == "artist"
        assert call.kwargs == {"on_conflict": "user_id,kind,external_id"}


def test_add_library_item_artist_database_failure_returns_upstream_error():
    _use_db(_fake_add_db(error=APIError({"message": "connection refused"})))
    _use_auth()

    response = client.post("/library", json=_ARTIST_BODY)

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_add_library_item_artist_database_timeout_returns_upstream_timeout():
    _use_db(_fake_add_db(error=httpx.ReadTimeout("timed out")))
    _use_auth()

    response = client.post("/library", json=_ARTIST_BODY)

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


def test_unauthenticated_add_library_item_returns_unauthorized():
    response = client.post("/library", json=_ARTIST_BODY)

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}


def test_unauthenticated_remove_library_item_returns_unauthorized():
    response = client.delete("/library/artist/artist-ext-1")

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}


# An own playlist made by an AI: the view carries its cover flat (054) and the
# entry folds it into cover.
_VIEW_AI_PLAYLIST = {
    **_VIEW_OWN_PLAYLIST,
    "title": "Late night",
    "cover_family": "noche",
    "cover_hue": -12,
}


def test_list_library_entry_of_an_ai_playlist_carries_its_cover():
    _use_auth()
    _use_db(_fake_list_db(data=[_VIEW_AI_PLAYLIST], count=1))

    response = client.get("/library")

    assert response.status_code == 200
    entry = response.json()["data"]["items"][1]
    assert entry["cover"] == {"family": "noche", "hue": -12}
    assert entry["source"] == "user"
    assert "cover_family" not in entry
    assert "cover_hue" not in entry


def test_list_library_entries_without_cover_are_null():
    _use_auth()
    row = {**_VIEW_SAVED_ALBUM, "cover_family": None, "cover_hue": None}
    _use_db(_fake_list_db(data=[_VIEW_OWN_PLAYLIST, row], count=2))

    response = client.get("/library")

    items = response.json()["data"]["items"]
    assert [item["cover"] for item in items] == [None, None, None]


def test_list_library_selects_the_cover_columns():
    _use_auth()
    db = _fake_list_db(data=[], count=0)
    _use_db(db)

    client.get("/library")

    selected = db.table.return_value.select.call_args.args[0]
    assert "cover_family" in selected
    assert "cover_hue" in selected
