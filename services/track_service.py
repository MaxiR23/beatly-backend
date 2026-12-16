# INFO: Fetches a single track, its up-next queue, lyrics, related content and credits from the external provider.

from datetime import UTC, datetime, timedelta

from supabase import Client

from core.album_ref import map_album_ref
from core.cache import CacheClient, cache_get, cache_key, cache_set, cache_ttl
from core.exceptions import NotFound, UpstreamError
from core.search_provider import (
    ProviderResourceMissing,
    SearchProvider,
    provider_get_lyrics,
    provider_get_song_credits,
    provider_get_song_related,
    provider_get_watch_playlist,
)
from core.thumbnails import square_thumbnail_url
from core.track_artist_rule import build_track
from core.upstream import translate_upstream_errors
from models.album import AlbumRef
from models.artist import ArtistRef
from models.track import (
    TrackCredits,
    TrackCreditSection,
    TrackLyricLine,
    TrackLyrics,
    TrackLyricsResult,
    TrackRef,
    TrackRelated,
    TrackUpNext,
    UpNextSource,
)
from services.activity_service import played_track_ids_since
from services.genre_service import genre_playlist_track_ids
from services.playlist_service import liked_track_ids, owned_playlist_track_ids
from services.unplayable_track_service import blocked_track_ids, without_blocked

# The provider's videoType value for a proper studio recording of a song
# (as opposed to a music video, a user-uploaded clip, or an official-source
# but non-ATV upload). Only items carrying this value enter related.songs.
_ATV = "MUSIC_VIDEO_TYPE_ATV"

_UPNEXT_LIMIT = 50

# What counts as "already played" for the personalized up-next: the caller's
# plays of the last 24 h, reading at most the 500 most recent rows.
_RECENT_PLAYS_WINDOW = timedelta(hours=24)
_RECENT_PLAYS_CAP = 500
# get_watch_playlist's continuation loop only runs while
# `limit - len(tracks) > 0`. With limit=1 and at least one track already
# parsed from the first response, that is never true, so /lyrics, /related
# and get_track() below -- which only need the first response (the first two,
# its browse ids; get_track(), its first track) -- never pay for
# continuation requests for tracks they are going to discard. Measured live
# on 2026-09-14 with limit 1, 3 and 50 over 3 tracks: the limit does not
# change the content of that first track either way.
_BROWSE_ONLY_LIMIT = 1

# The exact set of keys the library can set on a credits response
# (parsers/i18n.py, get_song_credit_section_map): tested by presence, never
# by truth -- the same rule _related_items already applies to
# audioPlaylistId and subscribers.
_TYPED_CREDIT_SECTIONS = (
    "performed_by",
    "written_by",
    "produced_by",
    "music_metadata_provided_by",
)

# upnext, lyrics, related and get_track all share the _watch_playlist()
# sub-call below, each with its own TTL, and none of the four deduplicates
# it: a miss of one pays for its own call to _watch_playlist() even when
# another of the four is already cached for the same track_id. Decided by
# the repo owner: no second cache layer inside core/search_provider.py.
_UPNEXT_TTL_SECONDS = 6 * 60 * 60
_LYRICS_TTL_SECONDS = 24 * 60 * 60
_RELATED_TTL_SECONDS = 12 * 60 * 60
_CREDITS_TTL_SECONDS = 24 * 60 * 60
# get_track() caches track metadata (title, artists, duration, album),
# which does not change, unlike the upnext queue: it is aligned with
# album/lyrics/credits, not with upnext's shorter TTL, even though it
# shares upnext's own _watch_playlist() sub-call.
_TRACK_TTL_SECONDS = 24 * 60 * 60

# Side of the square image requested from the provider's CDN, with smart
# crop, for tracks and for the artists of related. The albums of related take
# the same 544 from core/album_ref.py. The rule is the one in
# core/thumbnails.py, so a larger URL is rewritten down too.
_THUMBNAIL_SIZE = 544


