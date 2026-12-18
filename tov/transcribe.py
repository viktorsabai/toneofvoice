"""Распознавание речи через любой сервис с OpenAI-совместимым /audio/transcriptions.

Поменять сервис = поменять STT_BASE_URL, STT_API_KEY и STT_MODEL в .env.
"""
from __future__ import annotations

import httpx

from .config import Settings


def transcribe(settings: Settings, audio: bytes, filename: str = "voice.ogg", language: str = "ru") -> str:
    if not settings.stt_api_key:
        raise RuntimeError("STT_API_KEY is not set")
    resp = httpx.post(
        f"{settings.stt_base_url}/audio/transcriptions",
        headers={"Authorization": f"Bearer {settings.stt_api_key}"},
        data={"model": settings.stt_model, "language": language},
        files={"file": (filename, audio)},
        timeout=120.0,
    )
    resp.raise_for_status()
    return resp.json()["text"].strip()
