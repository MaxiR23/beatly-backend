# INFO: Playlist endpoints.

from uuid import UUID

from fastapi import APIRouter, Depends
from supabase import Client

from core.auth import get_current_user_id, get_user_db
from core.cache_control import private_no_cache
from core.database import get_db
from core.image_color_dependency import ImageColors, image_colors, with_image_colors
from core.pagination import PageRequest, page_params
from models.playlists import (
    AddPlaylistTrackRequest,
    BulkAddPlaylistTracksRequest,
    BulkAddResult,
    CreatePlaylistRequest,
    MovePlaylistTrackRequest,
    OwnedPlaylistIds,
    Playlist,
    PlaylistDetail,
    PlaylistDetailWithCovers,
    PlaylistListItem,
    PlaylistPageTrack,
    UpdatePlaylistRequest,
)
from models.responses import ApiSuccess, Paginated, ok_response
from services.playlist_service import (
    add_track,
    add_tracks,
    create_playlist,
    delete_playlist,
    get_liked_playlist,
    get_playlist,
    list_liked_playlist_track_ids,
    list_liked_playlist_tracks,
    list_owned_playlists_with_track,
    list_playlist_track_ids,
    list_playlist_tracks,
    list_playlists,
    move_track,
    remove_track,
    update_playlist,
)

router = APIRouter(
    prefix="/playlists", tags=["playlists"], dependencies=[Depends(private_no_cache)]
)


@router.post("", response_model=ApiSuccess[Playlist])
def create_playlist_route(
    item: CreatePlaylistRequest,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    catalog_db: Client = Depends(get_db),  # noqa: B008
) -> ApiSuccess[Playlist]:
    return ok_response(create_playlist(db, catalog_db, user_id, item))


