# INFO: Resolves songs an AI named (artist and title) to songs of the external provider.

import hashlib
import json
import logging
from collections import Counter
from dataclasses import dataclass

from core.cache import (
    CacheClient,
    cache_get_many,
    cache_key,
    cache_set_many,
)
from core.config import settings
from core.exceptions import UpstreamError, UpstreamTimeout
from core.parallel import run_parallel
from core.provider_session import provider_call_deadline
from core.rate_limit import enforce_fixed_window
from core.search_provider import SearchProvider, provider_search
from core.text import artist_matches, normalize_for_match, title_matches
from core.upstream import translate_upstream_errors
from models.ai import (
    ResolvedTrack,
    ResolveTrackItem,
    ResolveTracksRequest,
    ResolveTracksResult,
)
from models.search import SearchSong
from services.search_service import song_rows

logger = logging.getLogger(__name__)

# Requests per user per window (fixed window of one hour).
_RESOLVE_PER_HOUR = 20
_HOUR = 60 * 60

# Same TTL as a cached search: rankings shift.
_RESOLVE_TTL_SECONDS = 60 * 60

# Same value and rule as services/track_service.py::_ATV and the collector's
# AUDIO_VIDEO_TYPE: only the audio of a song, never a video of it.
_ATV = "MUSIC_VIDEO_TYPE_ATV"


@dataclass(frozen=True)
class _Failed:
    timed_out: bool
    # The original exception (the provider's, under the translated one), kept
    # so a total failure can chain it and the log has the traceback.
    cause: BaseException


def resolve_tracks(
    provider: SearchProvider,
    cache: CacheClient,
    user_id: str,
    payload: ResolveTracksRequest,
) -> ResolveTracksResult:
    # First: the body was validated already and the provider is not touched.
    enforce_fixed_window(
        cache,
        cache_key("ai_resolve_rate", user_id),
        limit=_RESOLVE_PER_HOUR,
        window_seconds=_HOUR,
    )

    # Distinct items by normalized artist and title, in order of first
    # appearance; the first one that produced a key is the query.
    first_by_key: dict[str, ResolveTrackItem] = {}
    item_keys: list[str] = []
    for item in payload.tracks:
        key = _item_key(item)
        item_keys.append(key)
        first_by_key.setdefault(key, item)
    keys = list(first_by_key)

    answers: dict[str, ResolvedTrack | _Failed] = {}
    for key, cached in zip(
        keys, cache_get_many(cache, keys, ResolvedTrack), strict=True
    ):
        if cached is not None:
            answers[key] = cached

    misses = [key for key in keys if key not in answers]
    searched = run_parallel(
        lambda key: _search_one(provider, first_by_key[key]),
        misses,
        max_workers=settings.ai_resolve_concurrency,
    )
    fresh: dict[str, ResolvedTrack] = {}
    failures: list[_Failed] = []
    for key, outcome in zip(misses, searched, strict=True):
        answers[key] = outcome
        if isinstance(outcome, _Failed):
            failures.append(outcome)
        else:
            fresh[key] = outcome

    if failures:
        # Counters and class names only: never the artist, the title or the
        # exception text.
        causes = Counter(type(failure.cause).__name__ for failure in failures)
        logger.warning(
            "ai resolve searches failed=%d of=%d timeouts=%d causes=%s",
            len(failures),
            len(misses),
            sum(1 for failure in failures if failure.timed_out),
            ",".join(f"{name}:{count}" for name, count in sorted(causes.items())),
        )
        # Nothing answered, not even the cache: the contract's error, not a
        # 200 with everything missing. Nothing is written.
        if len(failures) == len(keys):
            # Chained to the original cause, like GET /search, so the global
            # handler logs the traceback of the origin.
            if all(failure.timed_out for failure in failures):
                raise UpstreamTimeout() from failures[0].cause
            first_error = next(f for f in failures if not f.timed_out)
            raise UpstreamError() from first_error.cause

    # Failures are never cached; the legitimate "not found" is.
    cache_set_many(cache, fresh, ttl=_RESOLVE_TTL_SECONDS)

    found: list[SearchSong] = []
    seen: set[str] = set()
    not_found = 0
    for key in item_keys:
        answer = answers[key]
        track = answer.track if isinstance(answer, ResolvedTrack) else None
        if track is None:
            not_found += 1
        elif track.track_id not in seen:
            seen.add(track.track_id)
            found.append(track)
    return ResolveTracksResult(found=found, not_found=not_found)


def _item_key(item: ResolveTrackItem) -> str:
    # A hash of the JSON pair, not hashed_key(): that one cuts the text at
    # 200 characters, and artist + title can reach 400, so two items could
    # share a key. The pair has no separator ambiguity either.
    pair = [normalize_for_match(item.artist), normalize_for_match(item.title)]
    digest = hashlib.sha256(json.dumps(pair, ensure_ascii=False).encode()).hexdigest()
    return cache_key("ai_resolve", digest)


def _search_one(
    provider: SearchProvider, item: ResolveTrackItem
) -> ResolvedTrack | _Failed:
    try:
        with (
            provider_call_deadline(settings.ai_resolve_search_timeout),
            translate_upstream_errors(),
        ):
            candidates = song_rows(
                provider_search(provider, f"{item.artist} {item.title}", filter="songs")
            )
    except (UpstreamError, UpstreamTimeout) as exc:
        # Deliberate, bounded exception to "no except that returns empty"
        # (#250, ADR 030): one failed search is one not-found item, the
        # rest still resolve. It never hides a total failure: resolve_tracks
        # raises the contract's error when nothing answered. Not cached.
        return _Failed(
            timed_out=isinstance(exc, UpstreamTimeout),
            cause=exc.__cause__ or exc,
        )
    return ResolvedTrack(track=_first_match(candidates, item.artist, item.title))


def _first_match(
    candidates: list[tuple[dict, SearchSong]], artist: str, title: str
) -> SearchSong | None:
    # Audio of a song, by that artist AND with that title: the first row that
    # meets the three.
    for row, song in candidates:
        if (
            row.get("videoType") == _ATV
            and artist_matches(artist, [ref.name for ref in song.artists])
            and title_matches(title, song.title)
        ):
            return song
    return None
