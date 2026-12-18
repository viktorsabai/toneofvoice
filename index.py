"""Точка входа для Vercel: он ищет здесь объект `app` (FastAPI)."""
from tov.api import create_default_app

app = create_default_app()
