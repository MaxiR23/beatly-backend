# INFO: Search endpoint.

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from supabase import Client

from core.auth import get_current_user_id
from core.cache import CacheClient, get_redis
from core.cache_control import set_max_age
from core.database import get_unplayable_db
from core.image_color_dependency import ImageColors, image_colors, with_image_colors
from core.search_provider import SearchProvider, get_search_provider
from models.responses import ApiSuccess, ok_response
from models.search import SearchResult
from services.search_service import search

router = APIRouter(prefix="/search", tags=["search"])


@router.get("", response_model=ApiSuccess[SearchResult])
def search_route(
    q: Annotated[str, Query(min_length=1)],
    response: Response,
    # Access policy only: not passed to the service, does not affect the
    # response. This endpoint does not personalize results.
    user_id: str = Depends(get_current_user_id),
    provider: SearchProvider = Depends(get_search_provider),  # noqa: B008
    cache: CacheClient = Depends(get_redis),  # noqa: B008
    unplayable_db: Client = Depends(get_unplayable_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[SearchResult]:
    value, remaining, unfiltered = search(provider, cache, unplayable_db, q)
    # A list the blocked lookup could not filter is never cached (ADR 031).
    set_max_age(response, None if unfiltered else remaining)
    return with_image_colors(colors, ok_response(value))
