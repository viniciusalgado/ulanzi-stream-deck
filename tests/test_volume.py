"""The volume: when it counts as changing, and how the now-playing key shows it."""
from types import SimpleNamespace as NS

from deck.actions import Actions
from deck.keys import Do, Snapshot, View
from deck.plugins import Setup, media as media_plugin
from deck.render import ArtTile, Flashed, VolumeBar, render
from deck.sources.media import MediaState
from deck.sources.registry import Sources
from deck.sources.volume import SHOW_S, Volume, VolumeState
from deck.widgets import Ctx, Widgets


class Output:
    def __init__(self):
        self.now, self.value = 0.0, ("headphones", 0.134, False)
        self.volume = Volume(read=self.read, clock=lambda: self.now)

    def read(self):
        if self.value is None:
            raise OSError("no output")
        return self.value

    def set(self, *value):
        self.value = value
        return self.volume.poll()


def test_it_shows_from_a_change_until_a_moment_after_the_last_one():
    o = Output()
    assert o.volume.poll() == VolumeState(13, False, False)          # just started: nothing changed
    assert o.set("headphones", 0.20, False) == VolumeState(20, False, True)
    o.now = SHOW_S - 0.5
    assert o.set("headphones", 0.27, False) == VolumeState(27, False, True)
    o.now = SHOW_S + 1
    assert o.volume.poll().showing                                    # counted from the last change
    o.now = 2 * SHOW_S
    assert o.volume.poll() == VolumeState(27, False, False)


def test_muting_shows_too():
    o = Output()
    o.volume.poll()
    assert o.set("headphones", 0.134, True) == VolumeState(13, True, True)


def test_another_output_or_one_coming_back_is_not_a_change():
    o = Output()
    o.volume.poll()
    assert o.set("speakers", 0.61, False) == VolumeState(61, False, False)
    o.value = None
    assert o.volume.poll() == VolumeState()
    assert o.set("headphones", 0.5, False) == VolumeState(50, False, False)


def now_playing(volume):
    s = Setup({}, Sources(), Actions(), Widgets(), section={}, desktop=NS())
    media_plugin.setup(s)
    w = s.widgets.get("media.now_playing")
    snap = Snapshot(media=MediaState(True, True, "Song", "Artist"), volume=volume)
    return w.build(Ctx(View("fun"), snap, (8,), s.widgets.options(w, {})[0], NS(name="fun", color="#fff"), ()))


def test_the_now_playing_key_shows_the_volume_only_while_it_changes_and_still_plays_and_pauses():
    plain = now_playing(None)
    assert now_playing(VolumeState(40)) == plain and isinstance(plain.tile, ArtTile)
    key = now_playing(VolumeState(40, False, True))
    assert key.tile == VolumeBar(plain.tile, 40, False) and key.action == Do("media.toggle")


def test_the_bar_grows_with_the_volume():
    import io

    from PIL import Image

    def lit(level):
        img = Image.open(io.BytesIO(render(VolumeBar(ArtTile(None, "Song"), level)))).convert("L")
        x = img.width - 33
        return sum(img.getpixel((x, y)) > 200 for y in range(img.height))
    heights = [lit(n) for n in (0, 1, 25, 50, 75, 100)]
    assert heights == sorted(heights) and heights[0] == 0 and len(set(heights)) == 6
    assert render(Flashed(VolumeBar(ArtTile(None), 30), "busy"))      # a press while it shows
