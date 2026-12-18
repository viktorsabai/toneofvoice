# Tone of voice

Голос в текст для рилса. Наговариваешь мысль, выбираешь режим и длину, получаешь текст из своих слов.

Схема и экраны мини-апа: мокап в Claude (артборды «Мини-ап: голос в текст»).

## Как устроено

```
Мини-ап в Telegram → API (tov/api.py) → распознавание речи (tov/transcribe.py)
                                       → Claude API (tov/generate.py) ← spec/*.md + твои отметки
                                       → Turso или SQLite (tov/store.py): идеи, тексты, отметки «моё/чужое»
```

Текст пишет Claude через API. Правила голоса лежат в `spec/`:

| Файл | Что внутри |
|---|---|
| `spec/core.md` | ядро: «слова Виктора первичны», лицо, язык, удержание, формат ответа |
| `spec/modes/a.md` | А · экспертный: тезис, пары «утверждение и пруф», вердикт |
| `spec/modes/b.md` | Б · сухая ирония: ситуация, аналогия, абсурд, мысль |
| `spec/modes/g.md` | Г · другу за столом: ситуация, признание, поворот, что сделал, итог |
| `spec/bans.md` | запреты (растут из отметок «чужое») |
| `spec/samples.md` | образцы твоих фраз (растут из отметок «моё») |

Чтобы поменять голос, правь эти файлы. Код трогать не нужно.

## Быстрый старт: проверить голос без Telegram

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...           # бесплатно, aistudio.google.com
# или платно: export ANTHROPIC_API_KEY=...

python -m tov.cli "наговоренная мысль" --mode g --seconds 30
python -m tov.cli --file мысль.txt --mode b --seconds 45
python -m tov.cli --file мысль.txt --mode g --avoid прошлая_версия.txt   # «новая версия»: забыть прошлые образы
python -m tov.cli --file мысль.txt --mode a --dry-run                     # посмотреть промпт без вызова модели
```

Режимы: `a`, `b`, `g`. Длина: 15, 30, 45 секунд.
Текст может содержать пометки `[ФАКТ: ...]`: там нужен твой реальный факт, бот его не выдумывает.

## Деплой на Vercel

Vercel находит `index.py` в корне и запускает его как Python-функцию. Папку `public/` отдаёт CDN.

1. Импортируй репозиторий в Vercel.
2. В Settings → Environment Variables добавь переменные из `.env.example`:
   `GEMINI_API_KEY` (или платный `ANTHROPIC_API_KEY`), `TELEGRAM_BOT_TOKEN`, `ALLOWED_USER_IDS`, `STT_API_KEY`,
   `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`.
3. База: на Vercel файловая система не сохраняется, поэтому нужен Turso. Таблицы создаются сами при первом запросе.
   Адрес: `turso db show <имя> --url`, токен: `turso db tokens create <имя>`.
4. После деплоя проверь `https://<твой-домен>/api/health`.
5. В BotFather укажи адрес деплоя как адрес мини-апа (Mini App URL / Menu Button).

## Запуск локально

```bash
cp .env.example .env     # заполни и экспортируй переменные в окружение
uvicorn tov.api:app --host 0.0.0.0 --port 8000
```

Без `TURSO_*` база лежит в `data/tov.db`.

Нужно:
- `TELEGRAM_BOT_TOKEN` и `ALLOWED_USER_IDS` (твой числовой id). Без них API никого не пустит.
- `STT_API_KEY` для распознавания речи. Любой сервис с OpenAI-совместимым `/audio/transcriptions` (`STT_BASE_URL`, `STT_MODEL`).
- `TOV_DEV_USER_ID=1` только для локальной отладки без Telegram. На сервере не задавать.

Каждый запрос несёт подписанные данные мини-апа в заголовке `X-Tg-Init-Data` (`Telegram.WebApp.initData`).

### Эндпоинты

| Метод | Путь | Что делает |
|---|---|---|
| POST | `/api/voice` | файл голосового → текст |
| POST | `/api/understand` | «понял так» и рекомендованный режим |
| POST | `/api/generate` | текст по режиму и длине; `avoid_text_ids` = «новая версия» |
| POST | `/api/texts/{id}/revise` | поправить («короче», «жёстче») |
| POST | `/api/texts/{id}/approve` | «забираю», идея становится готовой |
| POST | `/api/marks` | отметка фразы `own` или `foreign` |
| GET, POST | `/api/ideas` | банк идей |
| GET | `/api/ideas/{id}` | идея с версиями текстов |

Папка `public/` отдаётся как статика: туда кладётся фронтенд мини-апа (сейчас там заглушка).

## Тесты

```bash
pip install -r requirements-dev.txt
pytest
```

## Что дальше

1. Фронтенд мини-апа в `public/` по мокапу (четыре экрана).
2. Бот: кнопка запуска мини-апа и приём голосовых прямо в чате.
3. Подбор `WORDS_PER_SECOND` по реальным записям.
