# test/integration/test_ai_integration.py
#
# Integration tests of the AI endpoints and of the ai_feedback table
# (migration 055) against the local stack.
#
# Tested:
# - A feedback is stored for the caller only, with every column of the body
#   and the playlist it is about
# - A playlist of another user is a 404 playlist_not_found and nothing is
#   stored
# - The cap query cuts a user at 30 rows in the hour and leaves others alone
# - anon and authenticated cannot read or write the table (42501)
# - The CHECKs reject, with 23514, the rows Python validation would never
#   let through: a playlist without vote, a session without mood, an unknown
#   provider, text over its limit and a negative counter
# - Deleting the playlist keeps the feedback with a null playlist_id
# - POST /ai/resolve-tracks stores one color per song found, none for the
#   other candidates, downloading each image once (the provider search and
#   the image download are replaced)
#
# What is covered:
# - The count, the playlist lookup and the insert of the route against the
#   real schema, through the service-role client (ai_feedback has RLS and no
#   policies), and the privileges and CHECKs of migration 055. Of
#   resolve-tracks, its color claims and writes; the blocked lookup is in
#   test_tracks_integration.py.
#
# Run with: pytest -m integration test/integration/test_ai_integration.py -v
#
# SEE: routes/ai.py, services/ai_feedback_service.py, models/ai.py,
#      db/migrations/055_ai_feedback.sql

from datetime import UTC, datetime
from io import BytesIO
from uuid import uuid4

import pytest
from PIL import Image
from postgrest.exceptions import APIError
from supabase import create_client

from core.config import settings
from core.database import get_user_client
from services import ai_resolve_service, image_color_service

pytestmark = pytest.mark.integration

_CDN = "https://images.example/it-"


def _body(**overrides):
    return {
        "kind": "playlist",
        "vote": "down",
        "reason": "wrong_songs",
        "comment": "line one\nline two",
        "prompt": "songs for a road trip",
        "provider": "claude",
        "model": "a-model",
        "tracks_requested": 20,
        "tracks_found": 12,
        **overrides,
    }


def _row(user_id, **overrides):
    return {
        "user_id": user_id,
        "kind": "playlist",
        "vote": "up",
        "provider": "openai",
        "model": "a-model",
        **overrides,
    }


def _rows(admin, user):
    return (
        admin.table("ai_feedback")
        .select("*")
        .eq("user_id", user.user_id)
        .execute()
        .data
    )


def _post(client, user, **overrides):
    return client.post("/ai/feedback", json=_body(**overrides), headers=user.headers)


def _playlist(client, user):
    response = client.post("/playlists", json={"title": "Mine"}, headers=user.headers)
    assert response.status_code == 200
    return response.json()["data"]["id"]


def test_post_feedback_stores_the_row_for_the_caller(client, make_user, admin):
    user = make_user()
    other = make_user()
    playlist_id = _playlist(client, user)

    response = _post(client, user, playlist_id=playlist_id)

    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "data": None}
    rows = _rows(admin, user)
    assert len(rows) == 1
    row = rows[0]
    expected = _body(playlist_id=playlist_id)
    for key, value in expected.items():
        assert row[key] == value
    assert row["mood"] is None
    assert row["user_id"] == user.user_id
    assert _rows(admin, other) == []


def test_post_session_feedback_without_a_playlist_is_stored(client, make_user, admin):
    user = make_user()

    response = client.post(
        "/ai/feedback",
        json={"kind": "session", "mood": "meh", "provider": "gemini", "model": "m"},
        headers=user.headers,
    )

    assert response.status_code == 200, response.text
    row = _rows(admin, user)[0]
    assert (row["kind"], row["mood"], row["vote"], row["playlist_id"]) == (
        "session",
        "meh",
        None,
        None,
    )


def test_post_feedback_with_another_users_playlist_is_404_and_stores_nothing(
    client, make_user, admin
):
    user = make_user()
    owner = make_user()
    foreign = _playlist(client, owner)

    response = _post(client, user, playlist_id=foreign)
    unknown = _post(client, user, playlist_id=str(uuid4()))

    for answer in (response, unknown):
        assert answer.status_code == 404
        assert answer.json() == {"ok": False, "reason": "playlist_not_found"}
    assert _rows(admin, user) == []
    assert _rows(admin, owner) == []


def test_post_feedback_over_the_cap_is_429(client, make_user, admin):
    user = make_user()
    other = make_user()
    now = datetime.now(UTC).isoformat()
    admin.table("ai_feedback").insert(
        [_row(user.user_id, created_at=now) for _ in range(30)]
    ).execute()

    over = _post(client, user)

    assert over.status_code == 429
    assert over.json() == {"ok": False, "reason": "rate_limited"}
    assert len(_rows(admin, user)) == 30
    assert _post(client, other).status_code == 200


