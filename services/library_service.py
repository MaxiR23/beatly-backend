# INFO: Reads the authenticated user's unified library (own playlists and
# saved items) and writes their saved library items in Supabase.

from dataclasses import replace
from typing import get_args

from supabase import Client

from core.exceptions import NotFound, UpstreamError
from core.pagination import PageRequest, SortKey, ValueType, apply_page, build_page
from core.thumbnails import square_thumbnail_url
from core.upstream import translate_upstream_errors
from models.library import (
    AddLibraryItemRequest,
    LibraryEntry,
    LibraryItem,
    LibraryItemKind,
    LibraryItemSavedState,
)
from models.responses import PageBlock
from services.playlist_service import LIKED_PLAYLIST_ID, get_user_playlists_thumbnails

# NOT NULL DEFAULT '' in 017, exposed by the API as str | None. They are
# omitted on write when None so the default applies, and '' reads back as
# None, as the library_entries view (035) already does for the two it exposes.
_OPTIONAL_COLUMNS = ("thumbnail_url", "artist", "artist_id", "album_id", "album_name")

# row_id and added_at are not part of LibraryEntry -- build_page() reads
# both off each row to decode/encode cursors and to pick the tiebreaker,
# and they are dropped before the row reaches LibraryEntry(**row). user_id
# is not selected: it is only a filter here, never returned. cover_family and
# cover_hue (054) are folded into LibraryEntry.cover by the model.
_ENTRY_COLUMNS = (
    "row_id, kind, source, id, title, thumbnail_url, subtitle, added_at, "
    "cover_family, cover_hue"
)

# A single order over the unified view: added_at desc, row_id as the
# tiebreaker. row_id is playlists.id or library_items.id depending on the
# row's branch in the view -- both gen_random_uuid() (017), so a uuid is
# unique within its own table and, in practice, never collides across the
# two. added_at on the playlists branch is created_at, which is nullable
# in 017 (playlists.created_at, line 1342) -- library_entries carries that
# assumption forward unchanged, the same one _LIST_SORT already makes for
# GET /playlists in playlist_service.py.
_ENTRIES_SORT = SortKey(
    "added_at",
    ValueType.TIMESTAMP,
    descending=True,
    id_column="row_id",
    id_type=ValueType.UUID,
)

# Without a kind filter the SortKey stays unscoped, so cursors already issued
# keep decoding. With a filter the cursor is tied to that kind (same pattern
# as _ADMIN_LIST_SORTS in services/bug_report_service.py).
_ENTRIES_SORTS: dict[LibraryItemKind | None, SortKey] = {
    None: _ENTRIES_SORT,
    **{k: replace(_ENTRIES_SORT, scope=f"kind={k}") for k in get_args(LibraryItemKind)},
}

# Same id and title GET /playlists/liked already returns for the virtual
# "liked songs" playlist -- that is where this entry opens on the client,
# so it has to carry the same identity, not a duplicate literal.
_LIKED_SOURCE = "liked"

# The only branch of library_entries (035) whose id is a playlists.id;
# library_items.source does not admit 'user' (017), so a saved item cannot
# pass for one.
_OWN_PLAYLIST_SOURCE = "user"

# Playlists curated by Beatly: a fixed backend value, not a stored one.
# Whatever library_items.artist holds for them is ignored (decisions 2 and
# 3 of #164): only a playlist with source "genre" qualifies, never an album.
_GENRE_PLAYLIST_SOURCE = "genre"
_GENRE_PLAYLIST_SUBTITLE = "Beatly"

# Side of the square image the stored thumbnail_url is rewritten to when it
# is read, with smart crop. It is never rewritten when written: what is
# stored stays as the client sent it, so old and new rows are both covered.
_THUMBNAIL_SIZE = 544


def _is_own_playlist(row: dict) -> bool:
    return row["kind"] == "playlist" and row["source"] == _OWN_PLAYLIST_SOURCE


def _is_genre_playlist(row: dict) -> bool:
    return row["kind"] == "playlist" and row["source"] == _GENRE_PLAYLIST_SOURCE


