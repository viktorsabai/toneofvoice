"""Хранилище: идеи, тексты, отметки «моё/чужое».

Работает поверх SQLite-файла (локально) или Turso (на Vercel): см. tov/db.py.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .db import SqliteDb, TursoDb

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ideas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        lane TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'raw',
        created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS texts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        idea_id INTEGER,
        mode TEXT NOT NULL,
        seconds INTEGER NOT NULL,
        body TEXT NOT NULL,
        why TEXT NOT NULL DEFAULT '',
        approved INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS marks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        phrase TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('own', 'foreign')),
        created_at REAL NOT NULL,
        UNIQUE (user_id, phrase)
    )""",
    """CREATE TABLE IF NOT EXISTS analyses (
        user_id INTEGER NOT NULL,
        hash TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at REAL NOT NULL,
        PRIMARY KEY (user_id, hash)
    )""",
    """CREATE TABLE IF NOT EXISTS reels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        idea_id INTEGER,
        title TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        seconds INTEGER NOT NULL,
        mood TEXT NOT NULL,
        state TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        body TEXT NOT NULL,
        created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS prefs (
        user_id INTEGER NOT NULL,
        key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (user_id, key)
    )""",
    """CREATE TABLE IF NOT EXISTS refs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        body TEXT NOT NULL,
        mood TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        UNIQUE(user_id, body)
    )""",
    """CREATE TABLE IF NOT EXISTS cases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        body TEXT NOT NULL,
        created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        card TEXT NOT NULL,
        verdict TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS pending (
        user_id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        ref_id INTEGER NOT NULL,
        created_at REAL NOT NULL
    )""",
]

IDEA_STATUSES = ("raw", "done")
MARK_KINDS = ("own", "foreign")


