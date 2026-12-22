# INFO: Reads the stored color of the images of a response and computes the
# missing ones, after it is sent or, in AI resolve, during its searches
# (ADR 021, ADR 023, ADR 032).

# Two excepts in this module look like the antipattern CLAUDE.md prohibits (an
# except that swallows an error and returns an empty value) and are not:
# - load_image_colors catches UpstreamError and UpstreamTimeout from the read
#   of the color table and lets the response go out with color null. This is
#   the explicit exception the owner decided (B2): a color is decoration, the
#   same degradation as core/cache.py (ADR 006). The WARNING line stays.
#   image_color_statuses (POST /images/colors) does not catch it: there the
#   color is the data asked for.
# - compute_image_colors runs as a background task: there is no caller to
#   return anything to, and the state is not lost, it is persisted in
#   image_colors.failed_at (D7). Its excepts are in _claim and _compute_one.
#   _claim catches UpstreamError and UpstreamTimeout of the claim; _compute_one
#   catches UpstreamError and UpstreamTimeout of the write of its row and a
#   fixed tuple for the image itself (_ImageRejected, httpx.HTTPError,
#   httpx.InvalidURL, OSError, ValueError, Image.DecompressionBombError,
#   SyntaxError); an exception outside them is a bug and escapes to the ASGI
#   server log.
# A third one, _claim_and_compute, catches Exception: it is the whole job of an
# early color (ADR 032), nobody reads its Future, so without it a bug would
# leave no trace. It logs the traceback.
# start_image_color catches the RuntimeError of a pool that cannot take the
# job and only logs it: it runs inside a request that must not fail for a
# color.
# The other log lines carry the class name of the failure and a digest of the
# image key, never a message and never the URL.

import asyncio
import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit

import httpx
from PIL import Image
from pydantic import BaseModel
from supabase import Client

from core.cache import CacheClient, cache_key
from core.config import settings
from core.dominant_color import (
    adjust_for_dark_theme,
    dominant_rgb,
    hex_to_rgb,
    to_hex,
)
from core.exceptions import UpstreamError, UpstreamTimeout
from core.image_color_scope import ImageColorScope
from core.rate_limit import enforce_fixed_window
from core.thumbnails import canonical_small_url, image_key
from core.upstream import translate_upstream_errors
from models.images import ImageColorsResult, ImageColorStatus, StoredImageColor

logger = logging.getLogger(__name__)

_MAX_URL_LENGTH = 2048

# POST /images/colors: requests per user per window (fixed window of one hour).
_STATUSES_PER_HOUR = 120
_HOUR = 60 * 60


# One pool per process, image_color_max_parallel_fetches threads: the only
# limit on simultaneous downloads. A background task waits for its jobs as a
# coroutine, so it does not take a thread of the threadpool the requests
# share, and no task is dropped for lack of room: its jobs wait in the queue.
@lru_cache
def _pool() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(
        max_workers=settings.image_color_max_parallel_fetches,
        thread_name_prefix="image-color",
    )


_pool_lock = threading.Lock()


def _shared_pool() -> ThreadPoolExecutor:
    # lru_cache may build the value twice when several threads ask for the
    # first one at once (the searches of POST /ai/resolve-tracks do): the lock
    # keeps it one pool per process.
    with _pool_lock:
        return _pool()


class _ImageRejected(Exception):
    # Not an AppError on purpose: it never reaches a handler or a client, it
    # is caught in compute_image_colors and stored as a failed attempt.
    pass


def is_color_eligible(url: str) -> bool:
    # The only gate between a URL in a response (which a client can have
    # stored through POST /likes) and a download made by the server: https,
    # an exact allowed hostname, no userinfo, the default port.
    # A malformed URL is not eligible, never an exception: this runs on the
    # path of every request. Control characters are refused before parsing
    # (urlsplit strips \t\r\n silently, and httpx rejects the rest).
    if len(url) > _MAX_URL_LENGTH:
        return False
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        return False
    try:
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https":
        return False
    if hostname is None or parts.username or parts.password:
        return False
    if port not in (None, 443):
        return False
    if hostname not in settings.image_color_allowed_hosts:
        logger.debug("image_color skipped host=%s", hostname)
        return False
    return True


