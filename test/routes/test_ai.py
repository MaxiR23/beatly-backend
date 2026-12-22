# test/routes/test_ai.py
#
# Tests for the AI endpoints.
#
# Tested:
# - POST /ai/resolve-tracks returns the songs found in the search shape, in
#   the order asked, with not_found counting the items that did not resolve
#   (a repeated item or a repeated track_id never counts twice)
# - One songs search per distinct item and nothing else; only the audio of a
#   song (videoType ATV) whose artist matches, ignoring case and accents
# - Nothing found, or every row discarded, is a 200 with found: [] and the
#   count, never a 404
# - A failed search counts as not found (200, logged with counters only) as
#   long as something answered; when nothing did the answer is 502
#   upstream_error, or 504 upstream_timeout when every failure was a timeout;
#   a failure is never cached
# - Concurrency capped by the setting, every worker under the request
#   budget, each search bounded by its own timeout
# - Cache: a hit does not call the provider, a miss writes every answer
#   (the legitimate not found included) with the TTL, Redis down or a
#   corrupt value falls back to the provider
# - Hourly limit: 429 rate_limited past 20, keyed on the user_id of the
#   token, evaluated after the body validation and before the provider,
#   open when Redis is down
# - 422 for a missing, empty or oversized list and for invalid text; 401
#   without a token; Cache-Control: no-store; stored image colors
# - Image colors (ADR 032): the answer waits for no claim, download or write;
#   a color stored during the searches is in the answer; after one request the
#   color of every song of found is stored, past the cap of 10, each image
#   downloaded once; the other candidates are never read, claimed or
#   downloaded; cached items are computed after the answer; a blocked first
#   match still colors the song returned; nothing found reads and claims
#   nothing; a failing read, claim, download, write or a bug in a job keeps
#   the status and the songs, also a pool that takes no job; the read goes
#   through one client and the claims and writes through another
# - POST /ai/feedback stores a row for the caller (user_id from the token,
#   created_at from the clock of the windows) and answers 200 data null
# - Own playlist_id is stored; a foreign or unknown one is 404
#   playlist_not_found without an insert, the lookup scoped to the caller
# - 429 rate_limited at 30 rows in the last hour, without inserting; the
#   count is scoped to the caller and to the hour
# - 422 for an unknown or extra field (user_id included), a playlist without
#   vote, a session without mood, values out of their enumerations or limits,
#   control characters, tracks_found over tracks_requested; text at its
#   limit with line breaks and tabs is accepted; 401 without a token
# - 502/504 on a failing count, lookup or insert, an insert with no row and
#   a missing count; responses and logs never hold the prompt or the comment
# - There is no read endpoint (GET /ai/feedback is a 405); no-store
# - A track recorded as unplayable (ADR 031) counts in not_found, not in
#   found, also for two items resolving to it; when the first candidate of
#   the search is blocked the next one that matches is used (also from the
#   cache) and the item counts in not_found only when none serves; the
#   cache keeps every matching candidate in order, and an entry in
#   the old shape is a miss; one query per request, none when nothing
#   resolved or the searches all failed; a failed read serves the first
#   candidate of each item
#
# What is covered:
# - Happy path, expected empty, partial and total upstream failure, invalid
#   input, unauthenticated, rate limit, cache. resolve-tracks has no parent
#   resource, so no parent not found. Its integration test (the colors against
#   the real table) is in test/integration/test_ai_integration.py.
# - feedback: happy path, parent not found (the playlist), cap, invalid
#   input, unauthenticated, database failure and timeout. No expected-empty
#   case (it is a write that returns nothing) and no external service: the
#   database is the only upstream. Its integration test is in
#   test/integration/test_ai_integration.py.
#
# The provider is a MagicMock through get_search_provider, Redis a MagicMock
# through get_redis, the database a MagicMock through get_db.
#
# Run with: pytest test/routes/test_ai.py -v
#
# SEE: routes/ai.py, services/ai_resolve_service.py,
#      services/ai_feedback_service.py, models/ai.py

import json
import logging
import threading
import time
from datetime import datetime
from io import BytesIO
from unittest.mock import MagicMock, call

import httpx
import pytest
import requests
from fastapi.testclient import TestClient
from PIL import Image
from postgrest.exceptions import APIError
from redis.exceptions import ConnectionError as RedisConnectionError

from app import app
from core import provider_session
from core.auth import get_current_user_id
from core.cache import get_redis
from core.config import settings
from core.database import get_db
from core.image_color_dependency import get_image_color_jobs_db
from core.provider_session import ProviderSession
from core.search_provider import PROVIDER_ERRORS, get_search_provider
from services import image_color_service
from services.search_service import song_rows
from test.conftest import FakeImageColorDb
from test.fake_provider_http import FakeAdapter, FakeClock, body_response

client = TestClient(app, raise_server_exceptions=False)

_ServerError = PROVIDER_ERRORS[0]
_USER_ID = "11111111-1111-1111-1111-111111111111"
_URL = "/ai/resolve-tracks"
_ATV = "MUSIC_VIDEO_TYPE_ATV"


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_search_provider, None)
    app.dependency_overrides.pop(get_current_user_id, None)
    app.dependency_overrides.pop(get_redis, None)
    app.dependency_overrides.pop(get_db, None)


def _row(video_id, title, artist, video_type=_ATV, **extra):
    row = {
        "videoId": video_id,
        "title": title,
        "artists": [{"id": f"id-{artist}", "name": artist}],
        "album": {"name": f"{title} album", "id": f"album-{video_id}"},
        "duration_seconds": 200,
        "thumbnails": [{"url": f"https://example.com/{video_id}.jpg"}],
    }
    if video_type is not None:
        row["videoType"] = video_type
    return {**row, **extra}


def _item(artist="Artist", title="Title"):
    return {"artist": artist, "title": title}


def _use_auth(user_id=_USER_ID):
    app.dependency_overrides[get_current_user_id] = lambda: user_id


def _use_provider(answers=None, default=None):
    """answers maps the query to the rows (or an exception to raise)."""
    provider = MagicMock()

    def search(query, filter=None, **kwargs):
        value = (answers or {}).get(query, default if default is not None else [])
        if isinstance(value, Exception):
            raise value
        return value

    provider.search.side_effect = search
    app.dependency_overrides[get_search_provider] = lambda: provider
    return provider


def _use_cache(count=1, cached=None, limiter_error=None):
    """A Redis whose limiter pipeline (transaction) and write pipeline differ."""
    cache = MagicMock()
    cache.mget.side_effect = lambda keys: (
        [cached.get(key) for key in keys] if cached else [None] * len(keys)
    )
    limiter = MagicMock()
    limiter.execute.return_value = [True, count, 3600]
    if limiter_error is not None:
        limiter.execute.side_effect = limiter_error
    writer = MagicMock()
    cache.limiter = limiter
    cache.writer = writer

    def pipeline(transaction=True):
        return limiter if transaction else writer

    cache.pipeline.side_effect = pipeline
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


