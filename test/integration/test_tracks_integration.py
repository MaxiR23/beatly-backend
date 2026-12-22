# test/integration/test_tracks_integration.py
#
# Integration tests of the blocked-tracks lookup behind the generated lists,
# against the local stack.
#
# Tested:
# - GET /tracks/{id}/upnext hides a track recorded in unplayable_tracks (056,
#   ADR 031) and keeps the requested one even when blocked; the queue is
#   replaced so no provider and no Redis are involved
# - blocked_track_ids reads only the listed ids that are blocked, with the
#   service-role client, and an empty list reads nothing; a failed read is
#   reported as failed, not as an empty answer
# - resolve_tracks skips a blocked first candidate and takes the next one,
#   and its worst case (50 items x 20 candidates = 1000 ids) is answered by
#   the real PostgREST in batches of 400, with the union of the blocked ones
#
# What is covered:
# - The query of the shared helper against the real schema. If it did not
#   match, the lookup would fail, log and serve the list unfiltered, and the
#   first test would see the blocked track
#
# Run with: pytest -m integration test/integration/test_tracks_integration.py -v
#
# SEE: routes/tracks.py, services/track_service.py,
#      services/unplayable_track_service.py,
#      db/migrations/056_unplayable_tracks.sql

from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest

from models.ai import ResolveTrackItem, ResolveTracksRequest
from models.track import TrackRef, TrackUpNext
from services import track_service
from services.ai_resolve_service import resolve_tracks
from services.unplayable_track_service import BlockedTracks, blocked_track_ids

pytestmark = pytest.mark.integration


def _ref(track_id):
    return TrackRef(
        track_id=track_id,
        title=track_id,
        artists=[{"id": "artist-1", "name": "Some Artist"}],
    )


def _block(admin, *track_ids):
    admin.table("unplayable_tracks").insert(
        [{"track_id": t, "reason": "login_required"} for t in track_ids]
    ).execute()


def test_upnext_hides_a_blocked_track_and_keeps_the_requested_one(
    client, make_user, admin, monkeypatch
):
    user = make_user()
    suffix = uuid4().hex
    head, kept, hidden = (f"it-{suffix}-{n}" for n in ("head", "kept", "hidden"))
    queue = TrackUpNext(tracks=[_ref(head), _ref(kept), _ref(hidden)])
    monkeypatch.setattr(
        track_service, "get_track_upnext", lambda provider, cache, track_id: (queue, 60)
    )
    _block(admin, hidden, head)

    response = client.get(f"/tracks/{head}/upnext", headers=user.headers)

    assert response.status_code == 200
    items = response.json()["data"]["tracks"]
    assert [t["track_id"] for t in items] == [head, kept]


def test_blocked_track_ids_reads_only_listed_blocked_ids(admin):
    suffix = uuid4().hex
    blocked, other, unlisted = (f"it-{suffix}-{n}" for n in ("a", "b", "c"))
    _block(admin, blocked, unlisted)

    assert blocked_track_ids(admin, [blocked, other]) == BlockedTracks(
        frozenset({blocked})
    )
    assert blocked_track_ids(admin, []) == BlockedTracks()


def _song_row(video_id, artist, title):
    return {
        "videoId": video_id,
        "title": title,
        "videoType": "MUSIC_VIDEO_TYPE_ATV",
        "artists": [{"id": f"id-{artist}", "name": artist}],
        "album": {"name": "Album", "id": f"album-{video_id}"},
        "duration_seconds": 100,
        "thumbnails": [{"url": f"https://example.com/{video_id}.jpg"}],
    }


def _resolve(admin, answers, items):
    provider = MagicMock()
    provider.search.side_effect = lambda query, filter=None, **_: answers[query]
    cache = MagicMock()
    cache.mget.side_effect = lambda keys: [None] * len(keys)
    cache.pipeline.return_value.execute.return_value = [True, 1, 3600]
    return resolve_tracks(
        provider,
        cache,
        admin,
        admin,
        f"it-{uuid4().hex}",
        ResolveTracksRequest(tracks=items),
    )


def test_resolve_tracks_takes_the_next_candidate_of_a_blocked_one(admin):
    suffix = uuid4().hex
    first, second = f"it-{suffix}-1", f"it-{suffix}-2"
    artist, title = f"Artist {suffix}", f"Title {suffix}"
    _block(admin, first)

    result = _resolve(
        admin,
        {
            f"{artist} {title}": [
                _song_row(first, artist, title),
                _song_row(second, artist, title),
            ]
        },
        [ResolveTrackItem(artist=artist, title=title)],
    )

    assert [song.track_id for song in result.found] == [second]
    assert result.not_found == 0


def test_resolve_tracks_worst_case_lookup_is_batched_and_the_database_answers(
    admin,
):
    # 50 items, 20 matching candidates each (a search page): 1000 distinct
    # ids, three queries of at most 400.
    # Ids of 11 characters, like the provider's.
    suffix = uuid4().hex
    tag = suffix[:7]
    answers = {}
    items = []
    blocked_ids = []
    for n in range(50):
        artist, title = f"Artist {suffix} {n}", f"Title {suffix} {n}"
        ids = [f"{tag}{n:02d}{c:02d}" for c in range(20)]
        answers[f"{artist} {title}"] = [_song_row(i, artist, title) for i in ids]
        items.append(ResolveTrackItem(artist=artist, title=title))
        # The first 19 are blocked: only the last candidate serves.
        blocked_ids.extend(ids[:19])
    _block(admin, *blocked_ids)

    result = _resolve(admin, answers, items)

    assert result.not_found == 0
    assert [song.track_id for song in result.found] == [
        f"{tag}{n:02d}19" for n in range(50)
    ]


def test_blocked_track_ids_reports_a_failed_read(monkeypatch, admin):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(admin, "table", boom)

    assert blocked_track_ids(admin, ["x"]) == BlockedTracks(failed=True)