def _key_digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:12]


# The version of the color algorithm, carried by every key stored in
# image_colors (ADR 023). 1 was the HLS adjustment, stored without a
# prefix. A change that changes the stored color of an image bumps it:
# the new keys miss every old row and the images are computed again.
_COLOR_ALGORITHM_VERSION = 2


def _stored_key(key: str) -> str:
    return f"v{_COLOR_ALGORITHM_VERSION}:{key}"


def _main_image_keys(dumped: object) -> list[str]:
    # The top-level image of the data and the tiles of its mosaic, small tier,
    # in order and without repeats. Anything else (a search result has none of
    # them at the top) gives [].
    data = dumped.get("data") if isinstance(dumped, dict) else None
    if not isinstance(data, dict):
        return []
    tiers = [data.get("image"), *(data.get("mosaic") or [])]
    keys: list[str] = []
    for tier in tiers:
        small = tier.get("small") if isinstance(tier, dict) else None
        if isinstance(small, str) and image_key(small) not in keys:
            keys.append(image_key(small))
    return keys


def load_image_colors(db: Client, scope: ImageColorScope, payload: BaseModel) -> None:
    # This dump is the pass that collects the keys: every _tiers() call notes
    # its image in the scope. The real serialization is made by FastAPI
    # afterwards and finds the colors loaded below.
    dumped = payload.model_dump()
    main_keys = _main_image_keys(dumped)

    eligible = {key: url for key, url in scope.seen.items() if is_color_eligible(url)}
    if not eligible:
        scope.loaded = True
        return

    try:
        _read_stored(db, scope, eligible, main_keys)
    except (UpstreamError, UpstreamTimeout) as exc:
        logger.warning(
            "image_colors read failed keys=%d: %s",
            len(eligible),
            type(exc.__cause__).__name__,
        )
        scope.read_failed = True
        scope.loaded = True


def _read_stored(
    db: Client,
    scope: ImageColorScope,
    eligible: dict[str, str],
    main_keys: list[str],
) -> None:
    # Reads the stored rows and sorts the eligible keys into the scope. A
    # failed read raises and leaves the scope untouched: each caller decides.
    stored_keys = {_stored_key(key): key for key in eligible}
    with translate_upstream_errors():
        response = db.rpc("get_image_colors", {"p_keys": list(stored_keys)}).execute()
        rows = [StoredImageColor.model_validate(row) for row in response.data]

    # A row of another key, which = ANY does not return, is ignored.
    rows = [
        row.model_copy(update={"image_key": stored_keys[row.image_key]})
        for row in rows
        if row.image_key in stored_keys
    ]
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=settings.image_color_retry_after)
    abandoned_cutoff = now - timedelta(seconds=settings.image_color_abandoned_after)
    scope.colors = {row.image_key: row.color for row in rows if row.color is not None}
    settled = {
        row.image_key
        for row in rows
        if row.color is not None
        or row.attempted_at
        >= (cutoff if row.failed_at is not None else abandoned_cutoff)
    }
    # A row without color and without failed_at is a key a request claimed
    # and has not written: still queued or downloading, or left hanging by a
    # forced shutdown, a failed write of _compute_one, or an exception outside
    # the tuple _compute_one catches (it escapes before the write). All of
    # them count as in progress during image_color_abandoned_after; after
    # that they go to pending and are claimed again, the main image first and
    # never cut by the cap, because pending is ordered that way. A job still
    # in the queue after that time is claimed again too and can be computed
    # twice (ADR 022).
    scope.in_progress = {
        row.image_key
        for row in rows
        if row.color is None
        and row.failed_at is None
        and row.attempted_at >= abandoned_cutoff
    }
    pending = {key: url for key, url in eligible.items() if key not in settled}
    # The main images go first, in order; the rest keep the order of the
    # response.
    scope.primary = [key for key in main_keys if key in pending]
    scope.pending = {key: pending[key] for key in scope.primary}
    scope.pending.update(
        {key: url for key, url in pending.items() if key not in scope.pending}
    )
    scope.loaded = True


