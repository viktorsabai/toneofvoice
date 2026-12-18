import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from tov import spec
from tov.api import create_app
from tov.config import ROOT, Settings
from tov.generate import Writer, parse_output, parse_understood
from tov.store import Store
from tov.tg_auth import validate_init_data

TOKEN = "123456:TEST-TOKEN"


def make_settings(**kw) -> Settings:
    base = dict(
        anthropic_model="test",
        db_path=Path(":memory:"),
        spec_dir=ROOT / "spec",
        words_per_second=2.7,
        bot_token=TOKEN,
        allowed_user_ids=frozenset({42}),
        dev_user_id=None,
        stt_base_url="http://stt.invalid",
        stt_api_key="x",
        stt_model="m",
    )
    base.update(kw)
    return Settings(**base)


def sign(fields: dict, token: str = TOKEN) -> str:
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields = {**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()}
    return urlencode(fields)


def init_data(user_id=42, age=0, token=TOKEN) -> str:
    return sign(
        {"auth_date": str(int(time.time()) - age), "user": json.dumps({"id": user_id, "first_name": "V"})},
        token,
    )


# --- проверка подписи Telegram ---
def test_init_data_ok():
    assert validate_init_data(init_data(), TOKEN)["id"] == 42


def test_init_data_wrong_token():
    with pytest.raises(ValueError):
        validate_init_data(init_data(token="1:other"), TOKEN)


def test_init_data_tampered():
    tampered = init_data().replace("%22id%22%3A+42", "%22id%22%3A+43")
    with pytest.raises(ValueError):
        validate_init_data(tampered, TOKEN)


def test_init_data_too_old():
    with pytest.raises(ValueError):
        validate_init_data(init_data(age=10 * 86400), TOKEN)


def test_init_data_no_token_configured():
    with pytest.raises(ValueError):
        validate_init_data(init_data(), "")


# --- спецификация и промпты ---
def test_system_prompt_has_all_parts_and_marks():
    s = spec.build_system_prompt(ROOT / "spec", "b", ["моя фраза"], ["чужая фраза"])
    assert "Ядро голоса" in s
    assert "Режим Б" in s and "Режим А" not in s
    assert "Запреты" in s and "Образцы голоса" in s
    assert "моя фраза" in s and "чужая фраза" in s


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        spec.build_system_prompt(ROOT / "spec", "x")


def test_target_words_scale_with_duration():
    lo15, hi15 = spec.target_words(15, 2.7)
    lo45, hi45 = spec.target_words(45, 2.7)
    assert lo15 < hi15 and lo45 > hi15


def test_regenerate_message_contains_previous_versions_and_reset_instruction():
    m = spec.build_user_message("мысль", 30, 2.7, ["про повара"])
    assert "про повара" in m and "Забудь их полностью" in m
    assert "Забудь" not in spec.build_user_message("мысль", 30, 2.7)


# --- разбор ответов модели ---
def test_parse_output_splits_why_and_finds_facts():
    g = parse_output("Первая фраза. [ФАКТ: кейс клиента] Вторая.\nПОЧЕМУ ТАК: громкий тезис")
    assert g.why == "громкий тезис"
    assert g.text == "Первая фраза. [ФАКТ: кейс клиента] Вторая."
    assert g.missing_facts == ["[ФАКТ: кейс клиента]"]


def test_parse_output_without_why():
    g = parse_output("Просто текст")
    assert g.text == "Просто текст" and g.why == "" and g.missing_facts == []


def test_parse_understood_maps_cyrillic_mode():
    u = parse_understood("ПОНЯЛ: ты умный.\nРЕЖИМ: Г\nПРИЧИНА: есть история")
    assert (u.mode, u.summary, u.reason) == ("g", "ты умный.", "есть история")


def test_parse_understood_falls_back_to_g():
    assert parse_understood("мусор").mode == "g"


# --- хранилище ---
def test_store_marks_and_status():
    s = Store(":memory:")
    s.add_mark(1, "чирикаю нормально", "own")
    s.add_mark(1, "угадай, кто я", "foreign")
    s.add_mark(1, "угадай, кто я", "own")  # перемаркировка
    assert s.list_marks(1, "own") == ["чирикаю нормально", "угадай, кто я"]
    assert s.list_marks(1, "foreign") == []
    assert s.list_marks(2, "own") == []  # чужие данные не видны
    with pytest.raises(ValueError):
        s.add_mark(1, "x", "bad")


