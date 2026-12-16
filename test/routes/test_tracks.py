# test/routes/test_tracks.py
#
# Tests for the tracks endpoints.
#
# Tested:
# - GET /tracks/{track_id}/upnext returns up to 50 tracks mapped field by
#   field from a single call to the external provider (videoId -> track_id,
#   thumbnail from "thumbnail" singular, length "3:07" -> duration_seconds
#   187)
# - image carries the 192 / 600 / 1320 tiers next to every thumbnail_url of
#   upnext and related, and a cache entry written before the tiers existed
#   still serves them
# - The upnext track thumbnail_url and the song, artist and album
#   thumbnail_url of related are requested at 544 x 544 with smart crop,
#   and a related cache miss writes the rewritten URLs
# - An item with an explicit duration_seconds wins over "length"
# - An item whose "length" is in an unexpected format returns
#   duration_seconds: null, never a 500
# - A first item without album still appears, with album/album_id null
#   (see _UPNEXT_CURRENT below)
# - The track artists rule (docs/api/conventions.md): a requested track
#   (the first upnext item) without artists or with an unlinked first artist
#   is 404 track_not_found, is never cached and does not build or log the
#   rest of the queue (a malformed later item cannot turn it into a 502); a later item that fails it is
#   dropped; a related song that fails it is dropped; an unlinked secondary
#   artist is kept whole with id: null
# - A single call to the provider (get_watch_playlist(videoId=..., limit=50)),
#   and get_song is never called on the happy path (the probe is lazy)
# - An empty tracks list returns 200 with data.tracks: []
# - A later item with artists but album: None, no length/duration_seconds and
#   thumbnail: None returns 200 with nulls
# - An item missing videoId or title returns 502, never 200 with nulls or 500
# - GET /tracks/{track_id}/lyrics returns has_timestamps/source/lines mapped
#   from timestamped LyricLine objects, in milliseconds
# - Lyrics without timestamps split the provider's \r\n text with
#   splitlines(), leaving no trailing \r, with start_ms/end_ms null on every
#   line
# - A blank line between stanzas is preserved as text: ""
# - watch["lyrics"] being None returns 200 with data.lyrics: null and never
#   calls get_lyrics (the falsy-browse-id cut)
# - get_lyrics returning None returns 200 with data.lyrics: null
# - source: None returns 200 with source: null
# - get_watch_playlist is called once with limit=1, get_lyrics once with the
#   watch playlist's lyrics browse id
# - Timestamped lines arriving as dicts instead of dataclasses return 502
#   (vars() raises TypeError), never 500
# - A lyrics payload missing hasTimestamps returns 502
# - GET /tracks/{track_id}/related concatenates the song-shaped sections,
#   keeping only MUSIC_VIDEO_TYPE_ATV items, in provider order, and maps
#   albums/artists; recommended playlists are absent from the result
# - A non-ATV song item (UGC, OMV, OFFICIAL_SOURCE_MUSIC) never appears in
#   data.songs
# - A song item missing the videoType key never appears in data.songs
# - A section whose contents is a string ("About the artist") and a None
#   item inside a list are both skipped without a 500
# - Sections are identified by the shape of their items, not by title:
#   translating every title still returns the same data
# - An album with audioPlaylistId: None and an artist with subscribers: None
#   are still classified by key presence, not by truth
# - An album of related without artists (absent, None or []) keeps artists: []
# - watch["related"] being None returns 200 with the three lists empty and
#   never calls get_song_related
# - get_song_related returning [] returns 200 with the three lists empty
# - Sections present but with no surviving ATV item return data.songs: []
#   with the other two lists populated
# - get_watch_playlist is called once with limit=1, get_song_related once
#   with the watch playlist's related browse id
# - A YTMusicServerError from get_watch_playlist whose get_song probe
#   reports playabilityStatus.status == "ERROR" returns 404
#   track_not_found, on all three endpoints, with get_song called exactly
#   once
# - The same error with status == "UNPLAYABLE" returns 502 upstream_error,
#   never 404 (fixes the D1 rule: != "OK" would wrongly 404 this case)
# - The same error with status == "OK" returns 502
# - The same error with the probe missing the playabilityStatus key returns
#   502, never 404 or 500
# - The same error with the probe itself failing (server error, or a
#   timeout) returns 502 / 504 respectively
# - The 404 body never contains the original exception's message, and its
#   keys are exactly {"ok", "reason"}
# - A network failure, a timeout, a ProviderParseError, a KeyError, a
#   TypeError, a ValueError and an IndexError from the provider each map to
#   502/504 as usual, on all three endpoints, on the first call
#   (get_watch_playlist) -- a failure after the track is confirmed to exist
#   is never a 404
# - The same, plus a provider server error (YTMusicServerError), on the
#   second call (get_lyrics / get_song_related)
# - No token returns 401 unauthorized without calling the provider, on all
#   three endpoints
# - GET /tracks/upnext and GET /tracks//upnext return 404 not_found,
#   ok: false (no route matches; produced by Starlette, not the domain)
# - None of the three endpoints wraps its response in Paginated[T]: data
#   never carries a "page" key
# - GET /tracks/{track_id}/credits builds the browseId as "MPTC" + track_id
#   and makes a single call to get_song_credits, with no get_watch_playlist,
#   no get_album and no get_song on the happy path
# - The four typed sections (performed_by, written_by, produced_by,
#   music_metadata_provided_by) are mapped with data -> names, and an
#   unrecognized section falls into other_sections instead of being dropped
# - A typed section present with data: [] returns names: [] (present, not
#   null); classification is by key presence, never by localized_title
# - A get_song_credits KeyError or IndexError, with the probe confirming the
#   track exists (status OK or UNPLAYABLE), returns 200 with all four typed
#   sections null and other_sections: [] -- never a 404 or a 502
# - The same KeyError, with the probe reporting status == "ERROR", returns
#   404 track_not_found, on par with a YTMusicServerError under the same
#   probe condition: the 404 fires from either failure path
# - A genuine provider failure (server error, timeout, ValueError,
#   TypeError) never returns 404 or an empty 200
# - The probe itself failing (server error, timeout, or a response missing
#   playabilityStatus) returns 502/504 instead of the empty 200, proving the
#   empty branch requires positive confirmation, not just a caught KeyError
# - A malformed credits payload (section missing localized_title, response
#   missing other_sections, names arriving as a string) returns 502, never
#   a 200 empty or a 500
# - No token returns 401 without calling get_song_credits; data never
#   carries a "page" key
# - A cache hit on each of the four endpoints returns the cached body
#   without calling the provider
# - A cache miss on each of the four writes the response under its own
#   key (beatly:v1:{upnext,lyrics,related,credits}:{track_id}) with its
#   own TTL (21600/86400/43200/86400)
# - The documented empty 200s (lyrics: null, the four-null credits) are
#   cached with the normal TTL of their domain, and served back from a
#   hit without calling the provider
# - A 404 and a 504 are never cached: a second request still calls the
#   provider
# - A Redis failure on read or on write still returns 200 with the
#   provider's data
# - A cached value that fails to deserialize falls back to the provider,
#   never 502
# - Cache-Control on upnext, lyrics, related and credits: a hit sends
#   max-age with the remaining TTL (1234), a miss or an empty result sends
#   the operation's full TTL (21600, 86400, 43200, 86400), and a 404
#   track_not_found or a 502 sends no-store; upnext sends the same with a
#   "private, " prefix because its body depends on the caller
# - GET /tracks/{track_id}/upnext leaves out, after the requested track,
#   what the token's user played in the last 24 h (at most the 500 most
#   recent plays) and the tracks of the optional source (source_kind +
#   source_id: album by the item's album_id, playlist, genre_playlist,
#   liked), keeping the provider's order; the requested track stays first
#   and an all-filtered queue is [head]
# - An unknown or another user's playlist source is ignored (200); a
#   source_kind outside the four, one param without the other, or a
#   source_id malformed for its kind is 422 invalid_request without
#   touching the provider or the database
# - The cache keeps the raw queue and two users get different lists from
#   the same cached queue
# - A database failure while filtering is 502 / 504, never an unfiltered
#   queue; a queue of 0 or 1 tracks never reads the database
# - Its Cache-Control is shortened to image_color_pending_max_age only while a
#   color is pending or the color read failed (ColorChecks.shortens_cache_control)
# - A track recorded as unplayable (ADR 031) is hidden from related.songs and
#   from the queue after the first item of upnext, in one query per request
#   with the ids of the rest (never the first one); the requested track stays
#   even when blocked; every later track blocked leaves only the first; a
#   queue of 0 or 1 tracks, an empty related and a 404 never read the blocked
#   tracks; a failed read serves the list unfiltered; the caches keep the raw
#   lists
#
# What is covered:
# - Happy path, single-call contract, expected empty states (by a falsy
#   browse id and by an empty provider response), the lazy 404 probe and
#   its != "OK" vs == "ERROR" distinction, malformed upstream data,
#   unauthenticated access, upstream failure, upstream timeout, no-route
#   404, the credits navigation-failure branch and its own probe, thumbnails
#   at 544 x 544 (smart crop), cache hit/miss/failure and corrupted value on
#   all four endpoints
#
# Run with: pytest test/routes/test_tracks.py -v
#
# Database access is overridden through get_user_db (core/auth.py).
#
# SEE: routes/tracks.py, services/track_service.py, core/search_provider.py,
# core/cache.py, services/activity_service.py, services/playlist_service.py,
# services/genre_service.py

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import pytest
import requests
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError
from redis.exceptions import ConnectionError as RedisConnectionError

from app import app
from core.auth import get_current_user_id, get_user_db
from core.cache import get_redis
from core.search_provider import PROVIDER_ERRORS, get_search_provider

client = TestClient(app, raise_server_exceptions=False)

_USER_ID = "11111111-1111-1111-1111-111111111111"
_TRACK_ID = "dQw4w9WgXcQ"

# --- /upnext fixtures --------------------------------------------------------

_UPNEXT_CURRENT = {
    # A first item of the queue with an artist and no album (a music video
    # arrives like this). "thumbnail" (singular) like every watch track.
    "videoId": "current-track",
    "title": "Current Track",
    "artists": [{"id": "artist-1", "name": "Artist One"}],
    "length": "3:07",
    "thumbnail": [
        {"url": "https://example.com/current-small.jpg"},
        {"url": "https://example.com/current-large.jpg"},
    ],
}

_UPNEXT_SONG_TWO = {
    "videoId": "song-2",
    "title": "Song Two",
    "artists": [{"id": "artist-2", "name": "Artist Two"}],
    "album": {"name": "Album Two", "id": "MPREb_album2"},
    "duration_seconds": 245,
    "length": "4:11",
    "thumbnail": [{"url": "https://example.com/song-2.jpg"}],
}

