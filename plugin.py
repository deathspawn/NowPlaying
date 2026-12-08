###
# Copyright (c) 2026, poxifide
# Copyright (c) 2026, Gemini
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
#   * Redistributions of source code must retain the above copyright notice,
#     this list of conditions, and the following disclaimer.
#   * Redistributions in binary form must reproduce the above copyright notice,
#     this list of conditions, and the following disclaimer in the
#     documentation and/or other materials provided with the distribution.
#   * Neither the name of the author of this software nor the name of
#     contributors to this software may be used to endorse or promote products
#     derived from this software without specific prior written consent.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED.  IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

###

import calendar
from datetime import datetime, timezone
import json
import math
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from googleapiclient.discovery import build
import pylast
import pylistenbrainz

import supybot.callbacks as callbacks
import supybot.commands as commands
import supybot.conf as conf
from supybot.i18n import PluginInternationalization
import supybot.ircutils as ircutils

_ = PluginInternationalization('NowPlaying')

VALID_BACKENDS = ('libre', 'listenbrainz', 'lastfm')
VALID_URL_BACKENDS = ('youtube', 'musiclink', 'musicbrainz')
MB_USER_AGENT = 'NowPlayingLimnoria/1.6 ( https://github.com/progval/Limnoria )'
MAX_TAGS = 5

MUSIC_SYMBOLS = (
    '♪',  # eighth note
    '♫',  # beamed eighth notes
    '♩',  # quarter note
    '♬',  # beamed sixteenth notes
    '𝄞',  # treble clef
    '♭',  # flat sign
    '♯',  # sharp sign
    '♮',  # natural sign
)

UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE,
)
LUCENE_SPECIAL_RE = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')


def _escape_lucene(text):
    """Escapes Lucene query syntax characters for MusicBrainz search queries."""
    return LUCENE_SPECIAL_RE.sub(r'\\\1', text or '')


def _clean_mbid(value):
    """Validates and normalizes a MusicBrainz UUID string, returning None if invalid."""
    if not isinstance(value, str):
        return None
    val = value.strip()
    return val if UUID_RE.match(val) else None


