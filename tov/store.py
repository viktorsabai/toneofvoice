"""Хранилище: идеи, тексты, отметки «моё/чужое». SQLite, один файл."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    lane TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'raw',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS texts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    idea_id INTEGER,
    mode TEXT NOT NULL,
    seconds INTEGER NOT NULL,
    body TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    approved INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS marks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    phrase TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('own', 'foreign')),
    created_at REAL NOT NULL,
    UNIQUE (user_id, phrase)
);
"""

IDEA_STATUSES = ("raw", "done")
MARK_KINDS = ("own", "foreign")


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # --- идеи ---
    def add_idea(self, user_id: int, title: str, raw_text: str, lane: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO ideas (user_id, title, raw_text, lane, created_at) VALUES (?,?,?,?,?)",
            (user_id, title, raw_text, lane, time.time()),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def list_ideas(self, user_id: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM ideas WHERE user_id=? ORDER BY created_at DESC, id DESC", (user_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_idea(self, user_id: int, idea_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM ideas WHERE user_id=? AND id=?", (user_id, idea_id)
        ).fetchone()
        return dict(row) if row else None

    def set_idea_status(self, user_id: int, idea_id: int, status: str) -> bool:
        if status not in IDEA_STATUSES:
            raise ValueError(f"status must be one of {IDEA_STATUSES}")
        cur = self.db.execute(
            "UPDATE ideas SET status=? WHERE user_id=? AND id=?", (status, user_id, idea_id)
        )
        self.db.commit()
        return cur.rowcount > 0

    # --- тексты ---
    def save_text(
        self, user_id: int, mode: str, seconds: int, body: str, why: str = "", idea_id: int | None = None
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO texts (user_id, idea_id, mode, seconds, body, why, created_at) VALUES (?,?,?,?,?,?,?)",
            (user_id, idea_id, mode, seconds, body, why, time.time()),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def get_text(self, user_id: int, text_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM texts WHERE user_id=? AND id=?", (user_id, text_id)
        ).fetchone()
        return dict(row) if row else None

    def list_texts(self, user_id: int, idea_id: int | None = None) -> list[dict]:
        if idea_id is None:
            rows = self.db.execute(
                "SELECT * FROM texts WHERE user_id=? ORDER BY id DESC", (user_id,)
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM texts WHERE user_id=? AND idea_id=? ORDER BY id DESC",
                (user_id, idea_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def approve_text(self, user_id: int, text_id: int) -> bool:
        row = self.get_text(user_id, text_id)
        if not row:
            return False
        self.db.execute("UPDATE texts SET approved=1 WHERE id=?", (text_id,))
        if row["idea_id"] is not None:
            self.db.execute(
                "UPDATE ideas SET status='done' WHERE id=? AND user_id=?", (row["idea_id"], user_id)
            )
        self.db.commit()
        return True

    # --- отметки ---
    def add_mark(self, user_id: int, phrase: str, kind: str) -> None:
        if kind not in MARK_KINDS:
            raise ValueError(f"kind must be one of {MARK_KINDS}")
        phrase = phrase.strip()
        if not phrase:
            raise ValueError("phrase is empty")
        self.db.execute(
            "INSERT INTO marks (user_id, phrase, kind, created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, phrase) DO UPDATE SET kind=excluded.kind, created_at=excluded.created_at",
            (user_id, phrase, kind, time.time()),
        )
        self.db.commit()

    def list_marks(self, user_id: int, kind: str) -> list[str]:
        rows = self.db.execute(
            "SELECT phrase FROM marks WHERE user_id=? AND kind=? ORDER BY id", (user_id, kind)
        ).fetchall()
        return [r["phrase"] for r in rows]