_WATCH_ROW = {
    "tracks": [_UPNEXT_CURRENT, _UPNEXT_SONG_TWO],
    "playlistId": "RDAMVMcurrent-track",
    "lyrics": "MPLYt_lyrics_browse_id",
    "related": "MPTRt_related_browse_id",
}

# --- /related fixtures -------------------------------------------------------

_RELATED_SONG_ATV_1 = {
    "title": "Related Song One",
    "videoId": "related-1",
    "videoType": "MUSIC_VIDEO_TYPE_ATV",
    "artists": [{"id": "artist-3", "name": "Artist Three"}],
    "album": {"name": "Album Three", "id": "MPREb_album3"},
    "duration_seconds": 180,
    "thumbnails": [{"url": "https://example.com/related-1.jpg"}],
}

_RELATED_SONG_ATV_2 = {
    "title": "Related Song Two",
    "videoId": "related-2",
    "videoType": "MUSIC_VIDEO_TYPE_ATV",
    "artists": [{"id": "artist-5", "name": "Artist Five"}],
    "thumbnails": [{"url": "https://example.com/related-2.jpg"}],
}

_RELATED_SONG_UGC = {
    "title": "Fan Cover",
    "videoId": "related-ugc",
    "videoType": "MUSIC_VIDEO_TYPE_UGC",
    "thumbnails": [{"url": "https://example.com/ugc.jpg"}],
}

_RELATED_ALBUM_ONE = {
    "title": "Related Album",
    "browseId": "MPREb_relalbum",
    "artists": [{"id": "artist-4", "name": "Artist Four"}],
    "year": "2021",
    "audioPlaylistId": "OLAK5uy_relalbum",
    "thumbnails": [{"url": "https://example.com/relalbum.jpg"}],
}

_RELATED_ARTIST_ONE = {
    "title": "Related Artist",
    "browseId": "UC-relartist",
    "subscribers": "500K",
    "thumbnails": [{"url": "https://example.com/relartist.jpg"}],
}

_RELATED_PLAYLIST_ONE = {
    "title": "Recommended Playlist",
    "playlistId": "PL-recommended",
    "thumbnails": [{"url": "https://example.com/playlist.jpg"}],
    "description": "Playlist - YouTube Music",
}

_RELATED_ABOUT_THE_ARTIST_TEXT = (
    "Oasis were a rock band consisting of Liam Gallagher, Paul ..."
)

_RELATED_SECTIONS = [
    {
        "title": "You might also like",
        "contents": [_RELATED_SONG_ATV_1, _RELATED_SONG_UGC, None],
    },
    {"title": "More by the artist", "contents": [_RELATED_SONG_ATV_2]},
    {"title": "Albums", "contents": [_RELATED_ALBUM_ONE]},
    {"title": "Similar artists", "contents": [_RELATED_ARTIST_ONE]},
    {"title": "Recommended playlists", "contents": [_RELATED_PLAYLIST_ONE]},
    {"title": "About the artist", "contents": _RELATED_ABOUT_THE_ARTIST_TEXT},
]

_MAPPED_RELATED_SONG_ONE = {
    "track_id": "related-1",
    "title": "Related Song One",
    "artists": [{"id": "artist-3", "name": "Artist Three"}],
    "album": "Album Three",
    "album_id": "MPREb_album3",
    "duration_seconds": 180,
    "thumbnail_url": "https://example.com/related-1.jpg",
}

_MAPPED_RELATED_SONG_TWO = {
    "track_id": "related-2",
    "title": "Related Song Two",
    "artists": [{"id": "artist-5", "name": "Artist Five"}],
    "album": None,
    "album_id": None,
    "duration_seconds": None,
    "thumbnail_url": "https://example.com/related-2.jpg",
}

_MAPPED_RELATED_ALBUM_ONE = {
    "id": "MPREb_relalbum",
    "title": "Related Album",
    "artists": [{"id": "artist-4", "name": "Artist Four"}],
    "year": "2021",
    "audio_playlist_id": "OLAK5uy_relalbum",
    "thumbnail_url": "https://example.com/relalbum.jpg",
}

_MAPPED_RELATED_ARTIST_ONE = {
    "id": "UC-relartist",
    "name": "Related Artist",
    "thumbnail_url": "https://example.com/relartist.jpg",
}


def _same_in_every_tier(url):
    # The fixture URLs carry no size suffix, so the three tiers are the URL.
    return {"small": url, "medium": url, "large": url, "color": None}


def _tiered(item):
    # What the API adds to a track, album or artist: image next to
    # thumbnail_url.
    return {**item, "image": _same_in_every_tier(item["thumbnail_url"])}


# --- /credits fixtures --------------------------------------------------------

_CREDITS_ROW = {
    "performed_by": {
        "localized_title": "Performed by",
        "data": ["Artist A", "Artist B"],
    },
    "written_by": {"localized_title": "Written by", "data": ["Writer A"]},
    "produced_by": {"localized_title": "Produced by", "data": ["Producer A"]},
    "music_metadata_provided_by": {
        "localized_title": "Music metadata provided by",
        "data": ["Metadata Co"],
    },
    "other_sections": [{"localized_title": "Piano", "data": ["Pianist A"]}],
}

_MAPPED_CREDITS = {
    "performed_by": {
        "localized_title": "Performed by",
        "names": ["Artist A", "Artist B"],
    },
    "written_by": {"localized_title": "Written by", "names": ["Writer A"]},
    "produced_by": {"localized_title": "Produced by", "names": ["Producer A"]},
    "music_metadata_provided_by": {
        "localized_title": "Music metadata provided by",
        "names": ["Metadata Co"],
    },
    "other_sections": [{"localized_title": "Piano", "names": ["Pianist A"]}],
}

_EMPTY_CREDITS = {
    "performed_by": None,
    "written_by": None,
    "produced_by": None,
    "music_metadata_provided_by": None,
    "other_sections": [],
}


@dataclass
class _FakeLyricLine:
    # Local, not imported from the library: the suite never names
    # ytmusicapi, and vars() works the same on any plain object.
    text: str
    start_time: int
    end_time: int
    id: int


# Deliberately not equal to any operation's full TTL, so a test can tell the
# remaining TTL from the full one.
_REMAINING_TTL = 1234


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.pop(get_search_provider, None)
    app.dependency_overrides.pop(get_current_user_id, None)
    app.dependency_overrides.pop(get_redis, None)
    app.dependency_overrides.pop(get_user_db, None)


@pytest.fixture(autouse=True)
def _default_empty_db():
    # Without an override of get_user_db every /upnext request is a 401
    # (it depends on the bearer). The default db has no plays.
    _use_db(_fake_db({"play_events": []}))


@pytest.fixture(autouse=True)
def _default_cache_miss():
    # .get.return_value = None is not decorative: a bare MagicMock would
    # return another MagicMock from .get(), which cache_get would read as
    # a hit, fail to deserialize it, and pollute every test in this file
    # with a WARNING. Explicit None is what makes every existing test see
    # a miss and keep calling the provider unchanged.
    _use_cache(_fake_cache())


def _fake_cache():
    cache = MagicMock()
    cache.get.return_value = None
    # Same reason as .get above: a bare MagicMock would return another
    # MagicMock from .ttl(), and every cache hit would end in a 500.
    cache.ttl.return_value = _REMAINING_TTL
    return cache


def _use_cache(cache):
    app.dependency_overrides[get_redis] = lambda: cache


def _fake_db(tables):
    # One mock query per table; every builder returns the same mock, so a
    # test can assert on the calls. execute() returns the rows, or raises the
    # configured exception. A table that was not configured raises KeyError,
    # so a test cannot go through a table it should not touch.
    queries = {}
    for name, rows in tables.items():
        query = MagicMock()
        for builder in ("select", "eq", "gte", "is_", "order", "limit", "in_"):
            getattr(query, builder).return_value = query
        if isinstance(rows, Exception):
            query.execute.side_effect = rows
        else:
            query.execute.return_value = MagicMock(data=rows)
        queries[name] = query
    db = MagicMock()
    db.table.side_effect = lambda name: queries[name]
    db.queries = queries
    return db


def _use_db(db):
    app.dependency_overrides[get_user_db] = lambda: db


def _use_auth(user_id=_USER_ID):
    app.dependency_overrides[get_current_user_id] = lambda: user_id


def _use_provider(provider):
    app.dependency_overrides[get_search_provider] = lambda: provider


def _fake_provider(
    watch=_WATCH_ROW,
    watch_error=None,
    lyrics=None,
    lyrics_error=None,
    related=None,
    related_error=None,
    song=None,
    song_error=None,
    credits=None,
    credits_error=None,
):
    provider = MagicMock()
    if watch_error is not None:
        provider.get_watch_playlist.side_effect = watch_error
    else:
        provider.get_watch_playlist.return_value = watch
    if lyrics_error is not None:
        provider.get_lyrics.side_effect = lyrics_error
    else:
        provider.get_lyrics.return_value = lyrics
    if related_error is not None:
        provider.get_song_related.side_effect = related_error
    else:
        provider.get_song_related.return_value = related
    if song_error is not None:
        provider.get_song.side_effect = song_error
    else:
        provider.get_song.return_value = song
    if credits_error is not None:
        provider.get_song_credits.side_effect = credits_error
    else:
        provider.get_song_credits.return_value = credits
    return provider


# =============================================================================
# /upnext
# =============================================================================


def test_get_upnext_returns_tracks_mapped_field_by_field():
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == {
        "tracks": [
            {
                "track_id": "current-track",
                "title": "Current Track",
                "artists": [{"id": "artist-1", "name": "Artist One"}],
                "album": None,
                "album_id": None,
                "duration_seconds": 187,
                "thumbnail_url": "https://example.com/current-large.jpg",
                "image": _same_in_every_tier("https://example.com/current-large.jpg"),
            },
            {
                "track_id": "song-2",
                "title": "Song Two",
                "artists": [{"id": "artist-2", "name": "Artist Two"}],
                "album": "Album Two",
                "album_id": "MPREb_album2",
                "duration_seconds": 245,
                "thumbnail_url": "https://example.com/song-2.jpg",
                "image": _same_in_every_tier("https://example.com/song-2.jpg"),
            },
        ]
    }


def test_get_upnext_explicit_duration_seconds_wins_over_length():
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"]["tracks"][1]["duration_seconds"] == 245


def test_get_upnext_unparseable_length_returns_null_duration():
    item = {**_UPNEXT_CURRENT, "length": "3m07"}
    row = {**_WATCH_ROW, "tracks": [item]}
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"]["tracks"][0]["duration_seconds"] is None


def test_get_upnext_first_item_without_album_is_kept():
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    first = response.json()["data"]["tracks"][0]
    assert first["album"] is None
    assert first["album_id"] is None


