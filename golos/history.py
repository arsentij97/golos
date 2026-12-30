"""Local dictation history (SQLite). Used from the GUI thread only."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR


@dataclass(frozen=True)
class Entry:
    id: int
    created: datetime
    text: str
    app: str


class History:
    def __init__(self, path: Path | str = DATA_DIR / "history.db"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        # SQLite's own lower() only handles ASCII, so Russian search needs this one.
        self._db.create_function("ulower", 1, lambda s: s.lower() if s else "", deterministic=True)
        self._db.execute("PRAGMA secure_delete = ON")  # deleted dictations must not linger in the file
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS entries("
            "id INTEGER PRIMARY KEY, created TEXT NOT NULL, text TEXT NOT NULL, app TEXT NOT NULL, words INTEGER NOT NULL)"
        )
        self._db.commit()

    def add(self, text: str, app: str = "") -> None:
        text = text.strip()
        if not text:
            return
        with self._db:
            self._db.execute(
                "INSERT INTO entries(created, text, app, words) VALUES (?, ?, ?, ?)",
                (datetime.now().isoformat(timespec="seconds"), text, app, len(text.split())),
            )

    def recent(self, limit: int = 200, query: str = "") -> list[Entry]:
        rows = self._db.execute(
            "SELECT id, created, text, app FROM entries WHERE instr(ulower(text), ?) > 0 ORDER BY id DESC LIMIT ?",
            (query.strip().lower(), limit),
        ) if query.strip() else self._db.execute(
            "SELECT id, created, text, app FROM entries ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [Entry(i, datetime.fromisoformat(c), t, a) for i, c, t, a in rows]

    def delete(self, entry_id: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM entries WHERE id = ?", (entry_id,))

    def clear(self) -> None:
        with self._db:
            self._db.execute("DELETE FROM entries")

    def words_total(self) -> int:
        return self._db.execute("SELECT COALESCE(SUM(words), 0) FROM entries").fetchone()[0]

    def close(self) -> None:
        self._db.close()
