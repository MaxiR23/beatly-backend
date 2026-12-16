# INFO: Records a track a user cannot play and hides the recorded ones from the lists the backend picks (ADR 031).

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol, TypeVar

from supabase import Client

from core.exceptions import UpstreamError, UpstreamTimeout
from core.upstream import translate_upstream_errors

logger = logging.getLogger(__name__)


class _HasTrackId(Protocol):
    track_id: str


_T = TypeVar("_T", bound=_HasTrackId)


# Ids per query. in_() goes into the query string and the gateway rejects a
# long one (414). With ids of 11 characters, quoted and comma-separated (about
# 14 characters each), 400 ids make a filter of about 5.6 KB, the size of the
# one the repo already sends with 150 uuids (playlist_service.py, about 5.9
# KB). Measured against the local stack: 500 ids are answered, 600 are
# rejected. Up to 400 distinct ids is one query, which is every list but the
# extreme case of AI resolve (50 items x the candidates of a search). That case
# is a bounded deviation from "one query per request" (ADR 031).
_BLOCKED_BATCH_SIZE = 400


@dataclass(frozen=True)
class BlockedTracks:
    # What one lookup found. failed is True when the read did not work: ids is
    # then empty and the list goes out unfiltered, which the router must not
    # let anybody cache (ADR 031). A lookup with no ids to ask is not failed.
    ids: frozenset[str] = frozenset()
    failed: bool = False

    def __contains__(self, track_id: object) -> bool:
        return track_id in self.ids


def record_unplayable_track(db: Client, track_id: str, reason: str) -> int:
    # One atomic upsert in the database (migration 056): two reports at the
    # same time both count. Returns the new report_count.
    with translate_upstream_errors():
        response = db.rpc(
            "record_unplayable_track", {"p_track_id": track_id, "p_reason": reason}
        ).execute()

    count = response.data
    # bool is an int: True would pass the isinstance check.
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise UpstreamError()
    return count


def blocked_track_ids(db: Client, track_ids: Iterable[str]) -> BlockedTracks:
    ids = sorted(set(track_ids))
    if not ids:
        return BlockedTracks()

    # Deliberate, bounded exception to "no except that returns empty"
    # (CLAUDE.md): the issue (#252) asks that a failed lookup logs and does
    # not block the response. "Nothing blocked" means serving the list as it
    # was before the blocked list existed, not inventing an empty one. Only
    # UpstreamError and UpstreamTimeout are caught, anything else escapes.
    # If any batch fails the whole lookup is failed, with no ids: never a
    # partial filter. The log line carries the count of ids and the class name
    # of the cause, never the exception text nor the ids. Same pattern as
    # load_image_colors() (ADR 021); ADR 031.
    blocked: set[str] = set()
    try:
        with translate_upstream_errors():
            for start in range(0, len(ids), _BLOCKED_BATCH_SIZE):
                response = (
                    db.table("unplayable_tracks")
                    .select("track_id")
                    .in_("track_id", ids[start : start + _BLOCKED_BATCH_SIZE])
                    .execute()
                )
                blocked.update(row["track_id"] for row in response.data)
    except (UpstreamError, UpstreamTimeout) as exc:
        logger.warning(
            "unplayable_tracks read failed ids=%d: %s",
            len(ids),
            type(exc.__cause__ or exc).__name__,
        )
        return BlockedTracks(failed=True)
    return BlockedTracks(frozenset(blocked))


def without_blocked(db: Client, tracks: Sequence[_T]) -> tuple[list[_T], bool]:
    # A new list in the same order; the input is not touched. One query. The
    # flag is True when the lookup failed and the list is the unfiltered one.
    blocked = blocked_track_ids(db, (track.track_id for track in tracks))
    return [t for t in tracks if t.track_id not in blocked], blocked.failed
