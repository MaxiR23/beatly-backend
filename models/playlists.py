# INFO: Playlist request/response models.

from typing import Literal

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from core.thumbnails import image_tiers, mosaic_tiers
from models.artist_refs import TrackArtists
from models.images import ImageTiers
from models.likes import TrackMetadata

# A batch cap, not pagination: a client with more tracks than this sends
# more than one request. Enforced by the model, so an over-long batch is
# a 422 before any database call.
BULK_TRACKS_LIMIT = 200

# Both id and title of the virtual "liked songs" playlist. title is
# deliberately not a display string: Playlist.title is non-nullable, and
# the client resolves the visible name with i18n. Defined here, not in the
# service, so models/activity.py can validate against it without a model
# importing a service (#168).
LIKED_PLAYLIST_ID = "liked"


# Mirrors playlists_source_check / playlists_cover_family_check (054), so a
# value outside the CHECK is a 422 instead of a 502.
PlaylistSource = Literal["user", "ai"]
CoverFamily = Literal[
    "energia",
    "calma",
    "fiesta",
    "nostalgia",
    "noche",
    "melancolia",
    "calle",
    "verano",
]


# The cover the app draws for an AI playlist: a mood family and a hue shift.
# Stored flat as cover_family / cover_hue (054); family and hue travel together.
class PlaylistCover(BaseModel):
    family: CoverFamily
    hue: int = Field(ge=-30, le=30)


def fold_cover_columns(data: object) -> object:
    # Folds the two flat columns into the nested cover. A half pair reaches
    # the model and fails as a ValidationError, which the services translate
    # to a 502. Data without the columns (a model_dump, which already carries
    # cover) is returned as it came.
    if isinstance(data, dict) and ("cover_family" in data or "cover_hue" in data):
        folded = {k: v for k, v in data.items() if k not in _COVER_COLUMNS}
        family = data.get("cover_family")
        hue = data.get("cover_hue")
        folded["cover"] = (
            None if family is None and hue is None else {"family": family, "hue": hue}
        )
        return folded
    return data


_COVER_COLUMNS = ("cover_family", "cover_hue")


class Playlist(BaseModel):
    id: str
    owner_id: str
    title: str
    description: str | None = None
    is_public: bool = False
    created_at: str
    updated_at: str
    # Defaults keep the models built by hand (the liked playlist) at
    # "user" with no cover. cover is folded from cover_family/cover_hue.
    source: PlaylistSource = "user"
    cover: PlaylistCover | None = None

    @model_validator(mode="before")
    @classmethod
    def _fold_cover(cls, data: object) -> object:
        return fold_cover_columns(data)

    @field_validator("is_public", mode="before")
    @classmethod
    def _null_is_public_is_false(cls, value: object) -> object:
        # The column is nullable with a default of false. Rows written by
        # this API always set it, but a row predating the domain can hold
        # a literal null, which means the same thing as false.
        return False if value is None else value


# Item of GET /playlists only. thumbnail_urls is required, no default, so
# list_playlists() cannot forget it; Playlist stays the shape of POST and
# PATCH, which do not carry the mosaic (#160). The detail endpoint carries
# it through PlaylistDetailWithCovers below (#168).
class PlaylistListItem(Playlist):
    thumbnail_urls: list[str]

    # image and mosaic are derived when the response is serialized, from the
    # legacy fields.
    # A computed field never goes in a model that is a request or that is
    # dumped to the database.
    @computed_field
    @property
    def mosaic(self) -> list[ImageTiers]:
        return mosaic_tiers(self.thumbnail_urls)


# Catalog fields read from public.tracks. Internal DTO of
# PlaylistWithTracks (the public share): it carries id because the catalog
# row has it, and services/public_service.py drops it before responding.
# No endpoint returns it with id (#174).
class PlaylistTrack(BaseModel):
    id: str
    track_id: str
    title: str
    artists: TrackArtists
    album: str
    album_id: str
    duration_seconds: int
    thumbnail_url: str
    # 1-based index across the whole playlist in order_key order (global,
    # not per page), computed on read, not a stored value; not a stable
    # identifier (#137, #139).
    position: int


