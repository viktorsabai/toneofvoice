"""Настройки из переменных окружения."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ids(raw: str) -> frozenset[int]:
    out = set()
    for part in raw.split(","):
        part = part.strip()
        if part:
            out.add(int(part))
    return frozenset(out)


def _public_url() -> str:
    """Адрес приложения для кнопки «Открыть в приложении»: PUBLIC_URL, иначе боевой домен Vercel."""
    explicit = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    prod = os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
    return f"https://{prod}" if prod else ""


@dataclass(frozen=True)
class Settings:
    anthropic_model: str
    db_path: Path
    spec_dir: Path
    words_per_second: float
    bot_token: str
    allowed_user_ids: frozenset[int]
    dev_user_id: int | None
    stt_base_url: str
    stt_api_key: str
    stt_model: str
    turso_url: str = ""
    turso_token: str = ""
    llm_provider: str = "anthropic"
    gemini_model: str = "gemini-3.6-flash"
    groq_model: str = "openai/gpt-oss-120b"
    groq_fallback_model: str = "openai/gpt-oss-20b,llama-3.3-70b-versatile,llama-3.1-8b-instant"
    public_url: str = ""


def _provider() -> str:
    forced = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if forced in ("anthropic", "gemini", "groq"):
        return forced
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("STT_API_KEY"):
        return "groq"  # один ключ Groq и на распознавание речи, и на текст
    return "anthropic"


def load() -> Settings:
    dev = os.environ.get("TOV_DEV_USER_ID", "").strip()
    return Settings(
        anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        db_path=Path(os.environ.get("TOV_DB_PATH", ROOT / "data" / "tov.db")),
        spec_dir=Path(os.environ.get("TOV_SPEC_DIR", ROOT / "spec")),
        words_per_second=float(os.environ.get("WORDS_PER_SECOND", "2.7")),
        bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", ""),
        allowed_user_ids=_ids(os.environ.get("ALLOWED_USER_IDS", "")),
        dev_user_id=int(dev) if dev else None,
        stt_base_url=os.environ.get("STT_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        stt_api_key=os.environ.get("STT_API_KEY", ""),
        stt_model=os.environ.get("STT_MODEL", "whisper-1"),
        turso_url=os.environ.get("TURSO_DATABASE_URL", "").strip(),
        turso_token=os.environ.get("TURSO_AUTH_TOKEN", "").strip(),
        llm_provider=_provider(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-3.6-flash"),
        groq_model=os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
        groq_fallback_model=os.environ.get("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b,llama-3.3-70b-versatile,llama-3.1-8b-instant"),
        public_url=_public_url(),
    )
