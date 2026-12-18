"""Генерация текста: вызов модели, разбор ответа."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from . import spec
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


def gemini_llm(model: str, api_key: str | None = None, max_tokens: int = 2000,
               client=None) -> LLM:
    """Вызов Gemini через REST. Ключ берётся из GEMINI_API_KEY (бесплатный ключ из Google AI Studio)."""
    import os

    import httpx

    key = api_key or os.environ.get("GEMINI_API_KEY", "")
    http = client or httpx.Client(timeout=120)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def call(system: str, user: str) -> str:
        resp = http.post(
            url,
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
             max_tokens: int = 2000, client=None) -> LLM:
    """Текст через Groq (OpenAI-совместимый chat/completions). Тот же ключ, что и для распознавания речи."""
    import httpx

    http = client or httpx.Client(timeout=120)
    url = base_url.rstrip("/") + "/chat/completions"

    def call(system: str, user: str) -> str:
        resp = http.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_completion_tokens": max_tokens,
                "reasoning_effort": "low",
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Groq {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError):
            raise RuntimeError(f"Groq вернул пустой ответ: {resp.text[:300]}")

    return call


def make_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "groq":
        return groq_llm(settings.groq_model, settings.stt_api_key, settings.stt_base_url)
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
    mode = {"a": "a", "а": "a", "b": "b", "б": "b", "g": "g", "г": "g"}.get(mode, "g")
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

    def understand(self, raw_thought: str) -> Understood:
        return parse_understood(self.llm(spec.UNDERSTAND_PROMPT, raw_thought.strip()))

    def generate(
        self,
        user_id: int,
        raw_thought: str,
        mode: str,
        seconds: int,
        avoid_texts: list[str] | None = None,
    ) -> Generated:
        system = self._system(user_id, mode)
        user = spec.build_user_message(
            raw_thought, seconds, self.settings.words_per_second, avoid_texts
        )
        g = parse_output(self.llm(system, user))
        return self._repair(system, g, seconds)

    def _repair(self, system: str, g: Generated, seconds: int, attempts: int = 2) -> Generated:
        """Код проверяет жёсткие правила и просит модель починить нарушения (до двух раз)."""
        wps = self.settings.words_per_second
        best, best_problems = g, spec.check_text(g.text, seconds, wps)
        for _ in range(attempts):
            if not best_problems:
                break
            fixed = parse_output(self.llm(system, spec.build_repair_message(best.text, best_problems)))
            problems = spec.check_text(fixed.text, seconds, wps)
            if len(problems) <= len(best_problems):
                best, best_problems = fixed, problems
        if not best.why:
            best.why = g.why
        return best

    def revise(self, user_id: int, text_row: dict, instruction: str) -> Generated:
        system = self._system(user_id, text_row["mode"])
        user = spec.build_revise_message(text_row["body"], instruction)
        return parse_output(self.llm(system, user))
