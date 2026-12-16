"""Start Spotify playlists with Spotify's own command-line tool, `spotify_cli.exe`.

Interface:
    cli = SpotifyCli()           # optional, for tests: run=, launcher=, sleep=, clock=
    cli.installed                # is the tool on this PC?
    cli.play(uri)                # returns once the playlist is playing; raises SpotifyCliError if it can't
    cli.now_playing() -> Playing(track, context, playing)

The tool comes with the Spotify app (seen in the Store app, 1.313) and talks to the running app: no account setup,
no API key, and no window is touched. It opens nothing by itself, so `play` starts Spotify first when it's closed.

Its `play` says "success" even when nothing happens (an unknown playlist; tested 2026-12-16), so `play` here checks
`now-playing`, which names the playlist the music comes from. Two playlists with the same name look alike there.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from .. import winutil

log = logging.getLogger(__name__)
EXE = "spotify_cli.exe"
CALL_TIMEOUT_S = 10.0    # one call takes ~0.3 s
OPEN_TIMEOUT_S = 30.0    # for a closed Spotify to open and sign in
START_TIMEOUT_S = 5.0    # for the playlist to be playing after `play`


class SpotifyCliError(RuntimeError):
    pass


@dataclass(frozen=True)
class Playing:
    track: str = ""      # spotify:track:...
    context: str = ""    # name of the playlist (or album, ...) it plays from
    playing: bool = False


def find_exe() -> str | None:
    """Looked up on every use, so the deck notices when Spotify is installed or updated."""
    return shutil.which(EXE) or shutil.which(os.path.expandvars(rf"%LOCALAPPDATA%\Microsoft\WindowsApps\{EXE}"))


def _run(args: list[str]) -> tuple[int, str, str]:
    exe = find_exe()
    if exe is None:
        raise SpotifyCliError(f"{EXE} isn't installed")
    try:
        r = subprocess.run([exe, *args], capture_output=True, stdin=subprocess.DEVNULL, timeout=CALL_TIMEOUT_S,
                           creationflags=winutil.NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise SpotifyCliError(f"Spotify didn't answer `{args[0]}` within {CALL_TIMEOUT_S:.0f} s") from None
    except OSError as e:
        raise SpotifyCliError(f"couldn't run {EXE}: {e}") from e
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


class SpotifyCli:
    def __init__(self, *, run=None, launcher=None, sleep=time.sleep, clock=time.monotonic):
        self._run = run or _run
        self._injected = run is not None
        self._launch = launcher or winutil.launch
        self._sleep = sleep
        self._clock = clock

    @property
    def installed(self) -> bool:
        return self._injected or find_exe() is not None

    def play(self, uri: str) -> None:
        try:
            name, before = self._look(uri)
        except SpotifyCliError:
            if self._ready():
                raise
            name, before = self._open_and_look(uri)
        if before.context == name:
            if not before.playing:
                self._call("resume")
                self._wait_until(lambda now: now.playing, f"Spotify didn't resume {name}")
                log.info("resumed %s (%s)", name, uri)
            return
        self._call("play", uri)
        self._wait_until(lambda now: now.playing and now.context != before.context, f"Spotify didn't start {name}",
                         again=("play", uri))   # an app that has only just opened can miss the first one
        log.info("started %s (%s)", name, uri)

    def now_playing(self) -> Playing:
        d = self._json("now-playing").get("currently_playing") or {}
        return Playing(d.get("uri") or "", d.get("context_description") or "", bool(d.get("is_playing")))

    # ----- internals -----

    def _look(self, uri: str) -> tuple[str, Playing]:
        """The playlist's name and what's playing now, asked at the same time (each takes ~0.3 s)."""
        with ThreadPoolExecutor(2, thread_name_prefix="spotify-cli") as pool:
            name, now = pool.submit(self._name, uri), pool.submit(self.now_playing)
            return name.result(), now.result()

    def _name(self, uri: str) -> str:
        entities = self._json("lookup", uri).get("entities") or [{}]
        name = entities[0].get("name")
        if not name:
            raise SpotifyCliError(f"Spotify doesn't know {uri}")
        return name

    def _ready(self) -> bool:
        try:
            s = self._json("status")
        except SpotifyCliError:
            return False
        return bool(s.get("running") and s.get("logged_in"))

    def _open_and_look(self, uri: str) -> tuple[str, Playing]:
        log.info("Spotify isn't ready; opening it")
        self._launch("spotify:")
        deadline = self._clock() + OPEN_TIMEOUT_S
        error = SpotifyCliError("Spotify didn't open, or nobody is signed in to it")
        while self._clock() < deadline:
            self._sleep(0.5)
            if not self._ready():
                continue
            try:
                return self._look(uri)
            except SpotifyCliError as e:    # signed in, but still loading
                error = e
        raise error

    def _wait_until(self, done, failure: str, again: tuple[str, ...] | None = None) -> None:
        start = self._clock()
        while (waited := self._clock() - start) < START_TIMEOUT_S:
            if done(self.now_playing()):
                return
            if again and waited >= START_TIMEOUT_S / 2:
                self._call(*again)
                again = None
            self._sleep(0.2)
        raise SpotifyCliError(failure)

    def _call(self, *args: str) -> str:
        code, out, err = self._run([*args, "--format", "json"])
        if code != 0:
            why = (err.strip() or out.strip() or f"exit code {code}").splitlines()[0]
            raise SpotifyCliError(f"Spotify refused `{args[0]}`: {why}")
        return out

    def _json(self, *args: str) -> dict:
        out = self._call(*args)
        try:
            d = json.loads(out)
        except ValueError:
            raise SpotifyCliError(f"Spotify answered `{args[0]}` with something else than JSON") from None
        return d if isinstance(d, dict) else {}
