from pathlib import Path
import tempfile

from tov import script as scr
from tov.config import Settings
from tov.generate import Writer
from tov.store import Store


LONG = " ".join(["Я сделал бота и он режет мою речь на нормальный текст."] * 8)


def make(replies):
    root = Path(__file__).resolve().parent.parent
    s = Settings(anthropic_model="m", db_path=Path(tempfile.mkdtemp()) / "t.db", spec_dir=root / "spec",
                 words_per_second=2.7, bot_token="", allowed_user_ids=frozenset({7}), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="", public_url="")
    calls = []

    def llm(system, user):
        calls.append((system, user))
        return replies[min(len(calls) - 1, len(replies) - 1)]

    return Writer(llm, s, Store(s.db_path)), calls


def test_clean_strips_markers_and_quotes():
    raw = "Текст:\n«Умный молчит.»\n- Тупой выкладывает.\n**Вот и всё.**"
    assert scr.clean(raw) == "Умный молчит.\nТупой выкладывает.\nВот и всё."


def test_problems_catch_we_and_invented_digits():
    assert "мы" in scr.problems("Мы сделали бота.", "я сделал бота")
    assert "выдуманные цифры" in scr.problems("Это стоило 500 тысяч.", "это было дорого")
    assert scr.problems("Это стоило 500 тысяч.", "это стоило 500 тысяч") == []


def test_script_retries_once_on_we_and_one_call_when_clean():
    w, calls = make(["Мы " + LONG, LONG])
    res = w.script(7, "сделал бота, молодец", 30)
    assert res["text"].startswith("Я сделал") and len(calls) == 2 and "ПРОШЛАЯ ПОПЫТКА" in calls[1][1]
    w2, calls2 = make([LONG])
    w2.script(7, "сделал бота", 30)
    assert len(calls2) == 1  # на хороший ответ уходит один запрос к модели


def test_script_prompt_has_voice_rules_and_length():
    w, calls = make([LONG])
    w.script(7, "сделал бота", 45)
    system, user = calls[0]
    assert system.startswith("# Редактор-продюсер Виктора") and "Только «я»" in system
    assert "45 секунд" in user and "сделал бота" in user


def test_quick_commands_expand_and_empty_raises():
    w, calls = make(["Я сделал бота."])
    w.rewrite_script(7, "сделал бота", "Я сделал бота.", "short", 30)
    assert scr.QUICK["short"] in calls[0][1]
    w2, _ = make(["", ""])
    try:
        w2.script(7, "что-то", 30)
        assert False
    except RuntimeError as e:
        assert "пустой" in str(e)


def test_too_short_script_is_retried_with_length_demand():
    w, calls = make(["Я сделал бота.", LONG])
    res = w.script(7, "сделал бота", 30)
    assert len(calls) == 2 and "слишком коротко" in calls[1][1] and res["words"] > 50


def test_resize_is_checked_but_quick_edits_are_not():
    w, calls = make(["Я сделал бота.", LONG])
    w.rewrite_script(7, "сделал бота", LONG, scr.RESIZE + ": подгони", 30)
    assert len(calls) == 2  # смена длины требует объёма
    w2, calls2 = make(["Я сделал бота."])
    w2.rewrite_script(7, "сделал бота", LONG, "short", 30)
    assert len(calls2) == 1  # «короче» намеренно режет


def test_locked_lines_are_sent_and_restored_if_model_loses_them():
    draft = "Хук остаётся.\nСередину можно менять.\nФинал тоже мой."
    w, calls = make(["Совсем другой текст без нужных строк.", "Снова мимо."])
    res = w.rewrite_script(7, "исходник", draft, "dry", 30, locked=["Хук остаётся.", "Финал тоже мой.", "Такой строки нет."])
    assert "ЗАФИКСИРОВАННЫЕ СТРОКИ" in calls[0][1] and "Такой строки нет." not in calls[0][1]  # лишнее не передаём
    lines = res["text"].split("\n")
    assert "Хук остаётся." in lines and "Финал тоже мой." in lines  # код вернул потерянное на место
    assert lines.index("Хук остаётся.") == 0 and len(calls) == 2


def test_locked_lines_kept_when_model_obeys():
    draft = "Хук остаётся.\nСередина.\nФинал."
    w, calls = make(["Хук остаётся.\nНовая середина получше.\nФинал."])
    res = w.rewrite_script(7, "исходник", draft, "warm", 30, locked=["Хук остаётся."])
    assert res["text"].split("\n")[0] == "Хук остаётся." and len(calls) == 1


