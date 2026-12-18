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


def make():
    root = Path(__file__).resolve().parent.parent
    s = Settings(anthropic_model="m", db_path=Path(tempfile.mkdtemp()) / "t.db", spec_dir=root / "spec",
                 words_per_second=2.7, bot_token="123:abc", allowed_user_ids=frozenset({7}), dev_user_id=None,
                 stt_base_url="", stt_api_key="", stt_model="")
    store = Store(s.db_path)

    def llm(system, user):
        if system.startswith("Ты помогаешь Виктору"):
            return "ПОНЯЛ: про бота\nРЕЖИМ: г\nПРИЧИНА: личная история"
        return "Я сделал бота.\nПОЧЕМУ ТАК: хук"

    tg = FakeTg()
    bot = Bot(s, store, Writer(llm, s, store), tg, lambda settings, audio, name: "наговорил мысль")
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
    assert not tg.sent


def test_voice_to_result_flow():
    bot, tg, store = make()
    bot.handle(msg(voice={"file_id": "f"}))
    assert tg.sent[0][0].startswith("Услышал")
    assert "Понял так" in tg.sent[1][0]
    kb = tg.sent[1][1]
    data = kb[0][0]["callback_data"]
    assert data.startswith("g:")           # рекомендованный режим одной кнопкой
    bot.handle(cb(data))
    text, kb = tg.sent[-2]
    assert text.startswith("Я сделал бота") and "слов" not in text  # текст отдельно, без приписок
    kb = tg.sent[-1][1]
    ids = [b["callback_data"] for row in kb for b in row]
    assert any(i.startswith("a:") for i in ids) and any(i.startswith("n:") for i in ids)
    # новая версия не падает и сохраняет второй текст
    bot.handle(cb([i for i in ids if i.startswith("n:")][0]))
    assert len(store.list_texts(7)) == 2
    # правка: сначала кнопка, потом сообщение
    fix = [i for i in ids if i.startswith("f:")][0]
    bot.handle(cb(fix))
    bot.handle(msg(text="короче"))
    assert len(store.list_texts(7)) == 3


def test_mode_then_duration():
    bot, tg, _ = make()
    bot.handle(msg(text="какая-то мысль"))
    modes = [b["callback_data"] for row in tg.sent[-1][1] for b in row]
    m = [x for x in modes if x.startswith("m:")][0]
    bot.handle(cb(m))
    assert "Какая длина" in tg.edited[-1][0]
