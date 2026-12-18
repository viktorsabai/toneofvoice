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

    def send(self, chat_id, text, keyboard=None):
        self.sent.append((text, keyboard)); return {"message_id": len(self.sent)}

    def edit(self, chat_id, message_id, text, keyboard=None):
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


def make():
    root = Path(__file__).resolve().parent.parent
    s = Settings(anthropic_model="m", db_path=Path(tempfile.mkdtemp()) / "t.db", spec_dir=root / "spec",
                 words_per_second=2.7, bot_token="123:abc", allowed_user_ids=frozenset({7}), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="")
    store = Store(s.db_path)

    def llm(system, user):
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
    return [b["callback_data"] for row in kb for b in row]


def test_voice_to_reel_flow():
    bot, tg, store = make()
    bot.handle(msg(voice={"file_id": "f"}))
    assert tg.sent[0][0].startswith("Услышал")
    body, kb = tg.sent[1]
    assert "Понял так" in body and "ринс → рилс" in body and "Выброшу" in body
    moods = kb_data(kb)
    assert [m.split(":")[2] for m in moods] == list(spec.MOODS) and kb[2][0]["text"].startswith("★")  # в = дерзко рекомендуется
    bot.handle(cb(moods[0]))
    assert "Какая длина" in tg.edited[-1][0]
    lens = kb_data(tg.edited[-1][1])
    assert [x for x in lens if x.startswith("g:")] and any(x.endswith(":60") for x in lens)
    bot.handle(cb([x for x in lens if x.endswith(":30")][0]))
    text, _ = tg.sent[-2]
    assert text == "\n".join(["Тупой просто выкладывает ролик.", "Умный анализирует и молчит.",
                              "Я собрал приложение для текста. Оно режет мою сбивчивую речь.", "Мне кажется, я просто гений."])
    meta, kb = tg.sent[-1]
    assert "30 с" in meta
    ids = kb_data(kb)
    assert any(i.endswith(":hook:n") for i in ids) and any(i.startswith("s:") for i in ids) and any(i.startswith("d:") for i in ids)
    rid = int(ids[0].split(":")[1])
    # листаем хук, текст обновляется на месте
    bot.handle(cb([i for i in ids if i.endswith(":hook:n")][0]))
    assert store.get_reel(7, rid)["state"]["blocks"][0]["idx"] == 1
    assert any(t.startswith("Мне кажется") for t, _ in tg.edited)
    # новые варианты и другое настроение для одного блока
    bot.handle(cb(f"r:{rid}:turn:m"))
    assert len(store.get_reel(7, rid)["state"]["blocks"][2]["variants"]) == 6
    bot.handle(cb(f"r:{rid}:end:t"))
    assert "в каком настроении" in tg.edited[-1][0]
    bot.handle(cb(f"u:{rid}:end:dry"))
    assert store.get_reel(7, rid)["state"]["blocks"][3]["mood"] == "dry"
    # склейка и «забрать»
    bot.handle(cb(f"s:{rid}"))
    assert tg.sent[-1][0].startswith("Мне кажется")  # модель выдала слишком короткое, взята простая сборка
    bot.handle(cb(f"d:{rid}"))
    assert store.get_reel(7, rid)["status"] == "done"


def test_drafts_command_lists_and_reopens():
    bot, tg, store = make()
    bot.handle(msg(text="/drafts"))
    assert "Черновиков пока нет" in tg.sent[-1][0]
    bot.handle(msg(text=DICT))
    bot.handle(cb(kb_data(tg.sent[-1][1])[0]))
    bot.handle(cb([x for x in kb_data(tg.edited[-1][1]) if x.endswith(":45")][0]))
    bot.handle(msg(text="/drafts"))
    text, kb = tg.sent[-1]
    assert text == "Черновики:" and "45 с" in kb[0][0]["text"]
    n = len(tg.sent)
    bot.handle(cb(kb[0][0]["callback_data"]))
    assert len(tg.sent) == n + 2  # текст и кнопки показаны заново
