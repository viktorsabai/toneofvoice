"""Бот в чате Telegram: скинул голосовое, получил текст. Всё то же, что в мини-апе, но без выхода из чата.

Telegram шлёт обновления на POST /api/telegram (вебхук). Состояние хранится в базе:
мысль лежит в таблице ideas, а в кнопках только короткие id.
"""
from __future__ import annotations

import hashlib
import html as _html
import hmac
import json
import time

import httpx

from . import producer
from . import reel as R
from . import spec
from .config import Settings
from .generate import Writer
from .store import Store

API = "https://api.telegram.org"
MOOD_NAMES = {k: v["title"] for k, v in spec.MOODS.items()}
DEFAULT_SECONDS = 30

WELCOME = (
    "Скинь голосовое или напиши мысль как есть: хаотично, с отступлениями, не до конца. "
    "Я уберу лишнее, найду суть, поставлю хук и верну готовый текст.\n\n"
    "Потом правишь коротко: «Короче», «Жёстче», «Другой хук» или говоришь своими словами.\n\n"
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

    def send(self, chat_id: int, text: str, keyboard: list | None = None, html: bool = False) -> dict:
        p = {"chat_id": chat_id, "text": text}
        if html:
            p["parse_mode"] = "HTML"
        if keyboard:
            p["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", **p)

    def edit(self, chat_id: int, message_id: int, text: str, keyboard: list | None = None, html: bool = False) -> None:
        p = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if html:
            p["parse_mode"] = "HTML"
        if keyboard:
            p["reply_markup"] = {"inline_keyboard": keyboard}
        try:
            self.call("editMessageText", **p)
        except RuntimeError as exc:
            if "not modified" not in str(exc):  # то же самое содержимое: не ошибка
                raise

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


def esc(text: str) -> str:
    return _html.escape(text, quote=False)


BLOCK_LABELS = {"hook": "Хук", "setup": "Завязка", "turn": "Поворот", "end": "Концовка"}


def moods_keyboard(idea_id: int, rec: str | None) -> list:
    return [[_btn(("★ " if k == rec else "") + MOOD_NAMES[k], f"m:{idea_id}:{k}")] for k in spec.MOODS]


def duration_keyboard(idea_id: int, mood: str) -> list:
    return [
        [_btn(f"{d} с", f"g:{idea_id}:{mood}:{d}") for d in spec.DURATIONS],
        [_btn("‹ Другое настроение", f"o:{idea_id}")],
    ]


def understand_keyboard(idea_id: int, rec: str, seconds: int) -> list:
    return [
        [_btn(f"★ {MOOD_NAMES[rec]} · {seconds} с: собрать сразу", f"g:{idea_id}:{rec}:{seconds}")],
        [_btn("Настроить настроение и длину", f"o:{idea_id}")],
    ]


def render_card(card: dict, seconds: int) -> str:
    """Карточка решения продюсера в чате."""
    if card["mode"] == "разговор":
        return f"<b>Разговор</b>\n{esc(card.get('reply') or 'Расскажи, что за этим стоит.')}"
    head = f"<b>{esc(card['format_title'])}" + (f" · слой: {esc(card['layer'])}" if card.get("layer") else "") + f" · {seconds} с</b>"
    out = [head]
    if card.get("thought"):
        out.append(f"<b>{esc(card['thought'])}</b>")
    if card.get("hook"):
        out.append(f"<b>Хук</b>\n{esc(card['hook'])}")
    beats = [b for b in card.get("beats", []) if not b.get("hook")]
    if beats:
        out.append("\n".join(f"<code>{b['from']}–{b['to']} с</code> {esc(b['text'])}" for b in beats))
    pr = card.get("proof") or {}
    if pr.get("kind") == "case":
        out.append(f"<b>Кейс:</b> {esc(pr['title'])}")
    elif pr.get("kind") == "fact":
        out.append(f"⚠ <b>Не хватает факта:</b> {esc(pr['need'])}")
    elif pr.get("kind") == "given":
        out.append(f"<b>Факт:</b> {esc(pr['text'][:120])}")
    elif pr.get("kind") == "skipped":
        out.append("<i>Без факта</i>")
    if card.get("objection"):
        out.append(f"<blockquote>{esc(card['objection'])}</blockquote>")
    if card.get("why"):
        out.append(f"<i>{esc(card['why'])}</i>")
    return "\n\n".join(out)


def script_keyboard(idea_id: int, seconds: int, app_url: str = "") -> list:
    rows = [
        [_btn("Короче", f"x:{idea_id}:short"), _btn("Жёстче", f"x:{idea_id}:sharp"), _btn("Другой хук", f"x:{idea_id}:hook")],
        [_btn(("✓ " if d == seconds else "") + f"{d} с", f"xl:{idea_id}:{d}") for d in spec.DURATIONS],
        [_btn("Сказать иначе", f"xs:{idea_id}")],
    ]
    if app_url:
        rows.append([{"text": "Открыть в приложении ↗", "web_app": {"url": app_url}}])
    return rows


def render_script(res: dict) -> str:
    return f"{esc(res['text'])}\n\n<i>≈{res['seconds']} с · {res['words']} слов</i>"


def card_keyboard(idea_id: int, card: dict, seconds: int, app_url: str = "") -> list:
    if card["mode"] == "разговор":
        rows = [[_btn(f"Всё равно собрать · {seconds} с", f"g:{idea_id}:auto:{seconds}")]]
    else:
        rows = [[_btn(f"★ {card['format_title']} · {seconds} с: писать", f"g:{idea_id}:auto:{seconds}")]]
        if (card.get("proof") or {}).get("kind") == "fact":
            rows.append([_btn("Сказать факт", f"pf:{idea_id}"), _btn("Пропустить факт", f"ps:{idea_id}")])
        rows.append([_btn("Спорить", f"pa:{idea_id}"), _btn("Настроение и длина", f"o:{idea_id}")])
    if app_url:
        rows.append([{"text": "Настроить продюсера ↗", "web_app": {"url": app_url}}])
    return rows


def reel_keyboard(rid: int, state: dict, app_url: str = "") -> list:
    sel = state.get("sel", "hook")
    tabs = [_btn(("✓ " if b["key"] == sel else "") + BLOCK_LABELS[b["key"]], f"r:{rid}:{b['key']}:s") for b in state["blocks"]]
    rows = [
        tabs,
        [_btn("‹", f"r:{rid}:{sel}:p"), _btn("Настроение", f"r:{rid}:{sel}:t"),
         _btn("Ещё ↻", f"r:{rid}:{sel}:m"), _btn("›", f"r:{rid}:{sel}:n")],
        [_btn("Склеить", f"s:{rid}"), _btn("Черновик", f"v:{rid}"), _btn("Забрать", f"d:{rid}")],
    ]
    if app_url:
        rows.append([{"text": "Открыть в приложении ↗", "web_app": {"url": f"{app_url}/?reel={rid}"}}])
    return rows


def block_mood_keyboard(rid: int, key: str, current: str) -> list:
    names = [(k, MOOD_NAMES[k]) for k in spec.MOODS]
    cells = [_btn(("✓ " if k == current else "") + n, f"u:{rid}:{key}:{k}") for k, n in names]
    return [
        [_btn(f"{BLOCK_LABELS[key]}: в каком настроении?", f"r:{rid}:{key}:s")],
        cells[:2], cells[2:],
        [_btn("‹ Назад к рилсу", f"b:{rid}")],
    ]


def render_reel(state: dict, seconds: int, wps: float) -> str:
    """Текст сообщения с рилсом: блоки с таймкодами, выбранный подсвечен цитатой."""
    sel = state.get("sel", "hook")
    n = R.words(state)
    out = [f"<b>Рилс</b> · {seconds} с · {n} слов ≈ {round(n / wps)} с", ""]
    for b in state["blocks"]:
        label = f"{b['title'].upper()} · {b['from']}–{b['to']} с"
        text = esc(R.current(b)) or "—"
        if b["key"] == sel:
            out += [f"<b>▸ {label} · {b['idx'] + 1}/{len(b['variants'])}</b>", f"<blockquote>{text}</blockquote>"]
        else:
            out += [f"<b>{label}</b>", text, ""]
    moods = []
    for b in state["blocks"]:
        name = MOOD_NAMES.get(b["mood"], b["mood"])
        if name not in moods:
            moods.append(name)
    out.append("<i>" + (moods[0] + " · все блоки" if len(moods) == 1 else ", ".join(moods)) + "</i>")
    return "\n".join(out).replace("\n\n\n", "\n\n")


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
            # длинный транскрипт сворачиваем в цитату: в чате не стена текста
            self.tg.send(chat_id, f"<b>Услышал</b>\n<blockquote expandable>{esc(text)}</blockquote>", html=True)
        if not text:
            self.tg.send(chat_id, "Скинь голосовое или напиши текстом.")
            return
        pending = self.store.pop_pending(uid)
        if pending and time.time() - pending["created_at"] > 1800:
            pending = None  # давно висит: это уже новая мысль, а не ответ продюсеру
        if pending:
            self._answer_pending(uid, chat_id, pending, text)
            return
        self._new_thought(uid, chat_id, text)

    # --- продюсер: карточка решения, возражение, факт ---
    def _seconds(self, uid: int) -> int:
        return int(self.store.get_prefs(uid).get("seconds", DEFAULT_SECONDS))

    def _save_card(self, uid: int, idea_id: int, card: dict) -> None:
        self.store.set_pref(uid, f"card:{idea_id}", json.dumps(card, ensure_ascii=False))

    def _load_card(self, uid: int, idea_id: int) -> dict | None:
        raw = self.store.get_prefs(uid).get(f"card:{idea_id}")
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return None

    def _send_card(self, uid: int, chat_id: int, idea_id: int, card: dict, mid: int | None = None) -> None:
        seconds = self._seconds(uid)
        text, kb = render_card(card, seconds), card_keyboard(idea_id, card, seconds, self.s.public_url)
        if mid:
            try:
                self.tg.edit(chat_id, mid, text, kb, html=True)
                return
            except Exception:
                pass
        self.tg.send(chat_id, text, kb, html=True)

    def _save_script(self, uid: int, idea_id: int, res: dict, seconds: int) -> None:
        self.store.set_pref(uid, f"script:{idea_id}", json.dumps({"res": res, "seconds": seconds}, ensure_ascii=False))

    def _load_script(self, uid: int, idea_id: int) -> dict | None:
        raw = self.store.get_prefs(uid).get(f"script:{idea_id}")
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return None

    def _send_script(self, uid: int, chat_id: int, idea_id: int, res: dict, seconds: int, mid: int | None = None) -> None:
        text, kb = render_script(res), script_keyboard(idea_id, seconds, self.s.public_url)
        if mid:
            try:
                self.tg.edit(chat_id, mid, text, kb, html=True)
                return
            except Exception:
                pass
        self.tg.send(chat_id, text, kb, html=True)

    def _new_thought(self, uid: int, chat_id: int, text: str) -> None:
        self.tg.typing(chat_id)
        idea_id = self.store.add_idea(uid, R.reel_title(text), text)
        seconds = self._seconds(uid)
        res = self.writer.script(uid, text, seconds)
        self._save_script(uid, idea_id, res, seconds)
        self._send_script(uid, chat_id, idea_id, res, seconds)

    def _revise(self, uid: int, chat_id: int, idea_id: int, instruction: str, mid: int | None = None, seconds: int | None = None) -> None:
        idea, cur = self.store.get_idea(uid, idea_id), self._load_script(uid, idea_id)
        if not idea or not cur:
            self.tg.send(chat_id, "Не нашёл этот текст, скинь мысль заново.")
            return
        self.tg.typing(chat_id)
        seconds = seconds or cur["seconds"]
        res = self.writer.rewrite_script(uid, idea["raw_text"], cur["res"]["text"], instruction, seconds)
        self._save_script(uid, idea_id, res, seconds)
        self._send_script(uid, chat_id, idea_id, res, seconds, mid)

    def _answer_pending(self, uid: int, chat_id: int, pending: dict, text: str) -> None:
        if pending["kind"] == "revise":
            self._revise(uid, chat_id, pending["ref_id"], text)
        else:
            self._new_thought(uid, chat_id, text)

    def _drafts(self, uid: int, chat_id: int) -> None:
        rows = self.store.list_reels(uid, "draft", 8)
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
                self._render(uid, chat_id, int(rest[0][1:]), fresh=True)
            else:
                self.tg.edit(chat_id, mid, "Выбери настроение:", moods_keyboard(int(rest[0]), None))
        elif kind == "x":  # быстрая правка текста
            self.tg.answer(cb["id"], "Правлю…")
            self._revise(uid, chat_id, int(rest[0]), rest[1], mid)
        elif kind == "xl":  # другая длина
            self.tg.answer(cb["id"], "Пересобираю…")
            self._revise(uid, chat_id, int(rest[0]), "Перепиши под новую длину: сохрани суть и хук, подгони объём.", mid, int(rest[1]))
        elif kind == "xs":  # правка своими словами: следующее сообщение пойдёт сюда
            self.store.set_pending(uid, "revise", int(rest[0]))
            self.tg.answer(cb["id"])
            self.tg.send(chat_id, "Что поправить? Голосом или текстом.")
        elif kind in ("pf", "pa"):  # сказать факт / поспорить: следующее сообщение пойдёт сюда
            idea_id = int(rest[0])
            self.store.set_pending(uid, "fact" if kind == "pf" else "argue", idea_id)
            self.tg.answer(cb["id"])
            self.tg.send(chat_id, "Называй факт, голосом или текстом." if kind == "pf" else "Что не так? Скажи голосом или напиши.")
        elif kind == "ps":  # пропустить факт
            idea_id = int(rest[0])
            card = self._load_card(uid, idea_id)
            self.tg.answer(cb["id"])
            if card:
                card["proof"] = {"kind": "skipped"}
                self._save_card(uid, idea_id, card)
                self._send_card(uid, chat_id, idea_id, card, mid)
        elif kind == "g":  # собрать рилс
            idea_id, mood, seconds = int(rest[0]), rest[1], int(rest[2])
            card = self._load_card(uid, idea_id)
            if card:
                self.store.add_decision(uid, card, "ok")
            self.tg.answer(cb["id"], "Собираю…")
            self._build(uid, chat_id, idea_id, mood, seconds)
        elif kind == "r":
            self._block_action(uid, chat_id, mid, cb, int(rest[0]), rest[1], rest[2])
        elif kind == "u":  # другое настроение для блока
            rid, key, mood = int(rest[0]), rest[1], rest[2]
            self.tg.answer(cb["id"], f"{MOOD_NAMES[mood]}…")
            self._more(uid, chat_id, rid, key, mood=mood)
        elif kind == "b":  # назад к рилсу
            self.tg.answer(cb["id"])
            self._render(uid, chat_id, int(rest[0]))
        elif kind == "s":  # склеить: отдельным сообщением, текст копируется нажатием
            row = self.store.get_reel(uid, int(rest[0]))
            if not row:
                self.tg.answer(cb["id"], "Рилс не найден")
                return
            self.tg.answer(cb["id"], "Склеиваю…")
            text = self.writer.stitch(uid, R.chosen(row["state"]), [b["key"] for b in row["state"]["blocks"] if b.get("locked")])
            self.tg.send(chat_id, f"<b>Склеено</b>, нажми на текст, чтобы скопировать\n<code>{esc(text)}</code>", html=True)
        elif kind == "v":  # черновик: рилс и так сохранён, кнопка подтверждает
            self.tg.answer(cb["id"], "Лежит в черновиках: /drafts")
        elif kind == "d":  # забрать
            self._done(uid, chat_id, mid, cb, int(rest[0]))
        else:
            self.tg.answer(cb["id"])

    def _build(self, uid: int, chat_id: int, idea_id: int, mood: str, seconds: int) -> None:
        idea = self.store.get_idea(uid, idea_id)
        if not idea:
            self.tg.send(chat_id, "Мысль не найдена, скинь заново.")
            return
        self.tg.typing(chat_id)
        card = self._load_card(uid, idea_id)
        material = producer.material_for(idea["raw_text"], card, self.store.list_cases(uid)) if card else idea["raw_text"]
        prefs = self.store.get_prefs(uid)
        if mood not in spec.MOODS:  # auto: настроение из профиля, иначе рекомендация из разбора
            mood = prefs["mood"] if prefs.get("mood") in spec.MOODS else None
        result = self.writer.blocks(uid, material, seconds, mood)
        state = R.new_state(result)
        rid = self.store.save_reel(uid, title=idea["title"], raw_text=material, seconds=seconds,
                                   mood=result["mood"], state=state, idea_id=idea_id)
        self._render(uid, chat_id, rid, fresh=True)

    def _block_action(self, uid, chat_id, mid, cb, rid, key, act) -> None:
        row = self.store.get_reel(uid, rid)
        if not row:
            self.tg.answer(cb["id"], "Рилс не найден")
            return
        st = row["state"]
        if act == "s":
            st["sel"] = key
            self._save(uid, row)
            self.tg.answer(cb["id"])
            self._render(uid, chat_id, rid)
        elif act in ("p", "n"):
            st["sel"] = key
            R.cycle(st, key, -1 if act == "p" else 1)
            self._save(uid, row)
            self.tg.answer(cb["id"])
            self._render(uid, chat_id, rid)
        elif act == "m":
            self.tg.answer(cb["id"], "Новые варианты…")
            st["sel"] = key
            self._save(uid, row)
            self._more(uid, chat_id, rid, key)
        elif act == "t":  # меню настроений для выбранного блока
            self.tg.answer(cb["id"])
            st["sel"] = key
            self._save(uid, row)
            self._render(uid, chat_id, rid, view="mood")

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
        st["sel"] = key
        self._save(uid, row)
        self._render(uid, chat_id, rid)

    def _done(self, uid, chat_id, mid, cb, rid) -> None:
        row = self.store.get_reel(uid, rid)
        if not row:
            self.tg.answer(cb["id"], "Рилс не найден")
            return
        text = R.assembled(row["state"])
        self.store.set_reel_status(uid, rid, "done")
        if text:
            self.store.add_ref(uid, text, row["mood"])  # утверждённый текст становится эталоном
        self.tg.answer(cb["id"], "Забрано ✓")
        self.tg.send(chat_id, f"<b>Готово</b>, нажми на текст, чтобы скопировать\n<code>{esc(text)}</code>", html=True)

    def _save(self, uid: int, row: dict) -> None:
        self.store.save_reel(uid, reel_id=row["id"], title=row["title"], raw_text=row["raw_text"], seconds=row["seconds"],
                             mood=row["mood"], state=row["state"], idea_id=row["idea_id"], status=row["status"])

    # --- показ: одно сообщение с рилсом и кнопками, дальше обновляется на месте ---
    def _render(self, uid: int, chat_id: int, rid: int, fresh: bool = False, view: str = "main") -> None:
        row = self.store.get_reel(uid, rid)
        if not row:
            return
        st = row["state"]
        text = render_reel(st, row["seconds"], self.s.words_per_second)
        if view == "mood":
            sel = st.get("sel", "hook")
            kb = block_mood_keyboard(rid, sel, R.block(st, sel)["mood"])
        else:
            kb = reel_keyboard(rid, st, self.s.public_url)
        mid = st.get("msg")
        if not fresh and mid:
            try:
                self.tg.edit(chat_id, mid, text, kb, html=True)
                return
            except Exception:
                pass  # сообщение удалено или слишком старое: пришлём новое
        sent = self.tg.send(chat_id, text, kb, html=True)
        st["msg"] = sent.get("message_id")
        self._save(uid, {**row, "state": st})
