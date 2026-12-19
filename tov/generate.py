"""Генерация текста: вызов модели, разбор ответа."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from . import script as scr, spec
from .config import Settings
from .store import Store

# (system, user) -> текст ответа модели
LLM = Callable[[str, str], str]

_FACT_RE = re.compile(r"\[ФАКТ:[^\]]*\]")
_WHY_RE = re.compile(r"^\s*ПОЧЕМУ ТАК:\s*(.*)$", re.MULTILINE)


@dataclass
class Generated:
    text: str
    why: str = ""
    missing_facts: list[str] = field(default_factory=list)


@dataclass
class Understood:
    summary: str
    mode: str
    reason: str
    analysis: str = ""


def anthropic_llm(model: str, max_tokens: int = 2000) -> LLM:
    """Вызов Claude через API. Ключ берётся из ANTHROPIC_API_KEY."""
    import anthropic

    client = anthropic.Anthropic()

    def call(system: str, user: str) -> str:
        resp = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(block.text for block in resp.content if block.type == "text")

    return call


def _post_retry(http, url, *, sleep=time.sleep, tries: int = 3, **kw):
    """POST с повтором при лимите запросов (429): ждём столько, сколько просит сервис (до 20 секунд)."""
    for attempt in range(tries):
        resp = http.post(url, **kw)
        if resp.status_code != 429 or attempt == tries - 1:
            return resp
        if re.search(r"per day|\(RPD\)|\(TPD\)", resp.text):
            return resp  # дневной лимит: ждать бесполезно, вызывающий решит, что делать
        wait = 8.0
        ra = resp.headers.get("retry-after")
        if ra:
            try:
                wait = float(ra)
            except ValueError:
                pass
        else:
            m = re.search(r"try again in ([\d.]+)\s*(ms|s)", resp.text)
            if m:
                wait = float(m.group(1)) / (1000 if m.group(2) == "ms" else 1)
        sleep(min(max(wait, 1.0) + 0.5, 20.0))
    return resp


def gemini_llm(model: str, api_key: str | None = None, max_tokens: int = 2000,
               client=None, sleep=time.sleep) -> LLM:
    """Вызов Gemini через REST. Ключ берётся из GEMINI_API_KEY (бесплатный ключ из Google AI Studio)."""
    import os

    import httpx

    key = api_key or os.environ.get("GEMINI_API_KEY", "")
    http = client or httpx.Client(timeout=120)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def call(system: str, user: str) -> str:
        resp = _post_retry(
            http, url, sleep=sleep,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"maxOutputTokens": max_tokens},
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError):
            raise RuntimeError(f"Gemini вернул пустой ответ: {str(data)[:300]}")
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))

    return call


def groq_llm(model: str, api_key: str, base_url: str = "https://api.groq.com/openai/v1",
             max_tokens: int = 2000, client=None, sleep=time.sleep, fallback_model: str | list[str] | None = None) -> LLM:
    """Текст через Groq (OpenAI-совместимый chat/completions). Тот же ключ, что и для распознавания речи."""
    import httpx

    http = client or httpx.Client(timeout=120)
    url = base_url.rstrip("/") + "/chat/completions"

    def post(name: str, system: str, user: str):
        body = {"model": name, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "max_completion_tokens": max_tokens}
        if "gpt-oss" in name:
            body["reasoning_effort"] = "low"
        return _post_retry(http, url, sleep=sleep, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, json=body)

    chain = [fallback_model] if isinstance(fallback_model, str) else list(fallback_model or [])
    chain = [m for m in chain if m and m != model]
    dead: dict[str, float] = {}  # модели с исчерпанным дневным лимитом: на час не трогаем, чтобы не жечь запросы впустую

    def call(system: str, user: str) -> str:
        now = time.time()
        order = [m for m in [model, *chain] if dead.get(m, 0) < now] or [model, *chain]
        resp = None
        for name in order:
            resp = post(name, system, user)
            if resp.status_code == 429 and re.search(r"per day|\(RPD\)|\(TPD\)", resp.text):
                dead[name] = now + 3600
                continue
            if resp.status_code == 429:
                continue
            break
        if resp.status_code == 429:
            m = re.search(r"try again in ([\dhms.]+)", resp.text)
            raise RuntimeError("Дневной лимит Groq на сегодня исчерпан" + (f", сбросится через {m.group(1)}" if m else "") + ".")
        if resp.status_code != 200:
            raise RuntimeError(f"Groq {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError):
            raise RuntimeError(f"Groq вернул пустой ответ: {resp.text[:300]}")

    return call


def make_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "groq":
        return groq_llm(settings.groq_model, settings.stt_api_key, settings.stt_base_url, fallback_model=[m.strip() for m in settings.groq_fallback_model.split(',') if m.strip()])
    if settings.llm_provider == "gemini":
        return gemini_llm(settings.gemini_model)
    return anthropic_llm(settings.anthropic_model)


def parse_output(raw: str) -> Generated:
    raw = raw.strip()
    why = ""
    matches = list(_WHY_RE.finditer(raw))
    if matches:
        last = matches[-1]
        why = last.group(1).strip()
        raw = raw[: last.start()].rstrip()
    return Generated(text=raw, why=why, missing_facts=_FACT_RE.findall(raw))


def parse_understood(raw: str) -> Understood:
    def grab(label: str) -> str:
        m = re.search(rf"^\s*{label}:\s*(.*)$", raw, re.MULTILINE | re.IGNORECASE)
        return m.group(1).strip() if m else ""

    mode = grab("РЕЖИМ").lower()[:1]
    mode = {"a": "a", "а": "a", "b": "b", "б": "b", "g": "g", "г": "g", "v": "v", "в": "v"}.get(mode, "g")
    return Understood(summary=grab("ПОНЯЛ"), mode=mode, reason=grab("ПРИЧИНА"))


class Writer:
    def __init__(self, llm: LLM, settings: Settings, store: Store):
        self.llm = llm
        self.settings = settings
        self.store = store

    def _system(self, user_id: int, mode: str) -> str:
        return spec.build_system_prompt(
            self.settings.spec_dir,
            mode,
            own_phrases=self.store.list_marks(user_id, "own"),
            foreign_phrases=self.store.list_marks(user_id, "foreign"),
        )

    # --- разбор диктовки: тезис, хуки, факты, поворот, что выбросить ---
    @staticmethod
    def _key(raw: str) -> str:
        import hashlib

        return hashlib.sha1(raw.strip().encode()).hexdigest()

    def _analyze(self, user_id: int, raw_thought: str) -> str:
        key = self._key(raw_thought)
        cached = self.store.get_analysis(user_id, key)
        if cached:
            return cached
        out = self.llm(spec.ANALYZE_PROMPT, raw_thought.strip())
        self.store.save_analysis(user_id, key, out)
        return out

    def understand(self, user_id: int, raw_thought: str) -> Understood:
        raw = self._analyze(user_id, raw_thought)
        u = parse_understood(raw)
        if not u.summary:
            u.summary = spec.grab_label(raw, "ТЕЗИС")
        u.analysis = raw
        return u

    def generate(
        self,
        user_id: int,
        raw_thought: str,
        mode: str,
        seconds: int,
        avoid_texts: list[str] | None = None,
    ) -> Generated:
        system = self._system(user_id, mode)
        try:
            analysis = self._analyze(user_id, raw_thought)
        except Exception:
            analysis = None  # без разбора тоже пишем, но хуже
        user = spec.build_user_message(
            raw_thought, seconds, self.settings.words_per_second, avoid_texts, analysis
        )
        g = parse_output(self.llm(system, user))
        return self._repair(g, seconds, mode)

    def _repair(self, g: Generated, seconds: int, mode: str, attempts: int = 2) -> Generated:
        """Код проверяет жёсткие правила и просит модель починить нарушения (до двух раз).
        Короткий системный промпт: так расходуется меньше токенов в минуту."""
        wps = self.settings.words_per_second
        best, best_problems = g, spec.check_text(g.text, seconds, wps, mode)
        for _ in range(attempts):
            if not best_problems:
                break
            try:
                fixed = parse_output(self.llm(spec.REPAIR_SYSTEM, spec.build_repair_message(best.text, best_problems)))
            except Exception:
                break  # не получилось починить: отдаём то, что есть, а не падаем
            problems = spec.check_text(fixed.text, seconds, wps, mode)
            if len(problems) <= len(best_problems):
                best, best_problems = fixed, problems
        if not best.why:
            best.why = g.why
        return best

    # --- рилс блоками: хук, завязка, поворот, концовка, по три варианта на блок ---
    def _blocks_system(self, user_id: int) -> str:
        return spec.build_extract_system(
            self.settings.spec_dir,
            own_phrases=self.store.list_marks(user_id, "own"),
            foreign_phrases=self.store.list_marks(user_id, "foreign"),
            rules=[r["body"] for r in self.store.list_rules(user_id)],
            refs=[r["body"] for r in self.store.list_refs(user_id, 4)],
        )

    def plan_idea(self, user_id: int, topic: str, takes: str = "", fmt: str | None = None) -> dict:
        raw = self.llm(spec.PLAN_PROMPT, spec.build_plan_message(topic, takes, fmt))
        plan = spec.parse_plan(raw)
        if len(plan["points"]) < 2:
            raise RuntimeError("модель не предложила пункты, попробуй переформулировать тему")
        return plan

    def _prepare(self, user_id: int, raw_thought: str) -> tuple[str, str | None, list[tuple[str, str]]]:
        """Разбор диктовки плюс исправление ошибок распознавания кодом, а не надеждой на модель."""
        try:
            analysis = self._analyze(user_id, raw_thought)
        except Exception:
            return raw_thought, None, []
        pairs = spec.corrections_from(analysis)
        return spec.apply_corrections(raw_thought, pairs), analysis, pairs

    def _ask_blocks(
        self, system: str, user: str, need: list[str], sentences: list[str], words: dict[str, int] | None = None
    ) -> dict[str, list[dict]]:
        """Модель выбирает предложения диктовки, код собирает текст и проверяет, что слова только его.
        Короткий результат перезапрашивается, но только если в диктовке реально хватает материала."""
        best: dict[str, list[dict]] | None = None
        best_score = None
        prompt = user
        material = sum(len(x.split()) for x in sentences)
        for attempt in range(3):
            parsed = spec.parse_extract(self.llm(system, prompt), sentences)
            for key in need:
                good = [v for v in parsed[key] if not spec.variant_problems(v["text"])]
                parsed[key] = good or parsed[key]
            # чего не хватает: блоков вообще, вариантов (нужно три разных) и объёма
            few = {k: len(parsed[k]) for k in need if len(parsed[k]) < 3}
            short = {}
            if words and material >= sum(words[k] for k in need) * 1.1:
                short = spec.short_blocks(parsed, words, [k for k in need if parsed[k]])
            score = (len(few) * 100) + sum(words[k] - n for k, n in short.items()) if words else len(few) * 100
            if best is None or score < best_score:
                best, best_score = parsed, score
            if not few and not short:
                break
            extra = []
            if few:
                titles = {k: t for k, t, _ in spec.BLOCKS}
                extra.append("ПРОШЛЫЙ ОТВЕТ НЕПОЛНЫЙ: " + ", ".join(f"{titles[k]}: {n} из 3 вариантов" for k, n in few.items())
                             + ". Нужно ровно три РАЗНЫХ варианта на каждый блок (разный выбор предложений). "
                               "Элементы одного варианта разделяй только символом / , например: #4 / #5.")
            if short:
                extra.append(spec.shortfall_message(short, words))
            prompt = user + "\n\n" + "\n".join(extra)
        best = best or {k: [] for k in need}
        fb = spec.fallback_blocks(sentences)
        for k in need:  # модель не справилась: дополняем его же словами, чтобы было из чего выбирать
            if not best.get(k):
                best[k] = fb[k]
            best[k] = spec.top_up_variants(best[k], sentences, k)
        return best

    def blocks(self, user_id: int, raw_thought: str, seconds: int, mood: str | None = None) -> dict:
        cleaned, analysis, pairs = self._prepare(user_id, raw_thought)
        wps = self.settings.words_per_second
        if mood not in spec.MOODS:  # не выбрано: берём рекомендацию из разбора
            mood = spec.MODE_TO_MOOD.get(parse_understood(analysis or "").mode, "friend") if analysis else "friend"
        sentences = spec.split_sentences(cleaned)
        if len(sentences) < 4:
            raise RuntimeError("в диктовке слишком мало: нужно хотя бы 4 законченные фразы")
        user = spec.build_extract_message(sentences, seconds, wps, analysis, mood=mood)
        words = spec.block_words(seconds, wps)
        parsed = self._ask_blocks(self._blocks_system(user_id), user, list(spec.BLOCK_KEYS), sentences, words)
        out, t = [], 0.0
        for key, title, share in spec.BLOCKS:
            start, t = t, t + seconds * share
            out.append({"key": key, "title": title.capitalize(), "from": round(start), "to": round(t),
                        "words": words[key], "mood": mood, "variants": parsed[key][:3]})
        got = sum(spec.wc(b["variants"][0]["text"]) for b in out if b["variants"])
        target = sum(words.values())
        return {
            "mood": mood,
            "target_words": target,
            "actual_seconds": round(got / wps),
            "short": got < target * 0.8,
            "blocks": out,
            "corrections": [{"from": a, "to": b} for a, b in pairs],
            "thesis": spec.grab_label(analysis or "", "ТЕЗИС"),
            "spine": spec.spine_from(analysis or ""),
            "drop": spec.grab_label(analysis or "", "ВЫБРОСИТЬ"),
        }

    def more_block(
        self, user_id: int, raw_thought: str, seconds: int, key: str,
        chosen: dict[str, str] | None = None, avoid: list[str] | None = None, feedback: str | None = None,
        mood: str | None = None,
    ) -> list[dict]:
        if key not in spec.BLOCK_KEYS:
            raise ValueError(f"block must be one of {spec.BLOCK_KEYS}")
        if feedback == "foreign":
            for phrase in (avoid or [])[-1:]:
                try:
                    self.store.add_mark(user_id, phrase[:200], "foreign")
                except Exception:
                    pass
        cleaned, analysis, _ = self._prepare(user_id, raw_thought)
        sentences = spec.split_sentences(cleaned)
        user = spec.build_extract_message(
            sentences, seconds, self.settings.words_per_second, analysis,
            only=key, chosen=chosen, avoid=avoid, feedback=feedback, mood=mood,
        )
        words = spec.block_words(seconds, self.settings.words_per_second)
        return self._ask_blocks(self._blocks_system(user_id), user, [key], sentences, words)[key][:3]

    def stitch(self, user_id: int, chosen: dict[str, str], locked: list[str] | None = None) -> str:
        plain = spec.assemble(chosen)
        try:
            text = self.llm(spec.STITCH_SYSTEM, spec.build_stitch_message(chosen, locked)).strip()
        except Exception:
            return plain
        if not text or spec.variant_problems(text) or len(text.split()) < len(plain.split()) * 0.7:
            return plain  # склейка испортила текст: отдаём как собрано
        return text

    def revise(self, user_id: int, text_row: dict, instruction: str) -> Generated:
        system = self._system(user_id, text_row["mode"])
        user = spec.build_revise_message(text_row["body"], instruction)
        return parse_output(self.llm(system, user))

    # --- продюсер: решение по мысли, спор, память ---
    # --- один проход: диктовка -> готовый текст ---
    def _script_system(self, user_id: int) -> str:
        return scr.system_prompt(
            self.settings.spec_dir,
            own_phrases=self.store.list_marks(user_id, "own"),
            foreign_phrases=self.store.list_marks(user_id, "foreign"),
            rules=[r["body"] for r in self.store.list_rules(user_id)],
        )

    def _script_ask(self, user_id: int, user_msg: str, source: str, min_words: int = 0,
                    locked: list[str] | None = None, draft: str = "") -> tuple[str, list[str]]:
        system = self._script_system(user_id)
        lines, roles = scr.parse(self.llm(system, user_msg))
        out = "\n".join(lines)
        bad = scr.problems(out, source, min_words, locked) if out else ["пусто"]
        if bad:  # один повтор с конкретной претензией, дальше берём что есть
            l2, r2 = scr.parse(self.llm(system, user_msg + "\n\nПРОШЛАЯ ПОПЫТКА НЕ ПОДОШЛА: " + ", ".join(bad)
                                        + ". Исправь это. Только «я», никаких «мы», цифры только из диктовки."))
            again = "\n".join(l2)
            nb = len(scr.problems(again, source, min_words, locked)) if again else 99
            if again and (nb < len(bad) or (nb == len(bad) and spec.wc(again) >= spec.wc(out))):
                lines, roles, out = l2, r2, again
        if not out:
            raise RuntimeError("модель вернула пустой текст, попробуй ещё раз")
        if locked:
            restored = scr.restore_locked(out, draft, locked)
            if restored != out:
                out, lines, roles = restored, restored.split("\n"), []
        return out, scr.fill_roles(roles, len(lines))

    def rate(self, user_id: int, text: str, seconds: int, dictation: str = "") -> dict:
        """Оценка текста глазами SMM-продюсера: критерии 1-10, охват словами, одна главная правка."""
        import json as _json, re as _re
        system = (self.settings.spec_dir / "rate.md").read_text("utf-8").strip()
        src = f"\n\nДИКТОВКА ВИКТОРА (из неё сделан текст):\n{dictation.strip()}" if dictation.strip() else ""
        raw = self.llm(system, f"ТЕКСТ РИЛСА ({seconds} секунд):\n{text.strip()}{src}")
        m = _re.search(r"\{.*\}", raw, _re.S)
        try:
            d = _json.loads(m.group(0)) if m else {}
        except ValueError:
            d = {}
        titles = {"hook": "Хук", "hold": "Удержание", "save": "Сохранения", "share": "Пересылки", "voice": "Звучит как ты"}
        rows = []
        for k, t in titles.items():
            v = d.get("scores", {}).get(k) or {}
            try:
                sc = max(1, min(10, int(round(float(v.get("score"))))))
            except (TypeError, ValueError):
                continue
            rows.append({"key": k, "title": t, "score": sc, "note": str(v.get("note", "")).strip()})
        if len(rows) < 3 or not str(d.get("fix", "")).strip():
            raise RuntimeError("модель не смогла оценить, попробуй ещё раз")
        reach = d.get("reach") or {}
        ok = {"ниже обычного", "обычный", "выше обычного"}
        return {"verdict": str(d.get("verdict", "")).strip(), "scores": rows,
                "reach": [{"title": t, "value": reach.get(k) if reach.get(k) in ok else "обычный"} for k, t in (("reach", "Охват"), ("saves", "Сохранения"), ("shares", "Пересылки"))],
                "fix": str(d.get("fix", "")).strip()}

    def script(self, user_id: int, text: str, seconds: int) -> dict:
        lo = scr.target(seconds, self.settings.words_per_second)[0]
        out, roles = self._script_ask(user_id, scr.build_message(text, seconds, self.settings.words_per_second), text, int(lo * 0.65))
        return self._script_result(out, roles)

    def rewrite_script(self, user_id: int, text: str, draft: str, instruction: str, seconds: int,
                       locked: list[str] | None = None, roles: list[str] | None = None) -> dict:
        instruction = scr.QUICK.get(instruction, instruction)
        lo = scr.target(seconds, self.settings.words_per_second)[0]
        have = {ln.strip() for ln in draft.split("\n")}
        locked = [x.strip() for x in (locked or []) if x.strip() and x.strip() in have]  # только то, что реально есть в тексте
        msg = scr.build_revise(text, scr.tagged(draft, roles), instruction, seconds, self.settings.words_per_second, locked)
        out, new_roles = self._script_ask(user_id, msg, text, int(lo * 0.65) if instruction.startswith(scr.RESIZE) else 0, locked, draft)
        return self._script_result(out, new_roles)

    def rewrite_line(self, user_id: int, text: str, draft: str, index: int, instruction: str, seconds: int,
                     roles: list[str] | None = None) -> dict:
        """Правка одной строки: все остальные фиксируются, поэтому код гарантирует, что они не изменятся."""
        lines = draft.split("\n")
        if not 0 <= index < len(lines):
            raise ValueError("нет такой строки")
        role = scr.ROLE_TITLES.get((roles or [""] * len(lines))[index] if roles and len(roles) == len(lines) else "", "строка")
        ask = (f"Перепиши ТОЛЬКО строку №{index + 1} ({role}): «{lines[index]}». "
               + (instruction.strip() or "Дай другой вариант: иной приём, тот же смысл.")
               + " Остальные строки оставь дословно.")
        locked = [ln for j, ln in enumerate(lines) if j != index and ln.strip() != lines[index].strip()]
        return self.rewrite_script(user_id, text, draft, ask, seconds, locked, roles)

    def _script_result(self, out: str, roles: list[str]) -> dict:
        n = spec.wc(out)
        return {"text": out, "roles": roles, "words": n, "seconds": round(n / self.settings.words_per_second)}
