"""Один проход: хаотичная диктовка -> готовый текст рилса. Без карточек, пруфов и вопросов."""
from __future__ import annotations

import re
from pathlib import Path

from . import spec

QUICK = {
    "short": "Сократи примерно на треть. Оставь только то, без чего мысль не держится. Хук оставь, если он сильный.",
    "sharp": "Сделай жёстче и суше: убери смягчения и воду, фразы короче и прямее, ирония если есть сухая.",
    "dry": "Измени подачу: суше и суровее. Сухая ирония, без эмоций и восклицаний, факты вместо красивостей. Смысл не меняй.",
    "warm": "Измени подачу: теплее и человечнее, как другу вслух. Мягче интонация, но без сиропа и пафоса. Смысл не меняй.",
    "bold": "Измени подачу: дерзче и смелее, с вызовом, короткие прямые удары. Без оскорблений и без пафоса. Смысл не меняй.",
    "calm": "Измени подачу: спокойнее и вдумчивее, без нажима, как размышление вслух. Смысл не меняй.",
    "hook": "Замени только первую строку на другой хук (иной по приёму, не перефраз прежнего). Остальной текст не трогай.",
}

_DIGITS = re.compile(r"\d+")
# книжные слова и штампы: если их не было в диктовке, модель их выдумала, и текст звучит как нейросетевой пафос
_POMP = ("итерац", "парадигм", "трансформац", "масштабир", "экосистем", "инсайт", "синерги", "ценност", "мышлени", "гаснет", "тухнет", "разваливают", "оптимизац", "эффективност", "потенциал", "достигн")


def _voice(spec_dir: Path) -> str:
    """Правила голоса без вводного абзаца про «сборку из слов»: он относился к прошлому, извлекающему режиму."""
    text = (spec_dir / "voice.md").read_text("utf-8").strip()
    i = text.find("## ")
    return "# Голос Виктора\n\n" + text[i:] if i >= 0 else text


def system_prompt(spec_dir: Path, own_phrases=(), foreign_phrases=(), rules=()) -> str:
    parts = [(spec_dir / "script.md").read_text("utf-8").strip(),
             _voice(spec_dir),
             (spec_dir / "bans.md").read_text("utf-8").strip()]
    if rules:
        parts.append("## Его правила\n" + "\n".join(f"- {r}" for r in rules))
    if own_phrases:
        parts.append("## Фразы, которые он отметил как «моё» (манера, не вставлять без повода)\n" + "\n".join(f"- {p}" for p in list(own_phrases)[:15]))
    if foreign_phrases:
        parts.append("## Фразы, которые он отметил как «чужое», так не писать\n" + "\n".join(f"- {p}" for p in list(foreign_phrases)[:15]))
    return "\n\n".join(parts)


def target(seconds: int, wps: float) -> tuple[int, int]:
    lo, hi = spec.target_words(seconds, wps)
    return lo, hi


def build_message(text: str, seconds: int, wps: float) -> str:
    lo, hi = target(seconds, wps)
    return (f"ДИКТОВКА ВИКТОРА (сырая речь):\n{text.strip()}\n\n"
            f"ДЛИНА: рилс на {seconds} секунд, это {lo}–{hi} слов. Если материала мало, текст получается короче, "
            "воду и новые мысли не добавляй. Сначала найди угол ([УГОЛ]), потом пиши текст.")


def build_revise(text: str, draft: str, instruction: str, seconds: int, wps: float, locked: list[str] | None = None) -> str:
    lo, hi = target(seconds, wps)
    lock = ""
    if locked:
        lock = ("ЗАФИКСИРОВАННЫЕ СТРОКИ (Виктор их утвердил: оставь дословно, каждую отдельной строкой, "
                "в прежнем порядке; правь, добавляй и убирай только остальное):\n" + "\n".join(locked) + "\n\n")
    return (lock + f"ДИКТОВКА ВИКТОРА (сырая речь, источник слов и смысла):\n{text.strip()}\n\n"
            f"ТЕКУЩИЙ ТЕКСТ РИЛСА:\n{draft.strip()}\n\n"
            f"ПРАВКА ОТ ВИКТОРА: {instruction.strip()}\n\n"
            f"Верни полный обновлённый текст в том же формате. Длина около {lo}–{hi} слов, если правка не про длину.")


RESIZE = "Перепиши под новую длину"

