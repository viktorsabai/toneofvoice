"""Состояние рилса из блоков: общее для бота и мини-апа (черновики хранятся в базе целиком)."""
from __future__ import annotations

from . import spec


def new_state(result: dict) -> dict:
    """Из ответа Writer.blocks: у каждого блока выбран первый вариант, замков нет."""
    blocks = [{**b, "idx": 0, "locked": False} for b in result["blocks"]]
    return {"blocks": blocks, "sel": "hook", "corrections": result.get("corrections", []), "thesis": result.get("thesis", "")}


def block(state: dict, key: str) -> dict:
    for b in state["blocks"]:
        if b["key"] == key:
            return b
    raise KeyError(key)


def current(b: dict) -> str:
    v = b["variants"]
    return v[b["idx"] % len(v)]["text"] if v else ""


def assembled(state: dict) -> str:
    return "\n".join(t for t in (current(b) for b in state["blocks"]) if t)


def chosen(state: dict, except_key: str | None = None) -> dict[str, str]:
    return {b["key"]: current(b) for b in state["blocks"] if b["key"] != except_key and current(b)}


def cycle(state: dict, key: str, delta: int) -> None:
    b = block(state, key)
    if b["variants"]:
        b["idx"] = (b["idx"] + delta) % len(b["variants"])


def add_variants(state: dict, key: str, variants: list[dict], mood: str | None = None) -> None:
    b = block(state, key)
    start = len(b["variants"])
    b["variants"].extend(variants)
    b["idx"] = start if variants else b["idx"]
    b["locked"] = False
    if mood:
        b["mood"] = mood


def words(state: dict) -> int:
    return len(assembled(state).split())


_FILLER = {"короче", "ну", "так", "вот", "слушай", "типа"}
_DANGLING = {"и", "а", "в", "во", "с", "со", "у", "к", "о", "об", "на", "по", "про", "за", "из", "от", "до", "но", "что", "как", "то", "же", "бы", "ли"}


def reel_title(raw_text: str) -> str:
    """Заголовок из первых слов: без вводных «короче/ну» и без повисших «и/про» на конце."""
    words = raw_text.split()
    while len(words) > 2 and words[0].strip(",.!?").lower() in _FILLER:
        words.pop(0)
    cut = len(words) > 6
    words = words[:6]
    while len(words) > 2 and words[-1].strip(",.!?").lower() in _DANGLING:
        words.pop()
    return " ".join(words) + ("…" if cut else "")