class Store:
    def __init__(self, db: SqliteDb | TursoDb | Path | str):
        self.db = SqliteDb(db) if isinstance(db, (str, Path)) else db
        self.db.execute_many([(sql, ()) for sql in SCHEMA])

    @classmethod
    def open(cls, settings) -> "Store":
        """Turso, если заданы TURSO_DATABASE_URL и TURSO_AUTH_TOKEN, иначе локальный файл."""
        if settings.turso_url:
            return cls(TursoDb(settings.turso_url, settings.turso_token))
        return cls(settings.db_path)

    def close(self) -> None:
        self.db.close()

    # --- идеи ---
    def add_idea(self, user_id: int, title: str, raw_text: str, lane: str = "") -> int:
        res = self.db.execute(
            "INSERT INTO ideas (user_id, title, raw_text, lane, created_at) VALUES (?,?,?,?,?)",
            (user_id, title, raw_text, lane, time.time()),
        )
        return int(res.last_insert_rowid)

    def list_ideas(self, user_id: int) -> list[dict]:
        return self.db.execute(
            "SELECT * FROM ideas WHERE user_id=? ORDER BY created_at DESC, id DESC", (user_id,)
        ).rows

    def get_idea(self, user_id: int, idea_id: int) -> dict | None:
        rows = self.db.execute(
            "SELECT * FROM ideas WHERE user_id=? AND id=?", (user_id, idea_id)
        ).rows
        return rows[0] if rows else None

    def append_idea_text(self, user_id: int, idea_id: int, text: str) -> bool:
        return self.db.execute(
            "UPDATE ideas SET raw_text = raw_text || ? WHERE user_id=? AND id=?", ("\n" + text.strip(), user_id, idea_id)
        ).affected > 0

    def set_idea_status(self, user_id: int, idea_id: int, status: str) -> bool:
        if status not in IDEA_STATUSES:
            raise ValueError(f"status must be one of {IDEA_STATUSES}")
        res = self.db.execute(
            "UPDATE ideas SET status=? WHERE user_id=? AND id=?", (status, user_id, idea_id)
        )
        return res.affected > 0

    # --- рилсы-черновики: состояние блоков целиком, чтобы продолжить из бота или мини-апа ---
    def save_reel(
        self, user_id: int, *, title: str, raw_text: str, seconds: int, mood: str, state: dict,
        reel_id: int | None = None, idea_id: int | None = None, status: str = "draft",
    ) -> int:
        now = time.time()
        body = json.dumps(state, ensure_ascii=False)
        if reel_id is not None:
            res = self.db.execute(
                "UPDATE reels SET title=?, raw_text=?, seconds=?, mood=?, state=?, status=?, updated_at=? "
                "WHERE user_id=? AND id=?",
                (title, raw_text, seconds, mood, body, status, now, user_id, reel_id),
            )
            if res.affected:
                return reel_id
            raise KeyError("reel not found")
        res = self.db.execute(
            "INSERT INTO reels (user_id, idea_id, title, raw_text, seconds, mood, state, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (user_id, idea_id, title, raw_text, seconds, mood, body, status, now, now),
        )
        return int(res.last_insert_rowid)

    def get_reel(self, user_id: int, reel_id: int) -> dict | None:
        rows = self.db.execute("SELECT * FROM reels WHERE user_id=? AND id=?", (user_id, reel_id)).rows
        if not rows:
            return None
        row = dict(rows[0])
        row["state"] = json.loads(row["state"])
        return row

    def list_reels(self, user_id: int, status: str | None = None, limit: int = 30) -> list[dict]:
        sql = "SELECT id, idea_id, title, seconds, mood, status, updated_at FROM reels WHERE user_id=?"
        params: list = [user_id]
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        return self.db.execute(sql, params).rows

    def set_reel_status(self, user_id: int, reel_id: int, status: str) -> bool:
        return self.db.execute(
            "UPDATE reels SET status=?, updated_at=? WHERE user_id=? AND id=?", (status, time.time(), user_id, reel_id)
        ).affected > 0

    def delete_reel(self, user_id: int, reel_id: int) -> None:
        self.db.execute("DELETE FROM reels WHERE user_id=? AND id=?", (user_id, reel_id))

    # --- тексты ---
    def save_text(
        self, user_id: int, mode: str, seconds: int, body: str, why: str = "", idea_id: int | None = None
    ) -> int:
        res = self.db.execute(
            "INSERT INTO texts (user_id, idea_id, mode, seconds, body, why, created_at) VALUES (?,?,?,?,?,?,?)",
            (user_id, idea_id, mode, seconds, body, why, time.time()),
        )
        return int(res.last_insert_rowid)

    def get_text(self, user_id: int, text_id: int) -> dict | None:
        rows = self.db.execute(
            "SELECT * FROM texts WHERE user_id=? AND id=?", (user_id, text_id)
        ).rows
        return rows[0] if rows else None

    def list_texts(self, user_id: int, idea_id: int | None = None) -> list[dict]:
        if idea_id is None:
            return self.db.execute(
                "SELECT * FROM texts WHERE user_id=? ORDER BY id DESC", (user_id,)
            ).rows
        return self.db.execute(
            "SELECT * FROM texts WHERE user_id=? AND idea_id=? ORDER BY id DESC", (user_id, idea_id)
        ).rows

    def approve_text(self, user_id: int, text_id: int) -> bool:
        row = self.get_text(user_id, text_id)
        if not row:
            return False
        statements = [("UPDATE texts SET approved=1 WHERE id=? AND user_id=?", (text_id, user_id))]
        if row["idea_id"] is not None:
            statements.append(
                ("UPDATE ideas SET status='done' WHERE id=? AND user_id=?", (row["idea_id"], user_id))
            )
        self.db.execute_many(statements)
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

    def delete_mark(self, user_id: int, phrase: str) -> None:
        self.db.execute("DELETE FROM marks WHERE user_id=? AND phrase=?", (user_id, phrase))

    # --- настройки пользователя (длина и настроение по умолчанию) ---
    def get_prefs(self, user_id: int) -> dict[str, str]:
        rows = self.db.execute("SELECT key, value FROM prefs WHERE user_id=?", (user_id,)).rows
        return {r["key"]: r["value"] for r in rows}

    def set_pref(self, user_id: int, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO prefs (user_id, key, value) VALUES (?,?,?) ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
            (user_id, key, value),
        )

    # --- правила голоса и эталоны ---
    def add_rule(self, user_id: int, body: str) -> int:
        body = body.strip()
        if not body:
            raise ValueError("rule is empty")
        res = self.db.execute("INSERT INTO rules (user_id, body, created_at) VALUES (?,?,?)", (user_id, body[:300], time.time()))
        return int(res.last_insert_rowid)

    def list_rules(self, user_id: int) -> list[dict]:
        return self.db.execute("SELECT id, body FROM rules WHERE user_id=? ORDER BY id", (user_id,)).rows

    def delete_rule(self, user_id: int, rule_id: int) -> None:
        self.db.execute("DELETE FROM rules WHERE user_id=? AND id=?", (user_id, rule_id))

    def add_ref(self, user_id: int, body: str, mood: str = "") -> None:
        body = body.strip()
        if not body:
            raise ValueError("ref is empty")
        self.db.execute(
            "INSERT INTO refs (user_id, body, mood, created_at) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, body) DO UPDATE SET created_at=excluded.created_at",
            (user_id, body, mood, time.time()),
        )

    def list_refs(self, user_id: int, limit: int = 50) -> list[dict]:
        return self.db.execute(
            "SELECT id, body, mood FROM refs WHERE user_id=? ORDER BY created_at DESC, id DESC LIMIT ?", (user_id, limit)
        ).rows

    def delete_ref(self, user_id: int, ref_id: int) -> None:
        self.db.execute("DELETE FROM refs WHERE user_id=? AND id=?", (user_id, ref_id))

    def list_marks(self, user_id: int, kind: str) -> list[str]:
        rows = self.db.execute(
            "SELECT phrase FROM marks WHERE user_id=? AND kind=? ORDER BY id", (user_id, kind)
        ).rows
        return [r["phrase"] for r in rows]

    # Ожидание следующего сообщения от пользователя (например, «что поправить»).
    def set_pending(self, user_id: int, kind: str, ref_id: int) -> None:
        self.db.execute(
            "INSERT INTO pending (user_id, kind, ref_id, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET kind=excluded.kind, ref_id=excluded.ref_id, "
            "created_at=excluded.created_at",
            (user_id, kind, ref_id, time.time()),
        )

    def pop_pending(self, user_id: int) -> dict | None:
        rows = self.db.execute("SELECT * FROM pending WHERE user_id=?", (user_id,)).rows
        if not rows:
            return None
        self.db.execute("DELETE FROM pending WHERE user_id=?", (user_id,))
        return rows[0]

    # Разбор диктовки кэшируется: «Новая версия» не платит за него второй раз.
    def get_analysis(self, user_id: int, key: str) -> str | None:
        rows = self.db.execute("SELECT body FROM analyses WHERE user_id=? AND hash=?", (user_id, key)).rows
        return rows[0]["body"] if rows else None

    def save_analysis(self, user_id: int, key: str, body: str) -> None:
        self.db.execute(
            "INSERT INTO analyses (user_id, hash, body, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, hash) DO UPDATE SET body=excluded.body",
            (user_id, key, body, time.time()),
        )

    # --- банк кейсов: реальный материал, на котором держатся пруфы ---
    def add_case(self, user_id: int, title: str, body: str) -> int:
        title, body = title.strip(), body.strip()
        if not title or not body:
            raise ValueError("case needs title and body")
        res = self.db.execute(
            "INSERT INTO cases (user_id, title, body, created_at) VALUES (?,?,?,?)",
            (user_id, title[:80], body[:1500], time.time()),
        )
        return int(res.last_insert_rowid)

    def list_cases(self, user_id: int) -> list[dict]:
        return self.db.execute(
            "SELECT id, title, body FROM cases WHERE user_id=? ORDER BY id", (user_id,)
        ).rows

    def get_case(self, user_id: int, case_id: int) -> dict | None:
        rows = self.db.execute(
            "SELECT id, title, body FROM cases WHERE user_id=? AND id=?", (user_id, case_id)
        ).rows
        return rows[0] if rows else None

    def update_case(self, user_id: int, case_id: int, title: str, body: str) -> bool:
        title, body = title.strip(), body.strip()
        if not title or not body:
            raise ValueError("case needs title and body")
        return self.db.execute(
            "UPDATE cases SET title=?, body=? WHERE user_id=? AND id=?", (title[:80], body[:1500], user_id, case_id)
        ).affected > 0

    def delete_case(self, user_id: int, case_id: int) -> None:
        self.db.execute("DELETE FROM cases WHERE user_id=? AND id=?", (user_id, case_id))

    # --- память продюсера: что Виктор принял и что отверг ---
    def add_decision(self, user_id: int, card: dict, verdict: str, note: str = "") -> int:
        if verdict not in ("ok", "no"):
            raise ValueError("verdict must be ok or no")
        res = self.db.execute(
            "INSERT INTO decisions (user_id, card, verdict, note, created_at) VALUES (?,?,?,?,?)",
            (user_id, json.dumps(card, ensure_ascii=False), verdict, note.strip()[:300], time.time()),
        )
        return int(res.last_insert_rowid)

    def recent_decisions(self, user_id: int, limit: int = 8) -> list[dict]:
        rows = self.db.execute(
            "SELECT card, verdict, note FROM decisions WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)
        ).rows
        out = []
        for r in rows:
            try:
                card = json.loads(r["card"])
            except ValueError:
                continue
            out.append({"card": card, "verdict": r["verdict"], "note": r["note"]})
        return out
