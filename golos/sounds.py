"""Two short, quiet cues generated on first use."""
from __future__ import annotations

import wave
import winsound

import numpy as np

from .config import DATA_DIR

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


def play(name: str) -> None:
    try:
        winsound.PlaySound(str(_path(name)), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except (OSError, RuntimeError):
        pass  # no output device: a missing cue must not break dictation