def _post(tracks, **kwargs):
    _use_auth_once()
    return client.post(_URL, json={"tracks": tracks}, **kwargs)


def _use_auth_once():
    if get_current_user_id not in app.dependency_overrides:
        _use_auth()


def _written(cache):
    return {call.args[0]: call.args[1] for call in cache.writer.set.call_args_list}


def test_resolve_tracks_returns_the_found_songs_in_the_search_shape():
    _use_provider({"Artist Title": [_row("v1", "Title", "Artist")]})
    _use_cache()

    response = _post([_item()])

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"]["not_found"] == 0
    (song,) = body["data"]["found"]
    assert set(song) == {
        "track_id",
        "title",
        "artists",
        "album",
        "album_id",
        "duration_seconds",
        "thumbnail_url",
        "image",
    }
    assert set(song["image"]) == {"small", "medium", "large", "color"}
    assert song["track_id"] == "v1"


def test_resolve_tracks_with_nothing_found_returns_an_empty_list_and_the_count():
    _use_provider()
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"found": [], "not_found": 2}}


def test_resolve_tracks_with_every_row_discarded_is_an_empty_200():
    _use_provider(
        {
            "Artist Title": [
                _row("v1", "Title", "Artist", video_type="MUSIC_VIDEO_TYPE_OMV"),
                _row("v2", "Title", "Someone Else"),
            ]
        }
    )
    _use_cache()

    response = _post([_item()])

    assert response.status_code == 200
    assert response.json()["data"] == {"found": [], "not_found": 1}


def test_resolve_tracks_without_token_returns_unauthorized():
    provider = _use_provider()
    cache = _use_cache()

    response = client.post(_URL, json={"tracks": [_item()]})

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}
    provider.search.assert_not_called()
    cache.pipeline.assert_not_called()


@pytest.mark.parametrize(
    "body",
    [{}, {"tracks": []}, {"tracks": [_item()] * 51}],
    ids=["missing", "empty", "oversized"],
)
def test_resolve_tracks_rejects_a_missing_empty_or_oversized_list(body):
    _use_auth()
    provider = _use_provider()
    cache = _use_cache()

    response = client.post(_URL, json=body)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    provider.search.assert_not_called()
    # A 422 does not use up the hourly allowance.
    cache.pipeline.assert_not_called()
    cache.mget.assert_not_called()


def test_resolve_tracks_accepts_1_and_50_items():
    _use_provider()
    _use_cache()

    one = _post([_item()])
    fifty = _post([_item("A", f"Title {n}") for n in range(50)])

    assert one.status_code == 200
    assert fifty.status_code == 200
    assert fifty.json()["data"]["not_found"] == 50


@pytest.mark.parametrize("field", ["artist", "title"])
@pytest.mark.parametrize(
    "value", ["", "   ", "x" * 201, "\x00", "a\nb", "a\u2028b", "tab\there"]
)
def test_resolve_tracks_rejects_an_invalid_artist_or_title(field, value):
    _use_auth()
    provider = _use_provider()
    cache = _use_cache()
    item = {**_item(), field: value}

    response = client.post(_URL, json={"tracks": [item]})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    provider.search.assert_not_called()
    cache.pipeline.assert_not_called()


def test_resolve_tracks_uses_the_trimmed_text_and_counts_the_length_after_strip():
    provider = _use_provider({"A T": [_row("v1", "T", "A")]})
    _use_cache()

    response = _post([_item("  A  ", "  T ")])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1"]
    provider.search.assert_called_once_with("A T", filter="songs")
    padded = _post([_item(" " + "x" * 200 + " ", "t")])
    assert padded.status_code == 200
    too_long = _post([_item("x" * 201, "t")])
    assert too_long.status_code == 422


def test_resolve_tracks_accepts_text_of_1_and_200_characters():
    _use_provider()
    _use_cache()

    response = _post([_item("a", "b"), _item("x" * 200, "y" * 200)])

    assert response.status_code == 200


def test_resolve_tracks_makes_one_songs_search_per_item_and_nothing_else():
    provider = _use_provider()
    _use_cache()

    _post([_item("A", "One"), _item("B", "Two"), _item("C", "Three")])

    queries = sorted(call.args[0] for call in provider.search.call_args_list)
    assert queries == ["A One", "B Two", "C Three"]
    assert all(
        call.kwargs == {"filter": "songs"} for call in provider.search.call_args_list
    )
    for name in (
        "get_song",
        "get_album",
        "get_artist",
        "get_playlist",
        "get_watch_playlist",
    ):
        getattr(provider, name).assert_not_called()


def test_resolve_tracks_repeated_item_is_searched_once():
    provider = _use_provider({"Artist Title": [_row("v1", "Title", "Artist")]})
    _use_cache()

    response = _post([_item(), _item("ARTIST", "title"), _item()])

    assert provider.search.call_count == 1
    # One track found; the repeats resolve to the same track_id and count nothing.
    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1"]
    assert response.json()["data"]["not_found"] == 0