# Same shape as PlaylistTrack minus id: the internal catalog uuid never
# crosses an endpoint boundary (docs/api/conventions.md, "Track identity").
# GET /playlists/{id}/tracks and GET /playlists/liked/tracks are new
# endpoints with no shape-parity precedent, so they follow the rule as
# written. It is the track returned by the two paginated /tracks GETs and
# by POST /playlists/{id}/tracks (#139, #174).
class PlaylistPageTrack(BaseModel):
    track_id: str
    title: str
    artists: TrackArtists
    album: str
    album_id: str
    duration_seconds: int
    thumbnail_url: str
    # 1-based index across the whole playlist in order_key order (global,
    # not per page), computed on read, not a stored value; not a stable
    # identifier (#137, #139).
    position: int

    @computed_field
    @property
    def image(self) -> ImageTiers | None:
        return image_tiers(self.thumbnail_url)


class PlaylistDetail(Playlist):
    total_count: int
    # The sum of duration_seconds across every track in the playlist.
    # Calculated by the database, not derived from any track list read in
    # Python -- this model carries no tracks at all (#139).
    total_duration_seconds: int


# Response of GET /playlists/{playlist_id} only. thumbnail_urls is required,
# no default, so get_playlist() cannot forget it; PlaylistDetail stays the
# shape of GET /playlists/liked (there is no mosaic RPC for likes) and the
# base of PlaylistWithTracks (#168).
class PlaylistDetailWithCovers(PlaylistDetail):
    thumbnail_urls: list[str]

    @computed_field
    @property
    def mosaic(self) -> list[ImageTiers]:
        return mosaic_tiers(self.thumbnail_urls)


# The public share's internal DTO: get_public_playlist() still returns the
# tracks and has_more the shrunk PlaylistDetail above dropped, capped at
# _TRACKS_LIMIT, because GET /public/playlists/{playlist_id} keeps
# returning its tracks inline. No owner-facing endpoint uses this as a
# response_model (#139).
class PlaylistWithTracks(PlaylistDetail):
    tracks: list[PlaylistTrack]
    has_more: bool


class UpdatePlaylistRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    is_public: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def _reject_null_title(cls, data: object) -> object:
        # title is non-nullable on Playlist: omitting it from the body
        # leaves it unchanged, but an explicit null must be rejected here
        # rather than reaching the database as an invalid update.
        if isinstance(data, dict) and data.get("title", False) is None:
            raise ValueError("title must not be null")
        return data


# The catalog metadata a track is written with, plus the provider id it is
# keyed on. Reuses TrackMetadata, the same shape POST /likes and a play event
# take; a like references the same catalog (tracks) row this write upserts.
# SEE: models/likes.py
class AddPlaylistTrackRequest(TrackMetadata):
    track_id: str

    # Narrowed from TrackMetadata's int | None. PlaylistTrack.duration_seconds
    # is not nullable, so a track stored without one would read back as a 502
    # from GET /playlists/{id}/tracks, and nothing here fills it in
    # afterwards: the duration comes from the body, not from a catalog
    # lookup. Requiring it makes that a 422 before the write instead.
    duration_seconds: int


class BulkAddPlaylistTracksRequest(BaseModel):
    tracks: list[AddPlaylistTrackRequest] = Field(
        min_length=1, max_length=BULK_TRACKS_LIMIT
    )


class CreatePlaylistRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = None
    is_public: bool = False
    source: PlaylistSource = "user"
    cover: PlaylistCover | None = None
    # Loaded right after the insert, same item shape and cap as the bulk add.
    tracks: list[AddPlaylistTrackRequest] | None = Field(
        default=None, min_length=1, max_length=BULK_TRACKS_LIMIT
    )

    @model_validator(mode="after")
    def _cover_matches_source(self) -> CreatePlaylistRequest:
        if self.source == "ai" and self.cover is None:
            raise ValueError("an ai playlist requires a cover")
        if self.source == "user" and self.cover is not None:
            raise ValueError("a user playlist has no cover")
        return self


# Counts rather than the added rows: the caller sent the metadata, so the
# only new information is how much of the batch actually landed.
class BulkAddResult(BaseModel):
    added: int
    skipped: int


class MovePlaylistTrackRequest(BaseModel):
    # Positions are 1-based, matching the move_playlist_track RPC's indices.
    # The upper bound depends on the playlist, so it is checked in the
    # service; only the lower bound can be fixed here.
    old_position: int = Field(ge=1)
    new_position: int = Field(ge=1)


class OwnedPlaylistIds(BaseModel):
    playlist_ids: list[str]
