import pytest

from deck.sources.media import Media, MediaState

URI = "spotify:playlist:abc"


class FakeCli:
    def __init__(self, installed=True, error=None):
        self.installed, self.error, self.played = installed, error, []

    def play(self, uri):
        self.played.append(uri)
        if self.error:
            raise self.error


class FakeApi:
    def __init__(self, error=None):
        self.error, self.played = error, []

    def play_context(self, uri):
        self.played.append(uri)
        if self.error:
            raise self.error


def media(cli, api=None):
    m = Media([URI], api, cli=cli, launcher=lambda t: m.launched.append(t))
    m.launched = []
    return m


def test_spotifys_own_tool_starts_playlists_even_when_the_web_api_is_set_up():
    cli, api = FakeCli(), FakeApi()
    m = media(cli, api)
    m.play_playlist(URI)
    assert cli.played == [URI] and api.played == [] and m.launched == []


def test_a_playlist_the_tool_cannot_start_fails_the_press():
    m = media(FakeCli(error=RuntimeError("Spotify didn't start it")))
    with pytest.raises(RuntimeError, match="didn't start"):
        m.play_playlist(URI)
    assert m.launched == []


def test_without_the_tool_the_web_api_starts_it():
    cli, api = FakeCli(installed=False), FakeApi()
    m = media(cli, api)
    m.play_playlist(URI)
    assert api.played == [URI] and cli.played == [] and m.launched == []


@pytest.mark.parametrize("api", [None, FakeApi(error=OSError("offline"))])
def test_without_either_it_opens_the_playlist_and_says_so(api):
    m = media(FakeCli(installed=False), api)
    with pytest.raises(RuntimeError, match="press Play"):
        m.play_playlist(URI)
    assert m.launched == [URI]


def test_a_media_session_call_that_never_answers_is_abandoned(monkeypatch):
    """A WinRT call that never completes must not hold the lock forever (it froze now-playing and play / pause)."""
    import asyncio

    from deck.sources import media as media_mod
    m = Media([], timeout=0.05)

    async def never():
        await asyncio.Event().wait()
    m._session = never
    keys = []
    monkeypatch.setattr(media_mod.winutil, "media_key", keys.append)
    assert m.poll() == MediaState()
    m.toggle()
    assert keys == ["media_play_pause"]
    assert m.poll() == MediaState()          # the lock was released: a later call doesn't hang