def test_resolve_tracks_keeps_only_the_audio_of_the_song():
    _use_provider(
        {
            "Artist Title": [
                _row("omv", "Title", "Artist", video_type="MUSIC_VIDEO_TYPE_OMV"),
                _row("ugc", "Title", "Artist", video_type="MUSIC_VIDEO_TYPE_UGC"),
                _row("none", "Title", "Artist", video_type=None),
                _row("atv", "Title", "Artist"),
            ],
            "Artist Video": [
                _row("omv", "Video", "Artist", video_type="MUSIC_VIDEO_TYPE_OMV")
            ],
        }
    )
    _use_cache()

    response = _post([_item(), _item("Artist", "Video")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["atv"]
    assert data["not_found"] == 1


def test_resolve_tracks_matches_the_artist_ignoring_case_and_accents():
    _use_provider(
        {
            "Beyoncé Halo": [_row("v1", "Halo", "beyonce")],
            "BEYONCE Crazy": [_row("v2", "Crazy", "Beyoncé")],
        }
    )
    _use_cache()

    response = _post([_item("Beyoncé", "Halo"), _item("BEYONCE", "Crazy")])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1", "v2"]


def test_resolve_tracks_skips_a_song_of_another_artist_with_the_same_title():
    _use_provider(
        {
            "Artist Title": [
                _row("other", "Title", "Other Artist"),
                _row("right", "Title", "Artist"),
            ]
        }
    )
    _use_cache()

    response = _post([_item()])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["right"]


def test_resolve_tracks_skips_a_row_of_the_artist_with_another_title():
    _use_provider(
        {
            "Artist Title": [
                _row("other", "Another Song", "Artist"),
                _row("right", "Title", "Artist"),
            ],
            "Artist Missing": [_row("other2", "Another Song", "Artist")],
        }
    )
    _use_cache()

    response = _post([_item(), _item("Artist", "Missing")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["right"]
    assert data["not_found"] == 1


def test_resolve_tracks_accepts_the_title_with_an_edition_suffix():
    _use_provider({"Artist Title": [_row("v1", "Title (Remastered 2011)", "Artist")]})
    _use_cache()

    response = _post([_item()])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1"]


def test_resolve_tracks_matches_a_part_of_the_requested_credit_known_limit():
    # Known limit (ADR 030): the credit is matched by parts, so a result whose
    # artist is "Fire" answers a request for "Earth, Wind & Fire" when the
    # title also matches.
    _use_provider({"Earth, Wind & Fire September": [_row("v1", "September", "Fire")]})
    _use_cache()

    response = _post([_item("Earth, Wind & Fire", "September")])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1"]


def test_resolve_tracks_skips_a_row_the_track_artists_rule_excludes():
    excluded = _row("bad", "Title", "Artist", artists=[{"id": None, "name": "Artist"}])
    _use_provider({"Artist Title": [excluded, _row("good", "Title", "Artist")]})
    _use_cache()

    response = _post([_item()])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["good"]


def test_resolve_tracks_keeps_the_requested_order():
    provider = MagicMock()

    def search(query, filter=None):
        # The first query answers last.
        time.sleep(0.05 if query == "A One" else 0)
        n = query.split()[-1]
        return [_row(n, n, query.split()[0])]

    provider.search.side_effect = search
    app.dependency_overrides[get_search_provider] = lambda: provider
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two"), _item("C", "Three")])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == [
        "One",
        "Two",
        "Three",
    ]


def test_resolve_tracks_drops_a_repeated_track_id_keeping_the_first():
    _use_provider(
        {
            "A One": [_row("same", "One", "A")],
            "B Two": [_row("same", "Two", "B")],
        }
    )
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    data = response.json()["data"]
    assert [(s["track_id"], s["title"]) for s in data["found"]] == [("same", "One")]
    assert data["not_found"] == 0


def test_resolve_tracks_partial_failure_counts_the_failed_item_as_not_found(caplog):
    _use_provider(
        {
            "Secret Artist Secret Title": _ServerError("boom secret"),
            "A One": [_row("v1", "One", "A")],
        }
    )
    cache = _use_cache()

    with caplog.at_level(logging.WARNING):
        response = _post([_item("Secret Artist", "Secret Title"), _item("A", "One")])

    assert response.status_code == 200
    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v1"]
    assert data["not_found"] == 1
    assert "ai resolve searches failed=1 of=2 timeouts=0" in caplog.text
    assert "causes=" in caplog.text
    assert f"{type(_ServerError('x')).__name__}:1" in caplog.text
    assert "Secret" not in caplog.text
    assert "boom" not in caplog.text
    # The failure is not cached, the answer is.
    assert len(_written(cache)) == 1


def test_resolve_tracks_total_failure_returns_upstream_error():
    cache = _use_cache()
    _use_provider({"A One": _ServerError("x"), "B Two": _ServerError("y")})

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    assert response.headers["Cache-Control"] == "no-store"
    cache.writer.set.assert_not_called()


def test_resolve_tracks_total_timeout_returns_upstream_timeout():
    timeout = requests.exceptions.ReadTimeout("slow")
    _use_provider({"A One": timeout, "B Two": timeout})
    cache = _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}
    assert response.headers["Cache-Control"] == "no-store"
    cache.writer.set.assert_not_called()


def test_resolve_tracks_mixed_total_failure_is_upstream_error():
    _use_provider(
        {
            "A One": requests.exceptions.ReadTimeout("slow"),
            "B Two": _ServerError("boom"),
        }
    )
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_resolve_tracks_cached_answer_prevents_a_total_failure():
    provider = _use_provider({"B Two": _ServerError("boom")})
    cached_key = _key("A", "One")
    cache = _use_cache(cached={cached_key: b'{"tracks": []}'})

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    assert response.json()["data"] == {"found": [], "not_found": 2}
    assert provider.search.call_count == 1
    assert cache.mget.call_count == 1


def test_resolve_tracks_unparseable_provider_answer_counts_as_a_failure():
    _use_provider({"A One": ValueError("layout"), "B Two": [_row("v2", "Two", "B")]})
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    assert response.json()["data"]["not_found"] == 1
    assert len(response.json()["data"]["found"]) == 1


def test_resolve_tracks_rows_all_dropped_for_their_format_count_as_a_failure():
    # Rows that all fall for their format answered, so it is a failure of the
    # item (502 by the search rules) and the other item still resolves.
    _use_provider({"A One": [{"junk": True}], "B Two": [_row("v2", "Two", "B")]})
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    assert response.json()["data"]["not_found"] == 1


def test_resolve_tracks_runs_at_most_the_configured_searches_at_once():
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}
    provider = MagicMock()

    def search(query, filter=None):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.02)
        with lock:
            state["now"] -= 1
        return []

    provider.search.side_effect = search
    app.dependency_overrides[get_search_provider] = lambda: provider
    _use_cache()

    response = _post([_item("A", f"Title {n}") for n in range(20)])

    assert response.status_code == 200
    assert 1 < state["peak"] <= 5


def _slow_provider(adapter, session):
    provider = MagicMock()

    def search(query, filter=None):
        session.post("https://provider.test/v1/search", json={})
        return []

    provider.search.side_effect = search
    app.dependency_overrides[get_search_provider] = lambda: provider
    return provider