def test_approve_marks_idea_done():
    s = Store(":memory:")
    idea = s.add_idea(1, "тема", "сырьё")
    t = s.save_text(1, "g", 30, "текст", idea_id=idea)
    assert s.approve_text(1, t)
    assert s.get_idea(1, idea)["status"] == "done"
    assert not s.approve_text(2, t)  # не свой текст


# --- API ---
class FakeLLM:
    def __init__(self):
        self.calls = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        if system.startswith("# Оценка рилса"):
            return getattr(self, "rate_out", None) or ('Вот оценка: {"verdict": "Слабо, но можно", "scores": {"hook": {"score": 11, "note": "н"}, "hold": {"score": "6", "note": "н"}, '
                                                        '"save": {"score": 4, "note": "н"}, "share": {"score": 5, "note": "н"}, "voice": {"score": 0, "note": "н"}}, '
                                                        '"reach": {"reach": "обычный", "saves": "что-то левое", "shares": "ниже обычного"}, "fix": "Начни с каши в голове"}')
        if system.startswith("Ты помогаешь Виктору"):
            return "ПОНЯЛ: ты про текст.\nРЕЖИМ: г\nПРИЧИНА: личная история"
        return "Текст ролика.\nПОЧЕМУ ТАК: тезис"


@pytest.fixture
def env():
    settings = make_settings()
    store = Store(":memory:")
    llm = FakeLLM()
    writer = Writer(llm, settings, store)
    app = create_app(settings, store, writer, transcriber=lambda s, a, n: "расшифровка")
    return TestClient(app), llm, store


def H(uid=42):
    return {"X-Tg-Init-Data": init_data(uid)}


def test_api_requires_auth(env):
    client, _, _ = env
    assert client.get("/api/ideas").status_code == 401
    assert client.get("/api/ideas", headers={"X-Tg-Init-Data": "hash=bad"}).status_code == 401


def test_api_rejects_unlisted_user(env):
    client, _, _ = env
    assert client.get("/api/ideas", headers=H(uid=7)).status_code == 403


def test_api_full_flow(env):
    client, llm, store = env
    assert client.post("/api/voice", headers=H(), files={"file": ("v.ogg", b"data")}).json() == {"text": "расшифровка"}

    u = client.post("/api/understand", headers=H(), json={"text": "мысль"}).json()
    assert u["mode"] == "g"

    r1 = client.post("/api/generate", headers=H(), json={"text": "мысль", "mode": "g", "seconds": 30}).json()
    assert r1["text"] == "Текст ролика." and r1["why"] == "тезис"

    r2 = client.post(
        "/api/generate",
        headers=H(),
        json={"text": "мысль", "mode": "g", "seconds": 30, "avoid_text_ids": [r1["id"]]},
    ).json()
    assert any("Текст ролика." in c[1] and "Забудь их полностью" in c[1] for c in llm.calls)
    assert r2["id"] != r1["id"]

    assert client.post("/api/marks", headers=H(), json={"phrase": "чирикаю", "kind": "own"}).status_code == 200
    client.post(f"/api/texts/{r2['id']}/revise", headers=H(), json={"instruction": "короче"})
    assert "чирикаю" in llm.calls[-1][0]  # отметки попадают в промпт
    assert "короче" in llm.calls[-1][1]

    assert client.post(f"/api/texts/{r2['id']}/approve", headers=H()).status_code == 200


def test_api_validates_mode_and_seconds(env):
    client, _, _ = env
    bad_mode = client.post("/api/generate", headers=H(), json={"text": "x", "mode": "z", "seconds": 30})
    bad_sec = client.post("/api/generate", headers=H(), json={"text": "x", "mode": "g", "seconds": 99})
    assert bad_mode.status_code == 422 and bad_sec.status_code == 422


def test_api_cannot_read_other_users_text(env):
    client, _, store = env
    tid = store.save_text(99, "g", 30, "чужой текст")
    r = client.post(f"/api/texts/{tid}/revise", headers=H(), json={"instruction": "x"})
    assert r.status_code == 404


