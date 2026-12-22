# INFO: AI endpoints.

from fastapi import APIRouter, Depends
from supabase import Client

from core.auth import get_current_user_id
from core.cache import CacheClient, get_redis
from core.database import get_db, get_unplayable_db
from core.image_color_dependency import ImageColors, image_colors, with_image_colors
from core.search_provider import SearchProvider, get_search_provider
from models.ai import AiFeedbackRequest, ResolveTracksRequest, ResolveTracksResult
from models.responses import ApiSuccess, ok_response
from services.ai_feedback_service import record_feedback
from services.ai_resolve_service import resolve_tracks

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/resolve-tracks", response_model=ApiSuccess[ResolveTracksResult])
def resolve_tracks_route(
    payload: ResolveTracksRequest,
    user_id: str = Depends(get_current_user_id),
    provider: SearchProvider = Depends(get_search_provider),  # noqa: B008
    cache: CacheClient = Depends(get_redis),  # noqa: B008
    unplayable_db: Client = Depends(get_unplayable_db),  # noqa: B008
    colors: ImageColors = Depends(image_colors),  # noqa: B008
) -> ApiSuccess[ResolveTracksResult]:
    result = resolve_tracks(
        provider, cache, unplayable_db, colors.jobs_db, user_id, payload
    )
    return with_image_colors(colors, ok_response(result), capped=False)


@router.post("/feedback", response_model=ApiSuccess[None])
def post_feedback(
    payload: AiFeedbackRequest,
    user_id: str = Depends(get_current_user_id),
    db: Client = Depends(get_db),  # noqa: B008
) -> ApiSuccess[None]:
    record_feedback(db, user_id, payload)
    return ok_response(None)