@router.get("", response_model=ApiSuccess[Paginated[PlaylistListItem]])
def list_playlists_route(
    page: PageRequest = Depends(page_params),  # noqa: B008
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[Paginated[PlaylistListItem]]:
    items, page_block = list_playlists(db, user_id, page)
    return with_image_colors(
        colors, ok_response(Paginated(items=items, page=page_block))
    )


# Declared before /{playlist_id} so the literal path is matched first. Its
# track_id is the provider id, not a uuid: it is the id a client holds while
# playing a track.
@router.get("/owned-with-track/{track_id}", response_model=ApiSuccess[OwnedPlaylistIds])
def list_owned_playlists_with_track_route(
    track_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[OwnedPlaylistIds]:
    return ok_response(list_owned_playlists_with_track(db, user_id, track_id))


# Declared before /{playlist_id} so the literal path is matched first.
# /{playlist_id} is typed UUID below, so a /liked declared after it would
# not fall through to this route at all -- FastAPI would reject "liked" as
# a malformed uuid with 422 invalid_request before this handler ever ran.
@router.get("/liked", response_model=ApiSuccess[PlaylistDetail])
def get_liked_playlist_route(
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[PlaylistDetail]:
    return ok_response(get_liked_playlist(db, user_id))


# Declared before /{playlist_id}/tracks for the same reason /liked is
# declared before /{playlist_id}: /{playlist_id}/tracks is typed UUID
# below, so a /liked/tracks declared after it would not fall through to
# this route at all -- FastAPI would reject "liked" as a malformed uuid
# with 422 invalid_request before this handler ever ran.
@router.get("/liked/tracks", response_model=ApiSuccess[Paginated[PlaylistPageTrack]])
def list_liked_playlist_tracks_route(
    page: PageRequest = Depends(page_params),  # noqa: B008
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[Paginated[PlaylistPageTrack]]:
    items, page_block = list_liked_playlist_tracks(db, user_id, page)
    return with_image_colors(
        colors, ok_response(Paginated(items=items, page=page_block))
    )


# Declared before /{playlist_id}/track-ids for the same reason /liked/tracks
# is declared before /{playlist_id}/tracks: /{playlist_id}/track-ids is typed
# UUID below, so a /liked/track-ids declared after it would not fall through
# to this route at all -- FastAPI would reject "liked" as a malformed uuid
# with 422 invalid_request before this handler ever ran.
@router.get("/liked/track-ids", response_model=ApiSuccess[Paginated[str]])
def list_liked_playlist_track_ids_route(
    page: PageRequest = Depends(page_params),  # noqa: B008
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[Paginated[str]]:
    items, page_block = list_liked_playlist_track_ids(db, user_id, page)
    return ok_response(Paginated(items=items, page=page_block))


@router.get("/{playlist_id}", response_model=ApiSuccess[PlaylistDetailWithCovers])
def get_playlist_route(
    playlist_id: UUID,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[PlaylistDetailWithCovers]:
    return with_image_colors(
        colors, ok_response(get_playlist(db, user_id, str(playlist_id)))
    )


@router.get(
    "/{playlist_id}/tracks", response_model=ApiSuccess[Paginated[PlaylistPageTrack]]
)
def list_playlist_tracks_route(
    playlist_id: UUID,
    page: PageRequest = Depends(page_params),  # noqa: B008
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[Paginated[PlaylistPageTrack]]:
    items, page_block = list_playlist_tracks(db, user_id, str(playlist_id), page)
    return with_image_colors(
        colors, ok_response(Paginated(items=items, page=page_block))
    )


@router.get("/{playlist_id}/track-ids", response_model=ApiSuccess[Paginated[str]])
def list_playlist_track_ids_route(
    playlist_id: UUID,
    page: PageRequest = Depends(page_params),  # noqa: B008
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[Paginated[str]]:
    items, page_block = list_playlist_track_ids(db, user_id, str(playlist_id), page)
    return ok_response(Paginated(items=items, page=page_block))


@router.patch("/{playlist_id}", response_model=ApiSuccess[Playlist])
def update_playlist_route(
    playlist_id: UUID,
    item: UpdatePlaylistRequest,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[Playlist]:
    return ok_response(update_playlist(db, user_id, str(playlist_id), item))


@router.delete("/{playlist_id}", response_model=ApiSuccess[None])
def delete_playlist_route(
    playlist_id: UUID,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[None]:
    delete_playlist(db, user_id, str(playlist_id))
    return ok_response(None)


# Declared before /{playlist_id}/tracks so the literal path is matched first.
@router.post("/{playlist_id}/tracks/bulk", response_model=ApiSuccess[BulkAddResult])
def add_playlist_tracks_route(
    playlist_id: UUID,
    item: BulkAddPlaylistTracksRequest,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    catalog_db: Client = Depends(get_db),  # noqa: B008
) -> ApiSuccess[BulkAddResult]:
    return ok_response(add_tracks(db, catalog_db, user_id, str(playlist_id), item))


@router.post("/{playlist_id}/tracks", response_model=ApiSuccess[PlaylistPageTrack])
def add_playlist_track_route(
    playlist_id: UUID,
    item: AddPlaylistTrackRequest,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
    catalog_db: Client = Depends(get_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[PlaylistPageTrack]:
    return with_image_colors(
        colors, ok_response(add_track(db, catalog_db, user_id, str(playlist_id), item))
    )


@router.delete("/{playlist_id}/tracks/{track_id}", response_model=ApiSuccess[None])
def remove_playlist_track_route(
    playlist_id: UUID,
    track_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[None]:
    remove_track(db, user_id, str(playlist_id), track_id)
    return ok_response(None)


@router.post("/{playlist_id}/move-track", response_model=ApiSuccess[None])
def move_playlist_track_route(
    playlist_id: UUID,
    item: MovePlaylistTrackRequest,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_user_db),  # noqa: B008
) -> ApiSuccess[None]:
    move_track(db, user_id, str(playlist_id), item)
    return ok_response(None)
