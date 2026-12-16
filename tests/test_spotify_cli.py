"""Starting playlists through Spotify's command-line tool, against a stand-in for it (no Spotify needed)."""
import json

import pytest

from deck.sources.spotify_cli import SpotifyCli, SpotifyCliError

A, B = "spotify:playlist:a", "spotify:playlist:b"
NAMES = {A: "Playlist A", B: "Playlist B 🇧🇷"}


class Spotify:
    """Answers like spotify_cli.exe: `play` exits 0 whatever happens, errors exit 1 with a line on stderr."""

    def __init__(self, context="", playing=False, running=True, ignored_plays=0):
        self.context, self.playing, self.running = context, playing, running
        self.ignored_plays = ignored_plays
        self.calls, self.launched, self.time = [], [], 0.0
        self.opens_after = None       # seconds from launch until it's running; None: never
        self.opened_at = None
        self.cli = SpotifyCli(run=self.run, launcher=self.launch, sleep=self.sleep, clock=lambda: self.time)

    def launch(self, target):
        self.launched.append(target)
        self.opened_at = self.time

    def sleep(self, s):
        self.time += s
        if self.opened_at is not None and self.opens_after is not None:
            self.running = self.time - self.opened_at >= self.opens_after

    def did(self, command):
        return [c for c in self.calls if c[0] == command]

    def run(self, args):
        assert args[-2:] == ["--format", "json"]
        cmd, *rest = args[:-2]
        self.calls.append((cmd, *rest))
        if not self.running:
            return 1, "", "Spotify desktop client is not running\r\n"
        if cmd == "status":
            return 0, '{"running":true,"logged_in":true}\r\n', ""
        if cmd == "lookup":
            name = NAMES.get(rest[0], "")
            return (0 if name else 1), json.dumps({"entities": [{"uri": rest[0], "name": name}]}), \
                "" if name else f"warning: could not resolve {rest[0]}\r\n"
        if cmd == "now-playing":
            if not self.context:
                return 0, '{"currently_playing":null}', ""
            return 0, json.dumps({"currently_playing": {"uri": "spotify:track:t", "is_playing": self.playing,
                                                        "context_description": self.context}}), ""
        if cmd == "play":
            if self.ignored_plays:
                self.ignored_plays -= 1
            else:
                self.context, self.playing = NAMES[rest[0]], True
        if cmd == "resume":
            self.playing = True
        return 0, "", ""


def test_switches_from_one_playlist_to_another():
    s = Spotify(NAMES[A], playing=True)
    s.cli.play(B)
    assert s.did("play") == [("play", B)] and s.context == NAMES[B] and not s.launched


def test_starts_when_nothing_was_playing():
    s = Spotify()
    s.cli.play(A)
    assert s.playing and s.context == NAMES[A]


def test_the_playlist_already_playing_is_left_alone():
    s = Spotify(NAMES[A], playing=True)
    s.cli.play(A)
    assert not s.did("play") and not s.did("resume")


def test_the_same_playlist_paused_resumes_instead_of_starting_over():
    s = Spotify(NAMES[A], playing=False)
    s.cli.play(A)
    assert s.did("resume") and not s.did("play") and s.playing


def test_an_unknown_playlist_fails_without_touching_the_music():
    s = Spotify(NAMES[A], playing=True)
    with pytest.raises(SpotifyCliError, match="could not resolve"):
        s.cli.play("spotify:playlist:gone")
    assert not s.did("play") and not s.launched and s.context == NAMES[A]


def test_play_that_spotify_ignores_is_reported_though_it_exits_0():
    s = Spotify(NAMES[A], playing=True, ignored_plays=99)
    with pytest.raises(SpotifyCliError, match="didn't start Playlist B"):
        s.cli.play(B)


def test_a_missed_play_is_sent_once_more():
    s = Spotify(NAMES[A], playing=True, ignored_plays=1)
    s.cli.play(B)
    assert len(s.did("play")) == 2 and s.context == NAMES[B]


def test_opens_spotify_first_when_it_is_closed():
    s = Spotify(running=False)
    s.opens_after = 6
    s.cli.play(A)
    assert s.launched == ["spotify:"] and s.playing and s.context == NAMES[A]


def test_gives_up_when_spotify_never_opens():
    s = Spotify(running=False)
    with pytest.raises(SpotifyCliError, match="didn't open"):
        s.cli.play(A)
    assert len(s.launched) == 1
