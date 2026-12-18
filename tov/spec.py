"""Сборка промптов из файлов спецификации и отметок «моё/чужое»."""
from __future__ import annotations

import re

from pathlib import Path

MODES = {
    "a": ("modes/a.md", "А · Экспертный"),
    "b": ("modes/b.md", "Б · Сухая ирония"),
    "g": ("modes/g.md", "Г · Другу за столом"),
    "v": ("modes/v.md", "В · Провокация"),
}
DURATIONS = (15, 30, 45, 60)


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
        _read(spec_dir, "dopamine.md"),
        _read(spec_dir, MODES[mode][0]),
        _read(spec_dir, "bans.md"),
        _read(spec_dir, "samples.md"),
    ]
    refs = spec_dir / "refs.md"
    if refs.exists() and refs.read_text(encoding="utf-8").strip():
        parts.append(refs.read_text(encoding="utf-8").strip())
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
    analysis: str | None = None,
) -> str:
    lo, hi = target_words(seconds, words_per_second)
    msg = [
        f"Длина ролика: {seconds} секунд. Это примерно {lo}-{hi} слов.",
        "",
        "Диктовка Виктора (сырая речь, оставь его обороты):",
        raw_thought.strip(),
    ]
    if analysis:
        msg += [
            "",
            "Разбор диктовки. Это опора, а не готовый текст. Ты редактор: выбери главное по разбору, "
            "лишнее выбрось, выстрой по скелету режима. Не пересказывай диктовку по порядку:",
            analysis_block(analysis, len(avoid_texts or [])),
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
_ANALOGY_RE = re.compile(r"(это как|как будто|как если|всё равно что|все равно что|представь|похоже на)", re.IGNORECASE)
_TURN_RE = re.compile(r"(понял|осознал|дошло|и тут|оказалось|только тогда|тогда я)", re.IGNORECASE)
_CONCESSION_RE = re.compile(r"(исключен|не всегда|не везде|признаю|был неправ|ошибал|не работает|конечно|честно)", re.IGNORECASE)
_GREETING_RE = re.compile(r"^\s*(всем привет|привет|друзья|сегодня я расскажу)", re.IGNORECASE)


def check_text(text: str, seconds: int, words_per_second: float, mode: str | None = None) -> list[str]:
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
    sentences = [x for x in re.split(r"(?<=[.!?…])\s+|\n+", text.strip()) if x.strip()]
    if sentences:
        first_len = len(sentences[0].split())
        if first_len > 16:
            problems.append(f"Первая фраза длиной {first_len} слов. Хук должен быть 6-12 слов: сожми до удара.")
        if len(sentences) >= 5 and not any(len(x.split()) <= 5 for x in sentences):
            problems.append("Нет коротких фраз. Добавь удар в 3-5 слов, особенно в конце.")
    if mode == "v" and not _CONCESSION_RE.search(text):
        problems.append("В режиме В нет честной уступки. Добавь одну фразу, где тезис не работает или я был неправ.")
    if mode == "b" and not _ANALOGY_RE.search(text):
        problems.append("В режиме Б нет аналогии. Добавь одну простую («это как…») и доведи её до абсурда.")
    if mode == "g" and not _TURN_RE.search(text):
        problems.append("В режиме Г нет поворота. Добавь фразу вида «и тут я понял», а перед ней признание: "
                        "что я считал или чувствовал раньше.")
    return problems


REPAIR_SYSTEM = (
    "Ты редактор текстов для озвучки рилса от первого лица. Говорит Виктор: продакт, сухой чёрный юмор, "
    "короткие фразы, без пафоса и лозунгов, без «мы». Исправляй только то, что просят. Ритм, обороты и "
    "структуру остального сохраняй."
)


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


_OLD_UNDERSTAND_PROMPT = """Ты помогаешь Виктору собрать текст для рилса. Прочитай его диктовку и ответь строго в трёх строках:

ПОНЯЛ: два-три коротких предложения, о чём мысль, в его манере, от второго лица («ты»). Без оценок и без своих выводов.
РЕЖИМ: одна буква, а, б, в или г. В если мысль спорит с общепринятым и есть чем это подкрепить. Г если в материале личная история и переживания, А если есть пруфы и факты и нет истории, Б если есть узнаваемая боль или абсурд ситуации.
ПРИЧИНА: одно предложение, почему такой режим.

Ничего кроме этих трёх строк."""


ANALYZE_PROMPT = """Ты редактор-помощник Виктора. Он наговорил сырую, сбивчивую мысль, с отступлениями и повторами. Не пиши рилс. Разбери диктовку и ответь строго строками с этими метками, больше ничего:

ПОНЯЛ: два-три коротких предложения, о чём мысль, от второго лица («ты»), без оценок.
РЕЖИМ: одна буква а, б, в или г. В если мысль спорит с общепринятым и есть чем это подкрепить. Г если в материале личная история и переживания, А если есть пруфы и факты и нет истории, Б если есть узнаваемая боль или абсурд ситуации.
ПРИЧИНА: одно предложение, почему такой режим.
ТЕЗИС: главная мысль одной фразой, до 15 слов. Выбери одну, даже если в диктовке их несколько.
ХУКИ: три разных сильных первых фразы через « | », до 12 слов каждая. Бери из диктовки дословно или сжимай, новых фактов не придумывай.
ФАКТЫ: самые сильные факты, числа, сцены и реплики из диктовки через « ; », не больше шести.
ПОВОРОТ: что он понял или решил, одной фразой из его слов.
ЕГО ФРАЗЫ: живые обороты дословно через « ; ».
ВЫБРОСИТЬ: что в диктовке лишнее (отступления, повторы, «бла-бла», слова-паразиты), через « ; ».
ИСПРАВЛЕНИЯ: слова, которые распознавание речи записало неправильно, в виде «ошибка > как надо» через « | ». Только очевидные по смыслу ошибки («ринс > рилс»). Нет таких: пусть будет «нет».
ХРЕБЕТ: сюжет в порядке подачи, от четырёх до шести шагов через « | », каждый шаг одной короткой фразой из его слов. Это порядок, в котором зритель узнаёт историю: что случилось, почему задело, что он решил, чем кончилось."""

ANALYSIS_LABELS = ("ТЕЗИС", "ХУКИ", "ФАКТЫ", "ПОВОРОТ", "ЕГО ФРАЗЫ", "ВЫБРОСИТЬ")


def grab_label(raw: str, label: str) -> str:
    m = re.search(rf"^\W*{re.escape(label)}\W*:\s*(.*)$", raw, re.MULTILINE | re.IGNORECASE)
    return m.group(1).strip() if m else ""


def hooks_from(raw: str) -> list[str]:
    return [h.strip(" «»\"") for h in grab_label(raw, "ХУКИ").split("|") if h.strip(" «»\"")]


def analysis_block(raw: str, version: int = 0) -> str:
    """Часть разбора, которую получает писатель: тезис, факты, поворот, его фразы, что выбросить, первая фраза."""
    lines = []
    for label in ("ТЕЗИС", "ФАКТЫ", "ПОВОРОТ", "ЕГО ФРАЗЫ", "ВЫБРОСИТЬ"):
        v = grab_label(raw, label)
        if v:
            lines.append(f"{label.capitalize() if False else label}: {v}")
    hooks = hooks_from(raw)
    if hooks:
        lines.append(f"ПЕРВАЯ ФРАЗА ЭТОЙ ВЕРСИИ (можно слегка сжать, смысл тот же): {hooks[version % len(hooks)]}")
    return "\n".join(lines)


def corrections_from(raw: str) -> list[tuple[str, str]]:
    out = []
    for part in grab_label(raw, "ИСПРАВЛЕНИЯ").split("|"):
        if ">" in part:
            a, b = (x.strip(" «»\"") for x in part.split(">", 1))
            if a and b and a.lower() != b.lower():
                out.append((a, b))
    return out


def apply_corrections(text: str, pairs: list[tuple[str, str]]) -> str:
    for a, b in pairs:
        text = re.sub(re.escape(a), b, text, flags=re.IGNORECASE)
    return text


def spine_from(raw: str) -> list[str]:
    return [h.strip(" «»\"") for h in grab_label(raw, "ХРЕБЕТ").split("|") if h.strip(" «»\"")]


# --- блочный рилс ---

BLOCKS = (
    ("hook", "ХУК", 0.12),
    ("setup", "ЗАВЯЗКА", 0.28),
    ("turn", "ПОВОРОТ", 0.45),
    ("end", "КОНЦОВКА", 0.15),
)
BLOCK_KEYS = tuple(b[0] for b in BLOCKS)
_BLOCK_BY_TITLE = {title: key for key, title, _ in BLOCKS}
_VARIANT_RE = re.compile(r"^\W*(ХУК|ЗАВЯЗКА|ПОВОРОТ|КОНЦОВКА)\s*\d?\s*(?:\(([^)]*)\))?\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)

FEEDBACK_HINTS = {
    "smooth": "Предыдущие варианты были слишком гладкими. Пиши проще, грубее, как говорят вслух, с живыми оборотами Виктора.",
    "rough": "Предыдущие варианты были слишком грубыми. Смягчи подачу, оставь сухую иронию без резкости.",
    "long": "Предыдущие варианты были длинными. Сделай заметно короче и плотнее.",
    "foreign": "Предыдущие варианты не похожи на Виктора. Бери больше его дословных оборотов из диктовки и меньше своих.",
}


def block_words(seconds: int, wps: float) -> dict[str, int]:
    total = seconds * wps
    return {key: max(6, round(total * share)) for key, _, share in BLOCKS}


MIN_SHARE = 0.7  # вариант короче 70% бюджета блока считается недобором


def wc(text: str) -> int:
    return len(text.split())


def short_blocks(parsed: dict[str, list[dict]], words: dict[str, int], need: list[str]) -> dict[str, int]:
    """Блоки, где ни один вариант не дотянул до 70% бюджета: {ключ: слов у лучшего варианта}."""
    out = {}
    for k in need:
        best = max((wc(v["text"]) for v in parsed.get(k, [])), default=0)
        if best < words[k] * MIN_SHARE:
            out[k] = best
    return out


def shortfall_message(short: dict[str, int], words: dict[str, int]) -> str:
    titles = {k: t for k, t, _ in BLOCKS}
    parts = ", ".join(f"{titles[k]}: вышло {n} слов, нужно от {words[k]}" for k, n in short.items())
    return ("ПРОШЛАЯ ПОПЫТКА ВЫШЛА СЛИШКОМ КОРОТКОЙ. " + parts + ". В диктовке хватает материала: возьми в эти блоки больше "
            "предложений (2-4 на вариант), только из списка. Верни все блоки заново в том же формате.")


def fallback_blocks(sentences: list[str]) -> dict[str, list[dict]]:
    """Без модели: предложения по порядку делятся между блоками по доле слов. Лучше, чем ошибка."""
    total = sum(len(x.split()) for x in sentences) or 1
    out: dict[str, list[dict]] = {k: [] for k in BLOCK_KEYS}
    acc, idx = 0.0, 0
    for key, _, share in BLOCKS:
        acc += share * total
        chunk, used = [], 0
        while idx < len(sentences) and (used < acc - sum(len(x.split()) for x in sentences[:idx]) or not chunk):
            chunk.append(sentences[idx]); used += len(sentences[idx].split()); idx += 1
        if chunk:
            out[key].append({"tone": "как сказал", "text": " ".join(chunk)})
    return out


_SENT_SPLIT = re.compile(r"(?<=[.!?…])\s+|\n+")
_FILLER_ONLY = re.compile(r"^(ну|короче|вот|так|эм+|мм+|типа|как бы|значит|да|ладно)[\s,.!?…-]*$", re.IGNORECASE)


_LEAD_FILLER = re.compile(r"^(?:(?:ну|короче|вот|значит|слушай|знаешь|так|и|а|блин|типа|эм+|мм+)[\s,]+)+", re.IGNORECASE)
_CUT_BEFORE = {"а", "но", "и", "потому", "поэтому", "в", "что", "когда", "если", "я"}


def _chunk_run(words: list[str], max_words: int) -> list[str]:
    """Сплошной кусок без точек (так распознавание отдаёт длинную речь) режется по союзам на части 10-24 слова."""
    parts, cur = [], []
    for k, w in enumerate(words):
        low = w.lower().strip(",.")
        boundary = low in _CUT_BEFORE and len(cur) >= 10 and len(words) - k >= 6
        if boundary or len(cur) >= 24:
            parts.append(" ".join(cur))
            cur = []
        cur.append(w)
    if cur:
        if parts and len(cur) < 6:
            parts[-1] += " " + " ".join(cur)
        else:
            parts.append(" ".join(cur))
    return parts


def split_sentences(text: str, max_words: int = 26) -> list[str]:
    """Диктовка в предложения для выбора. Обрывки, филлеры и короткие вопросы к себе выбрасываются."""
    out: list[str] = []
    for part in _SENT_SPLIT.split(text.strip()):
        part = _LEAD_FILLER.sub("", part.strip()).strip()
        if not part or _FILLER_ONLY.match(part):
            continue
        n = len(part.split())
        if n < 4 or (part.endswith(("...", "…")) and n < 7) or (part.endswith("?") and n < 6):
            continue
        for piece in (_chunk_run(part.split(), max_words) if n > max_words else [part]):
            piece = piece.strip(" ,")
            if piece:
                out.append(piece[0].upper() + piece[1:])
    return out


def numbered(sentences: list[str]) -> str:
    return "\n".join(f"#{i} {t}" for i, t in enumerate(sentences, 1))


EXTRACT_MOODS = {
    "friend": "По-дружески: оставляй живые вводные, признания и поворот как он говорил, порядок максимально его.",
    "dry": "Сухая ирония: выбирай самые сухие и смешные формулировки и аналогии, режь пафос и эмоции.",
    "bold": "Дерзко: выбирай резкие утверждения, контрасты и признания, режь оговорки и мягкие обороты.",
    "expert": "Экспертно: выбирай тезисы, факты и выводы, режь эмоции и вводные.",
}
_WORD = re.compile(r"[\w-]+", re.UNICODE)
BRIDGE_MAX = 8


def _norm_words(text: str) -> list[str]:
    return [w.lower().replace("ё", "е") for w in _WORD.findall(text)]


_SEP = re.compile(r"\s*(?:/|\+|;|\|)\s*")
_NUMS = re.compile(r"#?\s*(\d+)(?:\s*(?:-|–|—|\.\.|до)\s*#?\s*(\d+))?")


def _cut_or_whole(n: int, cut: str, sentences: list[str]) -> str:
    src = sentences[n - 1]
    cut = cut.strip().strip("«»\"")
    if cut:
        have = set(_norm_words(src))
        words = _norm_words(cut)
        if words and sum(w in have for w in words) / len(words) >= 0.85 and len(words) <= len(_norm_words(src)):
            return cut
    return src


def resolve_items(item: str, sentences: list[str]) -> list[tuple[str, int | None]]:
    """Один элемент ответа модели в список (текст, номер предложения или None для связки).
    Терпим к вариантам записи: «#3», «#3=подрезка», «#3, #4», «#3 #4», «#3-#5», «3–5», «~связка»."""
    item = item.strip()
    if not item:
        return []
    if item.startswith("~"):
        bridge = item[1:].strip()
        return [(bridge, None)] if bridge and len(bridge.split()) <= BRIDGE_MAX else []
    m = re.match(r"^#?\s*(\d+)\s*=\s*(.+)$", item, re.DOTALL)
    if m:
        n = int(m.group(1))
        return [(_cut_or_whole(n, m.group(2), sentences), n)] if 1 <= n <= len(sentences) else []
    out: list[tuple[str, int | None]] = []
    for a, b in _NUMS.findall(item):
        lo = int(a)
        hi = int(b) if b else lo
        if hi < lo or hi - lo > 5:
            hi = lo
        for n in range(lo, hi + 1):
            if 1 <= n <= len(sentences):
                out.append((sentences[n - 1], n))
    return out


def resolve_item(item: str, sentences: list[str]) -> tuple[str | None, int | None]:
    """Совместимость: первый элемент или (None, None)."""
    r = resolve_items(item, sentences)
    return r[0] if r else (None, None)


def parse_extract(raw: str, sentences: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in BLOCK_KEYS}
    for title, tone, body in _VARIANT_RE.findall(raw):
        key = _BLOCK_BY_TITLE.get(title.upper())
        if not key:
            continue
        parts, used, bridges = [], set(), 0
        for item in _SEP.split(body):
            for text, n in resolve_items(item, sentences):
                if n is not None and n in used:
                    continue
                if n is None:
                    bridges += 1
                    if bridges > 1:
                        continue
                else:
                    used.add(n)
                parts.append(text.strip())
        text = " ".join(parts)
        if text and all(v["text"] != text for v in out[key]):  # одинаковые варианты не плодим
            out[key].append({"tone": (tone or "").strip(), "text": text})
    return out


def top_up_variants(variants: list[dict], sentences: list[str], key: str, want: int = 3) -> list[dict]:
    """Если модель дала меньше трёх разных вариантов, добавляем детерминированные: окно предложений
    блока, сдвинутое на одно. Это его слова по порядку, без выдумки."""
    if len(variants) >= want or not sentences:
        return variants
    shares = {k: sh for k, _, sh in BLOCKS}
    order = list(BLOCK_KEYS)
    start = round(len(sentences) * sum(shares[k] for k in order[:order.index(key)]))
    size = max(1, round(len(sentences) * shares[key]))
    out = list(variants)
    offsets = [0] + [d for k in range(1, len(sentences)) for d in (-k, k)]
    for shift in offsets:
        if len(out) >= want:
            break
        lo = start + shift
        if lo < 0 or lo + size > len(sentences):
            continue
        text = " ".join(sentences[lo:lo + size])
        if text and all(v["text"] != text for v in out):
            out.append({"tone": "как сказал", "text": text})
    return out


def build_extract_system(spec_dir: Path, own_phrases=None, foreign_phrases=None, rules=None, refs=None) -> str:
    parts = [_read(spec_dir, "voice.md"), _read(spec_dir, "extract.md")]
    if rules:
        parts.append("## Правила Виктора (выполняй всегда)\n\n" + "\n".join(f"- {r}" for r in rules))
    if refs:
        parts.append("## Его утверждённые рилсы (ориентир по ритму и подаче, содержание не переноси)\n\n"
                     + "\n\n".join(f"Пример {i}:\n{r}" for i, r in enumerate(refs[:4], 1)))
    refs = spec_dir / "refs.md"
    if refs.exists() and refs.read_text(encoding="utf-8").strip():
        parts.append(refs.read_text(encoding="utf-8").strip())
    if own_phrases:
        parts.append("## Фразы, которые Виктор отметил как свои (выбирай предложения с ними охотнее)\n\n"
                     + "\n".join(f"- {p}" for p in own_phrases))
    if foreign_phrases:
        parts.append("## Фразы, которые Виктор отметил как чужие (предложения с ними не выбирай)\n\n"
                     + "\n".join(f"- {p}" for p in foreign_phrases))
    return "\n\n".join(parts)


def build_extract_message(
    sentences: list[str], seconds: int, wps: float, analysis: str | None = None, *,
    only: str | None = None, chosen: dict[str, str] | None = None,
    avoid: list[str] | None = None, feedback: str | None = None, mood: str | None = None,
) -> str:
    words = block_words(seconds, wps)
    keys = [only] if only else list(BLOCK_KEYS)
    lines = [f"Длина ролика: {seconds} секунд. Ориентир по словам: "
             + ", ".join(f"{t} около {words[k]}" for k, t, _ in BLOCKS if k in keys) + "."]
    if only:
        title = next(t for k, t, _ in BLOCKS if k == only)
        lines.append(f"Нужны только варианты блока {title} (три штуки). Остальные блоки уже выбраны, не повторяй их предложения:")
        for k, t, _ in BLOCKS:
            if k != only and chosen and chosen.get(k):
                lines.append(f"{t}: {chosen[k]}")
    if mood in EXTRACT_MOODS:
        lines += ["", "Настроение: " + EXTRACT_MOODS[mood]]
    if analysis:
        extra = []
        for label in ("ТЕЗИС", "ПОВОРОТ", "ВЫБРОСИТЬ"):
            v = grab_label(analysis, label)
            if v:
                extra.append(f"{label}: {v}")
        spine = spine_from(analysis)
        if spine:
            extra.append("ХРЕБЕТ СЮЖЕТА: " + " → ".join(spine))
        if extra:
            lines += ["", "Разбор диктовки (подсказка, что главное):", *extra]
    lines += ["", "Предложения диктовки:", numbered(sentences)]
    if avoid:
        lines += ["", "Эти варианты уже были. Выбери другие предложения:", *[f"- {a}" for a in avoid[-6:]]]
    if feedback in FEEDBACK_HINTS:
        lines += ["", FEEDBACK_HINTS[feedback]]
    return "\n".join(lines)


def build_blocks_system(spec_dir: Path, own_phrases=None, foreign_phrases=None) -> str:
    parts = [_read(spec_dir, "voice.md"), _read(spec_dir, "dopamine.md"), _read(spec_dir, "blocks.md"), _read(spec_dir, "bans.md")]
    refs = spec_dir / "refs.md"
    if refs.exists() and refs.read_text(encoding="utf-8").strip():
        parts.append(refs.read_text(encoding="utf-8").strip())
    if own_phrases:
        parts.append("## Фразы, которые Виктор отметил как свои\n\n" + "\n".join(f"- {p}" for p in own_phrases))
    if foreign_phrases:
        parts.append("## Фразы, которые Виктор отметил как чужие (не используй их и похожие)\n\n"
                     + "\n".join(f"- {p}" for p in foreign_phrases))
    return "\n\n".join(parts)


def build_blocks_message(
    raw: str, seconds: int, wps: float, analysis: str | None = None, *,
    only: str | None = None, chosen: dict[str, str] | None = None,
    avoid: list[str] | None = None, feedback: str | None = None, mood: str | None = None,
) -> str:
    words = block_words(seconds, wps)
    keys = [only] if only else list(BLOCK_KEYS)
    lines = [f"Длина ролика: {seconds} секунд."]
    lines.append("Объём блоков в словах (это минимум, не потолок, короче нельзя): "
                 + ", ".join(f"{t} от {words[k]} до {round(words[k] * 1.2)}" for k, t, _ in BLOCKS if k in keys)
                 + ". Каждый вариант должен реально набрать этот объём: считай слова. Если объём больше одного предложения, "
                   "пиши несколько предложений и раскрывай детали, шаги и примеры из диктовки.")
    if only:
        title = next(t for k, t, _ in BLOCKS if k == only)
        lines.append(f"Нужны только варианты блока {title} (три штуки). Остальные блоки уже выбраны, продолжай их, не повторяя:")
        for k, t, _ in BLOCKS:
            if k != only and chosen and chosen.get(k):
                lines.append(f"{t}: {chosen[k]}")
    if mood in MOODS:
        lines += ["", mood_block(mood),
                  "Три варианта блока пиши в этом настроении, но с разной подачей (в скобках назови подачу, 1-3 слова)."]
    lines += ["", "Диктовка Виктора (сырая речь, возможны ошибки распознавания):", raw.strip()]
    if analysis:
        spine = spine_from(analysis)
        extra = []
        for label in ("ТЕЗИС", "ФАКТЫ", "ПОВОРОТ", "ЕГО ФРАЗЫ", "ВЫБРОСИТЬ"):
            v = grab_label(analysis, label)
            if v:
                extra.append(f"{label}: {v}")
        if spine:
            extra.append("ХРЕБЕТ СЮЖЕТА (держи этот порядок): " + " → ".join(spine))
        if extra:
            lines += ["", "Разбор диктовки:", *extra]
    if avoid:
        lines += ["", "Эти варианты уже были, дай другие по подаче и первым словам:", *[f"- {a}" for a in avoid[-6:]]]
    if feedback in FEEDBACK_HINTS:
        lines += ["", FEEDBACK_HINTS[feedback]]
    return "\n".join(lines)


def parse_blocks(raw: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in BLOCK_KEYS}
    for title, tone, text in _VARIANT_RE.findall(raw):
        key = _BLOCK_BY_TITLE.get(title.upper())
        text = text.strip().strip("«»\"").strip()
        if key and text:
            out[key].append({"tone": (tone or "").strip(), "text": text})
    return out


def variant_problems(text: str) -> list[str]:
    problems = []
    if _WE_RE.search(text):
        problems.append("мы")
    if _LABEL_RE.search(text):
        problems.append("ярлык")
    if _GREETING_RE.search(text):
        problems.append("приветствие")
    if _THAI_RE.search(text):
        problems.append("тайское письмо")
    return problems


def assemble(chosen: dict[str, str]) -> str:
    return "\n".join(chosen[k].strip() for k in BLOCK_KEYS if chosen.get(k, "").strip())


STITCH_SYSTEM = (
    "Ты редактор текстов для озвучки рилса от первого лица. Говорит Виктор: сухой юмор, короткие фразы, без пафоса, "
    "без «мы». Тебе дают блоки одного ролика, выбранные из разных вариантов. Склей их в единый текст: правь только "
    "швы между блоками (связки, местоимения, повторы слов на стыке, порядок мысли). Смысл и слова блоков сохраняй. "
    "Новых фактов не добавляй. Блоки, помеченные как зафиксированные, не переписывай, меняй у них только первое "
    "слово или связку на стыке. Верни только готовый текст, без пояснений."
)


def build_stitch_message(chosen: dict[str, str], locked: list[str] | None = None) -> str:
    lines = ["Блоки ролика по порядку:"]
    for key, title, _ in BLOCKS:
        if chosen.get(key):
            mark = " (зафиксирован)" if locked and key in locked else ""
            lines.append(f"{title}{mark}: {chosen[key]}")
    lines.append("")
    lines.append("Верни склеенный текст целиком, каждый блок с новой строки.")
    return "\n".join(lines)


# --- настроения: что видит пользователь вместо режимов ---
MOODS = {
    "friend": {
        "title": "По-дружески", "mode": "g",
        "hint": "тепло, как другу за столом: признание, поворот, связки",
        "voice": "Тёплый разговорный голос, как другу через стол. Можно начать с живого входа («слушай», «у меня тут история»), если он звучит естественно. Фразы связаны словами «поэтому», «и тут», «а потом». Есть признание и поворот «и тут я понял». Рубить фразы нужно только на ударе в конце.",
        "sample": "Полгода я делал красивые презентации и считал, что продаю этим себя. Ночью правил шрифты, утром отправлял. Мне писали «спасибо, посмотрим». И тут я понял: красота им не нужна, им нужна цифра. Я выкинул дизайн, оставил три числа. Ответили в тот же день.",
    },
    "dry": {
        "title": "Сухая ирония", "mode": "b",
        "hint": "серьёзное лицо, смешная суть, аналогия до абсурда",
        "voice": "Серьёзное лицо, смешная суть. Докладывает факты и сам не смеётся. Аналогия из быта, доведённая до абсурда. Никаких восклицаний. Мысль приходит как удар в конце.",
        "sample": "Клиент просит сайт как у Apple, но недорого и за три дня. Это как попросить в пекарне парижский круассан из того, что есть в холодильнике. Пекарь согласится, посыплет хлеб пудрой и скажет «парижский». Клиент пишет: не похоже на Apple. Похоже. Это сайт за три дня.",
    },
    "bold": {
        "title": "Дерзко", "mode": "v",
        "hint": "спорит с общепринятым, рубленые фразы, честная уступка",
        "voice": "Уверенно, дерзко, быстро. Спорит с общепринятым, отраслью и собой прежним, не со зрителем. Короткие рубленые фразы, ни одного «возможно». Одна честная уступка, где тезис не работает. Добивание коротко и жёстко.",
        "sample": "Техзадание на сорок страниц признак плохого проекта. Его пишут, когда боятся ответственности. Бывают исключения: для тендера пишут для тендера. Мой последний проект стартовал с одной страницы, через две недели у клиента работал прототип. Сорок страниц нужны не проекту. Они нужны на случай суда.",
    },
    "expert": {
        "title": "Экспертно", "mode": "a",
        "hint": "ровно и сухо: тезис, факт, вердикт",
        "voice": "Ровно, сухо, как вердикт эксперта. Тезис, затем утверждения с фактом из диктовки, затем вердикт. Без эмоций и без «я» в каждой фразе, числа и факты вместо оценок.",
        "sample": "Бесплатный пробный период убивает продукт. Не всегда, но чаще, чем помогает. Приходят те, кому не нужно: из трёхсот регистраций платят двое. Метрика растёт, выручка стоит. Пробный период нужен продукту, который не может объяснить, зачем он нужен.",
    },
}
MODE_TO_MOOD = {v["mode"]: k for k, v in MOODS.items()}


def mood_block(mood: str | None) -> str:
    m = MOODS.get(mood or "")
    if not m:
        return ""
    return (f"Настроение: {m['title']}. {m['voice']}\n"
            f"Пример подачи на другом материале (копируй устройство, не слова): {m['sample']}")


# ---- режим «Из идеи» ----
PLAN_PROMPT = """Ты продюсер рилсов Виктора (продакт, сам делает бэкенд, фронтенд и дизайн). У него нет готовой истории, есть тема и, возможно, его тейки. Подбери подходящий формат и предложи кандидатов в пункты, которые он подтвердит или поправит. Ты не пишешь рилс.

Форматы (выбери один): 3 флага, Миф и факт, Разбор, Суд, Моя ошибка.

Ответь строго строками с метками, больше ничего:
ФОРМАТ: название формата
ЗАГОЛОВОК: рабочее название рилса, до 8 слов
ПУНКТ: короткое утверждение одним предложением | вопрос к Виктору, на который он ответит из своего опыта одной фразой
ПУНКТ: ...
ПУНКТ: ...

Правила: 3-5 пунктов. Пункт должен быть экспертным и проверяемым, без воды. Вопрос конкретный («на каком проекте ты это видел?»), не общий. Тейки Виктора учитывай и используй его формулировки. Никаких фактов, кейсов и цифр, которых он не называл. Только «я», никаких «мы»."""

_POINT_RE = re.compile(r"^\s*ПУНКТ:\s*(.+?)(?:\s*\|\s*(.+))?$", re.MULTILINE)


def parse_plan(raw: str) -> dict:
    points = [{"id": i, "claim": m.group(1).strip(), "ask": (m.group(2) or "").strip()}
              for i, m in enumerate(_POINT_RE.finditer(raw), 1)]
    return {"format": grab_label(raw, "ФОРМАТ") or "3 флага", "title": grab_label(raw, "ЗАГОЛОВОК"), "points": points}


def build_plan_message(topic: str, takes: str, fmt: str | None = None) -> str:
    lines = ["Тема: " + topic.strip()]
    if takes.strip():
        lines += ["", "Тейки Виктора:", takes.strip()]
    if fmt:
        lines += ["", "Формат уже выбран: " + fmt]
    return "\n".join(lines)


def compose_material(topic: str, takes: str, points: list[dict]) -> str:
    """Материал для обычного конвейера: тема, его тейки, подтверждённые им пункты и его фразы-доказательства.
    Каждое предложение отдельно, чтобы сборка из предложений работала так же, как с диктовкой."""
    out = []
    t = topic.strip().rstrip(".!?")
    if t:
        out.append(t + ".")
    for part in re.split(r"(?<=[.!?…])\s+|\n+", takes.strip()):
        part = part.strip()
        if part:
            out.append(part if part[-1] in ".!?…" else part + ".")
    for p in points:
        if not p.get("keep", True):
            continue
        claim = (p.get("claim") or "").strip().rstrip(".")
        if claim:
            out.append(claim + ".")
        proof = (p.get("proof") or "").strip()
        for part in re.split(r"(?<=[.!?…])\s+|\n+", proof):
            part = part.strip()
            if part:
                out.append(part if part[-1] in ".!?…" else part + ".")
    return " ".join(out)