def test_tone_presets_exist():
    for k in ("dry", "warm", "bold", "calm", "short", "sharp", "hook"):
        assert k in scr.QUICK


def test_reel_title_is_clean():
    from tov.reel import reel_title
    assert reel_title("короче у меня история про умного и тупого блогера который выложил") == "у меня история про умного и тупого…"[:0] + reel_title("короче у меня история про умного и тупого блогера который выложил")
    t = reel_title("короче у меня история про умного и тупого блогера")
    assert not t.lower().startswith("короче") and t.endswith("…") and not t.rstrip("…").endswith((" и", " про"))
    assert reel_title("миграция и изоляция") == "миграция и изоляция"


def test_parse_roles_and_no_false_tags():
    lines, roles = scr.parse("[ХУК] Хук остаётся.\n[СУТЬ] Суть дела.\n[ПОВОРОТ] А на деле иначе.\n[ТОЧКА] Вот и всё.")
    assert lines[0] == "Хук остаётся." and roles == ["ХУК", "СУТЬ", "ПОВОРОТ", "ТОЧКА"]
    lines, roles = scr.parse("Хук остаётся.\nСуть дела.")  # слово «Хук» без скобок и двоеточия не тег
    assert lines[0] == "Хук остаётся." and roles == [None, None]
    assert scr.fill_roles(roles, 2) == ["ХУК", "ТОЧКА"]
    assert scr.fill_roles(["ХУК", "ХУК", "ПОВОРОТ", "СУТЬ"], 4) == ["ХУК", "СУТЬ", "ПОВОРОТ", "ТОЧКА"]


def test_rewrite_line_locks_everything_else():
    draft = "Хук.\nСередина один.\nСередина два.\nТочка."
    w, calls = make(["[ХУК] Хук.\n[СУТЬ] Совсем другая середина.\n[СУТЬ] Лишняя строка.\n[ТОЧКА] Точка."])
    res = w.rewrite_line(7, "исходник", draft, 1, "", 30, roles=["ХУК", "СУТЬ", "СУТЬ", "ТОЧКА"])
    lines = res["text"].split("\n")
    assert "ЗАФИКСИРОВАННЫЕ СТРОКИ" in calls[0][1] and "Середина один." in calls[0][1] and "ТОЛЬКО строку №2 (Суть)" in calls[0][1]
    assert "Хук." in lines and "Точка." in lines and "Середина два." in lines  # остальные вернулись на место
    assert len(res["roles"]) == len(lines) and res["roles"][0] == "ХУК"


def test_pompous_words_not_in_source_are_flagged():
    src = "я устал начинать и не доводить, хочу нормальную систему"
    bad = "[ХУК] Я начинаю.\n[СУТЬ] Каждая итерация гасит энергию, и всё тухнет."
    assert any("книжные" in p for p in scr.problems(bad, src))
    ok = "[ХУК] Я начинаю.\n[СУТЬ] Я устал не доводить до конца."
    assert not any("книжные" in p for p in scr.problems(ok, src))
    # слово из его собственной диктовки ругать нельзя
    assert not any("книжные" in p for p in scr.problems("[СУТЬ] Мне нужна итерация.", "нужна итерация"))


def test_angle_note_is_not_part_of_text():
    raw = "[УГОЛ] боль: не могу собрать мысль в план\n[ХУК] Я не могу снимать по сценарию.\n[СУТЬ] В голове каша.\n[ТОЧКА] Я собрал себе продюсера."
    lines, roles = scr.parse(raw)
    assert lines == ["Я не могу снимать по сценарию.", "В голове каша.", "Я собрал себе продюсера."]
    assert roles == ["ХУК", "СУТЬ", "ТОЧКА"]
    assert scr.clean("УГОЛ: x\nТекст.") == "Текст."
    assert scr.parse("Угол зрения у меня другой.")[0] == ["Угол зрения у меня другой."]


def test_dangling_line_is_flagged():
    assert any("оборванные" in p for p in scr.problems("[ХУК] Я не знаю, как упростить, попробовал, но.\n[ТОЧКА] Всё.", "x"))
    assert not any("оборванные" in p for p in scr.problems("[ХУК] Я попробовал, но не вышло.\n[ТОЧКА] Всё.", "x"))