def test_post_feedback_cap_ignores_rows_older_than_an_hour(client, make_user, admin):
    user = make_user()
    admin.table("ai_feedback").insert(
        [_row(user.user_id, created_at="2020-01-01T00:00:00+00:00") for _ in range(30)]
    ).execute()

    assert _post(client, user).status_code == 200


def test_post_feedback_without_token_is_401_and_stores_nothing(client, admin):
    before = admin.table("ai_feedback").select("id", count="exact").execute().count

    response = client.post("/ai/feedback", json=_body())

    assert response.status_code == 401
    after = admin.table("ai_feedback").select("id", count="exact").execute().count
    assert after == before


def test_anon_and_authenticated_cannot_read_or_write_the_table(make_user):
    user = make_user()
    clients = [
        create_client(settings.supabase_url, settings.supabase_anon_key),
        get_user_client(user.token),
    ]

    for db in clients:
        with pytest.raises(APIError) as selected:
            db.table("ai_feedback").select("*").execute()
        with pytest.raises(APIError) as inserted:
            db.table("ai_feedback").insert(_row(user.user_id)).execute()
        assert selected.value.code == "42501"
        assert inserted.value.code == "42501"


@pytest.mark.parametrize(
    "override",
    [
        {"kind": "playlist", "vote": None},
        {"kind": "session", "mood": None},
        {"kind": "other"},
        {"vote": "sideways"},
        {"reason": "boring"},
        {"kind": "session", "mood": "great"},
        {"provider": "x"},
        {"comment": "x" * 501},
        {"prompt": "x" * 501},
        {"model": "x" * 101},
        {"tracks_requested": -1},
        {"tracks_found": -1},
    ],
)
def test_ai_feedback_checks_reject_invalid_rows(make_user, admin, override):
    user = make_user()

    with pytest.raises(APIError) as rejected:
        admin.table("ai_feedback").insert(_row(user.user_id, **override)).execute()

    assert rejected.value.code == "23514"


def test_ai_feedback_checks_accept_the_limits(make_user, admin):
    user = make_user()

    admin.table("ai_feedback").insert(
        _row(
            user.user_id,
            comment="x" * 500,
            prompt="x" * 500,
            model="x" * 100,
            tracks_requested=0,
            tracks_found=0,
        )
    ).execute()

    assert len(_rows(admin, user)) == 1


def test_deleting_the_playlist_keeps_the_feedback_with_a_null_playlist_id(
    client, make_user, admin
):
    user = make_user()
    playlist_id = _playlist(client, user)
    assert _post(client, user, playlist_id=playlist_id).status_code == 200

    deleted = client.delete(f"/playlists/{playlist_id}", headers=user.headers)

    assert deleted.status_code == 200
    rows = _rows(admin, user)
    assert len(rows) == 1
    assert rows[0]["playlist_id"] is None


def test_resolve_tracks_stores_the_color_of_every_song_found(
    client, make_user, admin, monkeypatch
):
    suffix = uuid4().hex
    downloads = []

    def fetch(url):
        downloads.append(url)
        buffer = BytesIO()
        Image.new("RGB", (8, 8), (255, 0, 0)).save(buffer, format="PNG")
        return buffer.getvalue()

    def search(provider, query, **kwargs):
        artist, _, n = query.rpartition(" ")
        return [
            {
                "videoId": f"{suffix}-{n}-{c}",
                "title": n,
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
                "artists": [{"id": "artist-1", "name": artist}],
                "album": {"name": "Album", "id": "album-1"},
                "duration_seconds": 200,
                "thumbnails": [
                    {"url": f"{_CDN}{suffix}-{n}-{c}=w60-h60-l90-rj"},
                ],
            }
            for c in range(2)
        ]

    monkeypatch.setattr(settings, "image_color_allowed_hosts", ["images.example"])
    monkeypatch.setattr(image_color_service, "_fetch_image", fetch)
    monkeypatch.setattr(ai_resolve_service, "provider_search", search)
    tracks = [{"artist": f"It {suffix}", "title": str(n)} for n in range(12)]

    response = client.post(
        "/ai/resolve-tracks", json={"tracks": tracks}, headers=make_user().headers
    )
    # The early jobs can outlive the request.
    image_color_service._pool().shutdown(wait=True)
    image_color_service._pool.cache_clear()

    assert response.status_code == 200, response.text
    assert len(response.json()["data"]["found"]) == 12
    keys = [
        image_color_service._stored_key(f"{_CDN}{suffix}-{n}-{c}")
        for n in range(12)
        for c in range(2)
    ]
    rows = admin.table("image_colors").select("*").in_("image_key", keys).execute().data
    assert {row["image_key"] for row in rows} == set(keys[::2])
    assert all(row["color"] == "#ee0000" for row in rows)
    assert sorted(downloads) == sorted(
        f"{_CDN}{suffix}-{n}-0=w192-h192-p-l90-rj" for n in range(12)
    )
