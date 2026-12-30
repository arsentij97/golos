"""Two short, quiet cues generated on first use."""
from __future__ import annotations

import sys
import wave

import numpy as np

from .config import DATA_DIR

if sys.platform == "win32":
    import winsound

_RATE = 44100
_NOTES = {"start": (660, 880), "stop": (880, 590)}


def _path(name: str):
    path = DATA_DIR / "sounds" / f"{name}.wav"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        t = np.arange(int(_RATE * 0.055)) / _RATE
        fade = np.sin(np.pi * t / t[-1]) ** 2
        tone = np.concatenate([np.sin(2 * np.pi * f * t) * fade for f in _NOTES[name]])
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(_RATE)
            w.writeframes((tone * 0.12 * 32767).astype("<i2").tobytes())
    return path


_playing = {}  # macOS stops a sound that nobody keeps


def _play_mac(name: str) -> None:
    from AppKit import NSSound

    sound = _playing.get(name)
    if sound is None:
        sound = NSSound.alloc().initWithContentsOfFile_byReference_(str(_path(name)), True)
        if sound is None:
            return
        _playing[name] = sound
    sound.stop()
    sound.play()


def play(name: str) -> None:
    try:
        if sys.platform == "darwin":
            _play_mac(name)
        else:
            flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            winsound.PlaySound(str(_path(name)), flags)
    except (OSError, RuntimeError):
        pass  # no output device: a missing cue must not break dictation