_NO_ARTISTS_CASES = [
    pytest.param({"artists": []}, id="empty"),
    pytest.param({"artists": None}, id="none"),
    pytest.param({"artists": [{"id": None, "name": "A"}]}, id="null-id"),
    pytest.param({"artists": [{"id": "", "name": "A"}]}, id="empty-id"),
    pytest.param({"artists": [{"name": "A"}]}, id="missing-id"),
]


@pytest.mark.parametrize("override", _NO_ARTISTS_CASES)
def test_get_upnext_first_item_failing_the_artist_rule_returns_track_not_found(
    override,
):
    row = {**_WATCH_ROW, "tracks": [{**_UPNEXT_CURRENT, **override}, _UPNEXT_SONG_TWO]}
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}


def test_get_upnext_first_item_without_the_artists_key_returns_track_not_found():
    item = {k: v for k, v in _UPNEXT_CURRENT.items() if k != "artists"}
    row = {**_WATCH_ROW, "tracks": [item]}
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}


def test_get_upnext_head_excluded_does_not_build_or_log_the_rest_of_the_queue(
    caplog,
):
    later_bad = {**_UPNEXT_SONG_TWO, "artists": []}
    row = {
        **_WATCH_ROW,
        "tracks": [{**_UPNEXT_CURRENT, "artists": []}, later_bad],
    }
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}
    assert "upnext track skipped" not in caplog.text


def test_get_upnext_head_excluded_wins_over_a_malformed_later_item():
    malformed = {k: v for k, v in _UPNEXT_SONG_TWO.items() if k != "videoId"}
    row = {
        **_WATCH_ROW,
        "tracks": [{**_UPNEXT_CURRENT, "artists": []}, malformed],
    }
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}


def test_get_upnext_head_excluded_by_artist_rule_is_never_cached():
    cache = _fake_cache()
    _use_cache(cache)
    row = {**_WATCH_ROW, "tracks": [{**_UPNEXT_CURRENT, "artists": []}]}
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    cache.set.assert_not_called()


def test_get_upnext_item_with_unlinked_secondary_is_kept_whole():
    song = {
        **_UPNEXT_SONG_TWO,
        "artists": [{"id": "artist-2", "name": "A"}, {"id": None, "name": "B"}],
    }
    row = {**_WATCH_ROW, "tracks": [_UPNEXT_CURRENT, song]}
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"]["tracks"][1]["artists"] == [
        {"id": "artist-2", "name": "A"},
        {"id": None, "name": "B"},
    ]


def test_get_upnext_single_call_and_lazy_probe_not_called():
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    provider.get_watch_playlist.assert_called_once_with(videoId=_TRACK_ID, limit=50)
    provider.get_song.assert_not_called()


def test_get_upnext_empty_tracks_returns_empty_list():
    row = {**_WATCH_ROW, "tracks": []}
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"]["tracks"] == []


def test_get_upnext_later_item_without_nullable_fields_returns_nulls():
    degraded = {
        "videoId": "degraded",
        "title": "Degraded Track",
        "artists": [{"id": "artist-9", "name": "Artist Nine"}],
        "thumbnail": None,
    }
    row = {**_WATCH_ROW, "tracks": [_UPNEXT_CURRENT, degraded]}
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    track = response.json()["data"]["tracks"][1]
    assert track["album"] is None
    assert track["album_id"] is None
    assert track["duration_seconds"] is None
    assert track["thumbnail_url"] is None


@pytest.mark.parametrize("override", _NO_ARTISTS_CASES)
def test_get_upnext_later_item_failing_the_artist_rule_is_excluded(override, caplog):
    bad = {**_UPNEXT_SONG_TWO, **override}
    row = {**_WATCH_ROW, "tracks": [_UPNEXT_CURRENT, bad]}
    _use_provider(_fake_provider(watch=row))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    ids = [t["track_id"] for t in response.json()["data"]["tracks"]]
    assert ids == ["current-track"]
    assert "upnext track skipped, artists" in caplog.text


@pytest.mark.parametrize("missing_key", ["videoId", "title"])
def test_get_upnext_item_missing_required_key_returns_upstream_error(missing_key):
    item = {k: v for k, v in _UPNEXT_CURRENT.items() if k != missing_key}
    row = {**_WATCH_ROW, "tracks": [item]}
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


# =============================================================================
# /lyrics
# =============================================================================


def test_get_lyrics_happy_path_with_timestamps():
    lines = [
        _FakeLyricLine(text="Line one", start_time=9200, end_time=10630, id=1),
        _FakeLyricLine(text="Line two", start_time=10680, end_time=12540, id=2),
    ]
    raw = {"lyrics": lines, "source": "Source: LyricFind", "hasTimestamps": True}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"] == {
        "lyrics": {
            "has_timestamps": True,
            "source": "Source: LyricFind",
            "lines": [
                {"text": "Line one", "start_ms": 9200, "end_ms": 10630},
                {"text": "Line two", "start_ms": 10680, "end_ms": 12540},
            ],
        }
    }


def test_get_lyrics_happy_path_without_timestamps_strips_carriage_returns():
    text = (
        "Today is gonna be the day\r\n"
        "That they're gonna throw it back to you\r\n"
        "\r\n"
        "Second verse\r\n"
    )
    raw = {"lyrics": text, "source": "Source: LyricFind", "hasTimestamps": False}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    lyrics = response.json()["data"]["lyrics"]
    assert lyrics["has_timestamps"] is False
    assert lyrics["lines"] == [
        {"text": "Today is gonna be the day", "start_ms": None, "end_ms": None},
        {
            "text": "That they're gonna throw it back to you",
            "start_ms": None,
            "end_ms": None,
        },
        {"text": "", "start_ms": None, "end_ms": None},
        {"text": "Second verse", "start_ms": None, "end_ms": None},
    ]
    assert all(
        line["start_ms"] is None and line["end_ms"] is None for line in lyrics["lines"]
    )


def test_get_lyrics_blank_line_between_stanzas_is_kept():
    raw = {"lyrics": "First\r\n\r\nSecond\r\n", "source": None, "hasTimestamps": False}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    lines = response.json()["data"]["lyrics"]["lines"]
    assert lines[1]["text"] == ""


def test_get_lyrics_no_lyrics_tab_returns_null_without_calling_provider():
    row = {**_WATCH_ROW, "lyrics": None}
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"] == {"lyrics": None}
    provider.get_lyrics.assert_not_called()


def test_get_lyrics_provider_returns_none_returns_null():
    provider = _fake_provider(lyrics=None)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"] == {"lyrics": None}


def test_get_lyrics_null_source_returns_null():
    raw = {"lyrics": "Some text", "source": None, "hasTimestamps": False}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"]["lyrics"]["source"] is None


def test_get_lyrics_calls_provider_with_limit_one_and_browse_id():
    raw = {"lyrics": "text", "source": None, "hasTimestamps": False}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    provider.get_watch_playlist.assert_called_once_with(videoId=_TRACK_ID, limit=1)
    provider.get_lyrics.assert_called_once_with(_WATCH_ROW["lyrics"], timestamps=True)


def test_get_lyrics_dict_lines_instead_of_dataclass_returns_upstream_error():
    raw = {
        "lyrics": [{"text": "x", "start_time": 0, "end_time": 1, "id": 1}],
        "source": None,
        "hasTimestamps": True,
    }
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_lyrics_missing_has_timestamps_key_returns_upstream_error():
    raw = {"lyrics": "text", "source": None}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


# =============================================================================
# /related
# =============================================================================


def test_get_related_happy_path_concatenates_song_sections():
    provider = _fake_provider(related=_RELATED_SECTIONS)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"] == {
        "songs": [_tiered(_MAPPED_RELATED_SONG_ONE), _tiered(_MAPPED_RELATED_SONG_TWO)],
        "artists": [_tiered(_MAPPED_RELATED_ARTIST_ONE)],
        "albums": [_tiered(_MAPPED_RELATED_ALBUM_ONE)],
    }


@pytest.mark.parametrize(
    "video_type",
    ["MUSIC_VIDEO_TYPE_UGC", "MUSIC_VIDEO_TYPE_OMV", "OFFICIAL_SOURCE_MUSIC"],
)
def test_get_related_non_atv_item_never_appears(video_type):
    item = {**_RELATED_SONG_ATV_1, "videoId": "non-atv", "videoType": video_type}
    sections = [{"title": "You might also like", "contents": [item]}]
    provider = _fake_provider(related=sections)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"]["songs"] == []


def test_get_related_song_item_without_video_type_key_is_excluded():
    item = {k: v for k, v in _RELATED_SONG_ATV_1.items() if k != "videoType"}
    sections = [{"title": "You might also like", "contents": [item]}]
    provider = _fake_provider(related=sections)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"]["songs"] == []


def test_get_related_string_section_and_none_item_are_skipped():
    provider = _fake_provider(related=_RELATED_SECTIONS)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    songs = response.json()["data"]["songs"]
    assert len(songs) == 2


def test_get_related_sections_identified_by_shape_not_title():
    localized_sections = [
        {**section, "title": "タイトル不明"} for section in _RELATED_SECTIONS
    ]
    provider = _fake_provider(related=localized_sections)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"] == {
        "songs": [_tiered(_MAPPED_RELATED_SONG_ONE), _tiered(_MAPPED_RELATED_SONG_TWO)],
        "artists": [_tiered(_MAPPED_RELATED_ARTIST_ONE)],
        "albums": [_tiered(_MAPPED_RELATED_ALBUM_ONE)],
    }


def test_get_related_album_and_artist_classified_by_key_presence_not_truth():
    album = {**_RELATED_ALBUM_ONE, "audioPlaylistId": None}
    artist = {**_RELATED_ARTIST_ONE, "subscribers": None}
    sections = [
        {"title": "Albums", "contents": [album]},
        {"title": "Similar artists", "contents": [artist]},
    ]
    provider = _fake_provider(related=sections)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["albums"] == [
        {**_tiered(_MAPPED_RELATED_ALBUM_ONE), "audio_playlist_id": None}
    ]
    assert data["artists"] == [_tiered(_MAPPED_RELATED_ARTIST_ONE)]


@pytest.mark.parametrize("mode", ["absent", "none", "empty"])
def test_get_related_album_without_artists_keeps_an_empty_list(mode):
    album = {k: v for k, v in _RELATED_ALBUM_ONE.items() if k != "artists"}
    if mode == "none":
        album["artists"] = None
    elif mode == "empty":
        album["artists"] = []
    provider = _fake_provider(related=[{"title": "Albums", "contents": [album]}])
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"]["albums"] == [
        {**_tiered(_MAPPED_RELATED_ALBUM_ONE), "artists": []}
    ]


def test_get_related_no_related_tab_returns_empty_lists_without_calling_provider():
    row = {**_WATCH_ROW, "related": None}
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"] == {"songs": [], "artists": [], "albums": []}
    provider.get_song_related.assert_not_called()