def get_track(
    provider: SearchProvider, cache: CacheClient, track_id: str
) -> tuple[TrackRef, int | None]:
    key = cache_key("track", track_id)
    # The read stays outside translate_upstream_errors(): a ValidationError
    # from a stale cached value is a cache failure, not a 502.
    cached = cache_get(cache, key, TrackRef)
    if cached is not None:
        return cached, cache_ttl(cache, key)

    # cache_set runs only after _fetch_track() returns: that function
    # raises UpstreamError() when the queue's first item does not match
    # track_id (the provider substituted the track), and this call must
    # never write a cache entry for a track that was never confirmed.
    # Moving this write inside _fetch_track(), before that identity check,
    # would risk caching the wrong track under the requested id for 24h.
    track = _fetch_track(provider, track_id)
    cache_set(cache, key, track, ttl=_TRACK_TTL_SECONDS)
    return track, _TRACK_TTL_SECONDS


def _fetch_track(provider: SearchProvider, track_id: str) -> TrackRef:
    with translate_upstream_errors():
        row = _watch_playlist(provider, track_id, limit=_BROWSE_ONLY_LIMIT)
        # row["tracks"] indexed: the library always builds this dict with
        # the four keys ("tracks", "playlistId", "lyrics", "related"), so
        # its absence is a layout change, not a documented branch.
        tracks = row["tracks"]
        if not tracks:
            # A confirmed track (_watch_playlist already turned a missing
            # one into 404 track_not_found) whose queue comes back empty is
            # an upstream anomaly, not a documented branch: measured 28/28
            # with the first item present. A 200 with every field null
            # would invent a response, and indexing tracks[0] blindly would
            # raise IndexError, which core/upstream.py does not translate
            # and would surface as a 500 instead of this 502.
            raise UpstreamError()

        # The first item of the queue is the track that was asked for
        # (measured 28/28 on 2026-09-14). The provider can still substitute
        # it -- a region-locked or age-restricted track, for example -- and
        # serving another track's metadata under this id would be worse
        # than a 502 on a share link.
        if tracks[0]["videoId"] != track_id:
            raise UpstreamError()

        track = _map_watch_track(tracks[0], "track")
        if track is None:
            # The requested track does not meet the track artists rule
            # (models/artist_refs.py). Nothing is cached: get_track() only
            # writes the cache after this function returns.
            raise NotFound("track_not_found")
        return track


def get_track_upnext(
    provider: SearchProvider, cache: CacheClient, track_id: str
) -> tuple[TrackUpNext, int | None]:
    key = cache_key("upnext", track_id)
    # The read stays outside translate_upstream_errors(): a ValidationError
    # from a stale cached value is a cache failure, not a 502.
    cached = cache_get(cache, key, TrackUpNext)
    if cached is not None:
        return cached, cache_ttl(cache, key)

    upnext = _fetch_upnext(provider, track_id)
    cache_set(cache, key, upnext, ttl=_UPNEXT_TTL_SECONDS)
    return upnext, _UPNEXT_TTL_SECONDS


def get_personal_upnext(
    provider: SearchProvider,
    cache: CacheClient,
    db: Client,
    unplayable_db: Client,
    user_id: str,
    track_id: str,
    source: UpNextSource | None,
) -> tuple[TrackUpNext, int | None, bool]:
    # The cache keeps the raw queue, shared between users; the filter is
    # applied afterwards, per caller, on a new model. The last value is True
    # when the blocked lookup failed and the queue is not filtered by it: the
    # router sends no-store.
    upnext, remaining = get_track_upnext(provider, cache, track_id)
    if len(upnext.tracks) <= 1:
        return upnext, remaining, False

    head, *rest = upnext.tracks
    # The blocked tracks (ADR 031) are looked up for the rest only: the head
    # is the track the client asked for and always stays.
    blocked = blocked_track_ids(unplayable_db, (t.track_id for t in rest))
    excluded = (
        played_track_ids_since(
            db, user_id, datetime.now(UTC) - _RECENT_PLAYS_WINDOW, _RECENT_PLAYS_CAP
        )
        | _source_track_ids(db, user_id, source)
        | blocked.ids
    )

    # The requested track always stays first; the rest keep the provider's
    # order. A queue that ends up shorter is accepted.
    kept = [t for t in rest if not _excluded(t, excluded, source)]
    return TrackUpNext(tracks=[head, *kept]), remaining, blocked.failed


