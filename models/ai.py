# INFO: AI endpoints request/response models.

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints, field_validator

from core.text import has_control_characters
from models.search import SearchSong

RESOLVE_TRACKS_LIMIT = 50
RESOLVE_TEXT_LIMIT = 200

_ResolveText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=RESOLVE_TEXT_LIMIT
    ),
]


class ResolveTrackItem(BaseModel):
    # Length is measured after strip and the trimmed value is the one used.
    artist: _ResolveText
    title: _ResolveText

    @field_validator("artist", "title")
    @classmethod
    def _no_control_characters(cls, value: str) -> str:
        # Rejects instead of cleaning: the text becomes a provider query.
        if has_control_characters(value):
            raise ValueError("must not contain control characters")
        return value


class ResolveTracksRequest(BaseModel):
    tracks: list[ResolveTrackItem] = Field(
        min_length=1, max_length=RESOLVE_TRACKS_LIMIT
    )


class ResolveTracksResult(BaseModel):
    found: list[SearchSong]
    not_found: int


class ResolvedTrack(BaseModel):
    # The cached answer of one item. A legitimate "not found" is stored as
    # track: null, so it is not searched again within the TTL.
    track: SearchSong | None