def test_get_related_provider_returns_empty_list_returns_empty_lists():
    provider = _fake_provider(related=[])
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"] == {"songs": [], "artists": [], "albums": []}


@pytest.mark.parametrize("override", _NO_ARTISTS_CASES)
def test_get_related_song_failing_the_artist_rule_is_excluded(override, caplog):
    bad = {**_RELATED_SONG_ATV_1, **override}
    sections = [{"title": "Songs", "contents": [bad, _RELATED_SONG_ATV_2]}]
    _use_provider(_fake_provider(related=sections))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    ids = [s["track_id"] for s in response.json()["data"]["songs"]]
    assert ids == ["related-2"]
    assert "related song skipped, artists" in caplog.text


def test_get_related_song_without_the_artists_key_is_excluded():
    bad = {k: v for k, v in _RELATED_SONG_ATV_1.items() if k != "artists"}
    sections = [{"title": "Songs", "contents": [bad]}]
    _use_provider(_fake_provider(related=sections))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"]["songs"] == []


def test_get_related_song_with_unlinked_secondary_is_kept_whole():
    song = {
        **_RELATED_SONG_ATV_1,
        "artists": [{"id": "artist-3", "name": "A"}, {"id": None, "name": "B"}],
    }
    sections = [{"title": "Songs", "contents": [song]}]
    _use_provider(_fake_provider(related=sections))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"]["songs"][0]["artists"] == [
        {"id": "artist-3", "name": "A"},
        {"id": None, "name": "B"},
    ]


def test_get_related_no_surviving_atv_item_returns_empty_songs():
    sections = [
        {
            "title": "You might also like",
            "contents": [{**_RELATED_SONG_ATV_1, "videoType": "MUSIC_VIDEO_TYPE_UGC"}],
        },
        {"title": "Albums", "contents": [_RELATED_ALBUM_ONE]},
        {"title": "Similar artists", "contents": [_RELATED_ARTIST_ONE]},
    ]
    provider = _fake_provider(related=sections)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["songs"] == []
    assert data["albums"] == [_tiered(_MAPPED_RELATED_ALBUM_ONE)]
    assert data["artists"] == [_tiered(_MAPPED_RELATED_ARTIST_ONE)]


def test_get_related_calls_provider_with_limit_one_and_browse_id():
    provider = _fake_provider(related=[])
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    provider.get_watch_playlist.assert_called_once_with(videoId=_TRACK_ID, limit=1)
    provider.get_song_related.assert_called_once_with(_WATCH_ROW["related"])


# =============================================================================
# /credits
# =============================================================================


def test_get_credits_happy_path_maps_all_five_keys():
    provider = _fake_provider(credits=_CREDITS_ROW)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"] == _MAPPED_CREDITS


def test_get_credits_single_call_no_watch_playlist_no_album_no_song():
    provider = _fake_provider(credits=_CREDITS_ROW)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    provider.get_song_credits.assert_called_once_with("MPTC" + _TRACK_ID)
    provider.get_album.assert_not_called()
    provider.get_watch_playlist.assert_not_called()
    provider.get_song.assert_not_called()