def list_library_entries(
    db: Client, user_id: str, page: PageRequest, kind: LibraryItemKind | None = None
) -> tuple[list[LibraryEntry], PageBlock]:
    sort = _ENTRIES_SORTS[kind]
    with translate_upstream_errors():
        # Decoded here, ahead of any db.table() call, so a bad cursor never
        # reaches the database — apply_page decodes it again below to build
        # the filter, but by then it is already known to be valid.
        page.decode(sort)

        query = (
            db.table("library_entries")
            .select(_ENTRY_COLUMNS, count=page.count_mode)
            .eq("user_id", user_id)
        )
        if kind is not None:
            query = query.eq("kind", kind)
        query = apply_page(query, sort, page)

        response = query.execute()

        rows, block = build_page(response.data or [], page, sort, response.count)
        # Only own playlists carry a mosaic; genre and the rest get [] with
        # no RPC: their id is not verified as a uuid, and a non-uuid id
        # would fail the whole RPC (#160).
        mosaics = get_user_playlists_thumbnails(
            db, [row["id"] for row in rows if _is_own_playlist(row)]
        )
        entries = [
            LibraryEntry(
                **_with_square_thumbnail(
                    {**row, "subtitle": _GENRE_PLAYLIST_SUBTITLE}
                    if _is_genre_playlist(row)
                    else row
                ),
                thumbnail_urls=mosaics.get(row["id"], [])
                if _is_own_playlist(row)
                else [],
            )
            for row in rows
        ]

    # Outside translate_upstream_errors(): synthesizing the fixed entry is
    # not a database call. It is prepended to the items, not folded into
    # build_page(), so limit/total/has_more/next_cursor stay computed
    # purely off library_entries -- the fixed entry does not count against
    # limit or total (decisions 6/7 of plan-153), and only ever appears on
    # the first page (no cursor), never on a page reached via cursor. With a
    # kind filter it never appears, not even for playlist: it is not a
    # stored item; decided on #219, see docs/api/library.md.
    if page.is_first_page and kind is None:
        liked_entry = LibraryEntry(
            kind="playlist",
            id=LIKED_PLAYLIST_ID,
            title=LIKED_PLAYLIST_ID,
            thumbnail_url=None,
            subtitle=None,
            source=_LIKED_SOURCE,
            thumbnail_urls=[],
        )
        entries = [liked_entry, *entries]

    return entries, block


def add_library_item(
    db: Client, user_id: str, item: AddLibraryItemRequest
) -> LibraryItem:
    with translate_upstream_errors():
        # Omitted and null optionals do not travel, so the column DEFAULT ''
        # applies. In a re-POST an omitted key stays out of the ON CONFLICT
        # DO UPDATE SET (postgrest-py sends no columns for a dict) and keeps
        # the stored value.
        payload = {**item.model_dump(exclude_none=True), "user_id": user_id}

        response = (
            db.table("library_items")
            .upsert(payload, on_conflict="user_id,kind,external_id")
            .execute()
        )

        # An upsert returning no row is an upstream anomaly. Indexing
        # blindly would raise IndexError, which is not translated, and
        # surface as a 500.
        if not response.data:
            raise UpstreamError()

        return LibraryItem(
            **_with_square_thumbnail(_with_null_blanks(response.data[0]))
        )


def get_library_item_saved_state(
    db: Client, user_id: str, kind: str, external_id: str
) -> LibraryItemSavedState:
    with translate_upstream_errors():
        # The user_id filter is the first barrier; RLS "library_items
        # readable by owner" (017) is the second.
        response = (
            db.table("library_items")
            .select("id")
            .eq("user_id", user_id)
            .eq("kind", kind)
            .eq("external_id", external_id)
            .limit(1)
            .execute()
        )

        # No row is the answer "not saved", not a swallowed error: a
        # database failure raises inside this block and comes out as 502/504.
        return LibraryItemSavedState(saved=bool(response.data))


def remove_library_item(db: Client, user_id: str, kind: str, external_id: str) -> None:
    with translate_upstream_errors():
        response = (
            db.table("library_items")
            .delete()
            .eq("user_id", user_id)
            .eq("kind", kind)
            .eq("external_id", external_id)
            .execute()
        )

        if not response.data:
            raise NotFound("library_item_not_found")


# Returns a copy of the row with thumbnail_url rewritten. The key is indexed
# on purpose: it is in every select, and if it were missing the KeyError is
# a 502 inside translate_upstream_errors(). It is a copy in each database
# service, not an import, like the other private mapping helpers.
def _with_square_thumbnail(row: dict) -> dict:
    return {
        **row,
        "thumbnail_url": square_thumbnail_url(
            row["thumbnail_url"], _THUMBNAIL_SIZE, smart_crop=True
        ),
    }


# Returns a copy of the row with '' mapped to None in the optional columns.
# Indexed on purpose, like _with_square_thumbnail: a missing column is a
# KeyError inside translate_upstream_errors(), a 502.
def _with_null_blanks(row: dict) -> dict:
    return {**row, **{col: row[col] or None for col in _OPTIONAL_COLUMNS}}
