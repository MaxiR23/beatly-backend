# INFO: AI endpoints request/response models.

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from core.text import has_control_characters
from models.search import SearchSong

RESOLVE_TRACKS_LIMIT = 50
RESOLVE_TEXT_LIMIT = 200
# Mirror ai_feedback_comment_check, ai_feedback_prompt_check and
# ai_feedback_model_check (055), counted in characters like Python's len.
FEEDBACK_TEXT_LIMIT = 500
FEEDBACK_MODEL_LIMIT = 100
# Line breaks and tabs are allowed in the free text of a feedback.
_TEXT_WHITESPACE = frozenset({"\n", "\r", "\t"})

_ResolveText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=RESOLVE_TEXT_LIMIT
    ),
]
_ModelText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=FEEDBACK_MODEL_LIMIT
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


class ResolvedCandidates(BaseModel):
    # The cached answer of one item: every song that matched, in the order of
    # the provider, with no cap. An empty list is a legitimate "not found",
    # stored so it is not searched again within the TTL. tracks has no default on purpose: an entry written before this
    # shape ({"track": ...}) fails validation and reads as a cache miss.
    tracks: list[SearchSong]


class AiFeedbackRequest(BaseModel):
    # extra="forbid": a user_id (or anything else) in the body is a 422; the
    # user is the one of the token. protected_namespaces=() because the field
    # is called model.
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    kind: Literal["playlist", "session"]
    vote: Literal["up", "down"] | None = None
    reason: (
        Literal["not_what_i_asked", "missing_songs", "wrong_songs", "other"] | None
    ) = None
    mood: Literal["good", "meh", "bad"] | None = None
    comment: str | None = Field(default=None, max_length=FEEDBACK_TEXT_LIMIT)
    prompt: str | None = Field(default=None, max_length=FEEDBACK_TEXT_LIMIT)
    provider: Literal["claude", "openai", "gemini"]
    model: _ModelText
    tracks_requested: int | None = Field(default=None, ge=0)
    tracks_found: int | None = Field(default=None, ge=0)
    playlist_id: UUID | None = None

    @field_validator("comment", "prompt")
    @classmethod
    def _text_without_control_characters(cls, value: str | None) -> str | None:
        if value is not None and has_control_characters(
            value, allowed=_TEXT_WHITESPACE
        ):
            raise ValueError("must not contain control characters")
        return value

    @field_validator("model")
    @classmethod
    def _model_is_one_line(cls, value: str) -> str:
        if has_control_characters(value):
            raise ValueError("must not contain control characters")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> AiFeedbackRequest:
        if self.kind == "playlist" and self.vote is None:
            raise ValueError("a playlist feedback requires a vote")
        if self.kind == "session" and self.mood is None:
            raise ValueError("a session feedback requires a mood")
        if (
            self.tracks_requested is not None
            and self.tracks_found is not None
            and self.tracks_found > self.tracks_requested
        ):
            raise ValueError("tracks_found cannot exceed tracks_requested")
        return self