def image_color_statuses(
    db: Client, cache: CacheClient, user_id: str, urls: list[str]
) -> tuple[ImageColorsResult, ImageColorScope]:
    # The stored color of each URL, and the scope with the ones still to be
    # computed, for compute_image_colors after the response. A failed read
    # raises (502/504): the color is the data asked for.
    enforce_fixed_window(
        cache,
        cache_key("image_colors_rate", user_id),
        limit=_STATUSES_PER_HOUR,
        window_seconds=_HOUR,
    )
    # The URL to download is built here, never the one received: see
    # canonical_small_url.
    canonical = [canonical_small_url(url) for url in urls]
    eligible: dict[str, str] = {}
    for url in canonical:
        if url is not None and is_color_eligible(url):
            eligible.setdefault(image_key(url), url)

    scope = ImageColorScope()
    if eligible:
        _read_stored(db, scope, eligible, [])
        # Every pending one is computed: none is cut by the per-request cap.
        scope.primary = list(scope.pending)

    colors = []
    for url, small in zip(urls, canonical, strict=True):
        # None (no size suffix) matches nothing: unavailable.
        key = None if small is None else image_key(small)
        color = scope.colors.get(key)
        if color is not None:
            status = "ready"
        elif key in scope.pending or key in scope.in_progress:
            status = "pending"
        else:
            status = "unavailable"
        colors.append(ImageColorStatus(url=url, color=color, status=status))
    return ImageColorsResult(colors=colors), scope


@lru_cache
def _http_client() -> httpx.Client:
    # No redirects, ever: a redirect would leave the allowed hosts.
    return httpx.Client(
        timeout=settings.image_color_fetch_timeout,
        follow_redirects=False,
        headers={"Accept": "image/*"},
    )


def _fetch_image(url: str) -> bytes:
    max_bytes = settings.image_color_max_bytes
    # The httpx timeout is per phase; this one is for the whole download.
    deadline = time.monotonic() + settings.image_color_fetch_timeout
    with _http_client().stream("GET", url) as response:
        if response.status_code != 200:
            raise _ImageRejected("unexpected status")
        if not response.headers.get("content-type", "").startswith("image/"):
            raise _ImageRejected("not an image")
        declared = response.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > max_bytes:
            raise _ImageRejected("declared length over the cap")
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > max_bytes:
                raise _ImageRejected("body over the cap")
            if time.monotonic() > deadline:
                raise _ImageRejected("download took too long")
    return bytes(body)


async def compute_image_colors(db: Client, scope: ImageColorScope) -> None:
    if not scope.loaded or scope.read_failed or not scope.pending:
        return
    # The main images are never cut by the cap.
    limit = max(settings.image_color_max_per_request, len(scope.primary))
    candidates = list(scope.pending)[:limit]
    now = datetime.now(UTC)
    claimed = await asyncio.to_thread(_claim, db, candidates, now)
    # The database does not promise the order of what it returns: queue in
    # the order of the candidates, so the main image goes first.
    claimed = [key for key in candidates if key in set(claimed)]
    loop = asyncio.get_running_loop()
    await asyncio.gather(
        *(
            loop.run_in_executor(
                _shared_pool(), _compute_one, db, key, scope.pending[key], now
            )
            for key in claimed
        )
    )


def start_image_color(db: Client, url: str) -> None:
    # Queues the color of one image and returns at once: the claim, the
    # download and the write all run in the pool (ADR 032).
    if not is_color_eligible(url):
        return
    key = image_key(url)
    try:
        _shared_pool().submit(_claim_and_compute, db, key, url)
    except RuntimeError as exc:
        # No thread to be had, or the pool is closing. The background task
        # asks for this color again after the response: a color never fails
        # the request.
        logger.warning(
            "image_color job not queued key=%s: %s",
            _key_digest(key),
            type(exc).__name__,
        )


