# INFO: Records the user's feedback on the AI results in Supabase, with a per-user cap.

import logging
from datetime import UTC, datetime, timedelta

from supabase import Client

from core.exceptions import NotFound, RateLimited, UpstreamError
from core.upstream import translate_upstream_errors
from models.ai import AiFeedbackRequest

logger = logging.getLogger(__name__)

# At most _CAP_ROWS stored feedbacks per user in this rolling window.
_CAP_WINDOW = timedelta(hours=1)
_CAP_ROWS = 30


def record_feedback(db: Client, user_id: str, payload: AiFeedbackRequest) -> None:
    # One clock for writing created_at and for the window: the database's or
    # the Docker VM's clock can drift from this one (see docs/testing.md).
    now = datetime.now(UTC)

    with translate_upstream_errors():
        # get_db (service-role) skips RLS on purpose, like error_logs (ADR
        # 013): an owner INSERT policy would let a client write ai_feedback
        # directly and bypass the cap. Isolation is these filters alone, so
        # each starts with user_id / owner_id. The prompt and the comment are
        # never logged.
        recent = (
            db.table("ai_feedback")
            .select("id", count="exact")
            .eq("user_id", user_id)
            .gte("created_at", (now - _CAP_WINDOW).isoformat())
            .limit(1)
            .execute()
        )
        count = recent.count
        # A missing count is not read as 0: that would lift the cap.
        if isinstance(count, bool) or not isinstance(count, int):
            raise UpstreamError()
        # Two simultaneous requests can pass the cap by a few rows; the race
        # is accepted (#191).
        if count >= _CAP_ROWS:
            logger.warning("ai feedback over the cap user_id=%s", user_id)
            raise RateLimited()

        if payload.playlist_id is not None:
            # A playlist that is not the caller's is indistinguishable from
            # one that does not exist. A playlist deleted between this read
            # and the insert is a foreign key error (502), accepted.
            playlist = (
                db.table("playlists")
                .select("id")
                .eq("id", str(payload.playlist_id))
                .eq("owner_id", user_id)
                .limit(1)
                .execute()
            )
            if not playlist.data:
                raise NotFound("playlist_not_found")

        response = (
            db.table("ai_feedback")
            .insert(
                {
                    **payload.model_dump(mode="json"),
                    "user_id": user_id,
                    "created_at": now.isoformat(),
                }
            )
            .execute()
        )
        if not response.data:
            raise UpstreamError()
