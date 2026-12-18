"""Тонкий слой над базой: локальный SQLite и Turso по HTTP.

Turso вызываем обычным HTTP (POST /v2/pipeline), без нативных пакетов:
так проще деплоить на Vercel.
"""
from __future__ import annotations

import base64
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import httpx


@dataclass
class Result:
    rows: list[dict] = field(default_factory=list)
    last_insert_rowid: int | None = None
    affected: int = 0


Statement = tuple[str, Sequence[Any]]


class SqliteDb:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Result:
        cur = self.conn.execute(sql, tuple(params))
        rows = [dict(r) for r in cur.fetchall()] if cur.description else []
        self.conn.commit()
        return Result(rows=rows, last_insert_rowid=cur.lastrowid, affected=cur.rowcount)

    def execute_many(self, statements: Sequence[Statement]) -> list[Result]:
        out = []
        try:
            for sql, params in statements:
                cur = self.conn.execute(sql, tuple(params))
                rows = [dict(r) for r in cur.fetchall()] if cur.description else []
                out.append(Result(rows=rows, last_insert_rowid=cur.lastrowid, affected=cur.rowcount))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return out

    def close(self) -> None:
        self.conn.close()


def _encode(value: Any) -> dict:
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, bytes):
        return {"type": "blob", "base64": base64.b64encode(value).decode()}
    return {"type": "text", "value": str(value)}


def _decode(cell: dict) -> Any:
    kind = cell.get("type")
    if kind == "null":
        return None
    if kind == "integer":
        return int(cell["value"])
    if kind == "float":
        return float(cell["value"])
    if kind == "blob":
        return base64.b64decode(cell["base64"])
    return cell.get("value")


class TursoError(RuntimeError):
    pass


class TursoDb:
    def __init__(self, url: str, token: str, client: httpx.Client | None = None):
        # libsql://name-org.turso.io -> https://name-org.turso.io
        if url.startswith("libsql://"):
            url = "https://" + url[len("libsql://") :]
        self.endpoint = url.rstrip("/") + "/v2/pipeline"
        self.token = token
        self.client = client or httpx.Client(timeout=30.0)

    def _pipeline(self, statements: Sequence[Statement]) -> list[Result]:
        requests = [
            {"type": "execute", "stmt": {"sql": sql, "args": [_encode(p) for p in params]}}
            for sql, params in statements
        ]
        requests.append({"type": "close"})
        resp = self.client.post(
            self.endpoint,
            headers={"Authorization": f"Bearer {self.token}"},
            json={"requests": requests},
        )
        if resp.status_code >= 400:
            raise TursoError(f"turso http {resp.status_code}: {resp.text[:300]}")
        out: list[Result] = []
        for item in resp.json()["results"][: len(statements)]:
            if item.get("type") != "ok":
                raise TursoError(item.get("error", {}).get("message", "unknown turso error"))
            res = item["response"]["result"]
            cols = [c["name"] for c in res.get("cols", [])]
            rows = [dict(zip(cols, (_decode(c) for c in row))) for row in res.get("rows", [])]
            rid = res.get("last_insert_rowid")
            out.append(
                Result(
                    rows=rows,
                    last_insert_rowid=int(rid) if rid is not None else None,
                    affected=int(res.get("affected_row_count", 0)),
                )
            )
        return out

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Result:
        return self._pipeline([(sql, params)])[0]

    def execute_many(self, statements: Sequence[Statement]) -> list[Result]:
        return self._pipeline(statements)

    def close(self) -> None:
        self.client.close()