ROLES = ("ХУК", "СУТЬ", "ПОВОРОТ", "ТОЧКА")
ROLE_TITLES = {"ХУК": "Хук", "СУТЬ": "Суть", "ПОВОРОТ": "Поворот", "ТОЧКА": "Точка"}
_ANGLE = re.compile(r"^[\s>*_`#]*(?:\[\s*УГОЛ\s*\]|УГОЛ\s*:)", re.IGNORECASE)
_TAG = re.compile(r"^[\s>*_`#]*(?:\[\s*(ХУК|СУТЬ|ПОВОРОТ|ТОЧКА)\s*\]|(ХУК|СУТЬ|ПОВОРОТ|ТОЧКА)\s*:)\s*[:\-–—]?\s*", re.IGNORECASE)


def parse(raw: str) -> tuple[list[str], list[str | None]]:
    """Строки текста без кавычек и маркеров плюс роли, которые модель пометила тегами [ХУК]/[СУТЬ]/…"""
    lines, roles = [], []
    for ln in raw.replace("\r", "").split("\n"):
        if _ANGLE.match(ln):  # служебная пометка про угол, вслух не читается
            continue
        role = None
        m = _TAG.match(ln)
        if m:
            role, ln = (m.group(1) or m.group(2)).upper(), ln[m.end():]
        ln = re.sub(r"^[\s>*_`#\-–—•\d.)]+(?=\S)", "", ln).strip().strip("«»\"'*_` ")
        if re.match(r"^(хук|текст|рилс|вот|готово)\b.{0,12}:\s*$", ln, re.I):
            continue
        if ln:
            lines.append(ln)
            roles.append(role)
    return lines, roles


def fill_roles(roles: list[str | None], n: int) -> list[str]:
    """Недостающие роли по позиции: первая строка хук, последняя точка, остальное суть. Лишние хуки и точки гасим."""
    r = list(roles[:n]) + [None] * (n - len(roles))
    out = []
    for i, x in enumerate(r):
        if i == 0:
            out.append("ХУК")
        elif i == n - 1 and n > 1:
            out.append("ТОЧКА")
        elif x in ("СУТЬ", "ПОВОРОТ"):
            out.append(x)
        else:
            out.append("СУТЬ")
    return out


def clean(raw: str) -> str:
    return "\n".join(parse(raw)[0])


def tagged(draft: str, roles: list[str] | None) -> str:
    lines = draft.split("\n")
    if not roles or len(roles) != len(lines):
        return draft
    return "\n".join(f"[{r}] {ln}" for r, ln in zip(roles, lines))


def lost_locked(out: str, locked: list[str]) -> list[str]:
    have = {ln.strip() for ln in out.split("\n")}
    return [x for x in locked if x.strip() not in have]


def restore_locked(out: str, draft: str, locked: list[str]) -> str:
    """Зафиксированная строка, которую модель всё же потеряла, возвращается на своё прежнее место."""
    lines = out.split("\n")
    old = [ln.strip() for ln in draft.split("\n")]
    for x in lost_locked(out, locked):
        i = old.index(x.strip()) if x.strip() in old else len(lines)
        lines.insert(min(i, len(lines)), x.strip())
    return "\n".join(lines)


def problems(out: str, source: str, min_words: int = 0, locked: list[str] | None = None) -> list[str]:
    found = list(spec.variant_problems(out))
    if locked and lost_locked(out, locked):
        found.append("потеряны зафиксированные строки, их нужно оставить дословно")
    if min_words and spec.wc(out) < min_words:
        found.append(f"слишком коротко: {spec.wc(out)} слов, нужно не меньше {min_words}. Добери только его собственными словами: договори его мысль простыми словами, вернись к хуку. Новых образов и мыслей не добавляй")
    dangling = [ln for ln in parse(out)[0] if re.search(r"(?:^|[\s,])(?:но|и|а|что|чтобы|как|если|потому что|который|когда)[.…]?\s*$", ln.strip(), re.I)]
    if dangling:
        found.append("оборванные фразы, которые заканчиваются на союз: «" + dangling[0] + "». Каждая строка должна быть законченной мыслью")
    low, srcl = out.lower(), source.lower()
    pomp = sorted({w for w in _POMP if w in low and w not in srcl})
    if pomp:
        found.append("книжные слова и красивости, которых он не говорил (" + ", ".join(pomp) + "): замени простыми словами из его речи")
    src = set(_DIGITS.findall(source))
    if any(d not in src for d in _DIGITS.findall(out)):
        found.append("выдуманные цифры")
    return found
