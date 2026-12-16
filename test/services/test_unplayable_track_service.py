# test/services/test_unplayable_track_service.py
#
# Tests for the unplayable tracks helper (ADR 031).
#
# Tested:
# - blocked_track_ids makes no query for no ids, one query with the distinct
#   ids sorted, and returns the ids the table holds
# - A failed read (connection, timeout, API error) logs the count and the
#   class name, never the text, and blocks nothing but is reported as failed
#   (an empty lookup is not failed); any other error escapes
# - Up to 400 distinct ids are one query and more are batches of 400, with the
#   union of the blocked ones; a failing batch fails the whole lookup
# - without_blocked keeps the order, does not mutate its input and reports
#   the failure of the lookup
# - record_unplayable_track returns the count of the rpc and rejects a
#   missing, boolean or non-positive one with UpstreamError
#
# What is covered:
# - services/unplayable_track_service.py; the endpoints are in
#   test/routes/. The query against the real schema is in
#   test/integration/test_tracks_integration.py
#
# Run with: pytest test/services/test_unplayable_track_service.py -v
#
# SEE: services/unplayable_track_service.py

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from postgrest.exceptions import APIError

from core.exceptions import UpstreamError
from services.unplayable_track_service import (
    BlockedTracks,
    blocked_track_ids,
    record_unplayable_track,
    without_blocked,
)
from test.conftest import FakeUnplayableDb


def test_blocked_track_ids_with_no_ids_makes_no_query():
    db = FakeUnplayableDb()

    assert blocked_track_ids(db, []) == BlockedTracks()
    assert db.calls == []


def test_blocked_track_ids_queries_once_with_distinct_ids():
    db = FakeUnplayableDb()
    db.blocked = {"b", "z"}

    result = blocked_track_ids(db, iter(["b", "a", "b", "c"]))

    assert result == BlockedTracks(frozenset({"b"}))
    assert "b" in result
    assert "a" not in result
    assert db.calls == [["a", "b", "c"]]


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("secret-detail"),
        httpx.ReadTimeout("secret-detail"),
        APIError({"message": "secret-detail"}),
    ],
)
def test_blocked_track_ids_failure_logs_the_class_only_and_blocks_nothing(
    error, caplog
):
    db = FakeUnplayableDb()
    db.blocked = {"a"}
    db.error = error

    with caplog.at_level(logging.WARNING):
        result = blocked_track_ids(db, ["a", "b"])

    assert result == BlockedTracks(failed=True)
    assert "unplayable_tracks read failed ids=2" in caplog.text
    assert type(error).__name__ in caplog.text
    assert "secret-detail" not in caplog.text


def test_blocked_track_ids_lets_other_errors_escape():
    db = FakeUnplayableDb()
    db.error = RuntimeError("bug")

    with pytest.raises(RuntimeError):
        blocked_track_ids(db, ["a"])


def test_blocked_track_ids_400_ids_are_one_query_and_401_are_two():
    db = FakeUnplayableDb()
    ids = [f"t{n:04d}" for n in range(401)]
    db.blocked = {ids[0], ids[399], ids[400]}

    one = blocked_track_ids(db, ids[:400])
    assert len(db.calls) == 1
    assert len(db.calls[0]) == 400
    assert one.ids == frozenset({ids[0], ids[399]})

    db.calls.clear()
    two = blocked_track_ids(db, ids)

    assert [len(call) for call in db.calls] == [400, 1]
    # The union of the batches, nothing lost at the edge.
    assert two == BlockedTracks(frozenset({ids[0], ids[399], ids[400]}))


def test_blocked_track_ids_a_failing_second_batch_fails_the_whole_lookup(caplog):
    db = FakeUnplayableDb()
    ids = [f"t{n:04d}" for n in range(401)]
    db.blocked = {ids[0], ids[400]}
    db.error_on_call = 2
    db.error = httpx.ConnectError("secret-detail")

    with caplog.at_level(logging.WARNING):
        result = blocked_track_ids(db, ids)

    # Never a partial filter: no ids, one warning with the whole count.
    assert result == BlockedTracks(failed=True)
    assert len(db.calls) == 2
    assert caplog.text.count("unplayable_tracks read failed ids=401") == 1
    assert "secret-detail" not in caplog.text


def test_without_blocked_keeps_order_and_does_not_mutate_the_input():
    db = FakeUnplayableDb()
    db.blocked = {"b"}
    tracks = [SimpleNamespace(track_id=t) for t in ("c", "b", "a")]
    original = list(tracks)

    result, failed = without_blocked(db, tracks)

    assert [t.track_id for t in result] == ["c", "a"]
    assert failed is False
    assert tracks == original
    assert len(db.calls) == 1


def test_without_blocked_reports_a_failed_lookup_with_the_list_unfiltered():
    db = FakeUnplayableDb()
    db.blocked = {"b"}
    db.error = httpx.ConnectError("x")
    tracks = [SimpleNamespace(track_id=t) for t in ("c", "b")]

    result, failed = without_blocked(db, tracks)

    assert result == tracks
    assert failed is True


def test_without_blocked_with_no_tracks_is_not_a_failure():
    result, failed = without_blocked(FakeUnplayableDb(), [])

    assert result == []
    assert failed is False


def _rpc_db(data):
    db = MagicMock()
    db.rpc.return_value.execute.return_value = MagicMock(data=data)
    return db


def test_record_unplayable_track_returns_the_count():
    db = _rpc_db(3)

    assert record_unplayable_track(db, "abc", "login_required") == 3
    db.rpc.assert_called_once_with(
        "record_unplayable_track", {"p_track_id": "abc", "p_reason": "login_required"}
    )


@pytest.mark.parametrize("data", [True, None, 0, [], "1"])
def test_record_unplayable_track_rejects_a_count_that_is_not_a_positive_int(data):
    with pytest.raises(UpstreamError):
        record_unplayable_track(_rpc_db(data), "abc", "login_required")
