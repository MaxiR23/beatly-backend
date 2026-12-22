# INFO: Image size tiers shared by every model that carries a provider image.

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# Leaf module on purpose: core/thumbnails.py imports it and the models import
# core/thumbnails.py. This file imports nothing from the repo, so there is no
# cycle. Keep it that way.


class ImageTiers(BaseModel):
    # Response only. The three URLs are derived in core/thumbnails.py and
    # never stored; color is read per request from public.image_colors
    # (ADR 021) and is null until it has been computed.
    small: str
    medium: str
    large: str
    color: str | None = None


class StoredImageColor(BaseModel):
    # A row of get_image_colors. The pattern is the same as the CHECK of the
    # table: a stored value that does not match is a failed read, not a
    # color sent to a client. failed_at (since migration 043) tells a key
    # being computed (color and failed_at null) from a recent failure.
    image_key: str
    color: Annotated[str, StringConstraints(pattern=r"^#[0-9a-f]{6}$")] | None
    attempted_at: datetime
    failed_at: datetime | None


# POST /images/colors.
IMAGE_COLORS_LIMIT = 50
_IMAGE_URL_LIMIT = 2048

_ImageUrl = Annotated[str, StringConstraints(min_length=1, max_length=_IMAGE_URL_LIMIT)]


class ImageColorsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    images: list[_ImageUrl] = Field(min_length=1, max_length=IMAGE_COLORS_LIMIT)


class ImageColorStatus(BaseModel):
    # url is the one received. pending: worth asking again. unavailable: a
    # host the server does not allow, an invalid URL or a recent failed
    # download.
    url: str
    color: str | None
    status: Literal["ready", "pending", "unavailable"]


class ImageColorsResult(BaseModel):
    colors: list[ImageColorStatus]
