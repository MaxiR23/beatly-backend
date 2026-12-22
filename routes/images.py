# INFO: Image endpoints.

from fastapi import APIRouter, BackgroundTasks, Depends
from supabase import Client

from core.auth import get_current_user_id
from core.cache import CacheClient, get_redis
from core.image_color_dependency import get_image_color_db, get_image_color_jobs_db
from models.images import ImageColorsRequest, ImageColorsResult
from models.responses import ApiSuccess, ok_response
from services.image_color_service import compute_image_colors, image_color_statuses

router = APIRouter(prefix="/images", tags=["images"])


@router.post("/colors", response_model=ApiSuccess[ImageColorsResult])
def image_colors_route(
    payload: ImageColorsRequest,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
    cache: CacheClient = Depends(get_redis),  # noqa: B008
    db: Client = Depends(get_image_color_db),  # noqa: B008
    jobs_db: Client = Depends(get_image_color_jobs_db),  # noqa: B008
) -> ApiSuccess[ImageColorsResult]:
    # Not the image_colors dependency: this response carries no images, only
    # their colors, and a failed read is an error here.
    result, scope = image_color_statuses(db, cache, user_id, payload.images)
    background_tasks.add_task(compute_image_colors, jobs_db, scope)
    return ok_response(result)
