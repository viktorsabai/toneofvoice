from tov import spec
from tov.bot import Bot, webhook_secret
from tov.config import Settings
from tov.generate import Writer
from tov.store import Store
from pathlib import Path
import tempfile


class FakeTg:
    def __init__(self):
        self.sent, self.edited, self.answers = [], [], []

    def send(self, chat_id, text, keyboard=None, html=False):
        self.sent.append((text, keyboard)); return {"message_id": len(self.sent)}

    def edit(self, chat_id, message_id, text, keyboard=None, html=False):
        self.edited.append((text, keyboard))

    def answer(self, cid, text=""):
        self.answers.append(text)

    def typing(self, chat_id): pass

    def download(self, file_id): return b"audio"


ANALYSIS = ("ПОНЯЛ: про бота\nРЕЖИМ: в\nПРИЧИНА: спорная мысль\nТЕЗИС: главное\nХУКИ: а | б | в\nФАКТЫ: ф\n"
            "ПОВОРОТ: п\nЕГО ФРАЗЫ: е\nВЫБРОСИТЬ: лишнее\nИСПРАВЛЕНИЯ: ринс > рилс\nХРЕБЕТ: раз | два | три | четыре")


DICT = ("Умный анализирует и молчит. Тупой просто выкладывает ролик. Я собрал приложение для текста. "
        "Оно режет мою сбивчивую речь. Мне кажется, я просто гений. Клиенты приходят сами.")
PICKS = {"ХУК": ("#2", "#5", "#1"), "ЗАВЯЗКА": ("#1", "#6", "#2"), "ПОВОРОТ": ("#3, #4", "#3", "#4"), "КОНЦОВКА": ("#5", "#6", "#1")}


def blocks_reply():
    return "\n".join(f"{t} {i} (подача {i}): {p}" for t, picks in PICKS.items() for i, p in enumerate(picks, 1))


SCRIPT_REPLY = "Умный анализирует и молчит.\nТупой просто выкладывает ролик.\nЯ собрал приложение, которое режет мою речь.\nКлиенты приходят сами."


def make():
    root = Path(__file__).resolve().parent.parent
    s = Settings(anthropic_model="m", db_path=Path(tempfile.mkdtemp()) / "t.db", spec_dir=root / "spec",
                 words_per_second=2.7, bot_token="123:abc", allowed_user_ids=frozenset({7}), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="", public_url="https://app.test")
    store = Store(s.db_path)

    def llm(system, user):
        if system.startswith("# Редактор-продюсер Виктора"):
            if "ПРАВКА ОТ ВИКТОРА" in user:
                return "Умный молчит.\nТупой выкладывает."
            return SCRIPT_REPLY
        if system.startswith("Ты редактор-помощник"):
            return ANALYSIS
        if system == spec.STITCH_SYSTEM:
            return "склеено"
        return blocks_reply()

    tg = FakeTg()
    bot = Bot(s, store, Writer(llm, s, store), tg, lambda settings, audio, name: DICT)
    return bot, tg, store


def msg(**kw):
    return {"message": {"from": {"id": 7}, "chat": {"id": 7}, **kw}}


def cb(data, mid=5):
    return {"callback_query": {"id": "c1", "from": {"id": 7}, "data": data,
                               "message": {"message_id": mid, "chat": {"id": 7}}}}


def test_secret_is_stable_and_token_bound():
    assert webhook_secret("a") == webhook_secret("a") != webhook_secret("b")


def test_stranger_ignored():
    bot, tg, _ = make()
    bot.handle({"message": {"from": {"id": 99}, "chat": {"id": 99}, "text": "hi"}})
    assert len(tg.sent) == 1 and "99" in tg.sent[0][0] and "ALLOWED_USER_IDS" in tg.sent[0][0]


def kb_data(kb):
    return [b["callback_data"] for row in kb for b in row if "callback_data" in b]


def test_voice_to_script_flow():
    bot, tg, store = make()
    bot.handle(msg(voice={"file_id": "f"}))
    assert tg.sent[0][0].startswith("<b>Услышал</b>") and "<blockquote expandable>" in tg.sent[0][0]
    body, kb = tg.sent[1]
    assert body.startswith("Умный анализирует и молчит.") and "Клиенты приходят сами." in body and "слов</i>" in body
    assert [b["text"] for b in kb[0]] == ["Короче", "Жёстче", "Другой хук"]
    assert [b["text"] for b in kb[1]] == ["Суше", "Теплее", "Дерзче", "Спокойнее"]
    assert [b["text"] for b in kb[2]] == ["15 с", "✓ 30 с", "45 с", "60 с"]
    assert kb[-1][0]["web_app"]["url"] == "https://app.test"
    idea = store.list_ideas(7)[0]["id"]
    # быстрая правка меняет сообщение на месте
    bot.handle(cb(f"x:{idea}:short"))
    assert tg.edited[-1][0].startswith("Умный молчит.\nТупой выкладывает.")
    # другая длина: подсвечена новая
    bot.handle(cb(f"xl:{idea}:45"))
    assert [b["text"] for b in tg.edited[-1][1][2]] == ["15 с", "30 с", "✓ 45 с", "60 с"]
    bot.handle(cb(f"x:{idea}:dry"))  # подача тоже быстрая правка
    assert tg.edited[-1][0].startswith("Умный молчит.")


def test_say_it_differently_then_new_thought():
    bot, tg, store = make()
    bot.handle(msg(text=DICT))
    idea = store.list_ideas(7)[0]["id"]
    bot.handle(cb(f"xs:{idea}"))
    assert "Что поправить" in tg.sent[-1][0]
    bot.handle(msg(text="сделай злее"))
    assert tg.sent[-1][0].startswith("Умный молчит.")  # правка, а не новая мысль
    assert len(store.list_ideas(7)) == 1
    bot.handle(msg(text="совсем другая мысль про кофе"))
    assert len(store.list_ideas(7)) == 2  # дальше снова новая мысль


def test_drafts_list_and_reopen_old_reel():
    from tov import reel as R
    bot, tg, store = make()
    bot.handle(msg(text="/drafts"))
    assert "Черновиков пока нет" in tg.sent[-1][0]
    result = bot.writer.blocks(7, DICT, 45, None)
    rid = store.save_reel(7, title="т", raw_text=DICT, seconds=45, mood=result["mood"], state=R.new_state(result))
    bot.handle(msg(text="/drafts"))
    text, kb = tg.sent[-1]
    assert text == "Черновики:" and "45 с" in kb[0][0]["text"]
    n = len(tg.sent)
    bot.handle(cb(kb[0][0]["callback_data"]))
    assert len(tg.sent) == n + 1 and "<b>Рилс</b> · 45 с" in tg.sent[-1][0]


def R_block(st, key):
    return next(b for b in st["blocks"] if b["key"] == key)


def R_block_idx(st, key):
    return R_block(st, key)["idx"]