def test_check_text_catches_hard_rules():
    from tov import spec
    bad = "Короче, мы сделали. Пруф: это работает. " + "слово " * 10
    probs = spec.check_text(bad, 30, 2.7)
    joined = " ".join(probs)
    assert "мы" in joined and "Пруф" in joined and "паразит" in joined and "коротко" in joined
    ok = ("Я сделал. " + "слово " * 78).strip()
    assert spec.check_text(ok, 30, 2.7) == []


def test_writer_repairs_violations(tmp_path):
    from tov.config import Settings
    from tov.generate import Writer
    from tov.store import Store
    s = Settings(anthropic_model="m", db_path=tmp_path / "t.db", spec_dir=Path(__file__).resolve().parent.parent / "spec", words_per_second=2.7,
                 bot_token="", allowed_user_ids=frozenset(), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="")
    calls = []

    def llm(system, user):
        calls.append(user)
        if "Что исправить" in user:
            return "Я сделал. " + "слово " * 70 + "и тут я понял\nПОЧЕМУ ТАК: хук"
        if system.startswith("Ты редактор-помощник"):
            return "ПОНЯЛ: про мысль\nРЕЖИМ: г\nТЕЗИС: главное\nХУКИ: первый | второй | третий"
        return "Мы сделали " + "слово " * 70 + "и тут я понял\nПОЧЕМУ ТАК: хук"

    w = Writer(llm, s, Store(s.db_path))
    g = w.generate(1, "мысль", "g", 30)
    assert g.text.startswith("Я сделал") and len(calls) == 3  # разбор, текст, починка


def test_analysis_cached_and_hooks_rotate(tmp_path):
    from tov.config import Settings
    from tov.generate import Writer
    from tov.store import Store
    s = Settings(anthropic_model="m", db_path=tmp_path / "t.db", spec_dir=Path(__file__).resolve().parent.parent / "spec",
                 words_per_second=2.7, bot_token="", allowed_user_ids=frozenset(), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="")
    seen = {"analyze": 0, "users": []}

    def llm(system, user):
        if system.startswith("Ты редактор-помощник"):
            seen["analyze"] += 1
            return "ПОНЯЛ: п\nРЕЖИМ: г\nПРИЧИНА: р\nТЕЗИС: т\nХУКИ: один | два | три\nФАКТЫ: ф\nПОВОРОТ: п\nЕГО ФРАЗЫ: е\nВЫБРОСИТЬ: в"
        seen["users"].append(user)
        return "Я сделал. " + "слово " * 70 + "и тут я понял"

    w = Writer(llm, s, Store(s.db_path))
    u = w.understand(1, "сырая мысль")
    assert u.mode == "g" and u.summary == "п"
    w.generate(1, "сырая мысль", "g", 30)
    w.generate(1, "сырая мысль", "g", 30, ["прошлая"])
    assert seen["analyze"] == 1                       # разбор один раз, дальше из кэша
    assert "ПЕРВАЯ ФРАЗА ЭТОЙ ВЕРСИИ (можно слегка сжать, смысл тот же): один" in seen["users"][0]
    assert "ПЕРВАЯ ФРАЗА ЭТОЙ ВЕРСИИ (можно слегка сжать, смысл тот же): два" in seen["users"][1]


def test_mode_checks():
    from tov import spec
    body = "Я так. " + "слово " * 78
    assert any("аналогии" in p for p in spec.check_text(body, 30, 2.7, "b"))
    assert any("поворота" in p for p in spec.check_text(body, 30, 2.7, "g"))
    assert not spec.check_text(body + " это как", 30, 2.7, "b")
    assert spec.check_text(body, 30, 2.7, "a") == []


def test_provocation_mode_and_hook_checks():
    from pathlib import Path
    from tov import spec
    assert "v" in spec.MODES
    body = "Я так. " + "слово " * 78
    assert any("уступки" in p for p in spec.check_text(body, 30, 2.7, "v"))
    assert not spec.check_text(body + " Не всегда.", 30, 2.7, "v")
    long_hook = "слово " * 20 + ". Я так. " + "слово " * 55
    assert any("Первая фраза" in p for p in spec.check_text(long_hook, 30, 2.7))
    sp = Path(__file__).resolve().parent.parent / "spec"
    assert "Механика удержания" in spec.build_system_prompt(sp, "v")


