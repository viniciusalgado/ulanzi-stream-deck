"""The sound output's volume, and whether it's changing right now (so a key can show it for a moment).

Interface:
    volume = Volume()            # optional, for tests: read= () -> (output id, level 0..1, muted), clock=
    state = volume.poll()        # VolumeState(level, muted, showing) (never raises)

It's the volume of Windows' default output: the one the keyboard, the Windows slider and Bluetooth headphones' own
controls change. `showing` is true from a change until SHOW_S after the last one. Switching to another output
isn't a change: its volume is just a different one.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)
SHOW_S = 2.0
POLL_S = 0.15       # the deck takes at most 4 screens a second; a read takes ~4 ms, nearly all of it waiting


@dataclass(frozen=True)
class VolumeState:
    level: int = 0          # 0-100, as Windows shows it
    muted: bool = False
    showing: bool = False   # it just changed


class Volume:
    def __init__(self, *, read=None, clock=time.monotonic):
        self._read = read or read_default_output
        self._clock = clock
        self._last: tuple[str, int, bool] | None = None
        self._until = 0.0

    def poll(self) -> VolumeState:
        try:
            output, scalar, muted = self._read()
        except Exception as e:           # no output at all, or it's just going away
            log.debug("volume read failed: %s", e)
            self._last = None
            return VolumeState()
        now, seen = self._clock(), (output, round(scalar * 100), bool(muted))
        if self._last is not None and seen != self._last:
            self._until = now + SHOW_S if output == self._last[0] else 0.0
        self._last = seen
        return VolumeState(seen[1], seen[2], now < self._until)


def read_default_output() -> tuple[str, float, bool]:
    """Asked afresh each time, so it follows the default output when that changes."""
    import comtypes
    from pycaw.api.endpointvolume import IAudioEndpointVolume
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator
    comtypes.CoInitialize()   # per thread; harmless when already initialised
    enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
    device = enum.GetDefaultAudioEndpoint(0, 1)      # eRender, eMultimedia
    volume = device.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None).QueryInterface(
        IAudioEndpointVolume)
    return device.GetId(), volume.GetMasterVolumeLevelScalar(), bool(volume.GetMute())
