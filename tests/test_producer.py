from fastapi.testclient import TestClient

from tov import producer
from tov.api import create_app
from tov.generate import Writer
from tov.store import Store
from tests.test_all import H, make_settings

CARD = """РЕЖИМ: формат
ФОРМАТ: xray
СЛОЙ: ум
МЫСЛЬ: сайт за 5 тысяч и за 500 тысяч отличается решениями
ХУК: Этот сайт стоит 500 тысяч, и вот за что.
БИТ: что видит владелец
БИТ: что за экраном
БИТ: чем пожертвовал
ПРУФ: кейс #1
ВОЗРАЖЕНИЕ: —
ПОЧЕМУ: есть готовый экран
"""


def make_env(reply):
    settings = make_settings()
    store = Store(":memory:")
    calls = []

    def llm(system, user):
        calls.append((system, user))
        return reply(system, user) if callable(reply) else reply

    app = create_app(settings, store, Writer(llm, settings, store))
    return TestClient(app), store, calls


def test_parse_card_basic():
    cases = [{"id": 1, "title": "Paradise", "body": "x"}]
    c = producer.parse_card(CARD, cases=cases, enabled=["xray"], seconds=30)
    assert c["mode"] == "формат" and c["format"] == "xray" and c["layer"] == "ум"
    assert c["proof"] == {"kind": "case", "case_id": 1, "title": "Paradise"}
    assert c["beats"][0]["hook"] and c["beats"][0]["from"] == 0
    assert len(c["beats"]) == 4 and c["beats"][-1]["to"] == 30


def test_disabled_format_falls_back_to_free():
    c = producer.parse_card(CARD, cases=[{"id": 1, "title": "P", "body": "x"}], enabled=["flags"], seconds=30)
    assert c["format"] == "" and c["mode"] == "свободный"


def test_no_proof_forces_fact_and_objection():
    raw = CARD.replace("ПРУФ: кейс #1", "ПРУФ: нет")
    c = producer.parse_card(raw, cases=[], enabled=["xray"], seconds=30)
    assert c["proof"]["kind"] == "fact" and "пруф" in c["objection"].lower()


def test_unknown_case_id_is_not_trusted():
    c = producer.parse_card(CARD.replace("#1", "#99"), cases=[{"id": 1, "title": "P", "body": "x"}], enabled=["xray"], seconds=30)
    assert c["proof"]["kind"] == "fact"


def test_talk_mode():
    raw = "РЕЖИМ: разговор\nФОРМАТ: —\nОТВЕТ: Это пока не рилс, а наблюдение. Какой случай за этим стоит?"
    c = producer.parse_card(raw, cases=[], enabled=["xray"], seconds=30)
    assert c["mode"] == "разговор" and "случай" in c["reply"] and not c["beats"]


def test_tones_validation():
    assert producer.parse_tones("45,30,15,10")["irony"] == 45
    assert producer.parse_tones("50,50,50,50") == producer.DEFAULT_TONES
    assert producer.parse_formats("none") == []
    assert "court" not in producer.parse_formats(None)


def test_decide_endpoint_sees_cases_rules_and_memory():
    client, store, calls = make_env(CARD)
    store.add_rule(42, "никаких метафор")
    r = client.post("/api/producer/decide", headers=H(), json={"text": "мой сайт", "seconds": 30})
    assert r.status_code == 200 and r.json()["format"] == "xray"
    system, user = calls[-1]
    assert "Product Observer" in system
    assert "#1 Paradise" in user and "никаких метафор" in user
    assert "Product Court" not in user.split("ВКЛЮЧЁННЫЕ ФОРМАТЫ")[1].split("ПРОПОРЦИИ")[0]  # Court выключен по умолчанию


def test_seed_cases_once_and_editable():
    client, store, _ = make_env(CARD)
    cs = client.get("/api/cases", headers=H()).json()["cases"]
    assert [c["title"] for c in cs][0] == "Paradise"
    client.delete(f"/api/cases/{cs[0]['id']}", headers=H())
    assert len(client.get("/api/cases", headers=H()).json()["cases"]) == len(cs) - 1  # не возвращаются
    cid = client.post("/api/cases", headers=H(), json={"title": "Новый", "body": "сделал X"}).json()["id"]
    assert client.put(f"/api/cases/{cid}", headers=H(), json={"title": "Новый2", "body": "сделал Y"}).status_code == 200


def test_argue_stores_rejection_and_memory_reaches_next_call():
    client, store, calls = make_env(CARD)
    card = client.post("/api/producer/decide", headers=H(), json={"text": "мой сайт", "seconds": 30}).json()
    r = client.post("/api/producer/argue", headers=H(), json={"text": "мой сайт", "seconds": 30, "card": card, "instruction": "слабый хук, это поза"})
    assert r.status_code == 200
    assert "ВИКТОР ВОЗРАЖАЕТ: слабый хук, это поза" in calls[-1][1]
    client.post("/api/producer/decide", headers=H(), json={"text": "ещё", "seconds": 30})
    assert "отклонил" in calls[-1][1] and "слабый хук, это поза" in calls[-1][1]


def test_verdict_ok_and_bad_value():
    client, _, _ = make_env(CARD)
    card = {"mode": "формат", "thought": "т"}
    assert client.post("/api/producer/verdict", headers=H(), json={"card": card, "verdict": "ok"}).status_code == 200
    assert client.post("/api/producer/verdict", headers=H(), json={"card": card, "verdict": "x"}).status_code == 422


def test_material_includes_case_body():
    client, _, _ = make_env(CARD)
    client.get("/api/cases", headers=H())
    card = {"proof": {"kind": "case", "case_id": 1}}
    t = client.post("/api/producer/material", headers=H(), json={"text": "моя мысль.", "card": card, "extra": "цифра 5 тысяч"}).json()["text"]
    assert "моя мысль." in t and "Paradise" in t and "5 тысяч" in t


def test_prefs_formats_tones_positioning():
    client, _, _ = make_env(CARD)
    r = client.post("/api/prefs", headers=H(), json={"formats": ["court", "xray"], "tones": {"irony": 40, "thinking": 30, "experiment": 20, "person": 10}, "positioning": "наблюдаю"})
    j = r.json()
    assert j["formats"] == ["court", "xray"] and j["tones"]["experiment"] == 20 and j["positioning"] == "наблюдаю"
    assert client.post("/api/prefs", headers=H(), json={"tones": {"irony": 90, "thinking": 30, "experiment": 20, "person": 10}}).status_code == 422
    assert client.post("/api/prefs", headers=H(), json={"formats": ["nope"]}).status_code == 422
