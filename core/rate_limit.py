# INFO: Fixed-window request limiter on Redis.

import logging

from redis.exceptions import RedisError

from core.cache import CacheClient
from core.exceptions import RateLimited

logger = logging.getLogger(__name__)


def enforce_fixed_window(
    cache: CacheClient, key: str, *, limit: int, window_seconds: int
) -> None:
    # SET NX EX + INCR inside MULTI, not INCR followed by a separate EXPIRE:
    # if Redis went down between the two, the key would be left with no TTL
    # and the user limited forever. Here the two commands go together or not
    # at all, the TTL is fixed when the key is created and INCR keeps it.
    # A rejected request increments too (the window does not reward retrying).
    # TTL rides in the same MULTI: a key that somehow has none (-1) gets its
    # EXPIRE, so no key is ever left without a window.
    try:
        pipe = cache.pipeline(transaction=True)
        pipe.set(key, 0, ex=window_seconds, nx=True)
        pipe.incr(key)
        pipe.ttl(key)
        _, count, ttl = pipe.execute()
        if ttl == -1:
            cache.expire(key, window_seconds)
    except RedisError as exc:
        # Fails open, like cache_get (ADR 006): a Redis outage must not take
        # the endpoint down. Only the class name is logged.
        logger.warning("rate limit check failed key=%s: %s", key, type(exc).__name__)
        return
    if not isinstance(count, int):
        # Redis answers INCR with an int; anything else is unexpected, and it
        # fails open like an outage.
        logger.warning("rate limit check failed key=%s: unexpected reply", key)
        return
    if count > limit:
        raise RateLimited()