ANALYSIS_FULL = (
    "ПОНЯЛ: п\nРЕЖИМ: г\nПРИЧИНА: р\nТЕЗИС: умному мешает формулировка\nХУКИ: а | б | в\nФАКТЫ: ф\nПОВОРОТ: п\n"
    "ЕГО ФРАЗЫ: е\nВЫБРОСИТЬ: в\nИСПРАВЛЕНИЯ: канализирует депозиты > анализирует гипотезы | ринс > рилс\n"
    "ХРЕБЕТ: тупой выложил | умный молчит | я автоматизировал | этот рилс по тексту бота"
)


DICT = ("Он канализирует депозиты постоянно. Я выложил ролик и получил клиента. Умный в это время анализирует и молчит. "
        "Тупой просто выкладывает ролики. Я собрал приложение для текста. Оно режет мою сбивчивую речь на блоки. "
        "Ну короче. Мне кажется, я просто гений.")
PICKS = {"ХУК": ("#4", "#2", "#7"), "ЗАВЯЗКА": ("#3 / #1", "#3", "#1 / #2"),
         "ПОВОРОТ": ("#5 / #6", "#6", "#5"), "КОНЦОВКА": ("#7", "#2", "#4")}


def _blocks_reply():
    lines = []
    for title, picks in PICKS.items():
        for i, (tone, pick) in enumerate(zip(("вердикт", "признание", "сцена"), picks), 1):
            lines.append(f"{title} {i} ({tone}): {pick}")
    return "\n".join(lines)


def test_extract_parse_resolve_and_guards():
    sents = spec.split_sentences(DICT)
    assert len(sents) == 7 and not any(x.startswith("Ну короче") for x in sents)  # филлер выброшен
    parsed = spec.parse_extract(_blocks_reply(), spec.split_sentences(spec.apply_corrections(DICT, [("канализирует депозиты", "анализирует гипотезы")])))
    assert all(len(parsed[k]) == 3 for k in spec.BLOCK_KEYS)
    assert parsed["hook"][1]["tone"] == "признание"
    # подрезка только из его слов, выдумка отбрасывается в целое предложение
    assert spec.resolve_item("#2=Я выложил ролик", sents) == ("Я выложил ролик", 2)
    assert spec.resolve_item("#2=Я выложил гениальный маркетинговый ролик", sents) == (sents[1], 2)
    # связка: до 8 слов, одна на вариант; повтор предложения и номер вне списка пропускаются
    assert spec.resolve_item("~и тут я понял", sents) == ("и тут я понял", None)
    assert spec.resolve_item("~" + "слово " * 9, sents) == (None, None)
    assert spec.resolve_item("#99", sents) == (None, None)
    two = spec.parse_extract("ХУК 1 (т): ~раз / #2 / #2 / ~два", sents)["hook"][0]["text"]
    assert two == "раз " + sents[1]
    pairs = spec.corrections_from(ANALYSIS_FULL)
    assert pairs == [("канализирует депозиты", "анализирует гипотезы"), ("ринс", "рилс")]
    assert spec.apply_corrections("Он канализирует депозиты, ринс", pairs) == "Он анализирует гипотезы, рилс"
    assert len(spec.spine_from(ANALYSIS_FULL)) == 4


def test_writer_blocks_and_stitch():
    s = make_settings()
    seen = {}

    def llm(system, user):
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS_FULL
        if system == spec.STITCH_SYSTEM:
            return "Склеено. " + user.split("\n")[1]
        seen.setdefault("users", []).append(user)
        seen["system"] = system
        return _blocks_reply()

    w = Writer(llm, s, Store(":memory:"))
    res = w.blocks(1, DICT, 30)
    assert [b["key"] for b in res["blocks"]] == list(spec.BLOCK_KEYS)
    assert all(len(b["variants"]) == 3 for b in res["blocks"])
    assert res["corrections"][0]["to"] == "анализирует гипотезы"
    assert "анализирует гипотезы" in seen["users"][0] and "канализирует" not in seen["users"][0]
    assert "ХРЕБЕТ СЮЖЕТА" in seen["users"][0]
    assert "Сборка рилса из предложений" in seen["system"]
    assert res["blocks"][0]["variants"][0]["text"] == "Тупой просто выкладывает ролики."
    more = w.more_block(1, DICT, 30, "hook", {"turn": "поворот выбран"}, ["старый"], "smooth")
    assert len(more) == 3 and "поворот выбран" in seen["users"][-1] and "слишком гладкими" in seen["users"][-1]
    text = w.stitch(1, {"hook": "хук", "setup": "завязка"}, ["hook"])
    assert text.startswith("Склеено")


