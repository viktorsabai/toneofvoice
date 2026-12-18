"""Сборка промптов из файлов спецификации и отметок «моё/чужое»."""
from __future__ import annotations

import re

from pathlib import Path

MODES = {
    "a": ("modes/a.md", "А · Экспертный"),
    "b": ("modes/b.md", "Б · Сухая ирония"),
    "g": ("modes/g.md", "Г · Другу за столом"),
}
DURATIONS = (15, 30, 45)


def mode_title(mode: str) -> str:
    return MODES[_check_mode(mode)][1]


def _check_mode(mode: str) -> str:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {tuple(MODES)}")
    return mode


def _read(spec_dir: Path, rel: str) -> str:
    return (spec_dir / rel).read_text(encoding="utf-8").strip()


def target_words(seconds: int, words_per_second: float) -> tuple[int, int]:
    """Диапазон слов под длину. Нижняя граница ближе к плотному тексту."""
    centre = seconds * words_per_second
    return int(centre * 0.9), int(centre * 1.1)


def build_system_prompt(
    spec_dir: Path,
    mode: str,
    own_phrases: list[str] | None = None,
    foreign_phrases: list[str] | None = None,
) -> str:
    _check_mode(mode)
    parts = [
        _read(spec_dir, "core.md"),
        _read(spec_dir, MODES[mode][0]),
        _read(spec_dir, "bans.md"),
        _read(spec_dir, "samples.md"),
    ]
    if own_phrases:
        parts.append("## Фразы, которые Виктор отметил как свои\n\n" + "\n".join(f"- {p}" for p in own_phrases))
    if foreign_phrases:
        parts.append(
            "## Фразы, которые Виктор отметил как чужие (не используй их и похожие)\n\n"
            + "\n".join(f"- {p}" for p in foreign_phrases)
        )
    return "\n\n".join(parts)


# Каждая новая версия получает свой угол подачи. Материал тот же (диктовка Виктора),
# меняется то, с чего начать и чем ударить. Иначе модель выдаёт одну и ту же нарезку.
ANGLES = (
    "Начни с самого неудобного признания из диктовки.",
    "Начни с резкого тезиса-вердикта, а признание отдай ближе к середине.",
    "Начни с одной конкретной сцены или момента из диктовки, без вступления.",
    "Начни с контраста: как это выглядит снаружи и как на самом деле.",
    "Начни с абсурда ситуации, сухо, как факт.",
    "Начни с итога, а историю разверни назад.",
)


def build_user_message(
    raw_thought: str,
    seconds: int,
    words_per_second: float,
    avoid_texts: list[str] | None = None,
) -> str:
    lo, hi = target_words(seconds, words_per_second)
    msg = [
        f"Длина ролика: {seconds} секунд. Это примерно {lo}-{hi} слов.",
        "",
        "Диктовка Виктора (сырая речь, оставь его обороты):",
        raw_thought.strip(),
    ]
    if avoid_texts:
        msg += [
            "",
            "Уже использованные образы. Это прошлые версии, Виктору они не подошли. "
            "Забудь их полностью: другой хук, другие образы, другой порядок, другая развязка. "
            "Первая фраза не должна совпадать с первой фразой ни одной прошлой версии. "
            "Бери из диктовки другие куски, чем в прошлых версиях. Пиши с нуля, а не пересказывай.",
            "",
            "Угол этой версии: " + ANGLES[len(avoid_texts) % len(ANGLES)],
        ]
        for i, text in enumerate(avoid_texts, 1):
            msg += ["", f"--- прошлая версия {i} ---", text.strip()]
    return "\n".join(msg)


def build_revise_message(current_text: str, instruction: str) -> str:
    return "\n".join(
        [
            "Поправь готовый текст по просьбе Виктора. Режим, структуру и длину не меняй, "
            "меняй только то, о чём он просит. Его обороты сохраняй.",
            "",
            "Текст:",
            current_text.strip(),
            "",
            "Просьба:",
            instruction.strip(),
        ]
    )


_WE_RE = re.compile(r"\b(мы|нас|нам|нами|наш\w*|у нас)\b", re.IGNORECASE)
_LABEL_RE = re.compile(r"(^|[\s.!?])(Пруф|Утверждение|Вердикт|Тезис)\s*:", re.IGNORECASE)
_FILLER_START_RE = re.compile(r"^\s*(короче|ну|так|вот|слушай|знаешь)\b[\s,.\-—–]", re.IGNORECASE)
_THAI_RE = re.compile(r"[\u0E00-\u0E7F]")
_GREETING_RE = re.compile(r"^\s*(всем привет|привет|друзья|сегодня я расскажу)", re.IGNORECASE)


def check_text(text: str, seconds: int, words_per_second: float) -> list[str]:
    """Жёсткие правила, которые проверяются кодом, а не моделью. Пустой список = всё в порядке."""
    problems: list[str] = []
    words = len(re.findall(r"\S+", text))
    lo, hi = target_words(seconds, words_per_second)
    if words < lo - 4:
        problems.append(f"Слишком коротко: {words} слов, нужно {lo}-{hi}. Добавь материал из диктовки "
                        "(диалог, число, поворот), не воду.")
    elif words > hi + 4:
        problems.append(f"Слишком длинно: {words} слов, нужно {lo}-{hi}. Убери слабое, оставь сильное.")
    if _WE_RE.search(text):
        problems.append("Есть «мы/нас/наш». Замени на «я» или на безличную форму («логи показали»).")
    if _LABEL_RE.search(text):
        problems.append("Есть служебные слова «Пруф:», «Утверждение:», «Вердикт:», «Тезис:». "
                        "Убери ярлыки, оставь только сами фразы.")
    if _FILLER_START_RE.search(text):
        problems.append("Текст начинается со слова-паразита. Начни с самой сильной фразы диктовки.")
    if _GREETING_RE.search(text):
        problems.append("Текст начинается с приветствия. Убери, начни с сильной фразы.")
    if _THAI_RE.search(text):
        problems.append("Тайское письмо в тексте. Только русская транскрипция.")
    return problems


def build_repair_message(text: str, problems: list[str]) -> str:
    return "\n".join(
        [
            "Это готовый текст для озвучки. Он нарушает правила. Исправь только перечисленное, "
            "остальное, его ритм, обороты и структуру режима сохрани.",
            "",
            "Текст:",
            text.strip(),
            "",
            "Что исправить:",
            *[f"- {p}" for p in problems],
            "",
            "Верни полный исправленный текст и последней строкой ПОЧЕМУ ТАК: ...",
        ]
    )


UNDERSTAND_PROMPT = """Ты помогаешь Виктору собрать текст для рилса. Прочитай его диктовку и ответь строго в трёх строках:

ПОНЯЛ: два-три коротких предложения, о чём мысль, в его манере, от второго лица («ты»). Без оценок и без своих выводов.
РЕЖИМ: одна буква, а, б или г. Г если в материале личная история и переживания, А если есть пруфы и факты и нет истории, Б если есть узнаваемая боль или абсурд ситуации.
ПРИЧИНА: одно предложение, почему такой режим.

Ничего кроме этих трёх строк."""
