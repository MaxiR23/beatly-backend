# test/routes/test_images_routes.py
#
# Tests for the image endpoints.
#
# Tested:
# - POST /images/colors answers one element per URL, in order and repeats
#   included, as ready, pending or unavailable, and computes the pending ones
#   after the response, all of them (no cap), so a second request finds them
# - With no eligible image: 200 with everything unavailable, no read, claim or
#   download
# - A failed read is 502, a timeout 504, with no claim; a failed claim after
#   the response does not change the 200
# - A recent failed download is unavailable, an old one pending, a key another
#   request is computing pending and not claimed
# - 401 without a token; 422 for an empty or oversized list, an empty or
#   overlong URL and an extra field; 429 past 120 in the hour, keyed on the
#   user of the token; open when Redis is down; no-store
# - Hosts not allowed, internal addresses, http, ports and userinfo are never
#   downloaded; the URL downloaded is built from the image key, so a path
#   after the size suffix cannot store another image's color
# - A URL without size suffix is unavailable: no read, claim or download
# - The read goes through one client and the claims and writes through
#   another
#
# What is covered:
# - Happy path, expected empty, database failure and timeout, invalid input,
#   unauthenticated, rate limit, SSRF. No parent resource, so no parent not
#   found. No provider call. The integration test is
#   test/integration/test_images_integration.py.
#
# Redis is a MagicMock through get_redis; the image color table and the
# download guard come from test/conftest.py.
#
# Run with: pytest test/routes/test_images_routes.py -v
#
# SEE: routes/images.py, services/image_color_service.py, models/images.py

import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from redis.exceptions import ConnectionError as RedisConnectionError

from app import app
from core.auth import get_current_user_id
from core.cache import get_redis
from core.config import settings
from core.image_color_dependency import get_image_color_jobs_db
from core.search_provider import get_search_provider
from services.image_color_service import _stored_key
from test.conftest import FakeImageColorDb

client = TestClient(app, raise_server_exceptions=False)

_URL = "/images/colors"
_USER_ID = "11111111-1111-1111-1111-111111111111"
_CDN = "https://images.example/"


@pytest.fixture(autouse=True)
def _neutral_image_host(monkeypatch):
    monkeypatch.setattr(settings, "image_color_allowed_hosts", ["images.example"])


@pytest.fixture(autouse=True)
def _overrides():
    provider = MagicMock()
    app.dependency_overrides[get_search_provider] = lambda: provider
    _use_cache()
    yield
    assert provider.mock_calls == []
    for dependency in (get_search_provider, get_current_user_id, get_redis):
        app.dependency_overrides.pop(dependency, None)


def _use_cache(count=1, error=None):
    cache = MagicMock()
    cache.pipeline.return_value.execute.return_value = [True, count, 3600]
    if error is not None:
        cache.pipeline.return_value.execute.side_effect = error
    app.dependency_overrides[get_redis] = lambda: cache
    return cache


def _post(images, user_id=_USER_ID):
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    return client.post(_URL, json={"images": images})


def _url(name, size=192):
    return f"{_CDN}{name}=w{size}-h{size}-p-l90-rj"


def _red_png(url=None):
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(buffer, format="PNG")
    return buffer.getvalue()


def _statuses(response):
    return [(c["status"], c["color"]) for c in response.json()["data"]["colors"]]


def test_colors_answers_every_url_in_order_and_computes_the_pending_ones(
    image_color_db, allow_image_downloads
):
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True
    image_color_db.store(_stored_key(f"{_CDN}done"), "#123456")
    images = [
        _url("new", 544),
        _url("done"),
        "https://example.com/other.jpg",
        _url("new", 1320),
    ]

    first = _post(images)

    assert first.status_code == 200
    assert [c["url"] for c in first.json()["data"]["colors"]] == images
    assert _statuses(first) == [
        ("pending", None),
        ("ready", "#123456"),
        ("unavailable", None),
        ("pending", None),
    ]
    assert stub.calls == [f"{_CDN}new=w192-h192-p"]
    assert first.headers["Cache-Control"] == "no-store"

    second = _post(images)

    assert _statuses(second)[0] == ("ready", "#ee0000")
    assert _statuses(second)[3] == ("ready", "#ee0000")
    assert len(stub.calls) == 1


def test_colors_reads_on_one_client_and_claims_and_writes_on_another(
    image_color_db, allow_image_downloads
):
    allow_image_downloads(_red_png)
    jobs = FakeImageColorDb()
    jobs.claims_like_the_database = True
    app.dependency_overrides[get_image_color_jobs_db] = lambda: jobs

    response = _post([_url("a")])

    assert response.status_code == 200
    assert image_color_db.reads and not jobs.reads
    assert jobs.claims and not image_color_db.claims
    assert jobs.writes and not image_color_db.writes


def test_colors_of_a_url_without_size_is_unavailable_and_touches_nothing(
    image_color_db,
):
    image_color_db.store(_stored_key(f"{_CDN}done"), "#123456")
    image_color_db.claims_like_the_database = True

    response = _post([f"{_CDN}abc", f"{_CDN}done", f"{_CDN}abc=s192"])

    assert response.status_code == 200
    assert _statuses(response) == [("unavailable", None)] * 3
    assert image_color_db.reads == []
    assert image_color_db.claims == []


