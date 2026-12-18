from pathlib import Path
import tempfile

from tov import script as scr
from tov.config import Settings
from tov.generate import Writer
from tov.store import Store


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
    w, calls = make(["Мы сделали бота.\nМы молодцы.", "Я сделал бота.\nЯ молодец."])
    res = w.script(7, "сделал бота, молодец", 30)
    assert res["text"].startswith("Я сделал") and len(calls) == 2 and "ПРОШЛАЯ ПОПЫТКА" in calls[1][1]
    w2, calls2 = make(["Я сделал бота.\nЯ молодец."])
    w2.script(7, "сделал бота", 30)
    assert len(calls2) == 1  # на хороший ответ уходит один запрос к модели


def test_script_prompt_has_voice_rules_and_length():
    w, calls = make(["Я сделал бота."])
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
