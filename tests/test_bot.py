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


def make():
    root = Path(__file__).resolve().parent.parent
    s = Settings(anthropic_model="m", db_path=Path(tempfile.mkdtemp()) / "t.db", spec_dir=root / "spec",
                 words_per_second=2.7, bot_token="123:abc", allowed_user_ids=frozenset({7}), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="", public_url="https://app.test")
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
    return [b["callback_data"] for row in kb for b in row if "callback_data" in b]


def test_voice_to_reel_flow():
    bot, tg, store = make()
    bot.handle(msg(voice={"file_id": "f"}))
    assert tg.sent[0][0].startswith("<b>Услышал</b>") and "<blockquote expandable>" in tg.sent[0][0]
    body, kb = tg.sent[1]
    assert "<b>Понял так</b>" in body and "<s>ринс</s> → <b>рилс</b>" in body and "<b>Выброшу</b>" in body
    # одна кнопка «собрать сразу» с рекомендованным настроением и длиной по умолчанию
    quick = kb[0][0]
    assert quick["text"] == "★ Дерзко · 30 с: собрать сразу" and quick["callback_data"].startswith("g:") and quick["callback_data"].endswith(":bold:30")
    # «настроить» открывает настроения, потом длины (в том числе 60)
    bot.handle(cb(kb[1][0]["callback_data"]))
    moods = kb_data(tg.edited[-1][1])
    assert [m.split(":")[2] for m in moods] == list(spec.MOODS) and tg.edited[-1][1][2][0]["text"] == "Дерзко"
    bot.handle(cb(moods[1]))
    lens = kb_data(tg.edited[-1][1])
    assert "Какая длина" in tg.edited[-1][0] and any(x.endswith(":60") for x in lens)
    bot.handle(cb(quick["callback_data"]))
    text, kb = tg.sent[-1]
    assert "<b>Рилс</b> · 30 с" in text and "<b>▸ ХУК · 0–4 с · 1/3</b>" in text and "<blockquote>Тупой просто выкладывает ролик.</blockquote>" in text
    ids = kb_data(kb)
    assert [b["text"] for b in kb[0]] == ["✓ Хук", "Завязка", "Поворот", "Концовка"]
    assert kb[-1][0]["web_app"]["url"].startswith("https://app.test/?reel=")
    assert len([b for row in kb for b in row]) == 12  # 12 кнопок вместо 17
    rid = int(ids[0].split(":")[1])
    # выбрали вкладку «Поворот»: сообщение обновилось на месте, подсвечен он
    bot.handle(cb(f"r:{rid}:turn:s", mid=tg.sent[-1] and 1))
    assert "<b>▸ ПОВОРОТ" in tg.edited[-1][0] and kb_data(tg.edited[-1][1])[5].startswith(f"r:{rid}:turn:")
    # листаем вариант выбранного блока
    bot.handle(cb(f"r:{rid}:turn:n"))
    st = store.get_reel(7, rid)["state"]
    assert R_block_idx(st, "turn") == 1
    # новые варианты и другое настроение только для этого блока
    bot.handle(cb(f"r:{rid}:turn:m"))
    assert len(R_block(st := store.get_reel(7, rid)["state"], "turn")["variants"]) >= 4
    bot.handle(cb(f"r:{rid}:end:t"))
    assert "в каком настроении" in str(tg.edited[-1][1])
    bot.handle(cb(f"u:{rid}:end:dry"))
    assert R_block(store.get_reel(7, rid)["state"], "end")["mood"] == "dry"
    # склейка: отдельное сообщение, текст в <code> (копируется нажатием)
    bot.handle(cb(f"s:{rid}"))
    assert tg.sent[-1][0].startswith("<b>Склеено</b>") and "<code>" in tg.sent[-1][0]
    # «Забрать»: статус, эталон, текст для копирования
    bot.handle(cb(f"d:{rid}"))
    assert store.get_reel(7, rid)["status"] == "done" and len(store.list_refs(7)) == 1
    assert tg.sent[-1][0].startswith("<b>Готово</b>")


def R_block(st, key):
    return next(b for b in st["blocks"] if b["key"] == key)


def R_block_idx(st, key):
    return R_block(st, key)["idx"]


def test_drafts_command_lists_and_reopens():
    bot, tg, store = make()
    bot.handle(msg(text="/drafts"))
    assert "Черновиков пока нет" in tg.sent[-1][0]
    store.set_pref(7, "seconds", "45")
    bot.handle(msg(text=DICT))
    assert "45 с: собрать сразу" in tg.sent[-1][1][0][0]["text"]  # длина по умолчанию из настроек
    bot.handle(cb(tg.sent[-1][1][0][0]["callback_data"]))
    bot.handle(msg(text="/drafts"))
    text, kb = tg.sent[-1]
    assert text == "Черновики:" and "45 с" in kb[0][0]["text"]
    n = len(tg.sent)
    bot.handle(cb(kb[0][0]["callback_data"]))
    assert len(tg.sent) == n + 1  # рилс показан заново одним сообщением