def _excluded(
    track: TrackRef, excluded: frozenset[str], source: UpNextSource | None
) -> bool:
    if track.track_id in excluded:
        return True
    # An album source reads nothing: it filters by the item's album_id. An
    # item without album (a music video) never matches.
    return (
        source is not None
        and source.kind == "album"
        and track.album_id is not None
        and track.album_id == source.id
    )


def _source_track_ids(
    db: Client, user_id: str, source: UpNextSource | None
) -> frozenset[str]:
    # The route already validated the format of source.id.
    if source is None:
        return frozenset()
    match source.kind:
        case "album":
            # Reads nothing: filtered by album_id in _excluded.
            return frozenset()
        case "playlist":
            return owned_playlist_track_ids(db, user_id, source.id)
        case "genre_playlist":
            return genre_playlist_track_ids(db, source.id)
        case "liked":
            return liked_track_ids(db, user_id)


def _fetch_upnext(provider: SearchProvider, track_id: str) -> TrackUpNext:
    with translate_upstream_errors():
        row = _watch_playlist(provider, track_id, limit=_UPNEXT_LIMIT)
        # row["tracks"] indexed: the library always builds this dict with
        # the four keys ("tracks", "playlistId", "lyrics", "related"), so
        # its absence is a layout change, not a documented branch.
        rows = row["tracks"]
        if not rows:
            return TrackUpNext(tracks=[])

        # The first item is the requested track: if it does not meet the
        # track artists rule the answer is the same as for get_track(), and
        # the rest of the queue is neither built nor logged, so a malformed
        # later item cannot turn that 404 into a 502. The later items that
        # do not meet the rule are dropped.
        head = _map_watch_track(rows[0], "upnext requested track")
        if head is None:
            raise NotFound("track_not_found")
        rest = [_map_watch_track(t, "upnext track") for t in rows[1:]]
        return TrackUpNext(tracks=[head, *(t for t in rest if t is not None)])


def get_track_lyrics(
    provider: SearchProvider, cache: CacheClient, track_id: str
) -> tuple[TrackLyricsResult, int | None]:
    key = cache_key("lyrics", track_id)
    # The read stays outside translate_upstream_errors(): a ValidationError
    # from a stale cached value is a cache failure, not a 502.
    cached = cache_get(cache, key, TrackLyricsResult)
    if cached is not None:
        return cached, cache_ttl(cache, key)

    lyrics = _fetch_lyrics(provider, track_id)
    cache_set(cache, key, lyrics, ttl=_LYRICS_TTL_SECONDS)
    return lyrics, _LYRICS_TTL_SECONDS


def _fetch_lyrics(provider: SearchProvider, track_id: str) -> TrackLyricsResult:
    with translate_upstream_errors():
        row = _watch_playlist(provider, track_id, limit=_BROWSE_ONLY_LIMIT)
        browse_id = row["lyrics"]
        if not browse_id:
            # watch["lyrics"] is None when get_tab_browse_ids found no
            # lyrics tab for this track (a documented branch, most
            # commonly an instrumental). Passing a falsy browseId to
            # get_lyrics raises the library's usage-error class, which is
            # deliberately excluded from PROVIDER_ERRORS and would surface
            # as a 500 instead of the 200 lyrics: null this case is.
            return TrackLyricsResult()

        raw = provider_get_lyrics(provider, browse_id)
        if raw is None:
            # get_lyrics returns None in its two documented branches when
            # the page it fetched carries no lyrics content.
            return TrackLyricsResult()

        return TrackLyricsResult(lyrics=_map_lyrics(raw))


def get_track_related(
    provider: SearchProvider,
    cache: CacheClient,
    unplayable_db: Client,
    track_id: str,
) -> tuple[TrackRelated, int | None, bool]:
    related, remaining = _track_related_cached(provider, cache, track_id)
    # The cache keeps the raw songs, shared by everybody; the blocked ones are
    # hidden from the output (ADR 031). artists and albums are not touched.
    # The last value is True when the blocked lookup failed and the songs are
    # the unfiltered ones: the router sends no-store.
    songs, lookup_failed = without_blocked(unplayable_db, related.songs)
    return related.model_copy(update={"songs": songs}), remaining, lookup_failed


