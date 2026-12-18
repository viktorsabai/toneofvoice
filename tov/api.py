"""HTTP API для мини-апа Telegram.

Запуск: uvicorn tov.api:app --host 0.0.0.0 --port 8000
Каждый запрос должен нести подписанные данные мини-апа в заголовке X-Tg-Init-Data.
Пускаем только пользователей из ALLOWED_USER_IDS: иначе чужие потратят твой ключ API.
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Callable

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, producer, reel, spec
from .config import Settings
from .bot import Bot, TgClient, webhook_secret
from .generate import Writer, anthropic_llm, gemini_llm, groq_llm, make_llm
from .store import Store
from .tg_auth import validate_init_data
from .transcribe import transcribe as stt


class UnderstandIn(BaseModel):
    text: str = Field(min_length=1)


class GenerateIn(BaseModel):
    text: str = Field(min_length=1)
    mode: str
    seconds: int
    idea_id: int | None = None
    avoid_text_ids: list[int] = []


class BlocksIn(BaseModel):
    text: str = Field(min_length=1)
    seconds: int = 30
    mood: str | None = None


class BlockMoreIn(BaseModel):
    text: str = Field(min_length=1)
    seconds: int = 30
    block: str
    chosen: dict[str, str] = {}
    avoid: list[str] = []
    feedback: str | None = None
    mood: str | None = None


class ArenaIn(BaseModel):
    text: str = Field(min_length=1)
    seconds: int = 30
    mood: str | None = None
    models: list[str] = Field(min_length=1, max_length=4)


class PlanIn(BaseModel):
    topic: str = Field(min_length=1)
    takes: str = ""
    format: str | None = None


class PointIn(BaseModel):
    claim: str = ""
    keep: bool = True
    proof: str = ""


class MaterialIn(BaseModel):
    topic: str = Field(min_length=1)
    takes: str = ""
    points: list[PointIn]


class PrefsIn(BaseModel):
    seconds: int | None = None
    mood: str | None = None  # "" или "auto" = рекомендация из разбора
    formats: list[str] | None = None
    tones: dict[str, int] | None = None
    positioning: str | None = Field(default=None, max_length=600)


class CaseIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    body: str = Field(min_length=1, max_length=1500)


class DecideIn(BaseModel):
    text: str = Field(min_length=1)
    seconds: int = 30


class ArgueIn(BaseModel):
    text: str = Field(min_length=1)
    seconds: int = 30
    card: dict
    instruction: str = Field(min_length=1)


class ScriptIn(BaseModel):
    text: str = Field(min_length=1)
    seconds: int = 30


class ReviseIn(BaseModel):
    text: str = Field(min_length=1)
    draft: str = Field(min_length=1)
    instruction: str = Field(min_length=1)
    seconds: int = 30


class MaterialFromCardIn(BaseModel):
    text: str = Field(min_length=1)
    card: dict
    extra: str = ""


class VerdictIn(BaseModel):
    card: dict
    verdict: str
    note: str = ""


class RuleIn(BaseModel):
    body: str = Field(min_length=1, max_length=300)


class ReelIn(BaseModel):
    id: int | None = None
    idea_id: int | None = None
    title: str = ""
    raw_text: str = Field(min_length=1)
    seconds: int = 30
    mood: str = "friend"
    state: dict
    status: str = "draft"


class StitchIn(BaseModel):
    blocks: dict[str, str]
    locked: list[str] = []


class ReviseIn(BaseModel):
    instruction: str = Field(min_length=1)


class MarkIn(BaseModel):
    phrase: str = Field(min_length=1)
    kind: str


class MarkDeleteIn(BaseModel):
    phrase: str = Field(min_length=1)


class IdeaIn(BaseModel):
    title: str = Field(min_length=1)
    raw_text: str = Field(min_length=1)
    lane: str = ""


Transcriber = Callable[[Settings, bytes, str], str]


def create_app(
    settings: Settings,
    store: Store,
    writer: Writer,
    transcriber: Transcriber = stt,
    webapp_dir: Path | None = None,
    tg: TgClient | None = None,
) -> FastAPI:
    app = FastAPI(title="Tone of voice")

    def current_user(x_tg_init_data: str = Header(default="")) -> int:
        if settings.dev_user_id is not None and not x_tg_init_data:
            return settings.dev_user_id  # только для локальной отладки: TOV_DEV_USER_ID
        try:
            user = validate_init_data(x_tg_init_data, settings.bot_token)
        except ValueError as exc:
            raise HTTPException(401, f"unauthorized: {exc}")
        uid = int(user["id"])
        if uid not in settings.allowed_user_ids:
            raise HTTPException(403, "this user is not allowed")
        return uid

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.post("/api/voice")
    async def voice(file: UploadFile = File(...), uid: int = Depends(current_user)):
        audio = await file.read()
        if not audio:
            raise HTTPException(400, "empty file")
        try:
            text = transcriber(settings, audio, file.filename or "voice.ogg")
        except Exception as exc:  # сеть, ключ, формат: показываем причину
            raise HTTPException(502, f"transcription failed: {exc}")
        return {"text": text}

    @app.post("/api/understand")
    def understand(body: UnderstandIn, uid: int = Depends(current_user)):
        try:
            u = writer.understand(uid, body.text)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")
        return {
            "summary": u.summary, "mode": u.mode, "reason": u.reason,
            "thesis": spec.grab_label(u.analysis, "ТЕЗИС"),
            "hooks": spec.hooks_from(u.analysis),
            "drop": spec.grab_label(u.analysis, "ВЫБРОСИТЬ"),
            "corrections": [{"from": a, "to": b} for a, b in spec.corrections_from(u.analysis)],
            "spine": spec.spine_from(u.analysis),
            "mood": spec.MODE_TO_MOOD.get(u.mode, "friend"),
        }

    @app.get("/api/moods")
    def moods(uid: int = Depends(current_user)):
        return {"moods": [{"key": k, "title": v["title"], "hint": v["hint"]} for k, v in spec.MOODS.items()]}

    @app.get("/api/marks")
    def list_marks(uid: int = Depends(current_user)):
        return {"own": store.list_marks(uid, "own"), "foreign": store.list_marks(uid, "foreign")}

    @app.post("/api/marks/delete")
    def delete_mark(body: MarkDeleteIn, uid: int = Depends(current_user)):
        store.delete_mark(uid, body.phrase)
        return {"ok": True}

    @app.post("/api/generate")
    def generate(body: GenerateIn, uid: int = Depends(current_user)):
        if body.mode not in spec.MODES:
            raise HTTPException(422, f"mode must be one of {list(spec.MODES)}")
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        avoid = []
        for tid in body.avoid_text_ids:
            row = store.get_text(uid, tid)
            if row:
                avoid.append(row["body"])
        try:
            g = writer.generate(uid, body.text, body.mode, body.seconds, avoid or None)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")
        text_id = store.save_text(uid, body.mode, body.seconds, g.text, g.why, body.idea_id)
        return {"id": text_id, "text": g.text, "why": g.why, "missing_facts": g.missing_facts}

    @app.post("/api/blocks")
    def blocks(body: BlocksIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        try:
            return writer.blocks(uid, body.text, body.seconds, body.mood)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")

    @app.post("/api/blocks/more")
    def blocks_more(body: BlockMoreIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        if body.block not in spec.BLOCK_KEYS:
            raise HTTPException(422, f"block must be one of {list(spec.BLOCK_KEYS)}")
        try:
            variants = writer.more_block(uid, body.text, body.seconds, body.block, body.chosen, body.avoid, body.feedback, body.mood)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")
        return {"variants": variants}

    @app.post("/api/reels")
    def save_reel(body: ReelIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        if body.status not in ("draft", "done"):
            raise HTTPException(422, "status must be draft or done")
        title = body.title.strip() or reel.reel_title(body.raw_text)
        try:
            rid = store.save_reel(uid, title=title, raw_text=body.raw_text, seconds=body.seconds, mood=body.mood,
                                  state=body.state, reel_id=body.id, idea_id=body.idea_id, status=body.status)
        except KeyError:
            raise HTTPException(404, "reel not found")
        return {"id": rid}

    @app.get("/api/reels")
    def list_reels(uid: int = Depends(current_user)):
        return {"reels": store.list_reels(uid)}

    @app.get("/api/reels/{reel_id}")
    def get_reel(reel_id: int, uid: int = Depends(current_user)):
        row = store.get_reel(uid, reel_id)
        if not row:
            raise HTTPException(404, "reel not found")
        return row

    @app.post("/api/reels/{reel_id}/done")
    def finish_reel(reel_id: int, uid: int = Depends(current_user)):
        """«Забрать»: рилс готов, его текст становится эталоном для следующих."""
        row = store.get_reel(uid, reel_id)
        if not row:
            raise HTTPException(404, "reel not found")
        store.set_reel_status(uid, reel_id, "done")
        text = reel.assembled(row["state"])
        if text:
            store.add_ref(uid, text, row["mood"])
        return {"ok": True}

    @app.post("/api/idea/plan")
    def idea_plan(body: PlanIn, uid: int = Depends(current_user)):
        try:
            return writer.plan_idea(uid, body.topic, body.takes, body.format)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")

    @app.post("/api/idea/material")
    def idea_material(body: MaterialIn, uid: int = Depends(current_user)):
        kept = [p for p in body.points if p.keep and p.claim.strip()]
        if not kept:
            raise HTTPException(422, "оставь хотя бы один пункт")
        text = spec.compose_material(body.topic, body.takes, [p.model_dump() for p in body.points])
        idea_id = store.add_idea(uid, reel.reel_title(body.topic), text)
        return {"text": text, "idea_id": idea_id}

    @app.get("/api/prefs")
    def get_prefs(uid: int = Depends(current_user)):
        p = store.get_prefs(uid)
        cfg = producer.settings_from_prefs(p)
        return {"seconds": int(p.get("seconds", 30)), "mood": p.get("mood", "auto"),
                "formats": cfg.formats, "tones": cfg.tones, "positioning": cfg.positioning,
                "format_catalog": [{"key": k, "title": v[0], "hint": v[1]} for k, v in producer.FORMATS.items()],
                "tone_titles": producer.TONE_TITLES}

    @app.post("/api/prefs")
    def set_prefs(body: PrefsIn, uid: int = Depends(current_user)):
        if body.seconds is not None:
            if body.seconds not in spec.DURATIONS:
                raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
            store.set_pref(uid, "seconds", str(body.seconds))
        if body.mood is not None:
            if body.mood not in ("", "auto", *spec.MOODS):
                raise HTTPException(422, "unknown mood")
            store.set_pref(uid, "mood", body.mood or "auto")
        if body.formats is not None:
            if any(k not in producer.FORMATS for k in body.formats):
                raise HTTPException(422, "unknown format")
            store.set_pref(uid, "formats", ",".join(body.formats) if body.formats else "none")
        if body.tones is not None:
            if set(body.tones) != set(producer.TONE_KEYS) or sum(body.tones.values()) != 100 or min(body.tones.values()) < 0:
                raise HTTPException(422, "tones must have 4 keys and sum to 100")
            store.set_pref(uid, "tones", producer.tones_to_str(body.tones))
        if body.positioning is not None:
            store.set_pref(uid, "positioning", body.positioning.strip())
        return get_prefs(uid)

    @app.get("/api/cases")
    def list_cases(uid: int = Depends(current_user)):
        writer.ensure_seed_cases(uid)
        return {"cases": store.list_cases(uid)}

    @app.post("/api/cases")
    def add_case(body: CaseIn, uid: int = Depends(current_user)):
        writer.ensure_seed_cases(uid)
        return {"id": store.add_case(uid, body.title, body.body)}

    @app.put("/api/cases/{case_id}")
    def update_case(case_id: int, body: CaseIn, uid: int = Depends(current_user)):
        if not store.update_case(uid, case_id, body.title, body.body):
            raise HTTPException(404, "case not found")
        return {"ok": True}

    @app.delete("/api/cases/{case_id}")
    def delete_case(case_id: int, uid: int = Depends(current_user)):
        store.delete_case(uid, case_id)
        return {"ok": True}

    @app.post("/api/producer/decide")
    def producer_decide(body: DecideIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        try:
            return writer.decide(uid, body.text, body.seconds)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")

    @app.post("/api/producer/argue")
    def producer_argue(body: ArgueIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        try:
            card = writer.argue(uid, body.text, body.card, body.instruction, body.seconds)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")
        store.add_decision(uid, body.card, "no", body.instruction)  # возражение тоже вкус: учимся на нём
        return card

    @app.post("/api/script")
    def make_script(body: ScriptIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        try:
            return writer.script(uid, body.text, body.seconds)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")

    @app.post("/api/script/revise")
    def revise_script(body: ReviseIn, uid: int = Depends(current_user)):
        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        try:
            return writer.rewrite_script(uid, body.text, body.draft, body.instruction, body.seconds)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")

    @app.post("/api/producer/material")
    def producer_material(body: MaterialFromCardIn, uid: int = Depends(current_user)):
        """Материал для сборки сценария: диктовка + кейс из банка + ответы на ФАКТ. Слова только его."""
        cases = store.list_cases(uid)
        return {"text": producer.material_for(body.text, body.card, cases, body.extra)}

    @app.post("/api/producer/verdict")
    def producer_verdict(body: VerdictIn, uid: int = Depends(current_user)):
        try:
            store.add_decision(uid, body.card, body.verdict, body.note)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return {"ok": True}

    @app.get("/api/rules")
    def list_rules(uid: int = Depends(current_user)):
        return {"rules": store.list_rules(uid)}

    @app.post("/api/rules")
    def add_rule(body: RuleIn, uid: int = Depends(current_user)):
        return {"id": store.add_rule(uid, body.body)}

    @app.delete("/api/rules/{rule_id}")
    def delete_rule(rule_id: int, uid: int = Depends(current_user)):
        store.delete_rule(uid, rule_id)
        return {"ok": True}

    @app.get("/api/refs")
    def list_refs(uid: int = Depends(current_user)):
        return {"refs": store.list_refs(uid)}

    @app.delete("/api/refs/{ref_id}")
    def delete_ref(ref_id: int, uid: int = Depends(current_user)):
        store.delete_ref(uid, ref_id)
        return {"ok": True}

    @app.delete("/api/reels/{reel_id}")
    def delete_reel(reel_id: int, uid: int = Depends(current_user)):
        store.delete_reel(uid, reel_id)
        return {"ok": True}

    @app.post("/api/stitch")
    def stitch(body: StitchIn, uid: int = Depends(current_user)):
        chosen = {k: v for k, v in body.blocks.items() if k in spec.BLOCK_KEYS and v.strip()}
        if not chosen:
            raise HTTPException(422, "no blocks")
        text = writer.stitch(uid, chosen, body.locked)
        words = len(text.split())
        return {"text": text, "words": words, "seconds": round(words / settings.words_per_second)}

    @app.post("/api/texts/{text_id}/revise")
    def revise(text_id: int, body: ReviseIn, uid: int = Depends(current_user)):
        row = store.get_text(uid, text_id)
        if not row:
            raise HTTPException(404, "text not found")
        try:
            g = writer.revise(uid, row, body.instruction)
        except Exception as exc:
            raise HTTPException(502, f"model error: {exc}")
        new_id = store.save_text(uid, row["mode"], row["seconds"], g.text, g.why, row["idea_id"])
        return {"id": new_id, "text": g.text, "why": g.why, "missing_facts": g.missing_facts}

    @app.post("/api/texts/{text_id}/approve")
    def approve(text_id: int, uid: int = Depends(current_user)):
        if not store.approve_text(uid, text_id):
            raise HTTPException(404, "text not found")
        return {"ok": True}

    @app.post("/api/marks")
    def mark(body: MarkIn, uid: int = Depends(current_user)):
        try:
            store.add_mark(uid, body.phrase, body.kind)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return {"ok": True}

    @app.get("/api/ideas")
    def ideas(uid: int = Depends(current_user)):
        return {"ideas": store.list_ideas(uid)}

    @app.post("/api/ideas")
    def add_idea(body: IdeaIn, uid: int = Depends(current_user)):
        return {"id": store.add_idea(uid, body.title, body.raw_text, body.lane)}

    @app.get("/api/ideas/{idea_id}")
    def idea(idea_id: int, uid: int = Depends(current_user)):
        row = store.get_idea(uid, idea_id)
        if not row:
            raise HTTPException(404, "idea not found")
        return {**row, "texts": store.list_texts(uid, idea_id)}

    bot = Bot(settings, store, writer, tg, transcriber) if tg else None

    @app.post("/api/telegram")
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str = Header(default=""),
    ):
        if not bot or not hmac.compare_digest(
            x_telegram_bot_api_secret_token, webhook_secret(settings.bot_token)
        ):
            raise HTTPException(403, "bad secret")
        update = await request.json()
        bot.handle(update)  # ошибки внутри показываются в чате, Telegram всегда получает 200
        return {"ok": True}

    @app.get("/api/telegram/setup")
    def telegram_setup(request: Request):
        """Открой один раз в браузере: подключит чат бота к этому адресу."""
        if not tg:
            raise HTTPException(500, "TELEGRAM_BOT_TOKEN is not set")
        host = request.headers.get("x-forwarded-host") or request.url.netloc
        url = f"https://{host}/api/telegram"
        tg.set_webhook(url, webhook_secret(settings.bot_token))
        return {"ok": True, "webhook": url}

    def arena_models() -> list[dict]:
        """Модели, для которых в окружении есть ключ. id вида «провайдер:модель»."""
        out = []
        if settings.stt_api_key:
            out.append({"id": f"groq:{settings.groq_model}", "title": "Groq · " + settings.groq_model, "price": "бесплатно"})
        if os.environ.get("ANTHROPIC_API_KEY"):
            out += [{"id": "anthropic:claude-haiku-5-5", "title": "Claude Haiku 5.5", "price": "≈0.4 цента за рилс"},
                    {"id": "anthropic:claude-sonnet-5-5", "title": "Claude Sonnet 5.5", "price": "≈7 центов за рилс"}]
        if os.environ.get("GEMINI_API_KEY"):
            out.append({"id": f"gemini:{settings.gemini_model}", "title": "Gemini " + settings.gemini_model, "price": "бесплатно"})
        return out

    def llm_for(model_id: str):
        provider, _, name = model_id.partition(":")
        if provider == "groq":
            return groq_llm(name, settings.stt_api_key, settings.stt_base_url)
        if provider == "anthropic":
            return anthropic_llm(name)
        if provider == "gemini":
            return gemini_llm(name)
        raise HTTPException(422, f"unknown model {model_id}")

    @app.get("/api/arena/models")
    def arena_list(uid: int = Depends(current_user)):
        return {"models": arena_models()}

    @app.post("/api/arena")
    def arena(body: ArenaIn, uid: int = Depends(current_user)):
        """Одна диктовка через разные модели: сравнить тексты вслепую или рядом."""
        import time as _t

        if body.seconds not in spec.DURATIONS:
            raise HTTPException(422, f"seconds must be one of {list(spec.DURATIONS)}")
        allowed = {m["id"] for m in arena_models()}
        results = []
        for mid in body.models:
            if mid not in allowed:
                raise HTTPException(422, f"model {mid} is not configured")
            w = Writer(llm_for(mid), settings, store)
            t0 = _t.time()
            try:
                r = w.blocks(uid, body.text, body.seconds, body.mood)
                text = "\n".join(b["variants"][0]["text"] for b in r["blocks"] if b["variants"])
                results.append({"model": mid, "text": text, "words": len(text.split()), "seconds": r["actual_seconds"],
                                "short": r["short"], "mood": r["mood"], "took": round(_t.time() - t0, 1)})
            except Exception as exc:
                results.append({"model": mid, "error": str(exc)[:300], "took": round(_t.time() - t0, 1)})
        return {"results": results}

    @app.get("/api/telegram/status")
    def telegram_status(request: Request):
        """Диагностика: куда смотрит вебхук и что Telegram о нём говорит. Токен не показывается."""
        if not tg:
            raise HTTPException(500, "TELEGRAM_BOT_TOKEN is not set")
        host = request.headers.get("x-forwarded-host") or request.url.netloc
        info = tg.webhook_info()
        return {
            "expected_webhook": f"https://{host}/api/telegram",
            "actual_webhook": info.get("url") or "",
            "matches": info.get("url") == f"https://{host}/api/telegram",
            "pending_updates": info.get("pending_update_count"),
            "last_error": info.get("last_error_message"),
            "last_error_date": info.get("last_error_date"),
            "allowed_users_configured": len(settings.allowed_user_ids),
        }

    if webapp_dir and webapp_dir.is_dir():
        app.mount("/", StaticFiles(directory=webapp_dir, html=True), name="webapp")
    return app


def create_default_app() -> FastAPI:
    settings = config.load()
    store = Store.open(settings)
    writer = Writer(make_llm(settings), settings, store)
    # На Vercel папку public/ отдаёт CDN, поэтому монтируем её только локально.
    public = None if os.environ.get("VERCEL") else config.ROOT / "public"
    tg = TgClient(settings.bot_token) if settings.bot_token else None
    return create_app(settings, store, writer, webapp_dir=public, tg=tg)


def __getattr__(name: str):
    # uvicorn tov.api:app создаёт приложение при первом обращении, а не при импорте,
    # чтобы тесты не требовали ключей.
    if name == "app":
        global app
        app = create_default_app()
        return app
    raise AttributeError(name)
