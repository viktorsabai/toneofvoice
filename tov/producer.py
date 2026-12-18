"""Продюсер: решает, что делать с мыслью Виктора, и спорит с ним.

Мозг лежит в spec/producer.md. Здесь код: собирает контекст (кейсы, правила, память решений),
просит модель выдать карточку решения, разбирает её и проверяет то, что нельзя оставлять на модель.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# ключ: (название, когда подходит, включён по умолчанию)
FORMATS = {
    "xray": ("X-Ray", "есть готовый экран или решение: разбираю по слоям, что видит пользователь, что за ним, чем пожертвовали", True),
    "decision": ("Decision Log", "спорная развилка: что выбрал, что отбросил и почему", True),
    "mistake": ("Моя ошибка", "собственный промах: что сделал, к чему привело, что понял", True),
    "flags": ("Флаги", "красные или зелёные флаги, каждый как риск, который снимается", True),
    "myth": ("Миф и факт", "все думают так, на самом деле иначе, подтверждение из его опыта", True),
    "patch": ("Patch Notes", "жизнь и продукты как журнал обновлений: NEW, FIX, KNOWN BUG", True),
    "court": ("Product Court", "суд над решением (сыгранный формат, он его отвергал)", False),
}
TONE_KEYS = ("irony", "thinking", "experiment", "person")
TONE_TITLES = {"irony": "Ирония", "thinking": "Мышление", "experiment": "Эксперимент", "person": "Личность"}
DEFAULT_TONES = {"irony": 45, "thinking": 30, "experiment": 15, "person": 10}
MODES = ("формат", "свободный", "разговор")
LAYERS = ("ум", "тело", "жизнь")
BEAT_SHARES = (0.25, 0.25, 0.25, 0.25)

SEED_CASES = [
    ("Paradise", "Сайт агентства недвижимости Paradise на Пхукете: сделал сам и сайт, и админку, гостевую сторону и сторону владельца. Около двух недель работы, обучение сотрудников, месяц бесплатных правок. Думал с двух сторон, посетитель и владелец, дал владельцу рабочий инструмент и автоматизацию, под ключ."),
    ("Аудит под ключ", "Прихожу к клиенту через аудит: рынок, текущие метрики, решение с обоснованием, окупаемость. Дальше общее рабочее пространство с доступами и вики, диаграмма Ганта что в объёме и что нет, отдельные тест и прод, совместное тестирование на кейсах пользователей."),
    ("Этот бот", "Делаю бота и мини-апп, которые превращают мою надиктованную мысль в текст рилса из моих же слов. Telegram, бесплатная модель Groq, база Turso. Решил не платить за модель, пока не сравню результат на арене."),
    ("Рилс про архитектуру", "Мой рилс про планирование технической архитектуры, этап между идеей и дизайном, из-за которого приложение потом проще масштабировать. Его сохраняли и пересылали."),
    ("Taika", "Делаю с нуля один приложение для изучения тайского языка Taika. Сейчас тестирую и хочу скоро выпустить."),
]


@dataclass
class Settings:
    formats: list[str]
    tones: dict[str, int]
    positioning: str


def parse_formats(raw: str | None) -> list[str]:
    if raw is None or raw == "":
        return [k for k, v in FORMATS.items() if v[2]]
    keys = [k for k in raw.split(",") if k in FORMATS]
    return keys


def parse_tones(raw: str | None) -> dict[str, int]:
    if not raw:
        return dict(DEFAULT_TONES)
    parts = raw.split(",")
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        return dict(DEFAULT_TONES)
    if len(nums) != 4 or sum(nums) != 100 or min(nums) < 0:
        return dict(DEFAULT_TONES)
    return dict(zip(TONE_KEYS, nums))


def tones_to_str(tones: dict[str, int]) -> str:
    return ",".join(str(int(tones[k])) for k in TONE_KEYS)


def settings_from_prefs(prefs: dict[str, str]) -> Settings:
    return Settings(
        formats=parse_formats(prefs.get("formats")),
        tones=parse_tones(prefs.get("tones")),
        positioning=prefs.get("positioning", "").strip(),
    )


# ---------- промпт ----------

def system_prompt(spec_dir: Path) -> str:
    return (spec_dir / "producer.md").read_text(encoding="utf-8").strip()


def context_block(*, cases: list[dict], rules: list[str], refs: list[str], decisions: list[dict],
                  cfg: Settings, own: list[str], foreign: list[str]) -> str:
    out = []
    on = [f"- {k}: {FORMATS[k][0]}, {FORMATS[k][1]}" for k in cfg.formats]
    out.append("ВКЛЮЧЁННЫЕ ФОРМАТЫ (только из них, ключ слева):\n" + ("\n".join(on) if on else "нет, работай в режимах свободный и разговор"))
    out.append("ПРОПОРЦИИ ТОНА СЕЙЧАС: " + ", ".join(f"{TONE_TITLES[k]} {cfg.tones[k]}%" for k in TONE_KEYS))
    if cfg.positioning:
        out.append("ПОЗИЦИОНИРОВАНИЕ ОТ ВИКТОРА СЕЙЧАС: " + cfg.positioning)
    if cases:
        out.append("БАНК КЕЙСОВ (пруфы бери только отсюда):\n" + "\n".join(f"#{c['id']} {c['title']}: {c['body']}" for c in cases))
    else:
        out.append("БАНК КЕЙСОВ пуст: для режима формат пруф только ФАКТ.")
    if rules:
        out.append("ЕГО ПРАВИЛА ГОЛОСА:\n" + "\n".join(f"- {r}" for r in rules))
    if own:
        out.append("ЕГО ФРАЗЫ (отмечены как свои):\n" + "\n".join(f"- {p}" for p in own[:10]))
    if foreign:
        out.append("ЧУЖИЕ ФРАЗЫ (не использовать):\n" + "\n".join(f"- {p}" for p in foreign[:10]))
    if refs:
        out.append("РИЛСЫ, КОТОРЫЕ ОН ЗАБРАЛ (эталон вкуса):\n" + "\n".join(f"- {r[:240]}" for r in refs[:3]))
    if decisions:
        lines = []
        for d in decisions:
            c = d["card"]
            if d["verdict"] == "ok":
                lines.append(f"принял: {c.get('format_title') or c.get('mode')}, мысль «{c.get('thought', '')}»")
            else:
                lines.append(f"отклонил: мысль «{c.get('thought', '')}»" + (f", потому что {d['note']}" if d["note"] else ""))
        out.append("ПАМЯТЬ ПРОШЛЫХ РЕШЕНИЙ (учитывай вкус, не повторяй отклонённое):\n" + "\n".join(f"- {l}" for l in lines))
    return "\n\n".join(out)


def build_decide_message(text: str, ctx: str, seconds: int) -> str:
    return f"{ctx}\n\nДЛИНА РИЛСА: {seconds} секунд\n\nДИКТОВКА ВИКТОРА:\n{text.strip()}"


def build_argue_message(text: str, ctx: str, card: dict, instruction: str, seconds: int) -> str:
    return (f"{ctx}\n\nДЛИНА РИЛСА: {seconds} секунд\n\nДИКТОВКА ВИКТОРА:\n{text.strip()}\n\n"
            f"ТЕКУЩЕЕ РЕШЕНИЕ:\n{card_to_text(card)}\n\n"
            f"ВИКТОР ВОЗРАЖАЕТ: {instruction.strip()}\n"
            "Ответь заново в том же формате. Если он прав, поменяй решение. Если он неправ, "
            "оставь суть и объясни в ВОЗРАЖЕНИИ одной фразой, но не упрямься без причины.")


# ---------- разбор ответа ----------

_LABEL = re.compile(r"^[\s>*_`#-]*\**\s*(РЕЖИМ|ФОРМАТ|СЛОЙ|МЫСЛЬ|ХУК|БИТ|ПРУФ|ВОЗРАЖЕНИЕ|ПОЧЕМУ|ОТВЕТ)\s*\d*\s*\**\s*[:：]\s*\**\s*(.*)$",
                    re.IGNORECASE)


def _clean(v: str) -> str:
    v = v.strip().strip("*_` ")
    return "" if v in ("—", "-", "–", "нет.") else v


def card_to_text(card: dict) -> str:
    lines = [f"РЕЖИМ: {card.get('mode', '')}", f"ФОРМАТ: {card.get('format') or '—'}",
             f"СЛОЙ: {card.get('layer') or '—'}", f"МЫСЛЬ: {card.get('thought', '')}", f"ХУК: {card.get('hook', '')}"]
    lines += [f"БИТ: {b['text']}" for b in card.get("beats", [])]
    pr = card.get("proof") or {}
    if pr.get("kind") == "case":
        lines.append(f"ПРУФ: кейс #{pr.get('case_id')}")
    elif pr.get("kind") == "fact":
        lines.append(f"ПРУФ: ФАКТ: {pr.get('need', '')}")
    else:
        lines.append("ПРУФ: нет")
    lines.append(f"ВОЗРАЖЕНИЕ: {card.get('objection') or '—'}")
    lines.append(f"ПОЧЕМУ: {card.get('why', '')}")
    return "\n".join(lines)


def parse_card(raw: str, *, cases: list[dict], enabled: list[str], seconds: int) -> dict:
    fields: dict[str, list[str]] = {}
    for line in raw.splitlines():
        m = _LABEL.match(line)
        if m:
            fields.setdefault(m.group(1).upper(), []).append(m.group(2).strip())
    first = lambda k: _clean(fields.get(k, [""])[0])

    mode = first("РЕЖИМ").lower()
    mode = next((m for m in MODES if mode.startswith(m[:4])), "")
    fmt = first("ФОРМАТ").lower()
    fmt_key = next((k for k, v in FORMATS.items() if fmt == k or fmt == v[0].lower()), "")
    if fmt_key and fmt_key not in enabled:
        fmt_key = ""  # формат выключен в настройках: модели нельзя его выбирать
    layer = next((l for l in LAYERS if first("СЛОЙ").lower().startswith(l)), "")
    hook, thought = first("ХУК"), first("МЫСЛЬ")
    beats_raw = [_clean(b) for b in fields.get("БИТ", [])]
    beats_raw = [re.sub(r"^\(?\d+\s*[-–]\s*\d+\s*(с|сек)?\)?\s*[|:.-]?\s*", "", b) for b in beats_raw if b]

    if not mode:  # модель не назвала режим: определяем по содержимому
        mode = "разговор" if (first("ОТВЕТ") and not hook) else ("формат" if fmt_key else "свободный")
    if mode == "формат" and not fmt_key:
        mode = "свободный"  # выбрала выключенный или неизвестный формат

    proof = {"kind": "none"}
    pr = first("ПРУФ")
    m = re.search(r"#\s*(\d+)", pr)
    ids = {c["id"] for c in cases}
    if m and int(m.group(1)) in ids:
        cid = int(m.group(1))
        title = next(c["title"] for c in cases if c["id"] == cid)
        proof = {"kind": "case", "case_id": cid, "title": title}
    elif re.match(r"(?i)факт", pr):
        need = re.sub(r"(?i)^факт\s*[:\-]?\s*", "", pr).strip()
        proof = {"kind": "fact", "need": need or "реальный факт или цифра из практики"}

    objection = first("ВОЗРАЖЕНИЕ")
    if mode == "формат" and proof["kind"] == "none":
        # правило «нет пруфа, нет рилса» держит код, а не надежда на модель
        proof = {"kind": "fact", "need": "реальный случай из практики, на котором держится мысль"}
        objection = objection or "Пока нет пруфа: назови случай или цифру, иначе это просто мнение."

    t0, beats = 0.0, []
    n = len(beats_raw[:4])
    per = seconds / (n + 1) if n else 0
    if n:
        hook_len = per
        t0 = hook_len
    for i, text in enumerate(beats_raw[:4]):
        beats.append({"text": text, "from": round(t0), "to": round(t0 + per)})
        t0 += per
    if hook and n:
        beats.insert(0, {"text": hook, "from": 0, "to": round(per), "hook": True})

    title = FORMATS[fmt_key][0] if fmt_key else ("Свободный" if mode == "свободный" else "Разговор")
    return {
        "mode": mode, "format": fmt_key, "format_title": title, "layer": layer,
        "thought": thought, "hook": hook, "beats": beats, "proof": proof,
        "objection": objection, "why": first("ПОЧЕМУ"), "reply": first("ОТВЕТ"),
    }


def material_for(text: str, card: dict, cases: list[dict], extra: str = "") -> str:
    """Что отдать сборщику блоков: диктовка, кейс (его же слова из банка) и ответы на ФАКТ."""
    parts = [text.strip()]
    pr = card.get("proof") or {}
    if pr.get("kind") == "case":
        case = next((c for c in cases if c["id"] == pr.get("case_id")), None)
        if case:
            parts.append(case["body"])
    if extra.strip():
        parts.append(extra.strip())
    return "\n".join(p for p in parts if p)
