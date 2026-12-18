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
        return parse_output(self.llm(system, user))

    def revise(self, user_id: int, text_row: dict, instruction: str) -> Generated:
        system = self._system(user_id, text_row["mode"])
        user = spec.build_revise_message(text_row["body"], instruction)
        return parse_output(self.llm(system, user))
