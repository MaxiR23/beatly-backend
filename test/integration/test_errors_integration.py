# test/integration/test_errors_integration.py
#
# Integration tests of the client error report endpoint against the local
# stack.
#
# Tested:
# - POST /errors/playback stores a row for the caller only, with
#   app_version (migration 040) and the resolution columns untouched
# - The dedup query skips only the same track and stage
# - The cap query cuts a user at 20 rows and leaves other users alone
# - A report with stage resolve and unplayable_reason login_required (056,
#   ADR 031) stores playability_status and creates one row in
#   unplayable_tracks; a second user's report of the same track updates it
#   (report_count 2, later last_seen_at, same first_seen_at)
# - Any other report stores playability_status (null when the field is
#   omitted) and records nothing; a deduplicated report does not count again
# - anon and authenticated cannot read or write unplayable_tracks nor call
#   record_unplayable_track (42501)
#
# What is covered:
# - The select, count and insert of this route against the real schema,
#   through the service-role client (error_logs has RLS and no policies), and
#   the table, the function and the privileges of migration 056
#
# Run with: pytest -m integration test/integration/test_errors_integration.py -v
#
# SEE: routes/errors.py, services/error_log_service.py,
#      db/migrations/040_error_logs_app_version.sql

from uuid import uuid4

import pytest
from postgrest.exceptions import APIError
from supabase import create_client

from core.config import settings
from core.database import get_user_client

pytestmark = pytest.mark.integration

_RESOLUTION_COLUMNS = [
    "itag",
    "mime_type",
    "bitrate",
    "audio_quality",
    "source",
    "client_name",
    "client_version",
    "visitor_data_used",
    "retried",
    "playability_status",
    "resolve_duration_ms",
    "cache_age_ms",
    "audio_url_host",
    "audio_url_expire",
    "audio_url_client",
    "audio_url_mirror",
    "adaptive_format_count",
    "audio_format_count",
    "audio_formats_without_url",
    "urls_withheld",
]


def _body(**overrides):
    return {
        "track_id": f"it-{uuid4().hex}",
        "platform": "android",
        "os_version": "14",
        "app_version": "1.2.3",
        "stage": "resolve",
        "error_code": "E_RESOLVE",
        "error_message": "could not resolve the stream",
        "http_status": 403,
        **overrides,
    }


def _rows(admin, user):
    return (
        admin.table("error_logs").select("*").eq("user_id", user.user_id).execute().data
    )


def test_post_playback_error_stores_a_row_for_the_caller_only(client, make_user, admin):
    user = make_user()
    other = make_user()
    body = _body()

    response = client.post("/errors/playback", json=body, headers=user.headers)

    assert response.status_code == 200
    assert response.json() == {"ok": True, "data": None}
    rows = _rows(admin, user)
    assert len(rows) == 1
    row = rows[0]
    for key, value in body.items():
        assert row[key] == value
    assert row["user_id"] == user.user_id
    assert row["resolved"] is False
    assert all(row[column] is None for column in _RESOLUTION_COLUMNS)
    assert _rows(admin, other) == []


def test_post_playback_error_dedups_only_the_same_track_and_stage(
    client, make_user, admin
):
    user = make_user()
    body = _body()

    first = client.post("/errors/playback", json=body, headers=user.headers)
    repeated = client.post("/errors/playback", json=body, headers=user.headers)
    other_stage = client.post(
        "/errors/playback",
        json={**body, "stage": "playback"},
        headers=user.headers,
    )

    assert [r.status_code for r in (first, repeated, other_stage)] == [200] * 3
    assert len(_rows(admin, user)) == 2


def test_post_playback_error_cuts_at_20_rows_per_user(client, make_user, admin):
    user = make_user()
    other = make_user()

    for _ in range(20):
        response = client.post("/errors/playback", json=_body(), headers=user.headers)
        assert response.status_code == 200

    over = client.post("/errors/playback", json=_body(), headers=user.headers)
    assert over.status_code == 429
    assert over.json() == {"ok": False, "reason": "rate_limited"}
    assert len(_rows(admin, user)) == 20

    unaffected = client.post("/errors/playback", json=_body(), headers=other.headers)
    assert unaffected.status_code == 200


def _blocked_rows(admin, track_id):
    return (
        admin.table("unplayable_tracks").select("*").eq("track_id", track_id).execute()
    ).data


def test_resolve_login_required_creates_one_row_and_counts_each_report(
    client, make_user, admin
):
    first_user = make_user()
    second_user = make_user()
    body = _body(unplayable_reason="login_required")

    first = client.post("/errors/playback", json=body, headers=first_user.headers)

    assert first.status_code == 200
    (row,) = _blocked_rows(admin, body["track_id"])
    assert row["reason"] == "login_required"
    assert row["report_count"] == 1
    (log,) = _rows(admin, first_user)
    assert log["playability_status"] == "login_required"

    second = client.post("/errors/playback", json=body, headers=second_user.headers)

    assert second.status_code == 200
    (updated,) = _blocked_rows(admin, body["track_id"])
    assert updated["report_count"] == 2
    assert updated["first_seen_at"] == row["first_seen_at"]
    assert updated["last_seen_at"] > row["last_seen_at"]


def test_other_reports_store_the_reason_and_record_nothing(client, make_user, admin):
    user = make_user()
    cases = [
        _body(stage="playback", unplayable_reason="login_required"),
        _body(unplayable_reason="not_playable"),
        _body(unplayable_reason="no_format"),
        _body(),
    ]

    for body in cases:
        response = client.post("/errors/playback", json=body, headers=user.headers)
        assert response.status_code == 200

    stored = {row["track_id"]: row for row in _rows(admin, user)}
    assert [stored[c["track_id"]]["playability_status"] for c in cases] == [
        "login_required",
        "not_playable",
        "no_format",
        None,
    ]
    assert all(_blocked_rows(admin, c["track_id"]) == [] for c in cases)


def test_deduplicated_report_does_not_count_again(client, make_user, admin):
    user = make_user()
    body = _body(unplayable_reason="login_required")

    for _ in range(2):
        response = client.post("/errors/playback", json=body, headers=user.headers)
        assert response.status_code == 200

    (row,) = _blocked_rows(admin, body["track_id"])
    assert row["report_count"] == 1


def test_anon_and_authenticated_cannot_touch_unplayable_tracks(make_user):
    user = make_user()
    clients = [
        create_client(settings.supabase_url, settings.supabase_anon_key),
        get_user_client(user.token),
    ]
    row = {"track_id": f"it-{uuid4().hex}", "reason": "login_required"}

    for db in clients:
        with pytest.raises(APIError) as selected:
            db.table("unplayable_tracks").select("*").execute()
        with pytest.raises(APIError) as inserted:
            db.table("unplayable_tracks").insert(row).execute()
        with pytest.raises(APIError) as called:
            db.rpc(
                "record_unplayable_track",
                {"p_track_id": row["track_id"], "p_reason": "login_required"},
            ).execute()
        assert selected.value.code == "42501"
        assert inserted.value.code == "42501"
        assert called.value.code == "42501"
