# test/core/test_rate_limit.py
#
# Tests for the fixed-window limiter.
#
# Tested:
# - The window is SET NX EX, INCR and TTL in one transactional pipeline; a key
#   with no TTL (-1) gets an EXPIRE
# - The count at the limit passes; one over raises RateLimited
# - A RedisError, or a reply that is not an int, fails open with a WARNING
#   that holds the class name only
#
# What is covered:
# - core/rate_limit.py
#
# Run with: pytest test/core/test_rate_limit.py -v
#
# SEE: core/rate_limit.py

import logging
from unittest.mock import MagicMock, call

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from core.exceptions import RateLimited
from core.rate_limit import enforce_fixed_window


def _cache(reply):
    cache = MagicMock()
    cache.pipeline.return_value.execute.return_value = reply
    return cache


def test_the_window_is_set_nx_ex_then_incr_in_a_transaction():
    cache = _cache([True, 1, 3600])

    enforce_fixed_window(cache, "k", limit=20, window_seconds=3600)

    cache.pipeline.assert_called_once_with(transaction=True)
    pipe = cache.pipeline.return_value
    assert pipe.mock_calls == [
        call.set("k", 0, ex=3600, nx=True),
        call.incr("k"),
        call.ttl("k"),
        call.execute(),
    ]
    cache.expire.assert_not_called()


def test_the_count_at_the_limit_passes():
    enforce_fixed_window(_cache([False, 20, 100]), "k", limit=20, window_seconds=3600)


def test_one_over_the_limit_raises_rate_limited():
    with pytest.raises(RateLimited):
        enforce_fixed_window(
            _cache([False, 21, 100]), "k", limit=20, window_seconds=3600
        )


def test_a_redis_error_fails_open_and_logs_the_class(caplog):
    cache = _cache(None)
    cache.pipeline.return_value.execute.side_effect = RedisConnectionError("secret")

    with caplog.at_level(logging.WARNING, logger="core.rate_limit"):
        enforce_fixed_window(cache, "k", limit=20, window_seconds=3600)

    assert "ConnectionError" in caplog.text
    assert "secret" not in caplog.text


def test_an_unexpected_reply_fails_open(caplog):
    with caplog.at_level(logging.WARNING, logger="core.rate_limit"):
        enforce_fixed_window(
            _cache([True, "21", 100]), "k", limit=20, window_seconds=3600
        )

    assert "unexpected reply" in caplog.text


def test_a_key_without_ttl_gets_its_expire():
    cache = _cache([False, 3, -1])

    enforce_fixed_window(cache, "k", limit=20, window_seconds=3600)

    cache.expire.assert_called_once_with("k", 3600)


def test_a_failing_expire_fails_open(caplog):
    cache = _cache([False, 3, -1])
    cache.expire.side_effect = RedisConnectionError("secret")

    with caplog.at_level(logging.WARNING, logger="core.rate_limit"):
        enforce_fixed_window(cache, "k", limit=1, window_seconds=3600)

    assert "ConnectionError" in caplog.text
    assert "secret" not in caplog.text