def _track_related_cached(
    provider: SearchProvider, cache: CacheClient, track_id: str
) -> tuple[TrackRelated, int | None]:
    key = cache_key("related", track_id)
    # The read stays outside translate_upstream_errors(): a ValidationError
    # from a stale cached value is a cache failure, not a 502.
    cached = cache_get(cache, key, TrackRelated)
    if cached is not None:
        return cached, cache_ttl(cache, key)

    related = _fetch_related(provider, track_id)
    cache_set(cache, key, related, ttl=_RELATED_TTL_SECONDS)
    return related, _RELATED_TTL_SECONDS


def _fetch_related(provider: SearchProvider, track_id: str) -> TrackRelated:
    with translate_upstream_errors():
        row = _watch_playlist(provider, track_id, limit=_BROWSE_ONLY_LIMIT)
        browse_id = row["related"]
        if not browse_id:
            # watch["related"] is None when get_tab_browse_ids found no
            # related tab for this track, the same documented branch as
            # lyrics above. Passing it to get_song_related would raise the
            # library's usage-error class.
            return TrackRelated()

        sections = provider_get_song_related(provider, browse_id)
        songs, artists, albums = _related_items(sections)
        return TrackRelated(songs=songs, artists=artists, albums=albums)


def get_track_credits(
    provider: SearchProvider, cache: CacheClient, track_id: str
) -> tuple[TrackCredits, int | None]:
    key = cache_key("credits", track_id)
    # The read stays outside translate_upstream_errors(): a ValidationError
    # from a stale cached value is a cache failure, not a 502.
    cached = cache_get(cache, key, TrackCredits)
    if cached is not None:
        return cached, cache_ttl(cache, key)

    credits_ = _fetch_credits(provider, track_id)
    cache_set(cache, key, credits_, ttl=_CREDITS_TTL_SECONDS)
    return credits_, _CREDITS_TTL_SECONDS


def _fetch_credits(provider: SearchProvider, track_id: str) -> TrackCredits:
    with translate_upstream_errors():
        raw = _song_credits(provider, track_id)
        if raw is None:
            # The wrapper only returns None after the provider confirmed,
            # in a structured field, that the track exists: no credits is
            # a documented empty, not a swallowed failure.
            return TrackCredits()
        return _map_credits(raw)


def _watch_playlist(provider: SearchProvider, track_id: str, *, limit: int) -> dict:
    # One of the two try/except blocks in this service (the other is
    # _song_credits, below). Neither is the provider-failure try/except
    # translate_upstream_errors() already does: each translates a
    # structured signal from the provider (get_song's playabilityStatus)
    # into a domain exception, returns no value, swallows nothing and
    # re-raises with `from`. Called inside translate_upstream_errors(), and
    # NotFound passes straight through it untranslated.
    try:
        return provider_get_watch_playlist(provider, track_id, limit=limit)
    except ProviderResourceMissing as exc:
        raise NotFound("track_not_found") from exc


def _song_credits(provider: SearchProvider, track_id: str) -> dict | None:
    # Copied from _watch_playlist above, same five lines, same reasoning:
    # it is not the provider-failure try/except CLAUDE.md prohibits (that
    # one is still translate_upstream_errors()); it translates a structured
    # signal from the provider into a domain exception, returns no value,
    # swallows nothing and re-raises with `from`. NotFound passes straight
    # through translate_upstream_errors() untranslated
    # (core/upstream.py:9-10).
    try:
        return provider_get_song_credits(provider, track_id)
    except ProviderResourceMissing as exc:
        raise NotFound("track_not_found") from exc