def test_get_credits_only_other_sections_returns_four_nulls():
    raw = {"other_sections": [{"localized_title": "Piano", "data": ["Pianist A"]}]}
    provider = _fake_provider(credits=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["performed_by"] is None
    assert data["written_by"] is None
    assert data["produced_by"] is None
    assert data["music_metadata_provided_by"] is None
    assert data["other_sections"] == [
        {"localized_title": "Piano", "names": ["Pianist A"]}
    ]


def test_get_credits_typed_section_with_empty_data_returns_empty_names_not_null():
    raw = {
        **_CREDITS_ROW,
        "performed_by": {"localized_title": "Performed by", "data": []},
    }
    provider = _fake_provider(credits=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"]["performed_by"] == {
        "localized_title": "Performed by",
        "names": [],
    }


def test_get_credits_unknown_section_falls_into_other_sections():
    raw = {
        "other_sections": [
            {"localized_title": "Piano", "data": ["Pianist A"]},
            {"localized_title": "Mixed by", "data": ["Mixer A"]},
        ]
    }
    provider = _fake_provider(credits=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"]["other_sections"] == [
        {"localized_title": "Piano", "names": ["Pianist A"]},
        {"localized_title": "Mixed by", "names": ["Mixer A"]},
    ]


def test_get_credits_classification_does_not_depend_on_localized_title():
    localized = {
        key: (
            {**section, "localized_title": "タイトル不明"}
            if key != "other_sections"
            else [{**s, "localized_title": "タイトル不明"} for s in section]
        )
        for key, section in _CREDITS_ROW.items()
    }
    provider = _fake_provider(credits=localized)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["performed_by"]["names"] == _MAPPED_CREDITS["performed_by"]["names"]
    assert data["written_by"]["names"] == _MAPPED_CREDITS["written_by"]["names"]
    assert data["produced_by"]["names"] == _MAPPED_CREDITS["produced_by"]["names"]
    assert (
        data["music_metadata_provided_by"]["names"]
        == _MAPPED_CREDITS["music_metadata_provided_by"]["names"]
    )
    assert (
        data["other_sections"][0]["names"]
        == _MAPPED_CREDITS["other_sections"][0]["names"]
    )


def test_get_credits_response_is_not_paginated():
    provider = _fake_provider(credits=_CREDITS_ROW)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert "page" not in response.json()["data"]


def test_get_credits_navigation_key_error_with_track_confirmed_returns_empty_200():
    provider = _fake_provider(
        credits_error=KeyError("sections"),
        song={"playabilityStatus": {"status": "OK"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"] == _EMPTY_CREDITS
    provider.get_song.assert_called_once_with(_TRACK_ID)


def test_get_credits_navigation_index_error_with_track_confirmed_returns_empty_200():
    provider = _fake_provider(
        credits_error=IndexError("list index out of range"),
        song={"playabilityStatus": {"status": "OK"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"] == _EMPTY_CREDITS


def test_get_credits_navigation_key_error_with_unplayable_track_returns_empty_200():
    provider = _fake_provider(
        credits_error=KeyError("sections"),
        song={"playabilityStatus": {"status": "UNPLAYABLE"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.status_code != 404
    assert response.json()["data"] == _EMPTY_CREDITS


def test_get_credits_navigation_key_error_with_track_missing_returns_404():
    provider = _fake_provider(
        credits_error=KeyError("a distinctive credits navigation message"),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}
    provider.get_song.assert_called_once_with(_TRACK_ID)


def test_get_credits_server_error_with_track_missing_returns_404():
    provider = _fake_provider(
        credits_error=PROVIDER_ERRORS[0]("a distinctive credits server error"),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}


def test_get_credits_404_body_never_leaks_the_original_message():
    provider = _fake_provider(
        credits_error=KeyError("a message that must never leak from credits"),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 404
    body = response.json()
    assert set(body.keys()) == {"ok", "reason"}
    assert "a message that must never leak from credits" not in response.text


def test_get_credits_server_error_with_track_playable_returns_upstream_error():
    provider = _fake_provider(
        credits_error=PROVIDER_ERRORS[0]("provider backend failed"),
        song={"playabilityStatus": {"status": "OK"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_server_error_with_track_unplayable_returns_upstream_error():
    provider = _fake_provider(
        credits_error=PROVIDER_ERRORS[0]("provider backend failed"),
        song={"playabilityStatus": {"status": "UNPLAYABLE"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_connection_error_never_calls_the_probe():
    provider = _fake_provider(credits_error=requests.exceptions.ConnectionError())
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    provider.get_song.assert_not_called()


def test_get_credits_timeout_never_calls_the_probe():
    provider = _fake_provider(credits_error=requests.exceptions.Timeout())
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}
    provider.get_song.assert_not_called()


def test_get_credits_value_error_from_library_returns_upstream_error():
    provider = _fake_provider(credits_error=ValueError("library misuse"))
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_type_error_returns_upstream_error():
    provider = _fake_provider(credits_error=TypeError("layout changed"))
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize(
    "song_error,status,reason",
    [
        (PROVIDER_ERRORS[0]("probe also failed"), 502, "upstream_error"),
        (requests.exceptions.Timeout(), 504, "upstream_timeout"),
    ],
)
def test_get_credits_probe_itself_failing_returns_expected_status(
    song_error, status, reason
):
    provider = _fake_provider(
        credits_error=KeyError("sections"),
        song_error=song_error,
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == status
    assert response.json() == {"ok": False, "reason": reason}


def test_get_credits_probe_missing_playability_status_returns_upstream_error():
    provider = _fake_provider(
        credits_error=KeyError("sections"),
        song={"some_other_field": True},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_section_missing_localized_title_returns_upstream_error():
    raw = {
        "other_sections": [{"data": ["Pianist A"]}],
    }
    provider = _fake_provider(credits=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_missing_other_sections_returns_upstream_error():
    raw = {"performed_by": {"localized_title": "Performed by", "data": ["Artist A"]}}
    provider = _fake_provider(credits=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_names_as_string_returns_upstream_error():
    raw = {
        "performed_by": {"localized_title": "Performed by", "data": "not-a-list"},
        "other_sections": [],
    }
    provider = _fake_provider(credits=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


def test_get_credits_unauthenticated_returns_unauthorized():
    provider = _fake_provider(credits=_CREDITS_ROW)
    _use_provider(provider)

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}
    provider.get_song_credits.assert_not_called()


# =============================================================================
# 404 track_not_found and the probe (parametrized over the three endpoints)
# =============================================================================

_ENDPOINTS = ["upnext", "lyrics", "related"]


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_missing_track_status_error_returns_track_not_found(endpoint):
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}
    provider.get_song.assert_called_once_with(_TRACK_ID)


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_unplayable_status_returns_upstream_error_not_not_found(endpoint):
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("Sign in to confirm your age."),
        song={"playabilityStatus": {"status": "UNPLAYABLE"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 502
    assert response.status_code != 404
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_ok_status_returns_upstream_error(endpoint):
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("Unexpected server response."),
        song={"playabilityStatus": {"status": "OK"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_probe_missing_playability_status_returns_upstream_error(endpoint):
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("Backend request failed."),
        song={"some_other_field": True},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_probe_itself_failing_with_server_error_returns_upstream_error(endpoint):
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("Original watch playlist failure."),
        song_error=PROVIDER_ERRORS[0]("Probe also failed."),
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_probe_itself_timing_out_returns_upstream_timeout(endpoint):
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("Original watch playlist failure."),
        song_error=requests.exceptions.Timeout(),
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}


def test_track_not_found_body_never_leaks_the_original_message():
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("a message that must never leak"),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    body = response.json()
    assert set(body.keys()) == {"ok", "reason"}
    assert "a message that must never leak" not in response.text


# =============================================================================
# Upstream failures (parametrized over the three endpoints)
# =============================================================================


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
@pytest.mark.parametrize(
    "error,status,reason",
    [
        (requests.exceptions.ConnectionError(), 502, "upstream_error"),
        (requests.exceptions.Timeout(), 504, "upstream_timeout"),
        (PROVIDER_ERRORS[1]("unparseable"), 502, "upstream_error"),
        (KeyError("layout changed"), 502, "upstream_error"),
        (TypeError("layout changed"), 502, "upstream_error"),
        (ValueError("library misuse"), 502, "upstream_error"),
        (IndexError("library misuse"), 502, "upstream_error"),
    ],
)
def test_watch_playlist_failure_maps_to_expected_status(
    endpoint, error, status, reason
):
    provider = _fake_provider(watch_error=error)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == status
    assert response.json() == {"ok": False, "reason": reason}


@pytest.mark.parametrize(
    "error,status,reason",
    [
        (requests.exceptions.ConnectionError(), 502, "upstream_error"),
        (requests.exceptions.Timeout(), 504, "upstream_timeout"),
        (PROVIDER_ERRORS[0]("provider backend failed"), 502, "upstream_error"),
        (PROVIDER_ERRORS[1]("unparseable"), 502, "upstream_error"),
        (KeyError("layout changed"), 502, "upstream_error"),
        (TypeError("layout changed"), 502, "upstream_error"),
        (ValueError("library misuse"), 502, "upstream_error"),
        (IndexError("library misuse"), 502, "upstream_error"),
    ],
)
def test_lyrics_call_failure_after_track_exists_is_never_not_found(
    error, status, reason
):
    provider = _fake_provider(lyrics_error=error)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == status
    assert response.status_code != 404
    assert response.json() == {"ok": False, "reason": reason}


@pytest.mark.parametrize(
    "error,status,reason",
    [
        (requests.exceptions.ConnectionError(), 502, "upstream_error"),
        (requests.exceptions.Timeout(), 504, "upstream_timeout"),
        (PROVIDER_ERRORS[0]("provider backend failed"), 502, "upstream_error"),
        (PROVIDER_ERRORS[1]("unparseable"), 502, "upstream_error"),
        (KeyError("layout changed"), 502, "upstream_error"),
        (TypeError("layout changed"), 502, "upstream_error"),
        (ValueError("library misuse"), 502, "upstream_error"),
        (IndexError("library misuse"), 502, "upstream_error"),
    ],
)
def test_related_call_failure_after_track_exists_is_never_not_found(
    error, status, reason
):
    provider = _fake_provider(related_error=error)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == status
    assert response.status_code != 404
    assert response.json() == {"ok": False, "reason": reason}


# =============================================================================
# Transversal
# =============================================================================


@pytest.mark.parametrize("endpoint", _ENDPOINTS)
def test_unauthenticated_returns_unauthorized(endpoint):
    provider = _fake_provider()
    _use_provider(provider)

    response = client.get(f"/tracks/{_TRACK_ID}/{endpoint}")

    assert response.status_code == 401
    assert response.json() == {"ok": False, "reason": "unauthorized"}
    provider.get_watch_playlist.assert_not_called()


@pytest.mark.parametrize(
    "path", ["/tracks/upnext", "/tracks//upnext", "/tracks//credits"]
)
def test_no_route_matches_returns_not_found(path):
    _use_auth()

    response = client.get(path)

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "not_found"}


def test_upnext_response_is_not_paginated():
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert "page" not in response.json()["data"]


def test_lyrics_response_is_not_paginated():
    raw = {"lyrics": "text", "source": None, "hasTimestamps": False}
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert "page" not in response.json()["data"]


def test_related_response_is_not_paginated():
    provider = _fake_provider(related=_RELATED_SECTIONS)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert "page" not in response.json()["data"]


# =============================================================================
# Cache
# =============================================================================

_MAPPED_UPNEXT_DATA = {
    "tracks": [
        {
            "track_id": "current-track",
            "title": "Current Track",
            "artists": [{"id": "artist-1", "name": "Artist One"}],
            "album": None,
            "album_id": None,
            "duration_seconds": 187,
            "thumbnail_url": "https://example.com/current-large.jpg",
        },
        {
            "track_id": "song-2",
            "title": "Song Two",
            "artists": [{"id": "artist-2", "name": "Artist Two"}],
            "album": "Album Two",
            "album_id": "MPREb_album2",
            "duration_seconds": 245,
            "thumbnail_url": "https://example.com/song-2.jpg",
        },
    ]
}

_MAPPED_LYRICS_DATA = {
    "lyrics": {
        "has_timestamps": True,
        "source": "Source: LyricFind",
        "lines": [
            {"text": "Line one", "start_ms": 9200, "end_ms": 10630},
            {"text": "Line two", "start_ms": 10680, "end_ms": 12540},
        ],
    }
}

_EMPTY_LYRICS_DATA = {"lyrics": None}

_MAPPED_RELATED_DATA = {
    "songs": [_MAPPED_RELATED_SONG_ONE, _MAPPED_RELATED_SONG_TWO],
    "artists": [_MAPPED_RELATED_ARTIST_ONE],
    "albums": [_MAPPED_RELATED_ALBUM_ONE],
}

# The two _MAPPED_*_DATA above are cache entries written before the tiers
# existed: no image. The response is the same body with image added.
_UPNEXT_BODY = {
    "tracks": [_tiered(t) for t in _MAPPED_UPNEXT_DATA["tracks"]],
}

_RELATED_BODY = {
    "songs": [_tiered(x) for x in _MAPPED_RELATED_DATA["songs"]],
    "artists": [_tiered(x) for x in _MAPPED_RELATED_DATA["artists"]],
    "albums": [_tiered(x) for x in _MAPPED_RELATED_DATA["albums"]],
}


# --- /upnext: hit, TTL, error not cached ------------------------------------


def test_get_upnext_cache_hit_returns_cached_body_without_calling_provider():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(_MAPPED_UPNEXT_DATA).encode()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"] == _UPNEXT_BODY
    provider.get_watch_playlist.assert_not_called()


def test_get_upnext_miss_writes_cache_with_the_6h_ttl_and_the_upnext_key():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    cache.set.assert_called_once()
    args, kwargs = cache.set.call_args
    assert args[0] == f"beatly:v1:upnext:{_TRACK_ID}"
    assert json.loads(args[1]) == response.json()["data"]
    assert kwargs == {"ex": 21600}


def test_get_upnext_track_not_found_is_never_cached():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(
        watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 404
    cache.set.assert_not_called()

    response_again = client.get(f"/tracks/{_TRACK_ID}/upnext")
    assert response_again.status_code == 404
    assert provider.get_watch_playlist.call_count == 2


def test_get_upnext_timeout_is_never_cached():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(watch_error=requests.exceptions.Timeout())
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 504
    cache.set.assert_not_called()


def test_get_upnext_redis_failure_on_read_falls_back_to_provider():
    cache = _fake_cache()
    cache.get.side_effect = RedisConnectionError("refused")
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"] == _UPNEXT_BODY
    assert "reason" not in response.json()


def test_get_upnext_redis_failure_on_write_still_returns_200():
    cache = _fake_cache()
    cache.set.side_effect = RedisConnectionError("refused")
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"] == _UPNEXT_BODY


def test_get_upnext_corrupted_cached_value_falls_back_to_provider_not_502():
    cache = _fake_cache()
    cache.get.return_value = b"{"
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"] == _UPNEXT_BODY


# --- /lyrics: hit, TTL, empty is cached --------------------------------------


def test_get_lyrics_cache_hit_returns_cached_body_without_calling_provider():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(_MAPPED_LYRICS_DATA).encode()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"] == _MAPPED_LYRICS_DATA
    provider.get_watch_playlist.assert_not_called()
    provider.get_lyrics.assert_not_called()


def test_get_lyrics_miss_writes_cache_with_the_24h_ttl_and_the_lyrics_key():
    lines = [
        _FakeLyricLine(text="Line one", start_time=9200, end_time=10630, id=1),
        _FakeLyricLine(text="Line two", start_time=10680, end_time=12540, id=2),
    ]
    raw = {"lyrics": lines, "source": "Source: LyricFind", "hasTimestamps": True}
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(lyrics=raw)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    cache.set.assert_called_once()
    args, kwargs = cache.set.call_args
    assert args[0] == f"beatly:v1:lyrics:{_TRACK_ID}"
    assert json.loads(args[1]) == response.json()["data"]
    assert kwargs == {"ex": 86400}


def test_get_lyrics_no_lyrics_tab_is_cached_as_the_empty_200():
    row = {**_WATCH_ROW, "lyrics": None}
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(watch=row)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"] == _EMPTY_LYRICS_DATA
    cache.set.assert_called_once()
    args, kwargs = cache.set.call_args
    assert json.loads(args[1]) == _EMPTY_LYRICS_DATA
    assert kwargs == {"ex": 86400}


def test_get_lyrics_empty_cached_value_is_served_without_calling_provider():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(_EMPTY_LYRICS_DATA).encode()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/lyrics")

    assert response.status_code == 200
    assert response.json()["data"] == _EMPTY_LYRICS_DATA
    provider.get_watch_playlist.assert_not_called()


# --- /related: hit, TTL -------------------------------------------------


def test_get_related_cache_hit_returns_cached_body_without_calling_provider():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(_MAPPED_RELATED_DATA).encode()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    assert response.json()["data"] == _RELATED_BODY
    provider.get_watch_playlist.assert_not_called()
    provider.get_song_related.assert_not_called()


def test_get_related_miss_writes_cache_with_the_12h_ttl_and_the_related_key():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(related=_RELATED_SECTIONS)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    cache.set.assert_called_once()
    args, kwargs = cache.set.call_args
    assert args[0] == f"beatly:v1:related:{_TRACK_ID}"
    assert json.loads(args[1]) == response.json()["data"]
    assert kwargs == {"ex": 43200}


# --- /credits: hit, TTL, empty is cached --------------------------------


def test_get_credits_cache_hit_returns_cached_body_without_calling_provider():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(_MAPPED_CREDITS).encode()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"] == _MAPPED_CREDITS
    provider.get_song_credits.assert_not_called()


def test_get_credits_miss_writes_cache_with_the_24h_ttl_and_the_credits_key():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(credits=_CREDITS_ROW)
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    cache.set.assert_called_once()
    args, kwargs = cache.set.call_args
    assert args[0] == f"beatly:v1:credits:{_TRACK_ID}"
    assert json.loads(args[1]) == response.json()["data"]
    assert kwargs == {"ex": 86400}


def test_get_credits_empty_branch_is_cached_as_the_empty_200():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(
        credits_error=KeyError("sectionListRenderer"),
        song={"playabilityStatus": {"status": "OK"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 200
    assert response.json()["data"] == _EMPTY_CREDITS
    cache.set.assert_called_once()
    args, kwargs = cache.set.call_args
    assert json.loads(args[1]) == _EMPTY_CREDITS
    assert kwargs == {"ex": 86400}


def test_get_credits_404_is_never_cached():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(
        credits_error=PROVIDER_ERRORS[0]("No content returned by the server."),
        song={"playabilityStatus": {"status": "ERROR"}},
    )
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/credits")

    assert response.status_code == 404
    cache.set.assert_not_called()


# =============================================================================
# Cache-Control (parametrized over the four cached endpoints)
# =============================================================================

_NOT_FOUND_SONG = {"playabilityStatus": {"status": "ERROR"}}
_OK_SONG = {"playabilityStatus": {"status": "OK"}}

# Per endpoint: the full TTL, the cached body of a hit, and the provider
# fakes for a miss with data, an expected empty result, a missing track and
# an upstream failure.
_CACHE_CONTROL_CASES = {
    "upnext": {
        "prefix": "private, ",
        "ttl": 21600,
        "cached": _MAPPED_UPNEXT_DATA,
        "data": lambda: _fake_provider(),
        "empty": lambda: _fake_provider(watch={**_WATCH_ROW, "tracks": []}),
        "missing": lambda: _fake_provider(
            watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song=_NOT_FOUND_SONG,
        ),
        "upstream": lambda: _fake_provider(
            watch_error=requests.exceptions.ConnectionError()
        ),
    },
    "lyrics": {
        "prefix": "",
        "ttl": 86400,
        "cached": _MAPPED_LYRICS_DATA,
        "data": lambda: _fake_provider(),
        "empty": lambda: _fake_provider(watch={**_WATCH_ROW, "lyrics": None}),
        "missing": lambda: _fake_provider(
            watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song=_NOT_FOUND_SONG,
        ),
        "upstream": lambda: _fake_provider(
            watch_error=requests.exceptions.ConnectionError()
        ),
    },
    "related": {
        "prefix": "",
        "ttl": 43200,
        "cached": _MAPPED_RELATED_DATA,
        "data": lambda: _fake_provider(related=_RELATED_SECTIONS),
        "empty": lambda: _fake_provider(watch={**_WATCH_ROW, "related": None}),
        "missing": lambda: _fake_provider(
            watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song=_NOT_FOUND_SONG,
        ),
        "upstream": lambda: _fake_provider(
            watch_error=requests.exceptions.ConnectionError()
        ),
    },
    "credits": {
        "prefix": "",
        "ttl": 86400,
        "cached": _MAPPED_CREDITS,
        "data": lambda: _fake_provider(credits=_CREDITS_ROW),
        "empty": lambda: _fake_provider(
            credits_error=KeyError("sectionListRenderer"), song=_OK_SONG
        ),
        "missing": lambda: _fake_provider(
            credits_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song=_NOT_FOUND_SONG,
        ),
        "upstream": lambda: _fake_provider(
            credits_error=requests.exceptions.ConnectionError()
        ),
    },
}


def _cache_control(response):
    return response.headers.get_list("cache-control")


def _get_with(endpoint, provider, cache=None):
    _use_cache(cache or _fake_cache())
    _use_provider(provider)
    _use_auth()
    return client.get(f"/tracks/{_TRACK_ID}/{endpoint}")


@pytest.mark.parametrize("endpoint", list(_CACHE_CONTROL_CASES))
def test_track_endpoint_cache_hit_sends_remaining_ttl_as_max_age(endpoint):
    cache = _fake_cache()
    cache.get.return_value = json.dumps(
        _CACHE_CONTROL_CASES[endpoint]["cached"]
    ).encode()

    response = _get_with(endpoint, _fake_provider(), cache)

    assert response.status_code == 200
    assert _cache_control(response) == [
        f"{_CACHE_CONTROL_CASES[endpoint]['prefix']}max-age=1234"
    ]
    cache.ttl.assert_called_once_with(f"beatly:v1:{endpoint}:{_TRACK_ID}")


@pytest.mark.parametrize("endpoint", list(_CACHE_CONTROL_CASES))
def test_track_endpoint_miss_sends_its_full_ttl_as_max_age(endpoint):
    case = _CACHE_CONTROL_CASES[endpoint]

    response = _get_with(endpoint, case["data"]())

    assert response.status_code == 200
    assert _cache_control(response) == [f"{case['prefix']}max-age={case['ttl']}"]


@pytest.mark.parametrize("endpoint", list(_CACHE_CONTROL_CASES))
def test_track_endpoint_empty_result_sends_full_ttl_as_max_age(endpoint):
    case = _CACHE_CONTROL_CASES[endpoint]

    response = _get_with(endpoint, case["empty"]())

    assert response.status_code == 200
    assert _cache_control(response) == [f"{case['prefix']}max-age={case['ttl']}"]


@pytest.mark.parametrize("endpoint", list(_CACHE_CONTROL_CASES))
def test_track_endpoint_track_not_found_sends_no_store(endpoint):
    response = _get_with(endpoint, _CACHE_CONTROL_CASES[endpoint]["missing"]())

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}
    assert _cache_control(response) == ["no-store"]


@pytest.mark.parametrize("endpoint", list(_CACHE_CONTROL_CASES))
def test_track_endpoint_upstream_error_sends_no_store(endpoint):
    response = _get_with(endpoint, _CACHE_CONTROL_CASES[endpoint]["upstream"]())

    assert response.status_code == 502
    assert _cache_control(response) == ["no-store"]


# =============================================================================
# Thumbnails at 544 x 544, smart crop
# =============================================================================

_SQUARE = "https://lh3.googleusercontent.com/abc=w544-h544-p-l90-rj"
_HOST = "https://lh3.googleusercontent.com/abc"


def _related_sections_with_suffixed_thumbnails():
    return [
        {
            "title": "You might also like",
            "contents": [
                {
                    **_RELATED_SONG_ATV_1,
                    "thumbnails": [{"url": f"{_HOST}=w60-h60-l90-rj"}],
                },
                {
                    **_RELATED_ARTIST_ONE,
                    "thumbnails": [{"url": f"{_HOST}=w226-h226-l90-rj"}],
                },
                {
                    **_RELATED_ALBUM_ONE,
                    "thumbnails": [{"url": f"{_HOST}=w226-h226-p-l90-rj"}],
                },
            ],
        }
    ]


def test_get_upnext_requests_track_thumbnails_at_544_smart_crop():
    watch = {
        **_WATCH_ROW,
        "tracks": [
            {**_UPNEXT_SONG_TWO, "thumbnail": [{"url": f"{_HOST}=w60-h60-l90-rj"}]}
        ],
    }
    _use_provider(_fake_provider(watch=watch))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    assert response.json()["data"]["tracks"][0]["thumbnail_url"] == _SQUARE


def test_get_related_requests_song_artist_and_album_thumbnails_at_544_smart_crop():
    provider = _fake_provider(related=_related_sections_with_suffixed_thumbnails())
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["songs"][0]["thumbnail_url"] == _SQUARE
    assert data["artists"][0]["thumbnail_url"] == _SQUARE
    assert data["albums"][0]["thumbnail_url"] == _SQUARE


_TIERS = {
    "small": f"{_HOST}=w192-h192-p-l90-rj",
    "medium": f"{_HOST}=w600-h600-p-l90-rj",
    "large": f"{_HOST}=w1320-h1320-p-l90-rj",
    "color": None,
}


def test_get_upnext_tracks_carry_image_tiers():
    watch = {
        **_WATCH_ROW,
        "tracks": [
            {**_UPNEXT_SONG_TWO, "thumbnail": [{"url": f"{_HOST}=w60-h60-l90-rj"}]}
        ],
    }
    _use_provider(_fake_provider(watch=watch))
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/upnext")

    assert response.status_code == 200
    track = response.json()["data"]["tracks"][0]
    assert track["thumbnail_url"] == _SQUARE
    assert track["image"] == _TIERS


def test_get_related_songs_artists_albums_carry_image_tiers():
    provider = _fake_provider(related=_related_sections_with_suffixed_thumbnails())
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["songs"][0]["image"] == _TIERS
    assert data["artists"][0]["image"] == _TIERS
    assert data["albums"][0]["image"] == _TIERS


def test_get_related_miss_caches_the_rewritten_thumbnail_urls():
    cache = _fake_cache()
    _use_cache(cache)
    provider = _fake_provider(related=_related_sections_with_suffixed_thumbnails())
    _use_provider(provider)
    _use_auth()

    response = client.get(f"/tracks/{_TRACK_ID}/related")

    assert response.status_code == 200
    args, _ = cache.set.call_args
    cached = json.loads(args[1])
    assert cached["songs"][0]["thumbnail_url"] == _SQUARE
    assert cached["artists"][0]["thumbnail_url"] == _SQUARE
    assert cached["albums"][0]["thumbnail_url"] == _SQUARE


# =============================================================================
# /upnext: personalized by the caller's plays and by the source
# =============================================================================

_PLAYLIST_ID = "22222222-2222-2222-2222-222222222222"
_GENRE_PLAYLIST_ID = "33333333-3333-3333-3333-333333333333"
_OTHER_USER_ID = "99999999-9999-9999-9999-999999999999"


def _watch_track(track_id, album_id=None):
    row = {
        "videoId": track_id,
        "title": track_id.upper(),
        "artists": [{"id": f"artist-{track_id}", "name": "Artist"}],
        "length": "3:00",
        "thumbnail": [{"url": f"https://example.com/{track_id}.jpg"}],
    }
    if album_id is not None:
        row["album"] = {"name": f"Album {album_id}", "id": album_id}
    return row


def _queue(*tracks):
    return _fake_provider(watch={**_WATCH_ROW, "tracks": list(tracks)})


def _ids(response):
    return [t["track_id"] for t in response.json()["data"]["tracks"]]


def _get_upnext(params=None):
    return client.get(f"/tracks/{_TRACK_ID}/upnext", params=params)


def _setup(tables, provider=None):
    db = _fake_db(tables)
    _use_db(db)
    _use_provider(
        provider
        or _queue(
            _watch_track("head"),
            _watch_track("a"),
            _watch_track("b"),
            _watch_track("c"),
        )
    )
    _use_auth()
    return db


def test_get_upnext_leaves_out_tracks_played_in_the_window():
    _setup({"play_events": [{"track_id": "b"}]})

    response = _get_upnext()

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert _ids(response) == ["head", "a", "c"]


def test_get_upnext_empty_queue_never_reads_the_database():
    db = _setup({}, provider=_queue())

    response = _get_upnext()

    assert response.status_code == 200
    assert response.json()["data"] == {"tracks": []}
    db.table.assert_not_called()


def test_get_upnext_single_track_queue_never_reads_the_database():
    db = _setup({}, provider=_queue(_watch_track("head")))

    response = _get_upnext()

    assert response.status_code == 200
    assert _ids(response) == ["head"]
    db.table.assert_not_called()


def test_get_upnext_all_filtered_returns_only_the_requested_track():
    _setup({"play_events": [{"track_id": t} for t in ("a", "b", "c")]})

    response = _get_upnext()

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert _ids(response) == ["head"]


def test_get_upnext_track_not_found_never_reads_the_database():
    db = _setup(
        {},
        provider=_fake_provider(
            watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song={"playabilityStatus": {"status": "ERROR"}},
        ),
    )

    response = _get_upnext()

    assert response.status_code == 404
    assert response.json() == {"ok": False, "reason": "track_not_found"}
    db.table.assert_not_called()


def test_get_upnext_play_events_failure_is_upstream_error():
    cache = _fake_cache()
    _use_cache(cache)
    _setup({"play_events": APIError({"message": "connection refused"})})

    response = _get_upnext()

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    # Only the raw queue is ever written to the cache.
    cached = json.loads(cache.set.call_args.args[1])
    assert [t["track_id"] for t in cached["tracks"]] == ["head", "a", "b", "c"]


def test_get_upnext_play_events_timeout_is_upstream_timeout():
    cache = _fake_cache()
    _use_cache(cache)
    _setup({"play_events": httpx.ReadTimeout("timed out")})

    response = _get_upnext()

    assert response.status_code == 504
    assert response.json() == {"ok": False, "reason": "upstream_timeout"}
    cached = json.loads(cache.set.call_args.args[1])
    assert [t["track_id"] for t in cached["tracks"]] == ["head", "a", "b", "c"]


@pytest.mark.parametrize(
    ("kind", "source_id", "table"),
    [
        ("playlist", _PLAYLIST_ID, "playlists"),
        ("genre_playlist", _GENRE_PLAYLIST_ID, "genre_playlist_tracks"),
        ("liked", "liked", "user_likes"),
    ],
)
def test_get_upnext_source_read_failure_is_upstream_error(kind, source_id, table):
    cache = _fake_cache()
    _use_cache(cache)
    _setup(
        {"play_events": [], table: APIError({"message": "connection refused"})},
    )

    response = _get_upnext({"source_kind": kind, "source_id": source_id})

    assert response.status_code == 502
    assert response.json() == {"ok": False, "reason": "upstream_error"}
    cached = json.loads(cache.set.call_args.args[1])
    assert [t["track_id"] for t in cached["tracks"]] == ["head", "a", "b", "c"]


def test_get_upnext_keeps_the_requested_track_first_even_if_played():
    _setup({"play_events": [{"track_id": "head"}, {"track_id": "a"}]})

    response = _get_upnext()

    assert _ids(response) == ["head", "b", "c"]


def test_get_upnext_keeps_the_requested_track_first_even_if_in_the_source():
    _setup({"play_events": [], "user_likes": [{"track_id": "head"}, {"track_id": "a"}]})

    response = _get_upnext({"source_kind": "liked", "source_id": "liked"})

    assert _ids(response) == ["head", "b", "c"]


def test_get_upnext_reads_the_token_users_plays_of_the_last_24h_capped_at_500():
    db = _setup({"play_events": []})

    _get_upnext()

    query = db.queries["play_events"]
    query.select.assert_called_once_with("track_id")
    query.eq.assert_called_once_with("user_id", _USER_ID)
    query.order.assert_called_once_with("played_at", desc=True)
    query.limit.assert_called_once_with(500)
    column, since = query.gte.call_args.args
    assert column == "played_at"
    expected = datetime.now(UTC) - timedelta(hours=24)
    assert abs(datetime.fromisoformat(since) - expected) < timedelta(seconds=60)


def test_get_upnext_ignores_a_user_id_query_param():
    db = _setup({"play_events": []})

    response = _get_upnext({"user_id": _OTHER_USER_ID})

    assert response.status_code == 200
    db.queries["play_events"].eq.assert_called_once_with("user_id", _USER_ID)


def test_get_upnext_without_source_reads_only_play_events():
    db = _setup({"play_events": []})

    _get_upnext()

    assert [c.args[0] for c in db.table.call_args_list] == ["play_events"]


def test_get_upnext_with_album_source_leaves_out_items_by_album_id():
    provider = _queue(
        _watch_track("head"),
        _watch_track("a", "MPREb_x"),
        _watch_track("b", "MPREb_y"),
        _watch_track("c", "MPREb_x"),
    )
    db = _setup({"play_events": []}, provider=provider)

    response = _get_upnext({"source_kind": "album", "source_id": "MPREb_x"})

    assert response.status_code == 200
    assert _ids(response) == ["head", "b"]
    # Only the queue was asked of the provider, and only play_events read.
    provider.get_watch_playlist.assert_called_once()
    assert [c[0] for c in provider.method_calls] == ["get_watch_playlist"]
    assert [c.args[0] for c in db.table.call_args_list] == ["play_events"]


def test_get_upnext_album_source_keeps_items_without_album():
    provider = _queue(
        _watch_track("head", "MPREb_x"),
        _watch_track("a"),
        _watch_track("b", "MPREb_x"),
    )
    _setup({"play_events": []}, provider=provider)

    response = _get_upnext({"source_kind": "album", "source_id": "MPREb_x"})

    # The head of that album stays first; the item without album survives.
    assert _ids(response) == ["head", "a"]


def test_get_upnext_with_own_playlist_source_leaves_out_its_tracks():
    now = "2026-01-01T00:00:00+00:00"
    playlist = {
        "id": _PLAYLIST_ID,
        "owner_id": _USER_ID,
        "title": "Mine",
        "description": None,
        "is_public": False,
        "created_at": now,
        "updated_at": now,
    }
    db = _setup(
        {
            "play_events": [],
            "playlists": [playlist],
            "playlist_tracks": [{"track_id": "uuid-a"}, {"track_id": "uuid-c"}],
            "tracks": [
                {
                    "id": "uuid-a",
                    "track_id": "a",
                    "title": "A",
                    "artists": [],
                    "album": None,
                    "album_id": None,
                    "duration_seconds": None,
                    "thumbnail_url": None,
                },
                {
                    "id": "uuid-c",
                    "track_id": "c",
                    "title": "C",
                    "artists": [],
                    "album": None,
                    "album_id": None,
                    "duration_seconds": None,
                    "thumbnail_url": None,
                },
            ],
        }
    )

    response = _get_upnext({"source_kind": "playlist", "source_id": _PLAYLIST_ID})

    assert response.status_code == 200
    assert _ids(response) == ["head", "b"]
    db.queries["playlists"].eq.assert_called_once_with("id", _PLAYLIST_ID)
    db.queries["tracks"].in_.assert_called_once_with("id", ["uuid-a", "uuid-c"])


def test_get_upnext_another_users_playlist_source_is_ignored():
    now = "2026-01-01T00:00:00+00:00"
    playlist = {
        "id": _PLAYLIST_ID,
        "owner_id": _OTHER_USER_ID,
        "title": "Theirs",
        "description": None,
        "is_public": True,
        "created_at": now,
        "updated_at": now,
    }
    db = _setup({"play_events": [{"track_id": "b"}], "playlists": [playlist]})

    response = _get_upnext({"source_kind": "playlist", "source_id": _PLAYLIST_ID})

    assert response.status_code == 200
    assert _ids(response) == ["head", "a", "c"]
    assert "playlist_tracks" not in [c.args[0] for c in db.table.call_args_list]


def test_get_upnext_unknown_playlist_source_is_ignored():
    _setup({"play_events": [{"track_id": "b"}], "playlists": []})

    response = _get_upnext({"source_kind": "playlist", "source_id": _PLAYLIST_ID})

    assert response.status_code == 200
    assert _ids(response) == ["head", "a", "c"]


def test_get_upnext_playlist_source_id_is_canonicalized():
    db = _setup({"play_events": [], "playlists": []})

    response = _get_upnext(
        {"source_kind": "playlist", "source_id": "{" + _PLAYLIST_ID.upper() + "}"}
    )

    assert response.status_code == 200
    db.queries["playlists"].eq.assert_called_once_with("id", _PLAYLIST_ID)


def test_get_upnext_with_genre_playlist_source_leaves_out_its_tracks():
    db = _setup(
        {
            "play_events": [],
            "genre_playlist_tracks": [{"track_id": "a"}, {"track_id": "b"}],
        }
    )

    response = _get_upnext(
        {"source_kind": "genre_playlist", "source_id": _GENRE_PLAYLIST_ID}
    )

    assert response.status_code == 200
    assert _ids(response) == ["head", "c"]
    db.queries["genre_playlist_tracks"].eq.assert_called_once_with(
        "playlist_id", _GENRE_PLAYLIST_ID
    )


def test_get_upnext_unknown_genre_playlist_source_is_ignored():
    _setup({"play_events": [{"track_id": "b"}], "genre_playlist_tracks": []})

    response = _get_upnext(
        {"source_kind": "genre_playlist", "source_id": _GENRE_PLAYLIST_ID}
    )

    assert response.status_code == 200
    assert _ids(response) == ["head", "a", "c"]


def test_get_upnext_with_liked_source_leaves_out_liked_tracks():
    db = _setup({"play_events": [], "user_likes": [{"track_id": "c"}]})

    response = _get_upnext({"source_kind": "liked", "source_id": "liked"})

    assert response.status_code == 200
    assert _ids(response) == ["head", "a", "b"]
    db.queries["user_likes"].eq.assert_called_once_with("user_id", _USER_ID)
    db.queries["user_likes"].is_.assert_called_once_with("deleted_at", "null")


def test_get_upnext_unknown_source_kind_is_invalid_request():
    provider = _queue(_watch_track("head"), _watch_track("a"))
    db = _setup({}, provider=provider)

    response = _get_upnext({"source_kind": "artist", "source_id": "x"})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    assert _cache_control(response) == ["no-store"]
    provider.get_watch_playlist.assert_not_called()
    db.table.assert_not_called()


@pytest.mark.parametrize(
    "params",
    [
        {"source_kind": "liked"},
        {"source_id": "liked"},
        {"source_kind": "liked", "source_id": ""},
        {"source_kind": "", "source_id": "liked"},
    ],
)
def test_get_upnext_incomplete_source_is_invalid_request(params):
    provider = _queue(_watch_track("head"), _watch_track("a"))
    db = _setup({}, provider=provider)

    response = _get_upnext(params)

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    provider.get_watch_playlist.assert_not_called()
    db.table.assert_not_called()


def test_get_upnext_empty_source_params_count_as_absent():
    _setup({"play_events": [{"track_id": "a"}]})

    response = _get_upnext({"source_kind": "", "source_id": ""})

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert _ids(response) == ["head", "b", "c"]


@pytest.mark.parametrize(
    ("kind", "source_id"),
    [
        ("album", "abc"),
        ("album", "mpreb_x"),
        ("playlist", "not-a-uuid"),
        ("genre_playlist", "not-a-uuid"),
        ("liked", "likes"),
        ("liked", _PLAYLIST_ID),
    ],
)
def test_get_upnext_malformed_source_id_is_invalid_request(kind, source_id):
    provider = _queue(_watch_track("head"), _watch_track("a"))
    db = _setup({}, provider=provider)

    response = _get_upnext({"source_kind": kind, "source_id": source_id})

    assert response.status_code == 422
    assert response.json() == {"ok": False, "reason": "invalid_request"}
    assert _cache_control(response) == ["no-store"]
    provider.get_watch_playlist.assert_not_called()
    db.table.assert_not_called()


def test_get_upnext_miss_caches_the_unfiltered_queue():
    cache = _fake_cache()
    _use_cache(cache)
    _setup({"play_events": [{"track_id": "b"}]})

    response = _get_upnext()

    assert _ids(response) == ["head", "a", "c"]
    cached = json.loads(cache.set.call_args.args[1])
    assert [t["track_id"] for t in cached["tracks"]] == ["head", "a", "b", "c"]


def test_get_upnext_same_cached_queue_differs_per_user():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(
        {
            "tracks": [
                {
                    "track_id": t,
                    "title": t,
                    "artists": [{"id": "x", "name": "X"}],
                    "album": None,
                    "album_id": None,
                    "duration_seconds": None,
                    "thumbnail_url": None,
                }
                for t in ("head", "a", "b", "c")
            ]
        }
    ).encode()
    _use_cache(cache)
    provider = _fake_provider()
    _use_provider(provider)

    _use_db(_fake_db({"play_events": [{"track_id": "a"}]}))
    _use_auth(_USER_ID)
    first = _get_upnext()
    _use_db(_fake_db({"play_events": [{"track_id": "c"}]}))
    _use_auth(_OTHER_USER_ID)
    second = _get_upnext()

    assert _ids(first) == ["head", "b", "c"]
    assert _ids(second) == ["head", "a", "b"]
    provider.get_watch_playlist.assert_not_called()


def test_get_upnext_unknown_remaining_ttl_sends_no_store():
    cache = _fake_cache()
    cache.get.return_value = json.dumps(_MAPPED_UPNEXT_DATA).encode()
    # -2: the key expired between the get and the ttl, so the TTL is unusable.
    cache.ttl.return_value = -2
    _use_cache(cache)
    _setup({"play_events": []})

    response = _get_upnext()

    assert response.status_code == 200
    assert _cache_control(response) == ["no-store"]


# --- Image colors ----------------------------------------------------------


def _request_upnext(empty=False):
    tracks = (
        []
        if empty
        else [{**_UPNEXT_SONG_TWO, "thumbnail": [{"url": f"{_HOST}=w60-h60-l90-rj"}]}]
    )
    _use_provider(_fake_provider(watch={**_WATCH_ROW, "tracks": tracks}))
    _use_auth()
    return client.get(f"/tracks/{_TRACK_ID}/upnext")


def _request_related(empty=False):
    sections = [] if empty else _related_sections_with_suffixed_thumbnails()
    _use_provider(_fake_provider(related=sections))
    _use_auth()
    return client.get(f"/tracks/{_TRACK_ID}/related")


def test_get_upnext_carries_the_stored_color(color_checks):
    color_checks.carries(_request_upnext)


def test_get_upnext_reads_no_colors_when_empty(color_checks):
    color_checks.reads_nothing(lambda: _request_upnext(empty=True))


def test_get_upnext_color_read_failure_keeps_the_body_with_null_color(color_checks):
    color_checks.survives_read_failure(_request_upnext)


def test_get_upnext_shortens_cache_control_only_while_a_color_is_pending(
    color_checks,
):
    color_checks.shortens_cache_control(_request_upnext)


def test_get_related_carries_the_stored_color(color_checks):
    color_checks.carries(_request_related)


def test_get_related_reads_no_colors_when_empty(color_checks):
    color_checks.reads_nothing(lambda: _request_related(empty=True))


def test_get_related_color_read_failure_keeps_the_body_with_null_color(color_checks):
    color_checks.survives_read_failure(_request_related)


def test_get_related_shortens_cache_control_only_while_a_color_is_pending(
    color_checks,
):
    color_checks.shortens_cache_control(_request_related)


def test_get_related_failed_blocked_read_with_a_pending_color_still_sends_no_store(
    color_checks, unplayable_db, monkeypatch
):
    from core.config import settings

    monkeypatch.setattr(settings, "image_color_pending_max_age", 5)
    color_checks.db.color_for_all = None
    unplayable_db.error = httpx.ConnectError("x")

    response = _request_related()

    assert response.status_code == 200, response.text
    assert unplayable_db.calls
    # The color cap only rewrites a plain max-age: no-store is not raised.
    assert response.headers.get_list("cache-control") == ["no-store"]


# =============================================================================
# Unplayable tracks (ADR 031)
# =============================================================================


def _get_related():
    return client.get(f"/tracks/{_TRACK_ID}/related")


def _related_ids(response):
    return [song["track_id"] for song in response.json()["data"]["songs"]]


def test_related_hides_a_blocked_song(unplayable_db):
    unplayable_db.blocked = {"related-1"}
    _use_provider(_fake_provider(related=_RELATED_SECTIONS))
    _use_auth()

    response = _get_related()

    assert response.status_code == 200
    data = response.json()["data"]
    assert _related_ids(response) == ["related-2"]
    assert data["artists"] == [_tiered(_MAPPED_RELATED_ARTIST_ONE)]
    assert data["albums"] == [_tiered(_MAPPED_RELATED_ALBUM_ONE)]
    assert unplayable_db.calls == [["related-1", "related-2"]]
    # A lookup that worked keeps the normal max-age.
    assert _cache_control(response) == ["max-age=43200"]


def test_related_with_every_song_blocked_is_200_with_no_songs(unplayable_db):
    unplayable_db.blocked = {"related-1", "related-2"}
    _use_provider(_fake_provider(related=_RELATED_SECTIONS))
    _use_auth()

    response = _get_related()

    assert response.status_code == 200
    assert response.json()["data"]["songs"] == []


def test_related_without_songs_does_not_read_the_blocked_tracks(unplayable_db):
    _use_provider(_fake_provider(related=[]))
    _use_auth()

    response = _get_related()

    assert response.status_code == 200
    assert response.json()["data"]["songs"] == []
    assert unplayable_db.calls == []


def test_related_unknown_track_reads_no_blocked_tracks(unplayable_db):
    _use_provider(
        _fake_provider(
            watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song={"playabilityStatus": {"status": "ERROR"}},
        )
    )
    _use_auth()

    response = _get_related()

    assert response.status_code == 404
    assert unplayable_db.calls == []


def test_related_serves_the_songs_unfiltered_when_the_blocked_read_fails(
    unplayable_db, caplog
):
    unplayable_db.blocked = {"related-1"}
    unplayable_db.error = httpx.ConnectError("secret-detail")
    _use_provider(_fake_provider(related=_RELATED_SECTIONS))
    _use_auth()

    response = _get_related()

    assert response.status_code == 200
    assert _related_ids(response) == ["related-1", "related-2"]
    # The list the lookup could not filter is not cached by anybody.
    assert _cache_control(response) == ["no-store"]
    assert "unplayable_tracks read failed" in caplog.text
    assert "ConnectError" in caplog.text
    assert "secret-detail" not in caplog.text


def test_related_caches_the_raw_songs(unplayable_db):
    cache = _fake_cache()
    _use_cache(cache)
    unplayable_db.blocked = {"related-1"}
    _use_provider(_fake_provider(related=_RELATED_SECTIONS))
    _use_auth()

    response = _get_related()

    assert _related_ids(response) == ["related-2"]
    cached = json.loads(cache.set.call_args.args[1])
    assert [song["track_id"] for song in cached["songs"]] == ["related-1", "related-2"]


def test_upnext_hides_a_blocked_track_after_the_first(unplayable_db):
    unplayable_db.blocked = {"b"}
    _setup({"play_events": [{"track_id": "a"}]})

    response = _get_upnext()

    assert response.status_code == 200
    assert _ids(response) == ["head", "c"]
    # One query, with the ids of the rest only: never the requested track.
    assert unplayable_db.calls == [["a", "b", "c"]]
    # A lookup that worked keeps the normal private max-age.
    assert _cache_control(response) == ["private, max-age=21600"]


def test_upnext_with_every_later_track_blocked_keeps_only_the_requested_one(
    unplayable_db,
):
    unplayable_db.blocked = {"a", "b", "c"}
    _setup({"play_events": []})

    response = _get_upnext()

    assert response.status_code == 200
    assert _ids(response) == ["head"]


def test_upnext_of_a_single_track_does_not_read_the_blocked_tracks(unplayable_db):
    _setup({}, provider=_queue(_watch_track("head")))

    response = _get_upnext()

    assert response.status_code == 200
    assert _ids(response) == ["head"]
    assert _cache_control(response) == ["private, max-age=21600"]
    assert unplayable_db.calls == []


def test_upnext_unknown_track_reads_no_blocked_tracks(unplayable_db):
    _setup(
        {},
        provider=_fake_provider(
            watch_error=PROVIDER_ERRORS[0]("No content returned by the server."),
            song={"playabilityStatus": {"status": "ERROR"}},
        ),
    )

    response = _get_upnext()

    assert response.status_code == 404
    assert unplayable_db.calls == []


def test_upnext_serves_the_queue_unfiltered_when_the_blocked_read_fails(
    unplayable_db, caplog
):
    unplayable_db.blocked = {"b"}
    unplayable_db.error = httpx.ReadTimeout("secret-detail")
    _setup({"play_events": []})

    response = _get_upnext()

    assert response.status_code == 200
    assert _ids(response) == ["head", "a", "b", "c"]
    # The queue the lookup could not filter is not cached by anybody.
    assert _cache_control(response) == ["no-store"]
    assert "unplayable_tracks read failed" in caplog.text
    assert "ReadTimeout" in caplog.text
    assert "secret-detail" not in caplog.text


def test_upnext_keeps_the_requested_track_even_when_blocked(unplayable_db):
    unplayable_db.blocked = {"head"}
    _setup({"play_events": []})

    response = _get_upnext()

    assert _ids(response) == ["head", "a", "b", "c"]


def test_upnext_cache_keeps_the_blocked_track(unplayable_db):
    cache = _fake_cache()
    _use_cache(cache)
    unplayable_db.blocked = {"b"}
    _setup({"play_events": []})

    response = _get_upnext()

    assert _ids(response) == ["head", "a", "c"]
    cached = json.loads(cache.set.call_args.args[1])
    assert [t["track_id"] for t in cached["tracks"]] == ["head", "a", "b", "c"]