def test_stitch_falls_back_when_model_breaks_text():
    w = Writer(lambda s, u: "Мы всё испортили", make_settings(), Store(":memory:"))
    assert w.stitch(1, {"hook": "хук один", "setup": "завязка два"}) == "хук один\nзавязка два"


def test_blocks_fallback_when_model_ignores_format_and_short_dictation():
    w = Writer(lambda s, u: "какая-то ерунда" if not s.startswith("Ты редактор-помощник") else ANALYSIS_FULL,
               make_settings(), Store(":memory:"))
    res = w.blocks(1, DICT, 30)
    assert all(b["variants"] for b in res["blocks"])  # собрано по порядку без модели
    with pytest.raises(RuntimeError):
        w.blocks(1, "Всего одна фраза.", 30)


def test_blocks_api():
    def llm(system, user):
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS_FULL
        if system == spec.STITCH_SYSTEM:
            return "хук склеен\nзавязка склеена"
        return _blocks_reply()

    settings = make_settings()
    store = Store(":memory:")
    client = TestClient(create_app(settings, store, Writer(llm, settings, store), transcriber=lambda s, a, n: "x"))
    r = client.post("/api/blocks", headers=H(), json={"text": DICT + " Ринс.", "seconds": 30}).json()
    assert len(r["blocks"]) == 4 and r["corrections"] and r["spine"]
    assert client.post("/api/blocks", headers=H(), json={"text": DICT, "seconds": 99}).status_code == 422
    m = client.post("/api/blocks/more", headers=H(), json={"text": DICT, "seconds": 30, "block": "end", "avoid": ["a"]}).json()
    assert len(m["variants"]) == 3
    assert client.post("/api/blocks/more", headers=H(), json={"text": DICT, "seconds": 30, "block": "zzz"}).status_code == 422
    st = client.post("/api/stitch", headers=H(), json={"blocks": {"hook": "хук", "setup": "завязка"}}).json()
    assert st["text"].startswith("хук склеен") and st["words"] == 4
    assert client.post("/api/stitch", headers=H(), json={"blocks": {}}).status_code == 422


def test_mood_in_prompt_and_api():
    seen = []

    def llm(system, user):
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS_FULL.replace("РЕЖИМ: г", "РЕЖИМ: в")
        seen.append(user)
        return _blocks_reply()

    settings = make_settings()
    store = Store(":memory:")
    client = TestClient(create_app(settings, store, Writer(llm, settings, store), transcriber=lambda s, a, n: "x"))
    r = client.post("/api/blocks", headers=H(), json={"text": DICT, "seconds": 30}).json()
    assert r["mood"] == "bold" and "Настроение: Дерзко" in seen[-1]  # рекомендация из разбора
    r = client.post("/api/blocks", headers=H(), json={"text": DICT, "seconds": 30, "mood": "dry"}).json()
    assert r["mood"] == "dry" and all(b["mood"] == "dry" for b in r["blocks"]) and "Настроение: Сухая ирония" in seen[-1]
    client.post("/api/blocks/more", headers=H(), json={"text": DICT, "seconds": 30, "block": "hook", "mood": "friend"})
    assert "Настроение: По-дружески" in seen[-1]
    assert [m["key"] for m in client.get("/api/moods", headers=H()).json()["moods"]] == list(spec.MOODS)
    client.post("/api/marks", headers=H(), json={"phrase": "чирикаю", "kind": "own"})
    assert client.get("/api/marks", headers=H()).json()["own"] == ["чирикаю"]
    client.post("/api/marks/delete", headers=H(), json={"phrase": "чирикаю"})
    assert client.get("/api/marks", headers=H()).json()["own"] == []


