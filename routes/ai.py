# INFO: AI endpoints.

from fastapi import APIRouter, Depends

from core.auth import get_current_user_id
from core.cache import CacheClient, get_redis
from core.image_color_dependency import ImageColors, image_colors, with_image_colors
from core.search_provider import SearchProvider, get_search_provider
from models.ai import ResolveTracksRequest, ResolveTracksResult
from models.responses import ApiSuccess, ok_response
from services.ai_resolve_service import resolve_tracks

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/resolve-tracks", response_model=ApiSuccess[ResolveTracksResult])
def resolve_tracks_route(
    payload: ResolveTracksRequest,
    user_id: str = Depends(get_current_user_id),
    provider: SearchProvider = Depends(get_search_provider),  # noqa: B008
    cache: CacheClient = Depends(get_redis),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[ResolveTracksResult]:
    return with_image_colors(
        colors, ok_response(resolve_tracks(provider, cache, user_id, payload))
    )