def test_resolve_tracks_worker_calls_share_the_request_budget(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(provider_session, "_now", clock)
    monkeypatch.setattr(settings, "ai_resolve_concurrency", 1)
    monkeypatch.setattr(settings, "ai_resolve_search_timeout", 60)
    adapter = FakeAdapter(lambda request: (clock.advance(7), body_response(request))[1])
    session = ProviderSession(
        connect_timeout=3.05, read_timeout=10.0, slow_threshold=60
    )
    session.mount("https://", adapter)
    _slow_provider(adapter, session)
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two"), _item("C", "Three")])

    # The first two searches spend the 12 s; the third never leaves.
    assert response.status_code == 200
    assert len(adapter.calls) == 2
    assert response.json()["data"] == {"found": [], "not_found": 3}


def test_resolve_tracks_bounds_each_search_by_its_own_timeout(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(provider_session, "_now", clock)
    monkeypatch.setattr(settings, "ai_resolve_concurrency", 1)
    monkeypatch.setattr(settings, "ai_resolve_search_timeout", 2)
    adapter = FakeAdapter()
    session = ProviderSession(
        connect_timeout=3.05, read_timeout=10.0, slow_threshold=60
    )
    session.mount("https://", adapter)
    _slow_provider(adapter, session)
    _use_cache()

    response = _post([_item()])

    assert response.status_code == 200
    assert sum(adapter.calls[0]["timeout"]) <= 2


def test_resolve_tracks_with_the_budget_spent_and_no_answer_is_504(monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(provider_session, "_now", clock)
    monkeypatch.setattr(settings, "ai_resolve_concurrency", 1)
    monkeypatch.setattr(settings, "ai_resolve_search_timeout", 60)
    adapter = FakeAdapter()
    session = ProviderSession(
        connect_timeout=3.05, read_timeout=10.0, slow_threshold=60
    )
    session.mount("https://", adapter)
    _slow_provider(adapter, session)
    _use_cache()
    # The budget is spent before the first search leaves.
    original = provider_session.provider_call_deadline

    def spent(seconds):
        clock.advance(13)
        return original(seconds)

    monkeypatch.setattr("services.ai_resolve_service.provider_call_deadline", spent)

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}
    assert adapter.calls == []


def _key(artist, title):
    from models.ai import ResolveTrackItem
    from services.ai_resolve_service import _item_key

    return _item_key(ResolveTrackItem(artist=artist, title=title))


def test_resolve_tracks_cached_item_does_not_call_the_provider():
    provider = _use_provider()
    song = _row("v1", "One", "A")
    from services.search_service import song_rows

    ((_, mapped),) = song_rows([song])
    payload = ('{"tracks": [' + mapped.model_dump_json() + "]}").encode()
    cache = _use_cache(cached={_key("A", "One"): payload})

    response = _post([_item("A", "One")])

    assert response.status_code == 200
    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1"]
    provider.search.assert_not_called()
    cache.writer.set.assert_not_called()


def test_resolve_tracks_miss_writes_every_answer_with_the_ttl():
    _use_provider({"A One": [_row("v1", "One", "A")]})
    cache = _use_cache()

    _post([_item("A", "One"), _item("B", "Two")])

    written = _written(cache)
    assert set(written) == {_key("A", "One"), _key("B", "Two")}
    assert written[_key("B", "Two")] == '{"tracks":[]}'
    assert all(call.kwargs == {"ex": 3600} for call in cache.writer.set.call_args_list)
    cache.writer.execute.assert_called_once()


def test_resolve_tracks_never_caches_a_failed_search():
    _use_provider({"A One": _ServerError("boom"), "B Two": []})
    cache = _use_cache()

    _post([_item("A", "One"), _item("B", "Two")])

    assert set(_written(cache)) == {_key("B", "Two")}


def test_resolve_tracks_with_redis_down_still_answers():
    provider = _use_provider({"A One": [_row("v1", "One", "A")]})
    cache = _use_cache()
    cache.mget.side_effect = RedisConnectionError("down")
    cache.limiter.execute.side_effect = RedisConnectionError("down")
    cache.writer.execute.side_effect = RedisConnectionError("down")

    response = _post([_item("A", "One")])

    assert response.status_code == 200
    assert len(response.json()["data"]["found"]) == 1
    provider.search.assert_called_once()


def test_resolve_tracks_corrupt_cached_value_falls_back_to_the_provider():
    provider = _use_provider({"A One": [_row("v1", "One", "A")]})
    _use_cache(cached={_key("A", "One"): b"not json"})

    response = _post([_item("A", "One")])

    assert response.status_code == 200
    assert len(response.json()["data"]["found"]) == 1
    provider.search.assert_called_once()


def test_resolve_tracks_502_and_504_write_nothing_to_the_cache():
    cache = _use_cache()
    _use_provider({"A One": _ServerError("boom")})
    assert _post([_item("A", "One")]).status_code == 502
    _use_provider({"A One": requests.exceptions.ReadTimeout("slow")})
    assert _post([_item("A", "One")]).status_code == 504

    cache.writer.set.assert_not_called()
    cache.writer.execute.assert_not_called()


def test_resolve_tracks_over_the_hourly_limit_returns_rate_limited():
    provider = _use_provider()
    cache = _use_cache(count=21)

    response = _post([_item()])

    assert response.status_code == 429
    assert response.json() == {"ok": False, "reason": "rate_limited"}
    provider.search.assert_not_called()
    cache.mget.assert_not_called()


def test_resolve_tracks_at_the_limit_is_allowed():
    _use_provider()
    _use_cache(count=20)

    assert _post([_item()]).status_code == 200


def test_resolve_tracks_limit_key_is_the_callers_user_id():
    _use_provider()
    cache = _use_cache()
    _use_auth("user-a")
    client.post(_URL, json={"tracks": [_item()], "user_id": "someone-else"})
    _use_auth("user-b")
    client.post(_URL, json={"tracks": [_item()]})

    keys = [call.args[0] for call in cache.limiter.set.call_args_list]
    assert "user-a" in keys[0] and "someone-else" not in keys[0]
    assert "user-b" in keys[1]
    assert keys[0] != keys[1]
    cache.limiter.set.assert_any_call(keys[0], 0, ex=3600, nx=True)


def test_resolve_tracks_with_redis_down_does_not_limit(caplog):
    _use_provider()
    _use_cache(limiter_error=RedisConnectionError("down"))

    with caplog.at_level(logging.WARNING):
        response = _post([_item()])

    assert response.status_code == 200
    assert "rate limit check failed" in caplog.text


def test_resolve_tracks_success_sends_no_store():
    _use_provider({"A One": [_row("v1", "One", "A")]})
    _use_cache()

    response = _post([_item("A", "One")])

    assert response.headers["Cache-Control"] == "no-store"


def test_resolve_tracks_carries_the_stored_color(color_checks):
    # Served from the cache: a fresh search claims the color as it ends.
    cache = _cached([_hosted_row("v1", "One", "A")])
    _use_provider()
    _use_cache(cached=cache)

    color_checks.carries(lambda: _post([_item("A", "One")]))


# --- POST /ai/resolve-tracks: image colors (ADR 032) -------------------------

_CDN = "https://images.example/"


@pytest.fixture(autouse=True)
def _neutral_image_host(monkeypatch):
    monkeypatch.setattr(settings, "image_color_allowed_hosts", ["images.example"])


def _hosted_row(video_id, title, artist):
    return _row(
        video_id,
        title,
        artist,
        thumbnails=[{"url": f"{_CDN}{video_id}=w60-h60-l90-rj"}],
    )


def _cached(*answers):
    # The cache entries of items already searched, each a list of rows.
    entries = {}
    for rows in answers:
        songs = [song for _, song in song_rows(rows)]
        payload = ",".join(song.model_dump_json() for song in songs)
        key = _key(rows[0]["artists"][0]["name"], rows[0]["title"])
        entries[key] = ('{"tracks": [' + payload + "]}").encode()
    return entries


def _songs(count, candidates=1):
    # count items "A <n>", each answered by `candidates` songs v<n>-<c>.
    items = [_item("A", f"Song {n}") for n in range(count)]
    answers = {
        f"A Song {n}": [
            _hosted_row(f"v{n}-{c}", f"Song {n}", "A") for c in range(candidates)
        ]
        for n in range(count)
    }
    return items, answers


def _stored(video_id):
    return image_color_service._stored_key(f"{_CDN}{video_id}")


def _download_url(video_id):
    return f"{_CDN}{video_id}=w192-h192-p-l90-rj"


def _red_png(url=None):
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


def _drain_color_jobs():
    # The early jobs can still be running when the request returns.
    image_color_service._pool().shutdown(wait=True)
    image_color_service._pool.cache_clear()


def _post_watching_the_body(tracks, on_body_sent):
    async def watched(scope, receive, send):
        async def wrapped(message):
            if message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                on_body_sent()
            await send(message)

        await app(scope, receive, wrapped)

    _use_auth_once()
    return TestClient(watched).post(_URL, json={"tracks": tracks})


def _colors(response):
    return [song["image"]["color"] for song in response.json()["data"]["found"]]


@pytest.mark.parametrize("count", [20, 50])
def test_resolve_stores_the_color_of_every_song_after_one_request(
    count, image_color_db, allow_image_downloads
):
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True
    items, answers = _songs(count)
    _use_provider(answers)
    _use_cache()

    response = _post(items)
    _drain_color_jobs()

    assert response.status_code == 200
    assert len(response.json()["data"]["found"]) == count
    assert all(
        image_color_db.stored[_stored(f"v{n}-0")]["color"] == "#ee0000"
        for n in range(count)
    )
    assert sorted(stub.calls) == sorted(_download_url(f"v{n}-0") for n in range(count))


@pytest.mark.parametrize("stage", ["claim", "download", "write"])
def test_resolve_answers_while_a_color_step_hangs(
    stage, image_color_db, allow_image_downloads, monkeypatch
):
    image_color_db.claims_like_the_database = True
    release = threading.Event()
    # False when a step had to give up waiting for the body to be sent.
    released = []

    def held(fn):
        def run(*args, **kwargs):
            released.append(release.wait(timeout=5))
            return fn(*args, **kwargs)

        return run

    fetch = _red_png
    if stage == "claim":
        monkeypatch.setattr(image_color_db, "_claim", held(image_color_db._claim))
    elif stage == "write":
        monkeypatch.setattr(image_color_db, "table", held(image_color_db.table))
    else:
        fetch = held(_red_png)
    allow_image_downloads(fetch)
    items, answers = _songs(12)
    _use_provider(answers)
    _use_cache()

    response = _post_watching_the_body(items, release.set)
    _drain_color_jobs()

    assert response.status_code == 200
    assert _colors(response) == [None] * 12
    assert released and all(released)
    assert len(image_color_db.stored) == 12


def test_resolve_carries_a_color_stored_during_the_searches(
    image_color_db, allow_image_downloads
):
    allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True
    items, answers = _songs(2)
    written = []
    provider = MagicMock()

    def search(query, filter=None):
        if query == "A Song 1":
            written.append(image_color_db.written.wait(timeout=5))
        return answers[query]

    provider.search.side_effect = search
    app.dependency_overrides[get_search_provider] = lambda: provider
    _use_cache()

    response = _post(items)

    assert written == [True]
    assert _colors(response)[0] == "#ee0000"


@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
@pytest.mark.parametrize("candidates", [1, 3])
def test_resolve_never_touches_the_other_candidates(
    candidates, warm, image_color_db, allow_image_downloads
):
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True
    items, answers = _songs(4, candidates)
    provider = _use_provider(answers)
    _use_cache(cached=_cached(*answers.values()) if warm else None)

    response = _post(items)
    _drain_color_jobs()

    assert response.status_code == 200
    assert provider.search.call_count == (0 if warm else 4)
    first = {_stored(f"v{n}-0") for n in range(4)}
    assert {key for batch in image_color_db.reads for key in batch} == first
    assert {key for batch in image_color_db.claims for key in batch} == first
    assert sorted(stub.calls) == [_download_url(f"v{n}-0") for n in range(4)]


def test_resolve_cached_items_are_all_computed_after_the_answer(
    image_color_db, allow_image_downloads
):
    # More than image_color_max_per_request: this route has no cap.
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True
    items, answers = _songs(12)
    _use_provider()
    _use_cache(cached=_cached(*answers.values()))
    claims_when_sent = []

    response = _post_watching_the_body(
        items, lambda: claims_when_sent.append(list(image_color_db.claims))
    )

    assert claims_when_sent == [[]]
    assert _colors(response) == [None] * 12
    assert len(image_color_db.claims) == 1
    assert len(stub.calls) == 12
    assert all(row["color"] == "#ee0000" for row in image_color_db.stored.values())


def test_resolve_a_blocked_first_match_still_colors_the_song_returned(
    image_color_db, unplayable_db, allow_image_downloads
):
    unplayable_db.blocked = {"v0-0"}
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True
    items, answers = _songs(1, candidates=2)
    _use_provider(answers)
    _use_cache()

    response = _post(items)
    _drain_color_jobs()

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v0-1"]
    assert image_color_db.stored[_stored("v0-1")]["color"] == "#ee0000"
    # The blocked one was asked for before the block was known: accepted cost.
    assert sorted(stub.calls) == [_download_url("v0-0"), _download_url("v0-1")]


def test_resolve_reads_colors_on_one_client_and_claims_and_writes_on_another(
    image_color_db, allow_image_downloads
):
    allow_image_downloads(_red_png)
    jobs = FakeImageColorDb()
    jobs.claims_like_the_database = True
    app.dependency_overrides[get_image_color_jobs_db] = lambda: jobs
    items, answers = _songs(2)
    _use_provider(answers)
    _use_cache()

    response = _post(items)
    _drain_color_jobs()

    assert response.status_code == 200
    assert image_color_db.reads and not jobs.reads
    assert jobs.claims and not image_color_db.claims
    assert len(jobs.writes) == 2 and not image_color_db.writes


def test_resolve_with_a_pool_that_takes_no_job_still_answers(
    image_color_db, monkeypatch, caplog
):
    # Both the early jobs and the background task fail to queue.
    pool = MagicMock()
    pool.submit.side_effect = RuntimeError("can't start new thread")
    monkeypatch.setattr(image_color_service, "_shared_pool", lambda: pool)
    image_color_db.claims_like_the_database = True
    items, answers = _songs(2)
    _use_provider(answers)
    _use_cache()

    with caplog.at_level(logging.WARNING):
        response = _post(items)

    assert response.status_code == 200
    assert [s["track_id"] for s in response.json()["data"]["found"]] == [
        "v0-0",
        "v1-0",
    ]
    assert "image_color job not queued" in caplog.text
    # The two early jobs and the first one of the background task.
    assert pool.submit.call_count == 3


def test_resolve_with_nothing_found_computes_no_color(image_color_db):
    _use_provider()
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"found": [], "not_found": 2}}
    assert image_color_db.reads == []
    assert image_color_db.claims == []