def test_short_blocks_are_retried_and_flagged():
    long_dict = " ".join(f"Это моя длинная фраза номер {i} про рилсы и клиентов." for i in range(1, 25))
    calls = []

    def llm(system, user):
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS_FULL
        calls.append(user)
        retry = "СЛИШКОМ КОРОТКОЙ" in user
        n = 4 if retry else 1
        total = sum(1 for ln in user.splitlines() if ln.startswith("#"))
        lines = []
        for bi, t in enumerate(("ХУК", "ЗАВЯЗКА", "ПОВОРОТ", "КОНЦОВКА")):
            for v in (1, 2, 3):
                base = bi * 5 + v
                lines.append(f"{t} {v} (подача): " + " / ".join(f"#{(base + k) % total + 1}" for k in range(n)))
        return "\n".join(lines)

    w = Writer(llm, make_settings(), Store(":memory:"))
    res = w.blocks(1, long_dict, 45)
    assert len(calls) == 2 and "СЛИШКОМ КОРОТКОЙ" in calls[1]
    assert res["target_words"] > 100 and res["actual_seconds"] > 25

    # материала в диктовке мало: повторов нет (не из чего добирать), пометка «не добрал» честная
    calls.clear()
    w2 = Writer(llm, make_settings(), Store(":memory:"))
    res2 = w2.blocks(1, DICT, 60)
    assert len(calls) == 1 and res2["short"] is True and res2["actual_seconds"] < 60