class NowPlaying(callbacks.Plugin):
    """Fetches currently playing tracks, user profiles, and taste compatibility
    from Libre.fm, ListenBrainz, and Last.fm.
    """

    threaded = True

    def __init__(self, irc):
        super().__init__(irc)
        self._lock = threading.RLock()
        self._mb_lock = threading.Lock()
        self._last_mb_call = 0.0
        data_dir = conf.supybot.directories.data()
        self._prefs_path = os.path.join(data_dir, 'NowPlaying_users.json')
        self._prefs = self._load_prefs()

    # ------------------------------------------------------------------
    # User Preference Persistence
    # ------------------------------------------------------------------

    def _load_prefs(self):
        """Loads saved IRC nick -> scrobble account mappings from disk."""
        if not os.path.exists(self._prefs_path):
            return {}
        try:
            with open(self._prefs_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_prefs(self):
        """Atomically writes IRC nick preferences to disk."""
        os.makedirs(os.path.dirname(self._prefs_path), exist_ok=True)
        tmp_path = f'{self._prefs_path}.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(self._prefs, f, indent=2, sort_keys=True)
        os.replace(tmp_path, self._prefs_path)

    def _user_key(self, irc, msg):
        """Builds a case-normalized '<network>:<nick>' key for preference storage."""
        network = irc.network or 'default'
        nick = ircutils.toLower(msg.nick or '')
        return f'{network}:{nick}'

    def _parse_backend_prefix(self, raw_arg):
        """Splits '[backend:]value' into (explicit_backend_or_None, value)."""
        if isinstance(raw_arg, str) and ':' in raw_arg:
            prefix, rest = raw_arg.split(':', 1)
            if prefix.lower() in VALID_BACKENDS and rest:
                return prefix.lower(), rest
        return None, raw_arg

    def _resolve_target(self, irc, raw_arg, default_backend):
        """Resolves '[backend:]user' or an IRC nick (via saved preferences)."""
        explicit_backend, target = self._parse_backend_prefix(raw_arg)

        network = irc.network or 'default'
        nick_key = f'{network}:{ircutils.toLower(target)}'
        with self._lock:
            saved = self._prefs.get(nick_key)

        if saved and saved.get('username'):
            username = saved['username']
            backend = explicit_backend or saved.get('backend') or default_backend
            return username, backend

        return target, explicit_backend or default_backend

    # ------------------------------------------------------------------
    # Scrobble & Link Network Clients
    # ------------------------------------------------------------------

    def _get_libre_network(self):
        """Creates a pylast network client configured for Libre.fm."""
        api_key = self.registryValue('libreApiKey') or 'librefm'
        api_secret = self.registryValue('libreApiSecret') or 'librefm'
        return pylast.LibreFMNetwork(
            api_key=api_key,
            api_secret=api_secret,
        )

    def _get_lastfm_network(self):
        """Creates a pylast network client configured for Last.fm."""
        api_key = (self.registryValue('lastfmApiKey') or '').strip()
        if not api_key:
            raise ValueError(
                'lastfmApiKey is not set; configure supybot.plugins.NowPlaying.lastfmApiKey.'
            )
        api_secret = (self.registryValue('lastfmApiSecret') or '').strip()
        return pylast.LastFMNetwork(
            api_key=api_key,
            api_secret=api_secret,
        )

    def get_youtube_url(self, song_name, api_key):
        """Searches YouTube Data API v3 for a track and returns a YouTube Music URL."""
        if not api_key or not song_name:
            return None
        try:
            youtube = build('youtube', 'v3', developerKey=api_key)
            request = youtube.search().list(
                q=song_name,
                part='id,snippet',
                maxResults=1,
                type='video',
            )
            response = request.execute()
            items = response.get('items') or []
            if items:
                video_id = (items[0].get('id') or {}).get('videoId')
                video_title = (items[0].get('snippet') or {}).get('title')
                if video_id:
                    return {
                        'id': video_id,
                        'title': video_title,
                        'url': f'https://music.youtube.com/watch?v={video_id}',
                    }
        except Exception as exc:
            self.log.debug('NowPlaying: YouTube API lookup failed for %r: %s', song_name, exc)
        return None

    def get_musiclink_url(self, query_value, api_key, item_type='track'):
        """Resolves a universal musiclink.one URL via the MusicLink v2 API."""
        if not api_key or not query_value:
            return None

        params = urllib.parse.urlencode({
            'q': query_value,
            'type': item_type,
        })
        url = f'https://api.musiclink.one/v2/resolve?{params}'
        req = urllib.request.Request(
            url,
            headers={
                'Authorization': f'Bearer {api_key}',
                'Accept': 'application/json',
                'User-Agent': MB_USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=28) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except Exception as exc:
            self.log.debug('NowPlaying: MusicLink lookup failed for %r: %s', query_value, exc)
            return None

        if not isinstance(data, dict):
            return None

        payload = data.get('data')
        if isinstance(payload, list) and payload:
            item = payload[0] if isinstance(payload[0], dict) else {}
        elif isinstance(payload, dict):
            item = payload
        else:
            item = data

        link = item.get('url')
        if isinstance(link, str) and link.strip():
            return link.strip()

        platforms = item.get('platforms')
        if isinstance(platforms, dict):
            for key in ('musiclink', 'youtube_music'):
                val = platforms.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()

        return None

    # ------------------------------------------------------------------
    # MusicBrainz & Track URL Enrichment
    # ------------------------------------------------------------------

    def _mb_request(self, url):
        """Performs a rate-limited (<= 1 req/sec) JSON GET request to MusicBrainz."""
        with self._mb_lock:
            elapsed = time.monotonic() - self._last_mb_call
            if elapsed < 1.05:
                time.sleep(1.05 - elapsed)
            req = urllib.request.Request(
                url,
                headers={
                    'User-Agent': MB_USER_AGENT,
                    'Accept': 'application/json',
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=8) as resp:
                    self._last_mb_call = time.monotonic()
                    return json.loads(resp.read().decode('utf-8'))
            except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
                self._last_mb_call = time.monotonic()
                return None

    def _extract_mb_tags(self, *tag_lists, limit=MAX_TAGS):
        """Extracts and deduplicates top tags/genres sorted by vote count."""
        combined = []
        for tlist in tag_lists:
            if isinstance(tlist, list):
                combined.extend(
                    t for t in tlist if isinstance(t, dict) and t.get('name')
                )
        if not combined:
            return []
        sorted_tags = sorted(
            combined,
            key=lambda t: t.get('count', 0),
            reverse=True,
        )
        seen = set()
        result = []
        for item in sorted_tags:
            name = item['name'].strip().lower()
            if name and name not in seen:
                seen.add(name)
                result.append(name)
            if len(result) >= limit:
                break
        return result

    def _extract_mb_release(self, recording_dict):
        """Returns the first non-empty release/album title from a MusicBrainz recording."""
        releases = recording_dict.get('releases') if isinstance(recording_dict, dict) else None
        if isinstance(releases, list):
            for rel in releases:
                if isinstance(rel, dict) and isinstance(rel.get('title'), str) and rel['title'].strip():
                    return rel['title'].strip()
        return None

    def _resolve_track_url(self, search_query, resolved_mbid, artist_mbid):
        """Resolves a track URL according to the configured `urlBackend` priority.

        Order:
        - 'youtube' (default): YouTube Music -> MusicBrainz -> MusicLink (last resort)
        - 'musicbrainz': MusicBrainz -> YouTube Music -> MusicLink (last resort)
        - 'musiclink': MusicLink -> YouTube Music -> MusicBrainz
        """
        preferred = (self.registryValue('urlBackend') or 'youtube').strip().lower()
        if preferred not in VALID_URL_BACKENDS:
            preferred = 'youtube'

        yt_api_key = (self.registryValue('youtubeApiKey') or '').strip()
        ml_api_key = (self.registryValue('musiclinkApiKey') or '').strip()

        ytm_url = None
        yt_checked = False

        def get_yt():
            nonlocal ytm_url, yt_checked
            if not yt_checked:
                yt_checked = True
                if yt_api_key and search_query:
                    res = self.get_youtube_url(search_query, yt_api_key)
                    ytm_url = res['url'] if res else None
            return ytm_url

        def get_mb():
            if resolved_mbid:
                return f'https://musicbrainz.org/recording/{resolved_mbid}'
            if artist_mbid:
                return f'https://musicbrainz.org/artist/{artist_mbid}'
            return None

        def get_ml():
            if not ml_api_key or not search_query:
                return None
            # Only hit MusicLink when explicitly requested or as a last resort.
            ml_query = ytm_url or search_query
            return self.get_musiclink_url(ml_query, ml_api_key, item_type='track')

        if preferred == 'musiclink':
            order = (get_ml, get_yt, get_mb)
        elif preferred == 'musicbrainz':
            order = (get_mb, get_yt, get_ml)
        else:
            order = (get_yt, get_mb, get_ml)

        for resolver in order:
            url = resolver()
            if url:
                return url
        return None

    def _enrich_metadata(
        self, artist, title, album=None, mbid=None, existing_tags=None
    ):
        """Fills missing album/tags/MBIDs via MusicBrainz and resolves the track URL."""
        tags = list(existing_tags or [])
        resolved_album = album.strip() if isinstance(album, str) and album.strip() else None
        resolved_mbid = _clean_mbid(mbid)
        artist_mbid = None
        search_query = f'{title} {artist}'.strip()

        # Check whether we need a MusicBrainz ID for URL resolution before hitting MB.
        preferred_url = (self.registryValue('urlBackend') or 'youtube').strip().lower()
        yt_api_key = (self.registryValue('youtubeApiKey') or '').strip()
        need_mb_url = (preferred_url == 'musicbrainz') or (not yt_api_key)

        if resolved_mbid and (need_mb_url or not tags or not resolved_album):
            lookup_url = (
                f'https://musicbrainz.org/ws/2/recording/'
                f'{urllib.parse.quote(resolved_mbid)}?inc=tags+genres+artists+releases&fmt=json'
            )
            data = self._mb_request(lookup_url)
            if isinstance(data, dict):
                if not resolved_album:
                    resolved_album = self._extract_mb_release(data)
                if not tags:
                    tags = self._extract_mb_tags(data.get('tags'), data.get('genres'))
                credits = data.get('artist-credit') or []
                if credits and isinstance(credits[0], dict):
                    artist_info = credits[0].get('artist') or {}
                    artist_mbid = _clean_mbid(artist_info.get('id'))
                    if not tags:
                        tags = self._extract_mb_tags(
                            artist_info.get('tags'),
                            artist_info.get('genres'),
                        )
            else:
                resolved_mbid = None

        if (need_mb_url and not resolved_mbid) or not tags or not resolved_album:
            esc_title = _escape_lucene(title)
            esc_artist = _escape_lucene(artist)
            queries = [
                f'recording:"{esc_title}" AND artist:"{esc_artist}"',
                f'recording:({esc_title}) AND artist:({esc_artist})',
            ]
            for q in queries:
                search_url = (
                    'https://musicbrainz.org/ws/2/recording/'
                    f'?query={urllib.parse.quote(q)}&limit=5&fmt=json'
                )
                data = self._mb_request(search_url)
                recordings = data.get('recordings', []) if isinstance(data, dict) else []
                if not recordings:
                    continue

                if not resolved_mbid:
                    resolved_mbid = _clean_mbid(recordings[0].get('id'))

                if not resolved_album:
                    for rec in recordings:
                        rel_title = self._extract_mb_release(rec)
                        if rel_title:
                            resolved_album = rel_title
                            break

                if not artist_mbid:
                    credits = recordings[0].get('artist-credit') or []
                    if credits and isinstance(credits[0], dict):
                        artist_mbid = _clean_mbid(
                            (credits[0].get('artist') or {}).get('id')
                        )

                if not tags:
                    for rec in recordings:
                        rec_tags = self._extract_mb_tags(
                            rec.get('tags'), rec.get('genres')
                        )
                        if rec_tags:
                            tags = rec_tags
                            if rec.get('id'):
                                resolved_mbid = _clean_mbid(rec['id']) or resolved_mbid
                            break
                break

        if (not tags or (need_mb_url and not resolved_mbid)) and artist and artist != 'Unknown Artist':
            if not artist_mbid:
                esc_artist = _escape_lucene(artist)
                artist_query = urllib.parse.quote(f'artist:"{esc_artist}"')
                artist_search = (
                    'https://musicbrainz.org/ws/2/artist/'
                    f'?query={artist_query}&limit=1&fmt=json'
                )
                adata = self._mb_request(artist_search)
                artists = adata.get('artists', []) if isinstance(adata, dict) else []
                if artists:
                    artist_mbid = _clean_mbid(artists[0].get('id'))
                    if not tags:
                        tags = self._extract_mb_tags(
                            artists[0].get('tags'), artists[0].get('genres')
                        )
            elif not tags:
                artist_lookup = (
                    f'https://musicbrainz.org/ws/2/artist/'
                    f'{urllib.parse.quote(artist_mbid)}?inc=tags+genres&fmt=json'
                )
                adata = self._mb_request(artist_lookup)
                if isinstance(adata, dict):
                    tags = self._extract_mb_tags(
                        adata.get('tags'), adata.get('genres')
                    )

        track_url = self._resolve_track_url(search_query, resolved_mbid, artist_mbid)
        return resolved_album, track_url, tags[:MAX_TAGS], resolved_mbid

    # ------------------------------------------------------------------
    # Last.fm & Libre.fm (pylast) Track / Profile Fetchers
    # ------------------------------------------------------------------

    def _extract_pylast_tags(self, entity):
        """Fetches up to MAX_TAGS lowercase tag names from a pylast Track or Artist."""
        if entity is None:
            return []
        try:
            top_tags = entity.get_top_tags(limit=MAX_TAGS)
        except Exception:
            return []
        tags = []
        for t in top_tags or []:
            item = getattr(t, 'item', None)
            name = getattr(item, 'name', None) if item else None
            if isinstance(name, str) and name.strip():
                tags.append(name.strip().lower())
        return tags[:MAX_TAGS]

    def _fetch_pylast_user_track_stats(self, net, username, artist, title):
        """Fetches user play count and loved/favorite status for a track via pylast."""
        plays = None
        loved = False
        if not artist or artist == 'Unknown Artist' or not title or title == 'Unknown Track':
            return plays, loved
        try:
            user_track = pylast.Track(artist, title, net, username=username)
            try:
                user_plays = user_track.get_userplaycount()
                if user_plays is not None:
                    plays = int(user_plays)
            except Exception:
                plays = None
            try:
                loved = bool(user_track.get_userloved())
            except Exception:
                loved = False
        except Exception:
            pass
        return plays, loved

    def _fetch_pylast_track(self, net, username):
        """Fetches current or most recent track metadata from Last.fm or Libre.fm."""
        user = net.get_user(username)
        track = user.get_now_playing()
        is_playing = track is not None
        album = None

        if track is None:
            recent = user.get_recent_tracks(limit=1)
            if not recent:
                return None
            played = recent[0]
            track = played.track
            raw_album = getattr(played, 'album', None)
            if isinstance(raw_album, str) and raw_album.strip():
                album = raw_album.strip()

        if not album and track is not None:
            try:
                album_obj = track.get_album()
                if album_obj is not None:
                    album_title = getattr(album_obj, 'title', None) or str(album_obj)
                    if isinstance(album_title, str) and album_title.strip():
                        album = album_title.strip()
            except Exception:
                album = None

        artist = track.artist.name if track and track.artist else 'Unknown Artist'
        title = track.title if track else 'Unknown Track'

        mbid = None
        try:
            mbid = _clean_mbid(track.get_mbid())
        except Exception:
            mbid = None

        tags = self._extract_pylast_tags(track)
        if not tags and getattr(track, 'artist', None):
            tags = self._extract_pylast_tags(track.artist)

        plays, loved = self._fetch_pylast_user_track_stats(net, username, artist, title)

        album, track_url, tags, _ = self._enrich_metadata(
            artist=artist,
            title=title,
            album=album,
            mbid=mbid,
            existing_tags=tags,
        )
        return {
            'is_playing': is_playing,
            'artist': artist,
            'title': title,
            'album': album,
            'tags': tags,
            'url': track_url,
            'plays': plays,
            'loved': loved,
        }

    # ------------------------------------------------------------------
    # ListenBrainz Track / Profile Fetchers
    # ------------------------------------------------------------------

    def _lb_api_get(self, path):
        """Performs a JSON GET request against the public ListenBrainz v1 API."""
        url = f'https://api.listenbrainz.org{path}'
        req = urllib.request.Request(
            url,
            headers={
                'User-Agent': MB_USER_AGENT,
                'Accept': 'application/json',
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 204:
                    return None
                raw = resp.read().decode('utf-8').strip()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ValueError('User not found on ListenBrainz.') from exc
            if exc.code == 204:
                return None
            return None
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError):
            return None

    def _extract_lb_metadata(self, listen_obj):
        """Extracts album, recording MBID/MSID, and tags from a pylistenbrainz Listen."""
        mbid = _clean_mbid(getattr(listen_obj, 'recording_mbid', None))
        msid = _clean_mbid(getattr(listen_obj, 'recording_msid', None))
        album = getattr(listen_obj, 'release_name', None)
        if not (isinstance(album, str) and album.strip()):
            album = None
        else:
            album = album.strip()
        tags = []

        additional = getattr(listen_obj, 'additional_info', None)
        if isinstance(additional, dict):
            if not mbid:
                mbid = _clean_mbid(additional.get('recording_mbid'))
            if not msid:
                msid = _clean_mbid(additional.get('recording_msid'))
            raw_tags = additional.get('tags')
            if isinstance(raw_tags, list):
                tags = [str(t).strip().lower() for t in raw_tags if str(t).strip()]

        track_meta = getattr(listen_obj, 'track_metadata', None)
        if isinstance(track_meta, dict):
            if not album and isinstance(track_meta.get('release_name'), str):
                album = track_meta['release_name'].strip() or None
            mapping = track_meta.get('mbid_mapping')
            if not mbid and isinstance(mapping, dict):
                mbid = _clean_mbid(mapping.get('recording_mbid'))
            add_info = track_meta.get('additional_info')
            if isinstance(add_info, dict):
                if not mbid:
                    mbid = _clean_mbid(add_info.get('recording_mbid'))
                if not msid:
                    msid = _clean_mbid(add_info.get('recording_msid'))
                if not tags and isinstance(add_info.get('tags'), list):
                    tags = [
                        str(t).strip().lower()
                        for t in add_info['tags']
                        if str(t).strip()
                    ]

        return album, mbid, msid, tags[:MAX_TAGS]

    def _fetch_lb_feedback(self, username, recording_mbid=None, recording_msid=None):
        """Checks ListenBrainz feedback API (score == 1 means loved/favorite)."""
        if not recording_mbid and not recording_msid:
            return False
        encoded_user = urllib.parse.quote(username)
        params = []
        if recording_mbid:
            params.append(f'recording_mbids={urllib.parse.quote(recording_mbid)}')
        if recording_msid:
            params.append(f'recording_msids={urllib.parse.quote(recording_msid)}')
        query_str = '&'.join(params)
        data = self._lb_api_get(
            f'/1/feedback/user/{encoded_user}/get-feedback-for-recordings?{query_str}'
        )
        if not isinstance(data, dict):
            return False
        feedback_list = data.get('feedback')
        if not isinstance(feedback_list, list):
            feedback_list = (data.get('payload') or {}).get('feedback')
        if isinstance(feedback_list, list):
            for entry in feedback_list:
                if isinstance(entry, dict) and entry.get('score') == 1:
                    return True
        return False

    def _fetch_lb_track_plays(self, username, artist, title, recording_mbid=None):
        """Gets user listen count for a track on ListenBrainz via stats or recent listens."""
        encoded_user = urllib.parse.quote(username)
        target_artist = (artist or '').strip().casefold()
        target_title = (title or '').strip().casefold()

        # 1. Check user's top recording stats for an exact listen_count match.
        for rng in ('all_time', 'year'):
            data = self._lb_api_get(
                f'/1/stats/user/{encoded_user}/recordings?range={rng}&count=100'
            )
            if isinstance(data, dict):
                payload = data.get('payload') or {}
                recordings = payload.get('recordings')
                if not isinstance(recordings, list):
                    recordings = payload.get('data')
                if isinstance(recordings, list):
                    for rec in recordings:
                        if not isinstance(rec, dict):
                            continue
                        rec_mbid = _clean_mbid(rec.get('recording_mbid'))
                        rec_title = (rec.get('track_name') or '').strip().casefold()
                        rec_artist = (rec.get('artist_name') or '').strip().casefold()
                        count = rec.get('listen_count')
                        if isinstance(count, int):
                            if recording_mbid and rec_mbid == recording_mbid:
                                return count
                            if rec_title == target_title and rec_artist == target_artist:
                                return count
                    if recordings:
                        break

        # 2. Fallback: tally matching tracks in user's recent listens.
        recent_data = self._lb_api_get(f'/1/user/{encoded_user}/listens?count=100')
        if isinstance(recent_data, dict):
            listens = (recent_data.get('payload') or {}).get('listens')
            if isinstance(listens, list):
                matches = 0
                for item in listens:
                    if not isinstance(item, dict):
                        continue
                    meta = item.get('track_metadata') or {}
                    l_title = (meta.get('track_name') or '').strip().casefold()
                    l_artist = (meta.get('artist_name') or '').strip().casefold()
                    mapping = meta.get('mbid_mapping') or {}
                    l_mbid = _clean_mbid(mapping.get('recording_mbid'))
                    if recording_mbid and l_mbid == recording_mbid:
                        matches += 1
                    elif l_title == target_title and l_artist == target_artist:
                        matches += 1
                if matches > 0:
                    return matches

        return None

    def _fetch_listenbrainz(self, username):
        """Fetches current or most recent track metadata from ListenBrainz."""
        client = pylistenbrainz.ListenBrainz()
        listen_obj = client.get_playing_now(username=username)
        is_playing = bool(listen_obj and getattr(listen_obj, 'track_name', None))

        if not is_playing:
            listens = client.get_listens(username=username, count=1)
            if not listens:
                return None
            listen_obj = listens[0]

        artist = getattr(listen_obj, 'artist_name', None) or 'Unknown Artist'
        title = getattr(listen_obj, 'track_name', None) or 'Unknown Track'
        album, mbid, msid, tags = self._extract_lb_metadata(listen_obj)

        album, track_url, tags, resolved_mbid = self._enrich_metadata(
            artist=artist,
            title=title,
            album=album,
            mbid=mbid,
            existing_tags=tags,
        )

        effective_mbid = mbid or resolved_mbid
        loved = self._fetch_lb_feedback(
            username, recording_mbid=effective_mbid, recording_msid=msid
        )
        plays = self._fetch_lb_track_plays(
            username, artist, title, recording_mbid=effective_mbid
        )
        if is_playing and isinstance(plays, int):
            plays += 1

        return {
            'is_playing': is_playing,
            'artist': artist,
            'title': title,
            'album': album,
            'tags': tags,
            'url': track_url,
            'plays': plays,
            'loved': loved,
        }

    # ------------------------------------------------------------------
    # Profile Statistics Helpers
    # ------------------------------------------------------------------

    def _month_start_timestamp(self):
        """Returns the Unix timestamp for the 1st of the current UTC month."""
        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return int(month_start.timestamp())

    def _fetch_pylast_profile(self, net, username, limit=5):
        """Fetches lifetime/monthly play counts and top artists via pylast."""
        user = net.get_user(username)

        total_listens = None
        try:
            total_listens = int(user.get_playcount())
        except Exception:
            total_listens = None

        month_artists = []
        try:
            top_month = user.get_top_artists(period=pylast.PERIOD_1MONTH, limit=limit)
            for entry in top_month or []:
                name = getattr(getattr(entry, 'item', None), 'name', None)
                weight = getattr(entry, 'weight', None)
                if name:
                    month_artists.append((name, int(weight) if weight else None))
        except Exception:
            month_artists = []

        alltime_artists = []
        try:
            top_all = user.get_top_artists(period=pylast.PERIOD_OVERALL, limit=limit)
            for entry in top_all or []:
                name = getattr(getattr(entry, 'item', None), 'name', None)
                weight = getattr(entry, 'weight', None)
                if name:
                    alltime_artists.append((name, int(weight) if weight else None))
        except Exception:
            alltime_artists = []

        month_listens = None
        try:
            since_ts = self._month_start_timestamp()
            recent_month = user.get_recent_tracks(time_from=since_ts, limit=1000)
            if recent_month is not None:
                month_listens = len(recent_month)
        except Exception:
            month_listens = None

        if (
            total_listens is None
            and month_listens is None
            and not month_artists
            and not alltime_artists
        ):
            return None

        return {
            'total_listens': total_listens,
            'month_listens': month_listens,
            'month_artists': month_artists,
            'alltime_artists': alltime_artists,
        }

    def _parse_lb_artists(self, data, limit=5):
        """Parses (artist_name, listen_count) tuples from ListenBrainz stats payloads."""
        if not isinstance(data, dict):
            return []
        payload = data.get('payload') or {}
        raw_list = payload.get('artists')
        if not isinstance(raw_list, list):
            raw_list = payload.get('data')
        if not isinstance(raw_list, list):
            return []

        artists = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            name = item.get('artist_name') or item.get('name')
            count = item.get('listen_count') or item.get('count')
            if isinstance(name, str) and name.strip():
                artists.append((name.strip(), int(count) if isinstance(count, int) else None))
            if len(artists) >= limit:
                break
        return artists

    def _tally_lb_recent_artists(self, encoded_user, min_ts=None, limit=5):
        """Tallies top artists directly from recent listens when stats charts aren't ready."""
        query = f'/1/user/{encoded_user}/listens?count=100'
        if min_ts is not None:
            query += f'&min_ts={min_ts}'
        data = self._lb_api_get(query)
        if not isinstance(data, dict):
            return []
        listens = (data.get('payload') or {}).get('listens')
        if not isinstance(listens, list) or not listens:
            return []

        counts = {}
        for item in listens:
            if not isinstance(item, dict):
                continue
            meta = item.get('track_metadata') or {}
            artist = meta.get('artist_name')
            if isinstance(artist, str) and artist.strip():
                clean = artist.strip()
                counts[clean] = counts.get(clean, 0) + 1

        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        return ranked[:limit]

    def _fetch_listenbrainz_profile(self, username, limit=5):
        """Fetches lifetime/monthly listen counts and top artists from ListenBrainz."""
        encoded_user = urllib.parse.quote(username)
        since_ts = self._month_start_timestamp()

        total_listens = None
        count_data = self._lb_api_get(f'/1/user/{encoded_user}/listen-count')
        if isinstance(count_data, dict):
            payload = count_data.get('payload') or {}
            if isinstance(payload.get('count'), int):
                total_listens = payload['count']

        month_listens = None
        for act_range in ('this_month', 'month'):
            act_data = self._lb_api_get(
                f'/1/stats/user/{encoded_user}/listening-activity?range={act_range}'
            )
            if isinstance(act_data, dict):
                activity = (act_data.get('payload') or {}).get('listening_activity')
                if isinstance(activity, list) and activity:
                    if act_range == 'this_month':
                        month_listens = sum(
                            item.get('listen_count', 0)
                            for item in activity
                            if isinstance(item, dict)
                        )
                    break

        if month_listens is None:
            listens_data = self._lb_api_get(
                f'/1/user/{encoded_user}/listens?min_ts={since_ts}&count=1000'
            )
            if isinstance(listens_data, dict):
                raw_listens = (listens_data.get('payload') or {}).get('listens')
                if isinstance(raw_listens, list):
                    month_listens = len(raw_listens)

        month_artists = []
        for rng in ('this_month', 'month'):
            month_art_data = self._lb_api_get(
                f'/1/stats/user/{encoded_user}/artists?range={rng}&count={limit}'
            )
            month_artists = self._parse_lb_artists(month_art_data, limit=limit)
            if month_artists:
                break
        if not month_artists:
            month_artists = self._tally_lb_recent_artists(
                encoded_user, min_ts=since_ts, limit=limit
            )

        alltime_artists = []
        for rng in ('all_time', 'year'):
            all_art_data = self._lb_api_get(
                f'/1/stats/user/{encoded_user}/artists?range={rng}&count={limit}'
            )
            alltime_artists = self._parse_lb_artists(all_art_data, limit=limit)
            if alltime_artists:
                break
        if not alltime_artists:
            alltime_artists = self._tally_lb_recent_artists(
                encoded_user, min_ts=None, limit=limit
            )

        if (
            total_listens is None
            and month_listens is None
            and not month_artists
            and not alltime_artists
        ):
            return None

        return {
            'total_listens': total_listens,
            'month_listens': month_listens,
            'month_artists': month_artists,
            'alltime_artists': alltime_artists,
        }

    # ------------------------------------------------------------------
    # Taste Comparison Helpers
    # ------------------------------------------------------------------

    def _get_artist_weights(self, backend, username, limit=50):
        """Builds a log-weighted artist vector {casefold_name: {'name', 'weight'}}."""
        raw_artists = []

        if backend in ('libre', 'lastfm'):
            net = (
                self._get_libre_network()
                if backend == 'libre'
                else self._get_lastfm_network()
            )
            user = net.get_user(username)
            try:
                top = user.get_top_artists(period=pylast.PERIOD_OVERALL, limit=limit)
                for entry in top or []:
                    name = getattr(getattr(entry, 'item', None), 'name', None)
                    weight = getattr(entry, 'weight', None)
                    if name:
                        raw_artists.append(
                            (name.strip(), int(weight) if weight else None)
                        )
            except Exception:
                raw_artists = []

            if not raw_artists:
                try:
                    recent = user.get_recent_tracks(limit=200)
                    counts = {}
                    for played in recent or []:
                        artist_obj = getattr(played.track, 'artist', None)
                        name = getattr(artist_obj, 'name', None)
                        if name:
                            counts[name.strip()] = counts.get(name.strip(), 0) + 1
                    raw_artists = sorted(
                        counts.items(), key=lambda kv: kv[1], reverse=True
                    )[:limit]
                except Exception:
                    raw_artists = []
        else:
            encoded_user = urllib.parse.quote(username)
            for rng in ('all_time', 'year', 'month'):
                data = self._lb_api_get(
                    f'/1/stats/user/{encoded_user}/artists?range={rng}&count={limit}'
                )
                raw_artists = self._parse_lb_artists(data, limit=limit)
                if raw_artists:
                    break
            if not raw_artists:
                raw_artists = self._tally_lb_recent_artists(
                    encoded_user, min_ts=None, limit=limit
                )

        if not raw_artists:
            return {}

        weights = {}
        total_items = len(raw_artists)
        for idx, (name, count) in enumerate(raw_artists):
            key = name.casefold()
            if isinstance(count, int) and count > 0:
                score = math.log1p(count)
            else:
                score = float(total_items - idx)
            if key in weights:
                weights[key]['weight'] += score
            else:
                weights[key] = {'name': name, 'weight': score}
        return weights

    def _fetch_lb_native_similarity(self, user1, user2):
        """Queries ListenBrainz's built-in user-to-user similarity score (0-100%)."""
        u1 = urllib.parse.quote(user1)
        u2 = urllib.parse.quote(user2)
        data = self._lb_api_get(f'/1/user/{u1}/similar-to/{u2}')
        if not isinstance(data, dict):
            return None
        payload = data.get('payload') if isinstance(data.get('payload'), dict) else data
        sim = payload.get('similarity')
        if isinstance(sim, (int, float)):
            return max(0.0, min(100.0, float(sim) * 100.0))
        return None

    def _compatibility_label(self, pct):
        """Maps a numeric compatibility percentage to a Last.fm-style tier label."""
        if pct >= 60.0:
            return 'Super'
        if pct >= 40.0:
            return 'Very High'
        if pct >= 25.0:
            return 'High'
        if pct >= 10.0:
            return 'Medium'
        if pct > 0.0:
            return 'Low'
        return 'None'

    def _compute_comparison(self, user1, backend1, user2, backend2, shared_limit=6):
        """Computes compatibility percentage, tier label, and top shared artists."""
        weights1 = self._get_artist_weights(backend1, user1, limit=50)
        weights2 = self._get_artist_weights(backend2, user2, limit=50)

        if not weights1:
            raise ValueError(f'No artist history found for {user1} on {backend1}.')
        if not weights2:
            raise ValueError(f'No artist history found for {user2} on {backend2}.')

        shared_keys = set(weights1.keys()) & set(weights2.keys())
        shared_ranked = sorted(
            shared_keys,
            key=lambda k: math.sqrt(weights1[k]['weight'] * weights2[k]['weight']),
            reverse=True,
        )
        shared_names = [weights1[k]['name'] for k in shared_ranked[:shared_limit]]

        pct = None
        if backend1 == 'listenbrainz' and backend2 == 'listenbrainz':
            pct = self._fetch_lb_native_similarity(user1, user2)

        if pct is None:
            dot = sum(weights1[k]['weight'] * weights2[k]['weight'] for k in shared_keys)
            norm1 = math.sqrt(sum(v['weight'] ** 2 for v in weights1.values()))
            norm2 = math.sqrt(sum(v['weight'] ** 2 for v in weights2.values()))
            if norm1 > 0 and norm2 > 0:
                pct = (dot / (norm1 * norm2)) * 100.0
            else:
                pct = 0.0

        pct = round(max(0.0, min(100.0, pct)), 1)
        return {
            'pct': pct,
            'rating': self._compatibility_label(pct),
            'shared': shared_names,
            'shared_total': len(shared_keys),
        }

    # ------------------------------------------------------------------
    # IRC Output Formatting
    # ------------------------------------------------------------------

    def _format_reply(self, target_user, backend, info):
        """Formats the IRC reply string for the `np` command."""
        symbol = random.choice(MUSIC_SYMBOLS)
        user_fmt = ircutils.bold(target_user)
        backend_fmt = ircutils.italic(backend)
        status = 'is now playing' if info['is_playing'] else 'last played'
        title_fmt = ircutils.bold(info['title'])
        artist_fmt = ircutils.bold(info['artist'])

        parts = [
            f'{symbol} {user_fmt} ({backend_fmt}) {status}: {title_fmt} by {artist_fmt}'
        ]
        if info.get('album'):
            parts.append(f"from the album {ircutils.italic(info['album'])}")
        if info.get('loved'):
            parts.append('♥')
        if isinstance(info.get('plays'), int) and info['plays'] > 0:
            parts.append(f"(Plays: {info['plays']:,})")
        if info.get('tags'):
            tag_str = ', '.join(ircutils.italic(t) for t in info['tags'])
            parts.append(f'(Tags: {tag_str})')
        if info.get('url'):
            parts.append(info['url'])

        return ' '.join(parts)

    def _format_artist_list(self, artists):
        """Formats a list of (artist_name, count) pairs for IRC display."""
        formatted = []
        for name, count in artists:
            bold_name = ircutils.bold(name)
            if isinstance(count, int) and count > 0:
                formatted.append(f'{bold_name} ({count:,})')
            else:
                formatted.append(bold_name)
        return ', '.join(formatted)

    def _format_profile_reply(self, target_user, backend, stats):
        """Formats the IRC reply string for the `profile` command."""
        symbol = random.choice(MUSIC_SYMBOLS)
        user_fmt = ircutils.bold(target_user)
        backend_fmt = ircutils.italic(backend)
        month_name = calendar.month_name[datetime.now(timezone.utc).month]

        sections = [f'{symbol} {user_fmt} ({backend_fmt}) profile:']

        count_bits = []
        if stats.get('total_listens') is not None:
            total_str = ircutils.bold(f"{stats['total_listens']:,}")
            count_bits.append(f'{total_str} total listens')
        if stats.get('month_listens') is not None:
            month_val = stats['month_listens']
            suffix = '+' if month_val >= 1000 else ''
            month_str = ircutils.bold(f'{month_val:,}{suffix}')
            count_bits.append(f'{month_str} in {month_name}')
        if count_bits:
            sections.append(' • '.join(count_bits))

        if stats.get('month_artists'):
            month_label = ircutils.italic(f'Top {month_name} artists')
            month_list = self._format_artist_list(stats['month_artists'])
            sections.append(f'{month_label}: {month_list}')

        if stats.get('alltime_artists'):
            alltime_label = ircutils.italic('All-time favorites')
            alltime_list = self._format_artist_list(stats['alltime_artists'])
            sections.append(f'{alltime_label}: {alltime_list}')

        return ' | '.join(sections)

    # ------------------------------------------------------------------
    # IRC Commands
    # ------------------------------------------------------------------

    @commands.wrap([
        commands.getopts({
            'backend': ('something',),
        }),
        commands.optional('something'),
    ])
    def setuser(self, irc, msg, args, optlist, username):
        """[--backend <libre|listenbrainz|lastfm>] [<[backend:]username>]

        Shows your current saved scrobble user/backend when called with no arguments,
        or updates your preferred backend and/or username.
        """
        opts = dict(optlist)
        opt_backend = opts.get('backend')
        if opt_backend is not None and opt_backend.lower() not in VALID_BACKENDS:
            irc.error(
                "Backend must be 'libre', 'listenbrainz', or 'lastfm'.",
                Raise=True,
            )

        prefix_backend, parsed_username = self._parse_backend_prefix(username)
        chosen_backend = (opt_backend.lower() if opt_backend else None) or prefix_backend

        key = self._user_key(irc, msg)
        with self._lock:
            current = dict(self._prefs.get(key, {}))

            if not chosen_backend and parsed_username is None:
                usage = 'Usage: setuser [--backend <libre|listenbrainz|lastfm>] <[backend:]username>'
                if current.get('username'):
                    saved_user = ircutils.bold(current['username'])
                    saved_backend = ircutils.italic(
                        current.get('backend') or self.registryValue('defaultBackend').lower()
                    )
                    irc.reply(
                        f'Current setting: {saved_user} ({saved_backend}) ({usage})'
                    )
                else:
                    irc.reply(
                        f'No scrobble user is currently set for you. ({usage})'
                    )
                return

            if chosen_backend:
                current['backend'] = chosen_backend
            if parsed_username is not None:
                current['username'] = parsed_username
            if not current.get('username'):
                irc.error(
                    'Please provide a username or set one first.',
                    Raise=True,
                )
            if not current.get('backend'):
                current['backend'] = self.registryValue('defaultBackend').lower()
            self._prefs[key] = current
            self._save_prefs()
        irc.replySuccess()

    @commands.wrap([
        commands.getopts({
            'backend': ('something',),
        }),
        commands.optional('something'),
    ])
    def np(self, irc, msg, args, optlist, username):
        """[--backend <libre|listenbrainz|lastfm>] [<[backend:]username>]

        Displays the current or most recent track with album, plays, favorite status,
        tags, and a track URL (YouTube Music by default, with MusicBrainz/MusicLink fallback).
        """
        opts = dict(optlist)
        opt_backend = opts.get('backend')
        if opt_backend is not None and opt_backend.lower() not in VALID_BACKENDS:
            irc.error(
                "Backend must be 'libre', 'listenbrainz', or 'lastfm'.",
                Raise=True,
            )

        default_backend = self.registryValue('defaultBackend').lower()
        key = self._user_key(irc, msg)
        with self._lock:
            saved = dict(self._prefs.get(key, {}))

        if username is None:
            target_user = saved.get('username')
            if not target_user:
                irc.error(
                    'No username specified and no saved preference found; '
                    'use "setuser <[backend:]username>".',
                    Raise=True,
                )
            backend = (
                opt_backend.lower()
                if opt_backend
                else (saved.get('backend') or default_backend).lower()
            )
        else:
            target_user, resolved_backend = self._resolve_target(
                irc, username, default_backend
            )
            backend = (opt_backend.lower() if opt_backend else resolved_backend).lower()

        try:
            if backend == 'libre':
                info = self._fetch_pylast_track(self._get_libre_network(), target_user)
            elif backend == 'lastfm':
                info = self._fetch_pylast_track(self._get_lastfm_network(), target_user)
            else:
                info = self._fetch_listenbrainz(target_user)
        except Exception as exc:
            irc.error(f'Error querying {backend} for {target_user}: {exc}', Raise=True)

        if info is None:
            irc.reply(f'No listens found for {target_user} on {backend}.')
            return

        irc.reply(self._format_reply(target_user, backend, info))

    @commands.wrap([
        commands.getopts({
            'backend': ('something',),
        }),
        commands.optional('something'),
    ])
    def profile(self, irc, msg, args, optlist, username):
        """[--backend <libre|listenbrainz|lastfm>] [<[backend:]username>]

        Displays total listens, monthly listens, top artists of the month, and
        all-time favorite artists for your saved user, an IRC nick, or <[backend:]username>.
        """
        opts = dict(optlist)
        opt_backend = opts.get('backend')
        if opt_backend is not None and opt_backend.lower() not in VALID_BACKENDS:
            irc.error(
                "Backend must be 'libre', 'listenbrainz', or 'lastfm'.",
                Raise=True,
            )

        default_backend = self.registryValue('defaultBackend').lower()
        key = self._user_key(irc, msg)
        with self._lock:
            saved = dict(self._prefs.get(key, {}))

        if username is None:
            target_user = saved.get('username')
            if not target_user:
                irc.error(
                    'No username specified and no saved preference found; '
                    'use "setuser <[backend:]username>".',
                    Raise=True,
                )
            backend = (
                opt_backend.lower()
                if opt_backend
                else (saved.get('backend') or default_backend).lower()
            )
        else:
            target_user, resolved_backend = self._resolve_target(
                irc, username, default_backend
            )
            backend = (opt_backend.lower() if opt_backend else resolved_backend).lower()

        try:
            if backend == 'libre':
                stats = self._fetch_pylast_profile(self._get_libre_network(), target_user)
            elif backend == 'lastfm':
                stats = self._fetch_pylast_profile(self._get_lastfm_network(), target_user)
            else:
                stats = self._fetch_listenbrainz_profile(target_user)
        except Exception as exc:
            irc.error(f'Error querying {backend} profile for {target_user}: {exc}', Raise=True)

        if stats is None:
            irc.reply(f'No profile stats found for {target_user} on {backend}.')
            return

        irc.reply(self._format_profile_reply(target_user, backend, stats))

    @commands.wrap([
        commands.getopts({
            'me': ('something',),
            'them': ('something',),
            'backend': ('something',),
        }),
        'something',
        commands.optional('something'),
    ])
    def compare(self, irc, msg, args, optlist, user1_arg, user2_arg):
        """[--me <backend>] [--them <backend>] <[backend:]user1> [<[backend:]user2>]

        Compares music compatibility and shared favorite artists between two users.
        Backends can be 'libre', 'listenbrainz', or 'lastfm', set via --me/--them
        or prefixed directly onto a username (e.g. 'lastfm:alice').
        """
        opts = dict(optlist)
        me_opt = opts.get('me')
        them_opt = opts.get('them')
        shared_opt = opts.get('backend')

        for val in (me_opt, them_opt, shared_opt):
            if val is not None and val.lower() not in VALID_BACKENDS:
                irc.error(
                    "Backend must be 'libre', 'listenbrainz', or 'lastfm'.",
                    Raise=True,
                )

        default_backend = self.registryValue('defaultBackend').lower()
        key = self._user_key(irc, msg)
        with self._lock:
            caller_saved = dict(self._prefs.get(key, {}))

        if user2_arg is None:
            if not caller_saved.get('username'):
                irc.error(
                    'Provide two users ("compare <user1> <user2>") or save your own '
                    'username first with "setuser".',
                    Raise=True,
                )
            u1 = caller_saved['username']
            b1 = (
                me_opt
                or shared_opt
                or caller_saved.get('backend')
                or default_backend
            ).lower()

            u2, resolved_b2 = self._resolve_target(irc, user1_arg, default_backend)
            b2 = (them_opt or shared_opt or resolved_b2).lower()
        else:
            u1, resolved_b1 = self._resolve_target(irc, user1_arg, default_backend)
            b1 = (me_opt or shared_opt or resolved_b1).lower()

            u2, resolved_b2 = self._resolve_target(irc, user2_arg, default_backend)
            b2 = (them_opt or shared_opt or resolved_b2).lower()

        try:
            comp = self._compute_comparison(u1, b1, u2, b2)
        except Exception as exc:
            irc.error(f'Error comparing {u1} and {u2}: {exc}', Raise=True)

        symbol = random.choice(MUSIC_SYMBOLS)
        u1_fmt = f'{ircutils.bold(u1)} ({ircutils.italic(b1)})'
        u2_fmt = f'{ircutils.bold(u2)} ({ircutils.italic(b2)})'
        rating_fmt = ircutils.bold(f"{comp['rating']} ({comp['pct']}%)")

        parts = [
            f'{symbol} Music compatibility between {u1_fmt} and {u2_fmt}: {rating_fmt}'
        ]
        if comp['shared']:
            shared_fmt = ', '.join(ircutils.bold(a) for a in comp['shared'])
            extra = (
                f" (+{comp['shared_total'] - len(comp['shared'])} more)"
                if comp['shared_total'] > len(comp['shared'])
                else ''
            )
            parts.append(f'Shared favorites: {shared_fmt}{extra}')
        else:
            parts.append('No shared top artists found.')

        irc.reply(' | '.join(parts))


Class = NowPlaying

# vim:set shiftwidth=4 softtabstop=4 expandtab textwidth=79:
