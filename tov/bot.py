"""Бот в чате Telegram: скинул голосовое, получил текст. Всё то же, что в мини-апе, но без выхода из чата.

Telegram шлёт обновления на POST /api/telegram (вебхук). Состояние хранится в базе:
мысль лежит в таблице ideas, а в кнопках только короткие id.
"""
from __future__ import annotations

import hashlib
import hmac

import httpx

from . import reel as R
from . import spec
from .config import Settings
from .generate import Writer
from .store import Store

API = "https://api.telegram.org"
MOOD_NAMES = {k: v["title"] for k, v in spec.MOODS.items()}
DEFAULT_SECONDS = 30

WELCOME = (
    "Скинь голосовое или напиши мысль. Я пойму, что в ней, и предложу настроение.\n\n"
    "Дальше выбираешь настроение и длину, и получаешь рилс из четырёх блоков: хук, завязка, поворот, концовка. "
    "Каждый блок можно листать, обновлять и переписывать в другом настроении.\n\n"
    "/drafts: твои черновики."
)


def webhook_secret(bot_token: str) -> str:
    """Секрет вебхука выводится из токена бота, отдельная переменная не нужна."""
    return hmac.new(bot_token.encode(), b"tov-webhook", hashlib.sha256).hexdigest()[:40]


class TgClient:
    def __init__(self, token: str, http: httpx.Client | None = None):
        self.token = token
        self.http = http or httpx.Client(timeout=60)

    def call(self, method: str, **params) -> dict:
        r = self.http.post(f"{API}/bot{self.token}/{method}", json=params)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"telegram {method}: {data.get('description')}")
        return data["result"]

    def send(self, chat_id: int, text: str, keyboard: list | None = None) -> dict:
        p = {"chat_id": chat_id, "text": text}
        if keyboard:
            p["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", **p)

    def edit(self, chat_id: int, message_id: int, text: str, keyboard: list | None = None) -> None:
        p = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if keyboard:
            p["reply_markup"] = {"inline_keyboard": keyboard}
        self.call("editMessageText", **p)

    def answer(self, callback_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    def typing(self, chat_id: int) -> None:
        try:
            self.call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:
            pass

    def download(self, file_id: str) -> bytes:
        info = self.call("getFile", file_id=file_id)
        r = self.http.get(f"{API}/file/bot{self.token}/{info['file_path']}")
        r.raise_for_status()
        return r.content

    def webhook_info(self) -> dict:
        return self.call("getWebhookInfo")

    def set_webhook(self, url: str, secret: str) -> None:
        self.call("setWebhook", url=url, secret_token=secret, allowed_updates=["message", "callback_query"])


def _btn(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def moods_keyboard(idea_id: int, rec: str | None) -> list:
    return [[_btn(("★ " if k == rec else "") + MOOD_NAMES[k], f"m:{idea_id}:{k}")] for k in spec.MOODS]


def duration_keyboard(idea_id: int, mood: str) -> list:
    return [
        [_btn(f"{d} с", f"g:{idea_id}:{mood}:{d}") for d in spec.DURATIONS],
        [_btn("‹ Другое настроение", f"o:{idea_id}")],
    ]


def reel_keyboard(rid: int, state: dict) -> list:
    rows = []
    for b in state["blocks"]:
        n, total = b["idx"] + 1, len(b["variants"])
        rows.append([
            _btn("‹", f"r:{rid}:{b['key']}:p"),
            _btn(f"{b['title']} {n}/{total}", f"r:{rid}:{b['key']}:t"),
            _btn("›", f"r:{rid}:{b['key']}:n"),
            _btn("Ещё", f"r:{rid}:{b['key']}:m"),
        ])
    rows.append([_btn("Склеить швы", f"s:{rid}"), _btn("Забрать", f"d:{rid}")])
    return rows


def block_mood_keyboard(rid: int, key: str, current: str) -> list:
    rows = [[_btn(("✓ " if k == current else "") + MOOD_NAMES[k], f"u:{rid}:{key}:{k}")] for k in spec.MOODS]
    rows.append([_btn("‹ Назад к рилсу", f"b:{rid}")])
    return rows


class Bot:
    def __init__(self, settings: Settings, store: Store, writer: Writer, tg: TgClient, transcriber):
        self.s = settings
        self.store = store
        self.writer = writer
        self.tg = tg
        self.transcribe = transcriber

    # --- вход ---
    def handle(self, update: dict) -> None:
        msg = update.get("message")
        cb = update.get("callback_query")
        user = (msg or cb or {}).get("from") or {}
        uid = user.get("id")
        if uid is None:
            return
        if uid not in self.s.allowed_user_ids:
            # не молчим: иначе «бот не отвечает» неотличимо от неверной настройки
            chat = (msg or {}).get("chat", {}).get("id")
            if chat:
                try:
                    self.tg.send(chat, f"Нет доступа. Твой Telegram id: {uid}. Его нужно добавить в ALLOWED_USER_IDS.")
                except Exception:
                    pass
            return
        chat_id = (msg or cb["message"])["chat"]["id"] if (msg or cb.get("message")) else uid
        try:
            if cb:
                self._callback(uid, chat_id, cb)
            elif msg:
                self._message(uid, chat_id, msg)
        except Exception as exc:  # показываем причину в чате, а не молчим
            self.tg.send(chat_id, f"Не получилось: {exc}")

    # --- сообщения ---
    def _message(self, uid: int, chat_id: int, msg: dict) -> None:
        text = (msg.get("text") or "").strip()
        if text.startswith("/start") or text.startswith("/help"):
            self.tg.send(chat_id, WELCOME)
            return
        if text.startswith("/drafts"):
            self._drafts(uid, chat_id)
            return
        file_id = None
        for key in ("voice", "audio", "video_note"):
            if msg.get(key):
                file_id = msg[key]["file_id"]
        if file_id:
            self.tg.typing(chat_id)
            audio = self.tg.download(file_id)
            text = self.transcribe(self.s, audio, "voice.ogg")
            if not text:
                self.tg.send(chat_id, "Ничего не расслышал. Попробуй ещё раз.")
                return
            self.tg.send(chat_id, f"Услышал:\n{text}")
        if not text:
            self.tg.send(chat_id, "Скинь голосовое или напиши текстом.")
            return
        self._new_thought(uid, chat_id, text)

    def _new_thought(self, uid: int, chat_id: int, text: str) -> None:
        self.tg.typing(chat_id)
        idea_id = self.store.add_idea(uid, R.reel_title(text), text)
        u = self.writer.understand(uid, text)
        body = f"Понял так: {u.summary}"
        thesis = spec.grab_label(u.analysis, "ТЕЗИС")
        if thesis:
            body += f"\n\nГлавная мысль: {thesis}"
        pairs = spec.corrections_from(u.analysis)
        if pairs:
            body += "\n\nПоправил слова: " + "; ".join(f"{a} → {b}" for a, b in pairs)
        drop = spec.grab_label(u.analysis, "ВЫБРОСИТЬ")
        if drop:
            body += f"\n\nВыброшу: {drop}"
        body += "\n\nВыбери настроение:"
        rec = spec.MODE_TO_MOOD.get(u.mode)
        self.tg.send(chat_id, body, moods_keyboard(idea_id, rec))

    def _drafts(self, uid: int, chat_id: int) -> None:
        rows = [r for r in self.store.list_reels(uid, "draft", 8)]
        if not rows:
            self.tg.send(chat_id, "Черновиков пока нет. Скинь голосовое, и рилс появится здесь.")
            return
        kb = [[_btn(f"{r['title']} · {r['seconds']} с", f"o:r{r['id']}")] for r in rows]
        self.tg.send(chat_id, "Черновики:", kb)

    # --- кнопки ---
    def _callback(self, uid: int, chat_id: int, cb: dict) -> None:
        data = cb.get("data", "")
        mid = cb["message"]["message_id"]
        kind, *rest = data.split(":")
        if kind == "m":  # выбрали настроение, спрашиваем длину
            idea_id, mood = int(rest[0]), rest[1]
            self.tg.answer(cb["id"])
            self.tg.edit(chat_id, mid, f"{MOOD_NAMES[mood]}. Какая длина?", duration_keyboard(idea_id, mood))
        elif kind == "o":
            self.tg.answer(cb["id"])
            if rest[0].startswith("r"):  # открыть черновик
                self._open(uid, chat_id, int(rest[0][1:]))
            else:
                self.tg.send(chat_id, "Выбери настроение:", moods_keyboard(int(rest[0]), None))
        elif kind == "g":  # собрать рилс
            idea_id, mood, seconds = int(rest[0]), rest[1], int(rest[2])
            self.tg.answer(cb["id"], "Собираю…")
            self._build(uid, chat_id, idea_id, mood, seconds)
        elif kind == "r":  # действие над блоком
            self._block_action(uid, chat_id, mid, cb, int(rest[0]), rest[1], rest[2])
        elif kind == "u":  # другое настроение для блока
            rid, key, mood = int(rest[0]), rest[1], rest[2]
            self.tg.answer(cb["id"], f"{MOOD_NAMES[mood]}…")
            self._more(uid, chat_id, rid, key, mood=mood)
        elif kind == "b":  # назад к рилсу
            self.tg.answer(cb["id"])
            self._render(uid, chat_id, int(rest[0]))
        elif kind == "s":  # склеить
            self.tg.answer(cb["id"], "Склеиваю…")
            row = self.store.get_reel(uid, int(rest[0]))
            if row:
                text = self.writer.stitch(uid, R.chosen(row["state"]), [])
                self.tg.send(chat_id, text)
        elif kind == "d":  # забрать
            self.store.set_reel_status(uid, int(rest[0]), "done")
            self.tg.answer(cb["id"], "Забрано ✓")
        else:
            self.tg.answer(cb["id"])

    def _build(self, uid: int, chat_id: int, idea_id: int, mood: str, seconds: int) -> None:
        idea = self.store.get_idea(uid, idea_id)
        if not idea:
            self.tg.send(chat_id, "Мысль не найдена, скинь заново.")
            return
        self.tg.typing(chat_id)
        result = self.writer.blocks(uid, idea["raw_text"], seconds, mood)
        state = R.new_state(result)
        rid = self.store.save_reel(uid, title=idea["title"], raw_text=idea["raw_text"], seconds=seconds,
                                   mood=result["mood"], state=state, idea_id=idea_id)
        self._render(uid, chat_id, rid, fresh=True)

    def _open(self, uid: int, chat_id: int, rid: int) -> None:
        self._render(uid, chat_id, rid, fresh=True)

    def _block_action(self, uid, chat_id, mid, cb, rid, key, act) -> None:
        row = self.store.get_reel(uid, rid)
        if not row:
            self.tg.answer(cb["id"], "Рилс не найден")
            return
        if act in ("p", "n"):
            R.cycle(row["state"], key, -1 if act == "p" else 1)
            self._save(uid, row)
            self.tg.answer(cb["id"])
            self._render(uid, chat_id, rid)
        elif act == "m":
            self.tg.answer(cb["id"], "Новые варианты…")
            self._more(uid, chat_id, rid, key)
        elif act == "t":  # меню настроений для блока
            self.tg.answer(cb["id"])
            b = R.block(row["state"], key)
            self.tg.edit(chat_id, mid, f"{b['title']}: в каком настроении писать?", block_mood_keyboard(rid, key, b["mood"]))

    def _more(self, uid, chat_id, rid, key, mood=None) -> None:
        row = self.store.get_reel(uid, rid)
        if not row:
            return
        self.tg.typing(chat_id)
        st = row["state"]
        b = R.block(st, key)
        variants = self.writer.more_block(
            uid, row["raw_text"], row["seconds"], key, R.chosen(st, key),
            [v["text"] for v in b["variants"]], None, mood or b["mood"],
        )
        R.add_variants(st, key, variants, mood)
        self._save(uid, row)
        self._render(uid, chat_id, rid)

    def _save(self, uid: int, row: dict) -> None:
        self.store.save_reel(uid, reel_id=row["id"], title=row["title"], raw_text=row["raw_text"], seconds=row["seconds"],
                             mood=row["mood"], state=row["state"], idea_id=row["idea_id"], status=row["status"])

    # --- показ: сообщение с текстом и сообщение с кнопками, оба обновляются на месте ---
    def _render(self, uid: int, chat_id: int, rid: int, fresh: bool = False) -> None:
        row = self.store.get_reel(uid, rid)
        if not row:
            return
        st = row["state"]
        text = R.assembled(st) or "—"
        n = R.words(st)
        meta = f"Рилс · {row['seconds']} с · {n} слов (≈{round(n / self.s.words_per_second)} с)"
        moods = {b["mood"] for b in st["blocks"]}
        meta += "\n" + ", ".join(MOOD_NAMES.get(m, m) for m in sorted(moods))
        kb = reel_keyboard(rid, st)
        msgs = st.get("msgs") or {}
        if not fresh and msgs.get("text") and msgs.get("ctl"):
            for mid, t, k in ((msgs["text"], text, None), (msgs["ctl"], meta, kb)):
                try:
                    self.tg.edit(chat_id, mid, t, k)
                except Exception:
                    pass  # «message is not modified» и подобное не страшно
            return
        a = self.tg.send(chat_id, text)
        c = self.tg.send(chat_id, meta, kb)
        st["msgs"] = {"text": a.get("message_id"), "ctl": c.get("message_id")}
        self._save(uid, {**row, "state": st})