@pytest.mark.parametrize("failure", ["read", "claim", "download", "write", "bug"])
def test_resolve_color_failures_keep_the_songs(
    failure, image_color_db, allow_image_downloads
):
    def fetch(url):
        if failure == "download":
            raise httpx.ConnectError("cdn down")
        return _red_png()

    allow_image_downloads(fetch)
    image_color_db.claims_like_the_database = True
    if failure == "read":
        image_color_db.read_error = httpx.ConnectError("database down")
    elif failure == "claim":
        image_color_db.claim_error = httpx.ConnectError("database down")
    elif failure == "write":
        image_color_db.write_error = httpx.ConnectError("database down")
    elif failure == "bug":
        image_color_db.claim_error = RuntimeError("not an upstream error")
    items, answers = _songs(2)
    _use_provider(answers)
    _use_cache()

    response = _post([*items, _item("B", "Missing")])
    _drain_color_jobs()

    assert response.status_code == 200
    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v0-0", "v1-0"]
    assert data["not_found"] == 1
    assert response.headers["Cache-Control"] == "no-store"


# --- POST /ai/resolve-tracks: unplayable tracks (ADR 031) --------------------


def test_resolve_counts_a_blocked_track_as_not_found(unplayable_db):
    unplayable_db.blocked = {"v1"}
    _use_provider(
        {
            "A One": [_row("v1", "One", "A")],
            "B Two": [_row("v2", "Two", "B")],
        }
    )
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v2"]
    assert data["not_found"] == 1
    # One query for the request, with the distinct ids of every matching candidate.
    assert unplayable_db.calls == [["v1", "v2"]]