def _map_watch_track(row: dict, kind: str) -> TrackRef | None:
    album, album_id = _song_album(row.get("album"))
    return build_track(
        kind,
        TrackRef,
        {
            "track_id": row["videoId"],  # parse_watch_track indexes this
            "title": row["title"],
            # Maps a single track of a get_watch_playlist() response -- shared
            # by /upnext (any position in the queue) and by get_track() above
            # (always the first item). Measured live on 2026-09-14: the first
            # item is populated in practice, with artists carrying an id in
            # 28/28 cases and album carrying one in 25/25 audio tracks (null
            # only on a music video, videoType == "MUSIC_VIDEO_TYPE_OMV", the
            # legitimate nullable _song_album() below already resolves). Still
            # read with .get() and never assumed: a degraded item is a possible
            # provider response. One without artists, or whose first artist has
            # no id, does not meet the track artists rule and comes back as None
            # (the callers decide: 404 for the requested track, dropped for the
            # rest of the queue). An album-less item is the legitimate nullable.
            "artists": _artist_refs(row.get("artists")),
            "album": album,
            "album_id": album_id,
            "duration_seconds": _duration_seconds(row),
            # "thumbnail", singular: parse_watch_track writes the track's
            # thumbnail list under that key, unlike related items below, which
            # use "thumbnails", plural, like album and artist rows do.
            "thumbnail_url": square_thumbnail_url(
                _thumbnail_url(row["thumbnail"]), _THUMBNAIL_SIZE, smart_crop=True
            ),
        },
    )


def _map_lyrics(raw: dict) -> TrackLyrics:
    # The three keys indexed: the library always builds the full TypedDict
    # in both branches (timestamped and plain).
    has_timestamps = bool(raw["hasTimestamps"])
    source = raw["source"]
    lines = (
        _timed_lines(raw["lyrics"]) if has_timestamps else _plain_lines(raw["lyrics"])
    )
    return TrackLyrics(has_timestamps=has_timestamps, source=source, lines=lines)


def _map_credits(raw: dict) -> TrackCredits:
    typed = {
        key: _credit_section(raw[key]) for key in _TYPED_CREDIT_SECTIONS if key in raw
    }
    # raw["other_sections"] indexed: the library initializes
    # credits = {"other_sections": []} before any navigation
    # (browsing.py:676), so its absence is a library change and has to be a
    # 502, not a silent default.
    return TrackCredits(
        **typed,
        other_sections=[_credit_section(s) for s in raw["other_sections"]],
    )


def _credit_section(section: dict) -> TrackCreditSection:
    # Both keys indexed: the library always builds the section dict with
    # the two of them (browsing.py:684-687). names is passed as-is, no
    # list(...) and no manual check: if the provider ever sent something
    # that is not a list of strings, pydantic raises ValidationError, which
    # core/upstream.py already translates to 502. A defensive list(...)
    # would turn a str into a list of characters and hide that failure.
    return TrackCreditSection(
        localized_title=section["localized_title"], names=section["data"]
    )


def _timed_lines(lines: list) -> list[TrackLyricLine]:
    # The provider returns LyricLine dataclasses, not dicts (measured).
    # Read with vars() on purpose, not by attribute: a type change on the
    # provider's side raises TypeError and a missing field raises KeyError,
    # both of which core/upstream.py translates to 502, while
    # line.text would raise AttributeError, which it does not translate
    # and would surface as a 500. Same reasoning as _thumbnail_url below.
    # id is discarded without being read.
    result = []
    for line in lines:
        data = vars(line)
        result.append(
            TrackLyricLine(
                text=data["text"], start_ms=data["start_time"], end_ms=data["end_time"]
            )
        )
    return result


def _plain_lines(text: str) -> list[TrackLyricLine]:
    # splitlines(), not split("\n"): the provider sends \r\n (measured),
    # and splitting on "\n" alone would leave a trailing \r on every line.
    # start_ms/end_ms stay None via the model's default, which is exactly
    # the explicit-null D2 requires. Blank lines are kept: they are the
    # provider's stanza breaks, not noise of our own.
    return [TrackLyricLine(text=line) for line in text.splitlines()]


