"""User settings, stored as JSON in the data folder of this app."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

MAC = sys.platform == "darwin"


def _data_dir() -> Path:
    if home := os.environ.get("GOLOS_HOME"):
        return Path(home)
    base = Path.home() / "Library" / "Application Support" if MAC else Path(os.environ["APPDATA"])
    return base / "Golos"


DATA_DIR = _data_dir()
CONFIG_PATH = DATA_DIR / "config.json"


@dataclass
class Config:
    # Keys held together to talk. Names understood by golos.hotkey (e.g. "ctrl", "win", "rctrl", "f9").
    hotkey: list[str] = field(default_factory=lambda: ["roption"] if MAC else ["ctrl", "win"])
    # Double-tapping the hotkey starts hands-free recording; the next tap stops it.
    double_tap: bool = True
    language: str = "auto"  # "auto", "ru", "en"
    engine: str = "auto"  # engine id from golos.engine.ENGINES, or "auto"
    microphone: str = ""  # input device name, "" = system default
    polish: bool = True  # punctuation, paragraphs and lists by a local language model
    remove_fillers: bool = True
    voice_commands: bool = True  # "новая строка", "новый абзац"
    sounds: bool = True
    keep_history: bool = True
    # Words the recognizer should know: names, brands, jargon.
    dictionary: list[str] = field(default_factory=list)
    # Spoken phrase -> text to insert. Also used for fixing recurring mistakes.
    replacements: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "Config":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError):
            # Keep the unreadable file for the user instead of silently overwriting it.
            try:
                path.replace(path.with_suffix(".broken.json"))
            except OSError:
                pass
            return cls()
        cfg = cls()
        for f in fields(cls):
            if f.name in raw and isinstance(raw[f.name], type(getattr(cfg, f.name))):
                setattr(cfg, f.name, raw[f.name])
        return cfg

    def save(self, path: Path = CONFIG_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
