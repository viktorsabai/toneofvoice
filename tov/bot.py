"""Бот в чате Telegram: скинул голосовое, получил текст. Всё то же, что в мини-апе, но без выхода из чата.

Telegram шлёт обновления на POST /api/telegram (вебхук). Состояние хранится в базе:
мысль лежит в таблице ideas, а в кнопках только короткие id.
"""
from __future__ import annotations

import hashlib
import hmac

import httpx

from . import spec
from .config import Settings
from .generate import Writer
from .store import Store

API = "https://api.telegram.org"
MODE_NAMES = {k: v[1] for k, v in spec.MODES.items()}
DEFAULT_SECONDS = 30

WELCOME = (
    "Скинь голосовое или напиши мысль. Я пойму, что в ней, и предложу режим.\n\n"
    "Дальше выбираешь режим и длину, и получаешь текст из своих слов."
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

    def set_webhook(self, url: str, secret: str) -> None:
        self.call("setWebhook", url=url, secret_token=secret, allowed_updates=["message", "callback_query"])


def _btn(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def modes_row(idea_id: int) -> list:
    return [[_btn(MODE_NAMES[k], f"m:{idea_id}:{k}")] for k in spec.MODES]


def duration_keyboard(idea_id: int, mode: str) -> list:
    return [
        [_btn(f"{d} с", f"g:{idea_id}:{mode}:{d}") for d in spec.DURATIONS],
        [_btn("‹ Другой режим", f"o:{idea_id}")],
    ]


def result_keyboard(text_id: int, idea_id: int) -> list:
    return [
        [_btn("Забираю", f"a:{text_id}"), _btn("Новая версия", f"n:{text_id}")],
        [_btn("Поправить", f"f:{text_id}"), _btn("Другой режим", f"o:{idea_id}")],
    ]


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
        if uid is None or uid not in self.s.allowed_user_ids:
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

        pending = self.store.pop_pending(uid)
        if pending and pending["kind"] == "fix":
            self._revise(uid, chat_id, pending["ref_id"], text)
            return
        self._new_thought(uid, chat_id, text)

    def _new_thought(self, uid: int, chat_id: int, text: str) -> None:
        self.tg.typing(chat_id)
        title = " ".join(text.split()[:7])
        idea_id = self.store.add_idea(uid, title, text)
        u = self.writer.understand(uid, text)
        body = f"Понял так: {u.summary}"
        thesis = spec.grab_label(u.analysis, "ТЕЗИС")
        if thesis:
            body += f"\n\nГлавная мысль: {thesis}"
        drop = spec.grab_label(u.analysis, "ВЫБРОСИТЬ")
        if drop:
            body += f"\n\nВыброшу: {drop}"
        if u.reason:
            body += f"\n\n{u.reason}"
        body += "\n\nВыбери режим:"
        rec = u.mode if u.mode in spec.MODES else None
        kb = []
        if rec:
            kb.append([_btn(f"★ {MODE_NAMES[rec]} · {DEFAULT_SECONDS} с", f"g:{idea_id}:{rec}:{DEFAULT_SECONDS}")])
        kb += modes_row(idea_id)
        self.tg.send(chat_id, body, kb)

    # --- кнопки ---
    def _callback(self, uid: int, chat_id: int, cb: dict) -> None:
        data = cb.get("data", "")
        mid = cb["message"]["message_id"]
        kind, *rest = data.split(":")
        if kind == "m":  # выбрали режим, спрашиваем длину
            idea_id, mode = int(rest[0]), rest[1]
            self.tg.answer(cb["id"])
            self.tg.edit(chat_id, mid, f"{MODE_NAMES[mode]}. Какая длина?", duration_keyboard(idea_id, mode))
        elif kind == "o":  # назад к выбору режима
            self.tg.answer(cb["id"])
            self.tg.send(chat_id, "Выбери режим:", modes_row(int(rest[0])))
        elif kind == "g":  # писать текст
            idea_id, mode, seconds = int(rest[0]), rest[1], int(rest[2])
            self.tg.answer(cb["id"], "Пишу…")
            self._generate(uid, chat_id, idea_id, mode, seconds)
        elif kind == "n":  # новая версия
            row = self.store.get_text(uid, int(rest[0]))
            if not row:
                self.tg.answer(cb["id"], "Текст не найден")
                return
            self.tg.answer(cb["id"], "Новая версия…")
            self._generate(uid, chat_id, row["idea_id"], row["mode"], row["seconds"])
        elif kind == "a":  # забрать
            self.store.approve_text(uid, int(rest[0]))
            self.tg.answer(cb["id"], "Забрано ✓")
        elif kind == "f":  # поправить: ждём следующее сообщение
            self.store.set_pending(uid, "fix", int(rest[0]))
            self.tg.answer(cb["id"])
            self.tg.send(chat_id, "Что поправить? Ответь одним сообщением, текстом или голосом.")
        else:
            self.tg.answer(cb["id"])

    def _generate(self, uid: int, chat_id: int, idea_id: int, mode: str, seconds: int) -> None:
        idea = self.store.get_idea(uid, idea_id)
        if not idea:
            self.tg.send(chat_id, "Мысль не найдена, скинь заново.")
            return
        self.tg.typing(chat_id)
        # «Новая версия» забывает прошлые: передаём их как «не повторять»
        avoid = [t["body"] for t in self.store.list_texts(uid, idea_id)]
        g = self.writer.generate(uid, idea["raw_text"], mode, seconds, avoid or None)
        text_id = self.store.save_text(uid, mode, seconds, g.text, g.why, idea_id)
        self._send_result(chat_id, g, mode, seconds, text_id, idea_id)

    def _send_result(self, chat_id, g, mode, seconds, text_id, idea_id) -> None:
        self.tg.send(chat_id, g.text)  # только текст, без приписок: долгое нажатие копирует всё
        self.tg.send(chat_id, self._meta(g, mode, seconds), result_keyboard(text_id, idea_id))

    def _revise(self, uid: int, chat_id: int, text_id: int, instruction: str) -> None:
        row = self.store.get_text(uid, text_id)
        if not row:
            self.tg.send(chat_id, "Текст не найден.")
            return
        self.tg.typing(chat_id)
        g = self.writer.revise(uid, row, instruction)
        new_id = self.store.save_text(uid, row["mode"], row["seconds"], g.text, g.why, row["idea_id"])
        self._send_result(chat_id, g, row["mode"], row["seconds"], new_id, row["idea_id"])

    @staticmethod
    def _meta(g, mode: str, seconds: int) -> str:
        words = len(g.text.split())
        out = f"{MODE_NAMES[mode]} · {seconds} с · {words} слов"
        if g.missing_facts:
            out += "\n\nНужны твои факты:\n" + "\n".join(g.missing_facts)
        if g.why:
            out += f"\n\nПочему так: {g.why}"
        return out