def _related_items(
    sections: list[dict],
) -> tuple[list[TrackRef], list[ArtistRef], list[AlbumRef]]:
    # A section's "contents" is not always a list of dicts: the "About the
    # artist" section (DESCRIPTION_SHELF branch) sends contents as a str,
    # and parse_mixed_content can append None for an item whose page_type
    # matches none of its five known branches. Iterating either blindly
    # raises AttributeError, which core/upstream.py does not translate, so
    # it would surface as a 500. Only list contents are walked, and only
    # dict items inside them are classified.
    #
    # Classified by key presence, never by title (localized) or by order
    # (the provider changes it without notice), and tested with `in`, not
    # by truth: audioPlaylistId and subscribers come from a nav(..., True)
    # and can be None on a legitimate item.
    songs: list[TrackRef] = []
    artists: list[ArtistRef] = []
    albums: list[AlbumRef] = []

    for section in sections:
        contents = section.get("contents")
        if not isinstance(contents, list):
            continue
        for item in contents:
            if not isinstance(item, dict):
                continue

            if "videoId" in item:
                if item.get("videoType") == _ATV:
                    song = _map_related_song(item)
                    if song is not None:
                        songs.append(song)
            elif "audioPlaylistId" in item:
                albums.append(map_album_ref(item))
            elif "subscribers" in item:
                # subscribers is discarded without being read, same as
                # services/artist_service.py.
                artists.append(
                    ArtistRef(
                        id=item["browseId"],
                        name=item["title"],
                        thumbnail_url=square_thumbnail_url(
                            _thumbnail_url(item["thumbnails"]),
                            _THUMBNAIL_SIZE,
                            smart_crop=True,
                        ),
                    )
                )
            # Anything else (recommended playlists, episodes, other
            # unrecognized shapes) is skipped: these are the sections the
            # issue explicitly excludes.

    return songs, artists, albums


def _map_related_song(item: dict) -> TrackRef | None:
    album, album_id = _song_album(item.get("album"))
    return build_track(
        "related song",
        TrackRef,
        {
            "track_id": item["videoId"],
            "title": item["title"],
            "artists": _artist_refs(item.get("artists")),
            "album": album,
            "album_id": album_id,
            "duration_seconds": item.get("duration_seconds"),
            # "thumbnails", plural, here -- unlike /upnext above.
            "thumbnail_url": square_thumbnail_url(
                _thumbnail_url(item["thumbnails"]), _THUMBNAIL_SIZE, smart_crop=True
            ),
        },
    )


def _duration_seconds(row: dict) -> int | None:
    # A watch track only carries the numeric duration_seconds when
    # parse_song_runs finds a duration run in its longBylineText, which a
    # watch track usually spends on "Artist • Album • Year" instead. When
    # the key is absent, fall back to parsing "length" ("3:07"), the text
    # field parse_watch_track always sets (nullable).
    if "duration_seconds" in row:
        return row["duration_seconds"]
    return _seconds_from_length(row.get("length"))


def _seconds_from_length(length: str | None) -> int | None:
    # Must not raise on purpose: an int() over unexpected text would raise
    # ValueError, which core/upstream.py does not translate and would
    # surface as a 500 instead of 502. Returning None here does not hide
    # any failure -- the field is nullable by contract, so the response is
    # still correct.
    if not length:
        return None

    parts = length.split(":")
    if not all(part.isdigit() for part in parts):
        return None

    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _artist_refs(rows: list[dict] | None) -> list[dict]:
    # The provider either omits the "artists" key or sets it to None when
    # nothing in the row parses as an artist run. Both normalize to []. The
    # rows go to the model raw: it builds the artist references and, for a
    # song, applies the track artists rule (models/artist_refs.py).
    #
    # Copied, not imported: the mapping helpers stay private to each service,
    # even though this module imports other services for the upnext filters.
    # The album reference mapping was extracted to core/album_ref.py (#229)
    # because its three copies were identical and had no domain reason of
    # their own; this helper stays private because it carries the reason of
    # this service (songs and the artists rule).
    return rows or []


def _song_album(album: dict | None) -> tuple[str | None, str | None]:
    # album/album_id always travel together. The provider can send a name
    # with no id ({"name": <text>, "id": None}); losing the name in that
    # case is deliberate, so the pair is always coherent.
    if album is None or album["id"] is None:
        return None, None
    return album["name"], album["id"]


def _thumbnail_url(thumbnails: list[dict] | None) -> str | None:
    # The largest resolution is the last entry. Returning None instead of
    # indexing blindly matters: an empty or absent list would raise
    # IndexError, which core/upstream.py does not translate, so it would
    # surface as a 500 instead of the 502 every other provider failure
    # gets.
    #
    # Copied, not imported, for the same reason as _artist_refs above.
    if not thumbnails:
        return None

    return thumbnails[-1]["url"]