def test_resolve_uses_the_next_candidate_when_the_first_is_blocked(unplayable_db):
    unplayable_db.blocked = {"v1"}
    provider = _use_provider(
        {"A One": [_row("v1", "One", "A"), _row("v9", "One", "A")]},
    )
    _use_cache()

    response = _post([_item("A", "One")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v9"]
    assert data["not_found"] == 0
    # The same search: no extra call to the provider, one blocked query.
    provider.search.assert_called_once()
    assert unplayable_db.calls == [["v1", "v9"]]


def test_resolve_skips_a_candidate_that_does_not_match_before_the_next(
    unplayable_db,
):
    unplayable_db.blocked = {"v1"}
    _use_provider(
        {
            "A One": [
                _row("v1", "One", "A"),
                _row("v5", "One", "Other"),
                _row("v6", "One", "A", video_type="MUSIC_VIDEO_TYPE_OMV"),
                _row("v9", "One", "A"),
            ]
        },
    )
    _use_cache()

    response = _post([_item("A", "One")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v9"]
    # Only the candidates that match are asked about.
    assert unplayable_db.calls == [["v1", "v9"]]


def test_resolve_with_every_candidate_of_an_item_blocked_counts_it_once(
    unplayable_db,
):
    unplayable_db.blocked = {"v1", "v9"}
    _use_provider(
        {
            "A One": [_row("v1", "One", "A"), _row("v9", "One", "A")],
            "B Two": [_row("v2", "Two", "B")],
        },
    )
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v2"]
    assert data["not_found"] == 1
    assert unplayable_db.calls == [["v1", "v2", "v9"]]


def test_resolve_uses_the_next_candidate_of_a_cached_answer(unplayable_db):
    unplayable_db.blocked = {"v1"}
    ((_, first), (_, second)) = song_rows(
        [_row("v1", "One", "A"), _row("v9", "One", "A")]
    )
    payload = (
        '{"tracks": [' + first.model_dump_json() + "," + second.model_dump_json() + "]}"
    ).encode()
    provider = _use_provider()
    _use_cache(cached={_key("A", "One"): payload})

    response = _post([_item("A", "One")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v9"]
    assert data["not_found"] == 0
    provider.search.assert_not_called()
    assert unplayable_db.calls == [["v1", "v9"]]


def test_resolve_caches_every_matching_candidate_in_order(unplayable_db):
    _use_provider(
        {"A One": [_row(f"v{i}", "One", "A") for i in range(1, 6)]},
    )
    cache = _use_cache()

    response = _post([_item("A", "One")])

    assert [s["track_id"] for s in response.json()["data"]["found"]] == ["v1"]
    stored = json.loads(_written(cache)[_key("A", "One")])
    assert [t["track_id"] for t in stored["tracks"]] == [f"v{i}" for i in range(1, 6)]
    assert unplayable_db.calls == [[f"v{i}" for i in range(1, 6)]]


def test_resolve_uses_the_fourth_candidate_when_the_first_three_are_blocked(
    unplayable_db,
):
    unplayable_db.blocked = {"v1", "v2", "v3"}
    _use_provider(
        {"A One": [_row(f"v{i}", "One", "A") for i in range(1, 6)]},
    )
    _use_cache()

    response = _post([_item("A", "One")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v4"]
    assert data["not_found"] == 0


@pytest.mark.parametrize("old", [b'{"track": null}', b'{"track": {"track_id": "v1"}}'])
def test_resolve_an_entry_in_the_old_shape_is_a_miss_not_an_answer(old, caplog):
    provider = _use_provider({"A One": [_row("v1", "One", "A")]})
    cache = _use_cache(cached={_key("A", "One"): old})

    with caplog.at_level(logging.WARNING):
        response = _post([_item("A", "One")])

    assert response.status_code == 200
    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v1"]
    assert data["not_found"] == 0
    provider.search.assert_called_once()
    # Searched again and rewritten in the new shape.
    assert (
        json.loads(_written(cache)[_key("A", "One")])["tracks"][0]["track_id"] == "v1"
    )
    assert "ValidationError" in caplog.text


def test_resolve_with_every_match_blocked_is_200_with_found_empty(unplayable_db):
    unplayable_db.blocked = {"v1", "v2"}
    _use_provider(
        {
            "A One": [_row("v1", "One", "A")],
            "B Two": [_row("v2", "Two", "B")],
        }
    )
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": {"found": [], "not_found": 2}}


def test_resolve_with_nothing_found_does_not_read_the_blocked_tracks(unplayable_db):
    _use_provider()
    _use_cache()

    response = _post([_item("A", "One")])

    assert response.status_code == 200
    assert unplayable_db.calls == []


def test_resolve_total_failure_does_not_read_the_blocked_tracks(unplayable_db):
    _use_provider({"A One": _ServerError("x")})
    _use_cache()

    response = _post([_item("A", "One")])

    assert response.status_code == 502
    assert unplayable_db.calls == []


def test_resolve_serves_found_unfiltered_when_the_blocked_read_fails(
    unplayable_db, caplog
):
    unplayable_db.blocked = {"v1"}
    unplayable_db.error = httpx.ConnectError("secret-detail")
    _use_provider({"A One": [_row("v1", "One", "A")]})
    _use_cache()

    with caplog.at_level(logging.WARNING):
        response = _post([_item("A", "One")])

    assert response.status_code == 200
    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v1"]
    assert data["not_found"] == 0
    assert "unplayable_tracks read failed" in caplog.text
    assert "ConnectError" in caplog.text
    assert "secret-detail" not in caplog.text


def test_resolve_two_items_on_one_blocked_track_count_twice(unplayable_db):
    unplayable_db.blocked = {"v1"}
    _use_provider(
        {
            "A One": [_row("v1", "One", "A")],
            "B Two": [_row("v1", "Two", "B")],
        }
    )
    _use_cache()

    response = _post([_item("A", "One"), _item("B", "Two")])

    assert response.json()["data"] == {"found": [], "not_found": 2}
    assert unplayable_db.calls == [["v1"]]


def test_resolve_caches_the_blocked_track_raw(unplayable_db):
    unplayable_db.blocked = {"v1"}
    _use_provider({"A One": [_row("v1", "One", "A")]})
    cache = _use_cache()

    first = _post([_item("A", "One")])

    assert first.json()["data"] == {"found": [], "not_found": 1}
    written = _written(cache)
    assert '"track_id":"v1"' in written[_key("A", "One")]
    assert '"tracks":[' in written[_key("A", "One")]

    # Served from the cache, the track is still hidden.
    provider = _use_provider()
    cache = _use_cache(cached={_key("A", "One"): written[_key("A", "One")].encode()})

    second = _post([_item("A", "One")])

    assert second.json()["data"] == {"found": [], "not_found": 1}
    provider.search.assert_not_called()


# --- POST /ai/feedback -------------------------------------------------------

_FEEDBACK_URL = "/ai/feedback"
_PLAYLIST_ID = "22222222-2222-2222-2222-222222222222"
_SECRET = "secret-db-detail"
_PROMPT = "a prompt the user typed in private"
_COMMENT = "a comment the user typed in private"

_FEEDBACK = {
    "kind": "playlist",
    "vote": "down",
    "reason": "missing_songs",
    "comment": _COMMENT,
    "prompt": _PROMPT,
    "provider": "claude",
    "model": "claude-sonnet-4",
    "tracks_requested": 20,
    "tracks_found": 15,
}


def _use_feedback_db(count=0, playlist_data=None, insert_data=None):
    """One MagicMock: the cap count, the playlist lookup and the insert."""
    feedback = MagicMock()
    chain = feedback.select.return_value.eq.return_value.gte.return_value
    chain.limit.return_value.execute.return_value = MagicMock(data=[], count=count)
    feedback.insert.return_value.execute.return_value = MagicMock(
        data=[{"id": "row"}] if insert_data is None else insert_data
    )
    playlists = MagicMock()
    lookup = playlists.select.return_value.eq.return_value.eq.return_value
    lookup.limit.return_value.execute.return_value = MagicMock(
        data=[{"id": _PLAYLIST_ID}] if playlist_data is None else playlist_data
    )
    db = MagicMock()
    db.tables = {"ai_feedback": feedback, "playlists": playlists}
    db.table.side_effect = db.tables.__getitem__
    app.dependency_overrides[get_db] = lambda: db
    return db


def _feedback_post(body=None, **kwargs):
    return client.post(
        _FEEDBACK_URL, json=_FEEDBACK if body is None else body, **kwargs
    )


def _inserted(db):
    return db.tables["ai_feedback"].insert.call_args.args[0]


def test_feedback_stores_a_row_for_the_caller():
    _use_auth()
    db = _use_feedback_db()

    response = _feedback_post()

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": None}
    inserted = _inserted(db)
    assert set(inserted) == {
        *_FEEDBACK,
        "mood",
        "playlist_id",
        "user_id",
        "created_at",
    }
    assert inserted["user_id"] == _USER_ID
    assert inserted["mood"] is None
    assert inserted["playlist_id"] is None
    assert {k: inserted[k] for k in _FEEDBACK} == _FEEDBACK
    datetime.fromisoformat(inserted["created_at"])
    assert [c.args[0] for c in db.table.call_args_list] == ["ai_feedback"] * 2


def test_feedback_with_an_own_playlist_id_stores_it():
    _use_auth()
    db = _use_feedback_db()

    response = _feedback_post({**_FEEDBACK, "playlist_id": _PLAYLIST_ID})

    assert response.status_code == 200
    assert _inserted(db)["playlist_id"] == _PLAYLIST_ID


def test_feedback_with_a_foreign_or_unknown_playlist_returns_404():
    _use_auth()
    db = _use_feedback_db(playlist_data=[])

    response = _feedback_post({**_FEEDBACK, "playlist_id": _PLAYLIST_ID})

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "playlist_not_found"}
    db.tables["ai_feedback"].insert.assert_not_called()


def test_feedback_playlist_lookup_is_scoped_to_the_caller():
    _use_auth()
    db = _use_feedback_db()

    _feedback_post({**_FEEDBACK, "playlist_id": _PLAYLIST_ID})

    playlists = db.tables["playlists"]
    first = playlists.select.return_value.eq
    assert first.call_args_list == [call("id", _PLAYLIST_ID)]
    assert first.return_value.eq.call_args_list == [call("owner_id", _USER_ID)]


def test_feedback_returns_502_when_the_count_fails():
    _use_auth()
    db = _use_feedback_db()
    cap = db.tables["ai_feedback"].select.return_value.eq.return_value.gte
    cap.return_value.limit.return_value.execute.side_effect = APIError(
        {"message": _SECRET}
    )

    response = _feedback_post()

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    assert _SECRET not in response.text


def test_feedback_returns_502_when_the_playlist_lookup_fails():
    _use_auth()
    db = _use_feedback_db()
    playlists = db.tables["playlists"]
    lookup = playlists.select.return_value.eq.return_value.eq.return_value
    lookup.limit.return_value.execute.side_effect = APIError({"message": _SECRET})

    response = _feedback_post({**_FEEDBACK, "playlist_id": _PLAYLIST_ID})

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    assert _SECRET not in response.text


def test_feedback_returns_502_when_the_insert_fails():
    _use_auth()
    db = _use_feedback_db()
    feedback = db.tables["ai_feedback"]
    feedback.insert.return_value.execute.side_effect = APIError({"message": _SECRET})

    response = _feedback_post()

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    assert _SECRET not in response.text


def test_feedback_returns_504_when_the_insert_times_out():
    _use_auth()
    db = _use_feedback_db()
    feedback = db.tables["ai_feedback"]
    feedback.insert.return_value.execute.side_effect = httpx.ReadTimeout(_SECRET)

    response = _feedback_post()

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}
    assert _SECRET not in response.text


def test_feedback_returns_502_when_the_insert_returns_no_row():
    _use_auth()
    _use_feedback_db(insert_data=[])

    response = _feedback_post()

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_feedback_returns_502_when_the_count_is_missing():
    _use_auth()
    db = _use_feedback_db(count=None)

    response = _feedback_post()

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    db.tables["ai_feedback"].insert.assert_not_called()


def test_feedback_rejects_a_user_id_in_the_body():
    _use_auth()
    db = _use_feedback_db()

    response = _feedback_post({**_FEEDBACK, "user_id": "someone-else"})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


_MINIMAL = {"kind": "playlist", "vote": "up", "provider": "openai", "model": "m"}


@pytest.mark.parametrize(
    "body",
    [
        {**_MINIMAL, "kind": "other"},
        {**_MINIMAL, "provider": "mistral"},
        {k: v for k, v in _MINIMAL.items() if k != "vote"},
        {**{k: v for k, v in _MINIMAL.items() if k != "vote"}, "vote": None},
        {"kind": "session", "provider": "gemini", "model": "m"},
        {**_MINIMAL, "vote": "sideways"},
        {**_MINIMAL, "reason": "boring"},
        {"kind": "session", "mood": "great", "provider": "gemini", "model": "m"},
        {**_MINIMAL, "comment": "x" * 501},
        {**_MINIMAL, "prompt": "x" * 501},
        {**_MINIMAL, "model": ""},
        {**_MINIMAL, "model": "   "},
        {**_MINIMAL, "model": "x" * 101},
        {**_MINIMAL, "model": "two\nlines"},
        {**_MINIMAL, "tracks_requested": -1},
        {**_MINIMAL, "tracks_found": -1},
        {**_MINIMAL, "tracks_requested": 3, "tracks_found": 4},
        {**_MINIMAL, "comment": "bad\x00char"},
        {**_MINIMAL, "prompt": "bad\x1bchar"},
        {**_MINIMAL, "extra": "field"},
        {**_MINIMAL, "playlist_id": "not-a-uuid"},
        {**_MINIMAL, "model": None},
    ],
)
def test_feedback_rejects_invalid_input(body):
    _use_auth()
    db = _use_feedback_db()

    response = _feedback_post(body)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    db.table.assert_not_called()


def test_feedback_accepts_text_at_its_limits_with_newlines_and_tabs():
    _use_auth()
    db = _use_feedback_db()
    text = "line\r\n\tindented" + "x" * (500 - len("line\r\n\tindented"))
    body = {
        **_MINIMAL,
        "comment": text,
        "prompt": text,
        "model": "m" * 100,
        "tracks_requested": 5,
        "tracks_found": 5,
    }

    response = _feedback_post(body)

    assert response.status_code == 200
    inserted = _inserted(db)
    assert inserted["comment"] == text
    assert inserted["prompt"] == text
    assert inserted["model"] == "m" * 100


def test_feedback_accepts_a_session_with_a_mood_and_no_vote():
    _use_auth()
    db = _use_feedback_db()

    response = _feedback_post(
        {"kind": "session", "mood": "good", "provider": "gemini", "model": "m"}
    )

    assert response.status_code == 200
    assert _inserted(db)["vote"] is None


def test_feedback_without_token_returns_401():
    db = _use_feedback_db()

    response = _feedback_post()

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}
    db.table.assert_not_called()


def test_feedback_over_the_cap_returns_429_without_insert():
    _use_auth()
    db = _use_feedback_db(count=30)

    response = _feedback_post()

    assert response.status_code == 429
    assert response.json() == {"ok": False, "reason": "rate_limited"}
    db.tables["ai_feedback"].insert.assert_not_called()


def test_feedback_below_the_cap_inserts():
    _use_auth()
    db = _use_feedback_db(count=29)

    response = _feedback_post()

    assert response.status_code == 200
    db.tables["ai_feedback"].insert.assert_called_once()


def test_feedback_cap_query_is_scoped_to_the_caller_and_the_hour():
    _use_auth()
    db = _use_feedback_db()

    _feedback_post()

    table = db.tables["ai_feedback"]
    assert table.select.call_args == call("id", count="exact")
    assert table.select.return_value.eq.call_args_list == [call("user_id", _USER_ID)]
    since = table.select.return_value.eq.return_value.gte.call_args.args
    assert since[0] == "created_at"
    created = datetime.fromisoformat(_inserted(db)["created_at"])
    assert (created - datetime.fromisoformat(since[1])).total_seconds() == 3600


def test_feedback_responses_never_echo_the_prompt_or_comment():
    _use_auth()
    cases = []

    db = _use_feedback_db()
    feedback = db.tables["ai_feedback"]
    feedback.insert.return_value.execute.side_effect = APIError(
        {"message": f"{_PROMPT} {_COMMENT}"}
    )
    cases.append(_feedback_post())

    db = _use_feedback_db()
    feedback = db.tables["ai_feedback"]
    feedback.insert.return_value.execute.side_effect = httpx.ReadTimeout(_PROMPT)
    cases.append(_feedback_post())

    _use_feedback_db(count=30)
    cases.append(_feedback_post())

    _use_feedback_db()
    cases.append(_feedback_post({**_FEEDBACK, "kind": "nope"}))

    assert [r.status_code for r in cases] == [502, 504, 429, 422]
    for response in cases:
        assert _PROMPT not in response.text
        assert _COMMENT not in response.text


def test_feedback_never_logs_the_prompt_or_comment(caplog):
    _use_auth()
    db = _use_feedback_db()
    feedback = db.tables["ai_feedback"]
    feedback.insert.return_value.execute.side_effect = APIError({"message": _SECRET})

    with caplog.at_level(logging.DEBUG):
        _feedback_post()
        _use_feedback_db(count=30)
        _feedback_post()

    assert caplog.records
    assert _PROMPT not in caplog.text
    assert _COMMENT not in caplog.text


def test_there_is_no_feedback_read_endpoint():
    _use_auth()
    _use_feedback_db()

    response = client.get(_FEEDBACK_URL)

    assert response.status_code == 405
    assert response.json() == {"ok": False, "reason": "method_not_allowed"}


def test_feedback_sends_no_store():
    _use_auth()
    _use_feedback_db()

    response = _feedback_post()

    assert response.headers["Cache-Control"] == "no-store"


def test_resolve_with_the_blocked_read_failing_uses_the_first_candidate(
    unplayable_db,
):
    unplayable_db.blocked = {"v1"}
    unplayable_db.error = httpx.ConnectError("x")
    _use_provider(
        {"A One": [_row("v1", "One", "A"), _row("v9", "One", "A")]},
    )
    _use_cache()

    response = _post([_item("A", "One")])

    data = response.json()["data"]
    assert [s["track_id"] for s in data["found"]] == ["v1"]
    assert data["not_found"] == 0