def test_colors_of_a_url_without_size_stays_unavailable_next_to_a_sized_one(
    image_color_db,
):
    image_color_db.store(_stored_key(f"{_CDN}done"), "#123456")

    response = _post([_url("done"), f"{_CDN}done"])

    assert _statuses(response) == [("ready", "#123456"), ("unavailable", None)]


def test_colors_computes_all_50_after_the_response(
    image_color_db, allow_image_downloads
):
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True

    response = _post([_url(f"i{n}") for n in range(50)])

    assert response.status_code == 200
    # Computed after the response: none of them is in it.
    assert _statuses(response) == [("pending", None)] * 50
    assert len(stub.calls) == 50
    assert len(image_color_db.stored) == 50


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/a=w60-h60",
        "https://169.254.169.254/latest=w60-h60",
        "http://images.example/a=w60-h60",
        "https://images.example:8443/a=w60-h60",
        "https://user@images.example/a=w60-h60",
        "https://images.example=w1-h1@example.com/a",
        "not a url",
    ],
)
def test_colors_with_no_eligible_image_reads_and_downloads_nothing(url, image_color_db):
    response = _post([url])

    assert response.status_code == 200
    assert response.json()["data"] == {
        "colors": [{"url": url, "color": None, "status": "unavailable"}]
    }
    assert image_color_db.reads == []
    assert image_color_db.claims == []


def test_colors_downloads_the_image_of_the_key_and_not_the_path_after_the_size(
    image_color_db, allow_image_downloads
):
    stub = allow_image_downloads(_red_png)
    image_color_db.claims_like_the_database = True

    _post([f"{_CDN}abc=w60-h60/../def"])

    assert stub.calls == [f"{_CDN}abc=w192-h192-p"]
    assert list(image_color_db.stored) == [_stored_key(f"{_CDN}abc")]


def test_colors_tells_a_recent_failure_from_an_old_one_and_a_claim(image_color_db):
    old = datetime.now(UTC) - timedelta(days=2)
    image_color_db.store(_stored_key(f"{_CDN}failed"), None, failed=True)
    image_color_db.store(_stored_key(f"{_CDN}old"), None, attempted_at=old, failed=True)
    image_color_db.store(_stored_key(f"{_CDN}busy"), None)

    response = _post([_url("failed"), _url("old"), _url("busy")])

    assert [c["status"] for c in response.json()["data"]["colors"]] == [
        "unavailable",
        "pending",
        "pending",
    ]
    assert image_color_db.claims == [[_stored_key(f"{_CDN}old")]]


@pytest.mark.parametrize(
    ("error", "status", "reason"),
    [
        (httpx.ConnectError("secret"), 502, "upstream_error"),
        (httpx.ReadTimeout("secret"), 504, "upstream_timeout"),
    ],
)
def test_colors_with_a_failed_read_is_an_error(error, status, reason, image_color_db):
    image_color_db.read_error = error

    response = _post([_url("a")])

    assert response.status_code == status
    assert response.json() == {"ok": False, "reason": reason}
    assert response.headers["Cache-Control"] == "no-store"
    assert image_color_db.claims == []


def test_colors_with_a_failed_claim_is_still_200(image_color_db):
    image_color_db.claim_error = httpx.ConnectError("database down")

    response = _post([_url("a")])

    assert response.status_code == 200
    assert _statuses(response) == [("pending", None)]


def test_colors_without_a_token_is_401(image_color_db):
    response = client.post(_URL, json={"images": [_url("a")]})

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}
    assert image_color_db.reads == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"images": []},
        {"images": [_url("a")] * 51},
        {"images": [""]},
        {"images": [_CDN + "a" * 2048]},
        {"images": [_url("a")], "user_id": "x"},
        {"images": [_CDN + "\ud800"]},
    ],
    ids=["missing", "empty", "51", "empty-url", "long-url", "extra", "surrogate"],
)
def test_colors_rejects_invalid_input(body, image_color_db):
    app.dependency_overrides[get_current_user_id] = lambda: _USER_ID

    # Sent as bytes: a lone surrogate is only expressible as a JSON escape.
    response = client.post(
        _URL,
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    assert image_color_db.reads == []


def test_colors_past_the_hourly_limit_is_429(image_color_db):
    cache = _use_cache(count=121)

    response = _post([_url("a")], user_id="someone")

    assert response.status_code == 429
    assert response.json() == {"ok": False, "reason": "rate_limited"}
    assert image_color_db.reads == []
    key = cache.pipeline.return_value.incr.call_args.args[0]
    assert key.endswith("image_colors_rate:someone")


def test_colors_at_the_limit_and_with_redis_down_is_allowed():
    _use_cache(count=120)
    at_the_limit = _post([_url("a")])
    _use_cache(error=RedisConnectionError("down"))
    without_redis = _post([_url("a")])

    assert at_the_limit.status_code == 200
    assert without_redis.status_code == 200
