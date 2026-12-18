"""Проверяем, что Store одинаково работает на SQLite и на Turso (по HTTP).

Настоящий Turso в тестах не нужен: ниже подставной сервер, который понимает
формат /v2/pipeline и исполняет запросы в SQLite в памяти.
"""
import json
import sqlite3

import httpx
import pytest

from tov.db import TursoDb, TursoError
from tov.store import Store

TOKEN = "secret-token"


def _decode_arg(a):
    t = a["type"]
    if t == "null":
        return None
    if t == "integer":
        return int(a["value"])
    if t == "float":
        return float(a["value"])
    return a["value"]


def _encode_cell(v):
    if v is None:
        return {"type": "null"}
    if isinstance(v, int):
        return {"type": "integer", "value": str(v)}
    if isinstance(v, float):
        return {"type": "float", "value": v}
    return {"type": "text", "value": v}


def make_fake_turso(seen: list):
    conn = sqlite3.connect(":memory:", check_same_thread=False)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, text="unauthorized")
        results = []
        for req in json.loads(request.content)["requests"]:
            if req["type"] == "close":
                results.append({"type": "ok", "response": {"type": "close"}})
                continue
            args = [_decode_arg(a) for a in req["stmt"]["args"]]
            try:
                cur = conn.execute(req["stmt"]["sql"], args)
            except sqlite3.Error as exc:
                results.append({"type": "error", "error": {"message": str(exc)}})
                break
            cols = [{"name": d[0]} for d in (cur.description or [])]
            rows = [[_encode_cell(v) for v in row] for row in cur.fetchall()] if cur.description else []
            conn.commit()
            results.append(
                {
                    "type": "ok",
                    "response": {
                        "type": "execute",
                        "result": {
                            "cols": cols,
                            "rows": rows,
                            "affected_row_count": max(cur.rowcount, 0),
                            "last_insert_rowid": str(cur.lastrowid) if cur.lastrowid else None,
                        },
                    },
                }
            )
        return httpx.Response(200, json={"baton": None, "base_url": None, "results": results})

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture(params=["sqlite", "turso"])
def store(request):
    if request.param == "sqlite":
        return Store(":memory:")
    return Store(TursoDb("libsql://db-org.turso.io", TOKEN, client=make_fake_turso([])))


def test_ideas_texts_and_approval(store):
    idea = store.add_idea(1, "тема", "сырьё", "работа")
    assert [i["title"] for i in store.list_ideas(1)] == ["тема"]
    t1 = store.save_text(1, "g", 30, "первый", "why", idea)
    t2 = store.save_text(1, "b", 15, "второй", "", idea)
    assert [t["body"] for t in store.list_texts(1, idea)] == ["второй", "первый"]
    assert store.get_text(1, t1)["why"] == "why"
    assert store.get_text(2, t1) is None
    assert store.approve_text(1, t2)
    assert store.get_text(1, t2)["approved"] == 1
    assert store.get_idea(1, idea)["status"] == "done"
    assert not store.approve_text(2, t2)


def test_marks_upsert_and_isolation(store):
    store.add_mark(1, "чирикаю нормально", "own")
    store.add_mark(1, "угадай, кто я", "foreign")
    store.add_mark(1, "угадай, кто я", "own")
    assert store.list_marks(1, "own") == ["чирикаю нормально", "угадай, кто я"]
    assert store.list_marks(1, "foreign") == []
    assert store.list_marks(2, "own") == []


def test_set_idea_status(store):
    idea = store.add_idea(1, "a", "b")
    assert store.set_idea_status(1, idea, "done")
    assert not store.set_idea_status(2, idea, "done")
    with pytest.raises(ValueError):
        store.set_idea_status(1, idea, "weird")


def test_turso_url_and_auth_header():
    seen = []
    db = TursoDb("libsql://db-org.turso.io/", TOKEN, client=make_fake_turso(seen))
    db.execute("SELECT 1")
    assert str(seen[0].url) == "https://db-org.turso.io/v2/pipeline"


def test_turso_bad_token_raises():
    db = TursoDb("https://x.turso.io", "wrong", client=make_fake_turso([]))
    with pytest.raises(TursoError):
        db.execute("SELECT 1")


def test_turso_sql_error_raises():
    db = TursoDb("https://x.turso.io", TOKEN, client=make_fake_turso([]))
    with pytest.raises(TursoError):
        db.execute("SELECT * FROM no_such_table")


def test_turso_roundtrip_types():
    db = TursoDb("https://x.turso.io", TOKEN, client=make_fake_turso([]))
    db.execute("CREATE TABLE t (i INTEGER, f REAL, s TEXT, n TEXT)")
    db.execute("INSERT INTO t VALUES (?,?,?,?)", (5, 1.5, "привет", None))
    row = db.execute("SELECT * FROM t").rows[0]
    assert row == {"i": 5, "f": 1.5, "s": "привет", "n": None}