def test_arena_runs_models_and_reports_errors(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    settings = make_settings()
    store = Store(":memory:")
    client = TestClient(create_app(settings, store, Writer(lambda s, u: ANALYSIS_FULL if s.startswith("Ты редактор-помощник") else _blocks_reply(),
                                                           settings, store), transcriber=lambda s, a, n: "x"))
    ids = [m["id"] for m in client.get("/api/arena/models", headers=H()).json()["models"]]
    assert "anthropic:claude-haiku-5-5" in ids
    assert client.post("/api/arena", headers=H(), json={"text": DICT, "models": ["anthropic:nope"]}).status_code == 422


def test_extract_parser_tolerates_separators_and_models_without_variants_get_topped_up():
    sents = spec.split_sentences(DICT)
    for body in ("#3, #4", "#3 #4", "#3 + #4", "#3-#4", "3–4", "#3 / #4", "#3; #4"):
        got = spec.parse_extract(f"ПОВОРОТ 1 (т): {body}", sents)["turn"]
        assert got and got[0]["text"] == sents[2] + " " + sents[3], body
    # одинаковые варианты схлопываются
    assert len(spec.parse_extract("ХУК 1 (а): #2\nХУК 2 (б): #2\nХУК 3 (в): #3", sents)["hook"]) == 2
    # недостающие варианты добираются его же фразами, все разные
    topped = spec.top_up_variants([{"tone": "а", "text": sents[0]}], sents, "end")
    assert len(topped) == 3 and len({v["text"] for v in topped}) == 3
    # модель даёт один вариант на блок: перезапрос просит три, итог всё равно три разных
    calls = []

    def llm(system, user):
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS_FULL
        calls.append(user)
        return "\n".join(f"{t} 1 (т): #3" for t in ("ХУК", "ЗАВЯЗКА", "ПОВОРОТ", "КОНЦОВКА"))

    res = Writer(llm, make_settings(), Store(":memory:")).blocks(1, DICT, 30)
    assert len(calls) == 3 and "НЕПОЛНЫЙ" in calls[1]
    assert all(len({v["text"] for v in b["variants"]}) == 3 for b in res["blocks"])


def test_rules_refs_idea_mode_and_done_flow():
    def llm(system, user):
        if system.startswith("Ты продюсер рилсов"):
            return ("ФОРМАТ: 3 флага\nЗАГОЛОВОК: Три зелёных флага продакта\n"
                    "ПУНКТ: Он считает деньги раньше экранов | на каком проекте ты это видел?\n"
                    "ПУНКТ: Он режет скоуп сам | что ты отрезал последним?\nПУНКТ: Он показывает прототип в первый день")
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS_FULL
        return _blocks_reply()

    settings = make_settings()
    store = Store(":memory:")
    client = TestClient(create_app(settings, store, Writer(llm, settings, store), transcriber=lambda s, a, n: "x"))
    plan = client.post("/api/idea/plan", headers=H(), json={"topic": "3 зелёных флага продакта", "takes": "Я люблю цифры."}).json()
    assert plan["format"] == "3 флага" and len(plan["points"]) == 3 and plan["points"][0]["ask"].startswith("на каком")
    pts = [{"claim": p["claim"], "keep": i != 2, "proof": "На Самокате мы считали каждую доставку." if i == 0 else ""} for i, p in enumerate(plan["points"])]
    mat = client.post("/api/idea/material", headers=H(), json={"topic": "3 зелёных флага продакта", "takes": "Я люблю цифры. Скоуп режу сам.", "points": pts}).json()
    assert "Он считает деньги раньше экранов." in mat["text"] and "показывает прототип" not in mat["text"]
    assert "На Самокате мы считали каждую доставку." in mat["text"] and mat["idea_id"]
    assert client.post("/api/idea/material", headers=H(), json={"topic": "т", "points": [{"claim": "х", "keep": False}]}).status_code == 422
    # правила и эталоны попадают в системный промпт
    rid = client.post("/api/rules", headers=H(), json={"body": "Не начинай со слова «слушай»"}).json()["id"]
    assert client.get("/api/rules", headers=H()).json()["rules"][0]["body"].startswith("Не начинай")
    blocks = client.post("/api/blocks", headers=H(), json={"text": DICT, "seconds": 30}).json()
    state = {"blocks": [{**b, "idx": 0, "locked": False} for b in blocks["blocks"]]}
    reel_id = client.post("/api/reels", headers=H(), json={"raw_text": DICT, "seconds": 30, "mood": "dry", "state": state}).json()["id"]
    assert client.post(f"/api/reels/{reel_id}/done", headers=H()).json() == {"ok": True}
    refs = client.get("/api/refs", headers=H()).json()["refs"]
    assert len(refs) == 1 and refs[0]["mood"] == "dry"
    sysm = Writer(llm, settings, store)._blocks_system(42)
    assert "Не начинай со слова" in sysm and refs[0]["body"] in sysm
    client.delete(f"/api/rules/{rid}", headers=H())
    client.delete(f"/api/refs/{refs[0]['id']}", headers=H())
    assert client.get("/api/rules", headers=H()).json()["rules"] == [] and client.get("/api/refs", headers=H()).json()["refs"] == []


def test_script_endpoints(env):
    client, llm, store = env
    r = client.post("/api/script", headers=H(), json={"text": "мысль про бота", "seconds": 30})
    assert r.status_code == 200, r.text
    first = r.json()
    for instr in ("short", "sharp", "hook", "dry", "warm", "bold", "calm", "сделай злее"):
        r2 = client.post("/api/script/revise", headers=H(), json={"text": "мысль про бота", "draft": first["text"], "instruction": instr, "seconds": 45, "locked": [first["text"].split("\n")[0]]})
        assert r2.status_code == 200, (instr, r2.text)
        assert r2.json()["text"]


def test_script_line_endpoint(env):
    client, llm, store = env
    first = client.post("/api/script", headers=H(), json={"text": "мысль про бота", "seconds": 30}).json()
    assert first["roles"] and len(first["roles"]) == len(first["text"].split("\n"))
    r = client.post("/api/script/line", headers=H(), json={"text": "мысль про бота", "draft": first["text"], "roles": first["roles"], "index": 0, "seconds": 30})
    assert r.status_code == 200, r.text
    assert client.post("/api/script/line", headers=H(), json={"text": "м", "draft": first["text"], "index": 99, "seconds": 30}).status_code == 422


def test_rate_endpoint(env):
    client, llm, _ = env
    r = client.post("/api/script/rate", headers=H(), json={"text": "Я не могу снимать.\nВ голове каша.", "seconds": 30})
    assert r.status_code == 200, r.text
    d = r.json()
    assert [x["score"] for x in d["scores"]] == [10, 6, 4, 5, 1]  # зажато в 1..10
    assert d["fix"] == "Начни с каши в голове"
    assert [x["value"] for x in d["reach"]] == ["обычный", "обычный", "ниже обычного"]  # левое значение заменено
    llm.rate_out = "не json"
    assert client.post("/api/script/rate", headers=H(), json={"text": "т", "seconds": 30}).status_code == 502