def _claim_and_compute(db: Client, key: str, url: str) -> None:
    try:
        # The claim is made when the job runs, not when it is queued: the time
        # in the queue does not count for image_color_abandoned_after. An
        # empty claim means the color exists or another job has the key.
        now = datetime.now(UTC)
        if _claim(db, [key], now):
            _compute_one(db, key, url, now)
    except Exception:
        # Nobody reads this Future: without this line a bug would be lost.
        logger.exception("image_color job failed key=%s", _key_digest(key))


def _claim(db: Client, candidates: list[str], now: datetime) -> list[str]:
    retry_before = now - timedelta(seconds=settings.image_color_retry_after)
    abandoned_before = now - timedelta(seconds=settings.image_color_abandoned_after)
    stored_keys = {_stored_key(key): key for key in candidates}
    try:
        with translate_upstream_errors():
            response = db.rpc(
                "claim_image_colors",
                {
                    "p_keys": list(stored_keys),
                    "p_attempted_at": now.isoformat(),
                    "p_retry_before": retry_before.isoformat(),
                    "p_abandoned_before": abandoned_before.isoformat(),
                },
            ).execute()
            return [
                stored_keys[row["image_key"]]
                for row in response.data
                if row["image_key"] in stored_keys
            ]
    except (UpstreamError, UpstreamTimeout) as exc:
        logger.warning(
            "image_color claim failed keys=%d: %s",
            len(candidates),
            type(exc.__cause__).__name__,
        )
        return []


def _compute_one(db: Client, key: str, url: str, attempted_at: datetime) -> None:
    # Runs in the pool: downloads, computes and writes the row of ONE image as
    # soon as it is done.
    background = hex_to_rgb(settings.image_color_background)
    color = None
    try:
        data = _fetch_image(url)
        rgb = dominant_rgb(data, max_pixels=settings.image_color_max_pixels)
        color = to_hex(
            adjust_for_dark_theme(
                rgb,
                background=background,
                min_background_contrast=settings.image_color_min_background_contrast,
                min_white_text_contrast=settings.image_color_min_white_text_contrast,
            )
        )
    except (
        _ImageRejected,
        httpx.HTTPError,
        # Does not inherit from HTTPError; defense in depth, the
        # eligibility guard already keeps such URLs out.
        httpx.InvalidURL,
        OSError,
        ValueError,
        Image.DecompressionBombError,
        # How Pillow reports a PNG with broken chunks.
        SyntaxError,
    ) as exc:
        # A type outside this tuple is a bug and is left to escape on
        # purpose, to the server log.
        logger.warning(
            "image_color failed key=%s: %s", _key_digest(key), type(exc).__name__
        )
    else:
        logger.info("image_color computed key=%s color=%s", _key_digest(key), color)
    row = {
        "image_key": _stored_key(key),
        "color": color,
        "attempted_at": attempted_at.isoformat(),
        "failed_at": None if color else datetime.now(UTC).isoformat(),
    }
    try:
        with translate_upstream_errors():
            table = db.table("image_colors")
            if color:
                table.upsert([row], on_conflict="image_key").execute()
            else:
                # A failure never overwrites a color: a second job of the same
                # key (claimed again after image_color_abandoned_after) may
                # have stored one meanwhile. The attempted_at of the claim is
                # this job's token: if another job claimed the key again (a
                # newer claim), this failure does not touch it and the other
                # job decides. The row exists, the claim inserted it
                # (ADR 022).
                (
                    table.update(row)
                    .eq("image_key", row["image_key"])
                    .is_("color", "null")
                    .eq("attempted_at", row["attempted_at"])
                    .execute()
                )
    except (UpstreamError, UpstreamTimeout) as exc:
        # The row stays without color and without failed_at: it counts as in
        # progress during image_color_abandoned_after and is claimed again
        # after that.
        logger.warning(
            "image_color write failed rows=1: %s", type(exc.__cause__).__name__
        )
