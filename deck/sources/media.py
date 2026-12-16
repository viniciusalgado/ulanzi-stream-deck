"""Music: what's playing (any app, Spotify preferred), transport keys, and playlist shortcuts.

Interface:
    media = Media(playlists=["spotify:playlist:..."], spotify=SpotifyApi.load() or None,
                  played=PlayedPlaylists() or None)   # optional, for tests: cli= (a SpotifyCli), launcher=
    state = media.poll()                 # MediaState from Windows' media session (title, artist, cover, playing)
    media.toggle() / next() / prev()
    media.play_playlist(uri)             # starts it with Spotify's own command-line tool (see spotify_cli)
    media.playlist(uri) -> Playlist      # title + cover, from Spotify's public oEmbed, cached on disk
    media.shelf() -> (Playlist, ...)     # with `played`: what you've played, newest first, then `playlists`;
                                         # else just `playlists`

Now-playing needs no account: it reads the Windows media session that Spotify (and browsers) publish.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass

from .. import winutil
from ..paths import CACHE_DIR
from .spotify_cli import SpotifyCli

log = logging.getLogger(__name__)
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PLAYING = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING
WINRT_TIMEOUT_S = 3.0  # a media-session call (poll, play / pause) that takes longer is abandoned
RETRY_S = 3600.0  # a playlist Spotify couldn't describe (deleted, private, offline) is asked about again after this


@dataclass(frozen=True)
class MediaState:
    available: bool = False
    playing: bool = False
    title: str = ""
    artist: str = ""
    art: bytes | None = None
    app: str = ""


@dataclass(frozen=True)
class Playlist:
    uri: str
    title: str
    cover: bytes | None


class Media:
    def __init__(self, playlists: list[str], spotify=None, played=None, *, cli=None, launcher=None,
                 timeout: float = WINRT_TIMEOUT_S):
        self.playlists = playlists
        self._timeout = timeout
        self.spotify = spotify
        self.played = played
        self.cli = cli or SpotifyCli()
        self._launch = launcher or winutil.launch
        self._art_key = None
        self._art = None
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._playlists: dict[str, Playlist] = {}
        self._failed: dict[str, float] = {}
        self._pending: set[str] = set()
        self._pool = ThreadPoolExecutor(6, thread_name_prefix="playlist")

    # ----- now playing -----

    def _call(self, coro):
        """Run one WinRT conversation on our loop, given up after WINRT_TIMEOUT_S. A WinRT call that never answers
        (seen when Spotify changed or closed its session mid-call) otherwise holds the lock forever: now-playing
        freezes and every play / pause press queues behind it."""
        with self._lock:
            return self._loop.run_until_complete(asyncio.wait_for(coro, self._timeout))

    def poll(self) -> MediaState:
        try:
            return self._call(self._poll())
        except TimeoutError:
            log.info("media poll: Windows' media session didn't answer within %.0f s", self._timeout)
            return MediaState()
        except Exception as e:
            log.debug("media poll failed: %s", e)
            return MediaState()

    async def _session(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
        mgr = await Manager.request_async()
        sessions = list(mgr.get_sessions())
        spotify = [s for s in sessions if "spotify" in (s.source_app_user_model_id or "").lower()]
        if spotify:
            return spotify[0]
        return mgr.get_current_session() or (sessions[0] if sessions else None)

    async def _poll(self) -> MediaState:
        s = await self._session()
        if s is None:
            return MediaState()
        props = await s.try_get_media_properties_async()
        playing = s.get_playback_info().playback_status == PLAYING
        key = (props.title, props.artist)
        if key != self._art_key:
            self._art_key, self._art = key, await self._read_thumbnail(props.thumbnail)
        return MediaState(True, playing, props.title or "", props.artist or "", self._art,
                          s.source_app_user_model_id or "")

    @staticmethod
    async def _read_thumbnail(ref) -> bytes | None:
        if ref is None:
            return None
        try:
            from winrt.windows.storage.streams import Buffer, DataReader, InputStreamOptions
            stream = await ref.open_read_async()
            buf = Buffer(stream.size)
            await stream.read_async(buf, stream.size, InputStreamOptions.READ_AHEAD)
            data = bytearray(buf.length)
            DataReader.from_buffer(buf).read_bytes(data)
            return bytes(data)
        except Exception as e:
            log.debug("thumbnail read failed: %s", e)
            return None

    def _transport(self, method: str, fallback_key: str) -> None:
        async def go():
            s = await self._session()
            return bool(s) and await getattr(s, method)()
        try:
            if self._call(go()):
                return
        except TimeoutError:
            log.info("%s: Windows' media session didn't answer within %.0f s; sending the media key",
                     method, self._timeout)
        except Exception as e:
            log.debug("%s failed: %s", method, e)
        winutil.media_key(fallback_key)   # no session yet (e.g. Spotify just opened): the media key still works

    def toggle(self) -> None:
        self._transport("try_toggle_play_pause_async", "media_play_pause")

    def next(self) -> None:
        self._transport("try_skip_next_async", "media_next")

    def prev(self) -> None:
        self._transport("try_skip_previous_async", "media_prev")

    # ----- playlists -----

    def play_playlist(self, uri: str) -> None:
        """Start a playlist; raises if it didn't start. Spotify's own command-line tool does it (spotify_cli). Where
        the app doesn't have the tool: the Web API if logged in, else this only opens the playlist."""
        if self.cli.installed:
            self.cli.play(uri)
        elif not self._play_with_web_api(uri):
            self._launch(uri)
            raise RuntimeError("opened the playlist, but this Spotify can't be told to play it (no spotify_cli.exe; "
                               "update the Spotify app): press Play there")
        if self.played is not None:
            self.played.started(uri)      # first on the shelf right away

    def _play_with_web_api(self, uri: str) -> bool:
        if self.spotify is None:
            return False
        try:
            self.spotify.play_context(uri)
            return True
        except Exception as e:
            log.warning("Spotify Web API play failed (%s); opening the playlist instead", e)
            return False

    def shelf(self, budget: float = 8.0) -> tuple[Playlist, ...]:
        """The playlists keys can offer. With `played`: every one you've played in Spotify, newest first, then the
        configured ones not among them. Played ones are looked up in parallel for up to `budget` seconds; those
        not back yet show on a later call, and those Spotify can't describe are left out."""
        if self.played is None:
            return tuple(self.playlist(uri) for uri in self.playlists)
        try:
            played = self.played.recent()
        except Exception as e:
            log.info("couldn't read Spotify's play history: %s", e)
            played = []
        now = time.time()
        todo = [u for u in played if u not in self._playlists and u not in self._pending
                and now - self._failed.get(u, -RETRY_S) >= RETRY_S]
        if todo:
            self._pending.update(todo)

            def look(uri):
                try:
                    if self._lookup(uri) is None:
                        self._failed[uri] = time.time()
                finally:
                    self._pending.discard(uri)
            wait([self._pool.submit(look, u) for u in todo], timeout=budget)
        out = [self._playlists[u] for u in played if u in self._playlists]
        shown = {p.uri for p in out}
        return tuple(out + [self.playlist(u) for u in self.playlists if u not in shown])

    def playlist(self, uri: str) -> Playlist:
        """Title and cover for a playlist; cached on disk after the first lookup."""
        return self._playlists.get(uri) or self._lookup(uri) or Playlist(uri, _short(uri), None)

    def _lookup(self, uri: str) -> Playlist | None:
        """Title and cover from the disk cache or Spotify's oEmbed; None when Spotify couldn't say (not cached)."""
        if uri in self._playlists:
            return self._playlists[uri]
        cache = CACHE_DIR / "playlists"
        name = hashlib.sha1(uri.encode()).hexdigest()[:16]
        meta_file, cover_file = cache / f"{name}.json", cache / f"{name}.img"
        title, cover = None, None
        if meta_file.is_file():
            title = json.loads(meta_file.read_text(encoding="utf-8")).get("title")
            cover = cover_file.read_bytes() if cover_file.is_file() else None
        else:
            try:
                url = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(uri, safe="")
                with _opener.open(url, timeout=6) as r:
                    meta = json.load(r)
                title = meta.get("title")
                if meta.get("thumbnail_url"):
                    with _opener.open(meta["thumbnail_url"], timeout=6) as r:
                        cover = r.read()
                cache.mkdir(parents=True, exist_ok=True)
                meta_file.write_text(json.dumps({"title": title}), encoding="utf-8")
                if cover:
                    cover_file.write_bytes(cover)
            except Exception as e:
                gone = isinstance(e, urllib.error.HTTPError) and e.code == 404   # deleted or private: expected
                log.log(logging.DEBUG if gone else logging.INFO, "playlist lookup failed for %s: %s", uri, e)
                return None   # not cached: try again next time
        pl = Playlist(uri, title or _short(uri), cover)
        self._playlists[uri] = pl
        return pl


def _short(uri: str) -> str:
    m = re.search(r"playlist[:/]([A-Za-z0-9]+)", uri)
    return f"Playlist {m.group(1)[:5]}" if m else "Playlist"
