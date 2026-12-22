# test/services/test_ai_resolve_service.py
#
# Tests for the pieces of the AI song resolution that the route tests do not
# reach by themselves.
#
# Tested:
# - The cache key is the same for items that differ only in case, accents
#   and spacing, and different for items that differ only past 200 combined
#   characters
# - not_found counts the items that did not resolve; a repeated item counts
#   once per appearance only when it does not resolve, and a repeated
#   track_id counts nothing
# - A total failure is a timeout only when every failure was a timeout, and
#   it keeps the original exception as __cause__
# - The partial-failure warning carries the cause class names, not the text
# - Writing the candidates to the cache notes none of their images in the color
#   scope of the request, which stays active
#
# What is covered:
# - services/ai_resolve_service.py; the endpoint is in test/routes/test_ai.py
#
# Run with: pytest test/services/test_ai_resolve_service.py -v
#
# SEE: services/ai_resolve_service.py

import contextvars
import logging
from unittest.mock import MagicMock

import pytest
import requests

from core.config import settings
from core.exceptions import UpstreamError, UpstreamTimeout
from core.image_color_scope import observe_image, open_image_color_scope
from core.search_provider import PROVIDER_ERRORS
from models.ai import ResolveTrackItem, ResolveTracksRequest
from services.ai_resolve_service import _item_key, resolve_tracks
from test.conftest import FakeImageColorDb, FakeUnplayableDb

_ServerError = PROVIDER_ERRORS[0]


def _item(artist, title):
    return ResolveTrackItem(artist=artist, title=title)


def _cache():
    cache = MagicMock()
    cache.mget.side_effect = lambda keys: [None] * len(keys)
    cache.pipeline.return_value.execute.return_value = [True, 1, 3600]
    return cache


def _row(video_id, artist, title="T"):
    return {
        "videoId": video_id,
        "title": title,
        "videoType": "MUSIC_VIDEO_TYPE_ATV",
        "artists": [{"id": "a", "name": artist}],
        "album": {"name": "Al", "id": "al"},
        "duration_seconds": 100,
        "thumbnails": [{"url": "https://example.com/x.jpg"}],
    }


def _resolve(provider, items):
    return resolve_tracks(
        provider,
        _cache(),
        FakeUnplayableDb(),
        MagicMock(),
        "user",
        ResolveTracksRequest(tracks=items),
    )


def test_the_key_ignores_case_accents_and_spacing():
    assert _item_key(_item("Beyoncé", "Halo")) == _item_key(_item("beyonce ", "HALO"))
    assert _item_key(_item("Beyoncé  Halo", "x")) == _item_key(
        _item("beyonce halo", "x")
    )


def test_the_key_tells_apart_texts_that_differ_only_past_200_characters():
    long = "a" * 200
    assert _item_key(_item(long, "x" * 150 + "1")) != _item_key(
        _item(long, "x" * 150 + "2")
    )


def test_the_key_has_no_separator_ambiguity():
    assert _item_key(_item("a b", "c")) != _item_key(_item("a", "b c"))


def test_not_found_counts_unresolved_items_and_a_repeated_track_id_counts_nothing():
    provider = MagicMock()
    provider.search.side_effect = lambda q, filter=None: (
        [_row("same", "A", q.split()[1])] if q in ("A One", "A Two") else []
    )

    result = _resolve(
        provider, [_item("A", "One"), _item("A", "Two"), _item("B", "None")]
    )

    assert [s.track_id for s in result.found] == ["same"]
    assert result.not_found == 1


def test_a_repeated_item_that_does_not_resolve_counts_each_time():
    provider = MagicMock()
    provider.search.return_value = []

    result = _resolve(provider, [_item("A", "One"), _item("a", "one")])

    assert result.not_found == 2
    provider.search.assert_called_once()


def test_a_total_failure_of_timeouts_only_is_a_timeout():
    provider = MagicMock()
    provider.search.side_effect = requests.exceptions.ReadTimeout("slow")

    with pytest.raises(UpstreamTimeout):
        _resolve(provider, [_item("A", "One"), _item("B", "Two")])


def test_a_total_failure_with_any_other_error_is_an_upstream_error():
    provider = MagicMock()
    provider.search.side_effect = [
        requests.exceptions.ReadTimeout("slow"),
        _ServerError("boom"),
    ]

    with pytest.raises(UpstreamError):
        _resolve(provider, [_item("A", "One"), _item("B", "Two")])


def test_a_total_failure_keeps_the_original_exception_as_its_cause():
    slow = requests.exceptions.ReadTimeout("slow")
    provider = MagicMock()
    provider.search.side_effect = slow
    with pytest.raises(UpstreamTimeout) as timeout:
        _resolve(provider, [_item("A", "One"), _item("B", "Two")])
    assert timeout.value.__cause__ is slow

    boom = _ServerError("boom")
    provider.search.side_effect = [requests.exceptions.ReadTimeout("slow"), boom]
    with pytest.raises(UpstreamError) as error:
        _resolve(provider, [_item("A", "One"), _item("B", "Two")])
    assert error.value.__cause__ is boom


def test_the_partial_failure_warning_has_the_cause_classes_and_no_user_text(caplog):
    provider = MagicMock()

    def search(q, filter=None):
        value = provider.search.answers[q]
        if isinstance(value, Exception):
            raise value
        return value

    provider.search.side_effect = search
    provider.search.answers = {
        "Secret Artist Secret Title": requests.exceptions.ReadTimeout("slow secret"),
        "Other Name Other Song": _ServerError("boom secret"),
        "A One": [_row("v1", "A", "One")],
    }

    with caplog.at_level(logging.WARNING):
        result = _resolve(
            provider,
            [
                _item("Secret Artist", "Secret Title"),
                _item("Other Name", "Other Song"),
                _item("A", "One"),
            ],
        )

    assert result.not_found == 2
    assert "failed=2 of=3 timeouts=1" in caplog.text
    names = sorted(["ReadTimeout", _ServerError.__name__])
    assert f"causes={names[0]}:1,{names[1]}:1" in caplog.text
    for secret in ("Secret", "Other", "slow", "boom"):
        assert secret not in caplog.text


def test_writing_the_cache_notes_no_candidate_image(monkeypatch):
    monkeypatch.setattr(settings, "image_color_allowed_hosts", ["images.example"])
    rows = [_row("v1", "A"), _row("v2", "A")]
    for n, row in enumerate(rows):
        url = f"https://images.example/{n}=w60-h60"
        row["thumbnails"] = [{"url": url}]
    provider = MagicMock()
    provider.search.return_value = rows
    cache = _cache()

    def run():
        scope = open_image_color_scope()
        resolve_tracks(
            provider,
            cache,
            FakeUnplayableDb(),
            FakeImageColorDb(),
            "user",
            ResolveTracksRequest(tracks=[_item("A", "T")]),
        )
        noted = dict(scope.seen)
        observe_image("still", "active")
        return noted, scope.seen

    noted, after = contextvars.copy_context().run(run)

    written = [call.args[0] for call in cache.pipeline.return_value.set.call_args_list]
    assert _item_key(_item("A", "T")) in written
    assert noted == {}
    assert after == {"still": "active"}
