"""Проверка подписи данных мини-апа Telegram (initData).

Без этой проверки любой, кто узнает адрес сервера, сможет тратить твой ключ API.
Алгоритм из документации Telegram Web Apps: HMAC-SHA256 с ключом, выведенным из токена бота.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


def validate_init_data(init_data: str, bot_token: str, max_age_seconds: int = 86400) -> dict:
    """Возвращает данные пользователя или поднимает ValueError."""
    if not bot_token:
        raise ValueError("bot token is not configured")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", None)
    if not received_hash:
        raise ValueError("hash is missing")

    check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise ValueError("bad signature")

    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError as exc:
        raise ValueError("bad auth_date") from exc
    if time.time() - auth_date > max_age_seconds:
        raise ValueError("init data is too old")

    try:
        user = json.loads(pairs.get("user", ""))
    except json.JSONDecodeError as exc:
        raise ValueError("user is missing") from exc
    if "id" not in user:
        raise ValueError("user id is missing")
    return user
