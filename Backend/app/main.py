"""FastAPI app. Run: uv run uvicorn app.main:app --host 127.0.0.1 --port 8010"""
import hmac
import json
import logging
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from . import agents, alerts, analytics, ingest, insights, llm
from .mcp_server import server as mcp
from .config import settings
from .db import (AlertChannel, Brief, Explanation, Instrument, IngestRun, LLMProvider, LLMSetting, MarketDay, Mover,
                 NewsItem, SessionLocal, WatchItem, get_db, get_setting, init_db, set_setting)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("marketpulse")
logging.getLogger("httpx").setLevel(logging.WARNING)

Symbol = Annotated[str, Path(pattern=r"^[A-Z0-9&\-]{1,32}$")]
DB = Annotated[Session, Depends(get_db)]


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with SessionLocal() as db:
        llm.seed(db)
        # Jobs run in-process: any still marked running were cut off by the last shutdown.
        db.execute(update(IngestRun).where(IngestRun.ok.is_(None))
                   .values(ok=False, finished_at=func.now(), detail="Interrupted by a backend restart"))
        db.commit()
    scheduler = ingest.start_scheduler() if settings.scheduler_enabled else None
    async with mcp.session_manager.run():          # MarketPulse's own MCP server, mounted at /mcp
        yield
    if scheduler:
        scheduler.shutdown(wait=False)


mcp_app = mcp.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True)
app = FastAPI(title="MarketPulse AI", version="0.2.0", lifespan=lifespan)
app.mount("/mcp", mcp_app)
origins = {o.strip().rstrip("/") for o in settings.frontend_origin.split(",") if o.strip()}
origins |= {o.replace("localhost", "127.0.0.1") for o in origins}
app.add_middleware(CORSMiddleware, allow_origins=sorted(origins), allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Content-Type", "X-Admin-Token"])


# ---------- access control ----------

def is_admin(request: Request) -> bool:
    """No ADMIN_TOKEN configured (local use): everyone is admin. Otherwise the header must match."""
    if not settings.admin_token:
        return True
    return hmac.compare_digest(request.headers.get("x-admin-token", ""), settings.admin_token)


def require_admin(request: Request) -> None:
    if not is_admin(request):
        raise HTTPException(401, "Admin token required. Add it in Settings → Admin access.")


_hits: dict[tuple[str, str], deque] = defaultdict(deque)


def rate_limit(request: Request, bucket: str, limit: int, per_seconds: int) -> None:
    """Public visitors share the owner's LLM key, so AI endpoints are limited per IP. Admin is exempt.

    ponytail: in-memory, per process; fine for one free instance, use Redis if it ever runs on several.
    """
    if is_admin(request):
        return
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() or (request.client.host if request.client else "?")
    now, hits = time.time(), _hits[(bucket, ip)]
    while hits and hits[0] < now - per_seconds:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(429, f"Limit reached ({limit} per {per_seconds // 60} min). Please try again later.")
    hits.append(now)


@app.exception_handler(llm.LLMError)
async def llm_error(_, exc: llm.LLMError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


def sse(events) -> StreamingResponse:
    """Wrap a generator of (event, data) into a Server-Sent Events response. Errors become an `error` event."""
    def body():
        try:
            for event, data in events:
                yield f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"
        except Exception as e:  # keep the stream well-formed; details go to the log
            log.exception("stream failed")
            yield f"event: error\ndata: {json.dumps(str(e)[:400])}\n\n"
        yield "event: done\ndata: {}\n\n"
    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------- system ----------

@app.get("/", include_in_schema=False)
def root():
    return {"name": "MarketPulse AI API", "docs": "/docs", "health": "/api/v1/health"}


@app.get("/api/v1/health")
def health(db: DB):
    db.execute(text("select 1"))
    last_runs = {job: {"ok": ok, "finished_at": fin} for job, ok, fin in db.execute(
        select(IngestRun.job, IngestRun.ok, IngestRun.finished_at)
        .distinct(IngestRun.job).order_by(IngestRun.job, IngestRun.started_at.desc())).all()}
    default = db.get(LLMSetting, "default")
    return {"ok": True, "latest_eod": analytics.latest_day(db),
            "instruments": db.scalar(select(func.count()).select_from(Instrument).where(Instrument.in_universe)),
            "news_items": db.scalar(select(func.count()).select_from(NewsItem)),
            "llm_configured": bool(default), "jobs": last_runs}


JobName = Literal["setup", "eod", "news", "movers", "universe", "backfill", "snapshot", "history", "explain"]


@app.post("/api/v1/jobs/{name}", status_code=202)
def start_job(request: Request, name: JobName, x_jobs_token: Annotated[str | None, Header()] = None,
              token: Annotated[str | None, Query(max_length=200)] = None):
    """Start a data job. With JOBS_TOKEN set (cloud), an external cron sends it; the admin may also start jobs."""
    cron_ok = bool(settings.jobs_token) and hmac.compare_digest(x_jobs_token or token or "", settings.jobs_token)
    if not cron_ok and (settings.jobs_token or settings.admin_token) and not is_admin(request):
        raise HTTPException(401, "Missing or wrong jobs token")

    def run():
        try:
            ingest.run_job(name, record=name != "snapshot")
        except Exception:
            log.exception("job %s failed", name)
    threading.Thread(target=run, daemon=True, name=f"job-{name}").start()
    return {"started": name}


@app.get("/api/v1/jobs", dependencies=[Depends(require_admin)])
def jobs(db: DB):
    rows = db.scalars(select(IngestRun).order_by(IngestRun.started_at.desc()).limit(20)).all()
    return [{"id": r.id, "job": r.job, "started_at": r.started_at, "finished_at": r.finished_at, "ok": r.ok,
             "detail": r.detail} for r in rows]


# ---------- market ----------

@app.get("/api/v1/market/overview")
def market_overview(db: DB, day: date | None = None):
    ov = analytics.overview(db, day)
    if not ov:
        raise HTTPException(404, "No market data yet. Run the setup job first.")
    return ov


@app.get("/api/v1/market/days")
def market_days(db: DB):
    return list(db.scalars(select(MarketDay.date).order_by(MarketDay.date.desc()).limit(30)))


@app.get("/api/v1/market/brief")
def market_brief(db: DB, day: date | None = None):
    ov = analytics.overview(db, day)
    if not ov:
        raise HTTPException(404, "No market data yet.")
    stored = db.get(Brief, date.fromisoformat(ov["date"]))
    return {"date": ov["date"], "markdown": analytics.brief_markdown(ov),
            "narrative": stored.narrative if stored else None, "model": stored.model if stored else None}


@app.post("/api/v1/market/brief", dependencies=[Depends(require_admin)])
def market_brief_generate(db: DB, day: date | None = None):
    ov = analytics.overview(db, day)
    if not ov:
        raise HTTPException(404, "No market data yet.")
    narrative, meta = agents.generate_brief(db, ov)
    d = date.fromisoformat(ov["date"])
    brief = db.get(Brief, d) or Brief(date=d)
    brief.narrative, brief.model = narrative, f"{meta['provider']} / {meta['model']}"
    db.add(brief)
    db.commit()
    return {"date": ov["date"], "narrative": narrative, "model": brief.model}


# ---------- stocks ----------

@app.get("/api/v1/stocks/search")
def stock_search(db: DB, q: Annotated[str, Query(min_length=1, max_length=50)]):
    return analytics.search(db, q)


@app.get("/api/v1/stocks/compare")
def stock_compare(db: DB, symbols: Annotated[str, Query(pattern=r"^[A-Z0-9&\-]{1,32}(,[A-Z0-9&\-]{1,32}){0,9}$")],
                  sessions: Annotated[int, Query(ge=20, le=1300)] = 126):
    return analytics.compare(db, symbols.split(","), sessions)


@app.get("/api/v1/stocks/{symbol}")
def stock(db: DB, symbol: Symbol):
    p = analytics.stock_profile(db, symbol)
    if not p:
        raise HTTPException(404, f"{symbol} is not in the universe")
    return p


# ---------- industries ----------

@app.get("/api/v1/industries")
def industry_list(db: DB):
    return analytics.industries(db)


@app.get("/api/v1/industries/{name}")
def industry(db: DB, name: Annotated[str, Path(max_length=100)],
             sessions: Annotated[int, Query(ge=20, le=1300)] = 248):
    if name not in analytics.industries(db):
        raise HTTPException(404, "Unknown industry")
    trend = analytics.industry_trend(db, name, sessions)
    if not trend:
        raise HTTPException(404, "No price history for this industry yet")
    return trend


# ---------- movers and explanations ----------

@app.get("/api/v1/movers")
def movers(db: DB, day: date | None = None):
    day = day or analytics.latest_day(db)
    return {"date": day, "movers": analytics.movers_for(db, day) if day else []}


@app.get("/api/v1/movers/{mover_id}")
def mover(db: DB, mover_id: int):
    m = db.get(Mover, mover_id)
    if not m:
        raise HTTPException(404, "Mover not found")
    inst = db.get(Instrument, m.symbol)
    latest = db.scalar(select(Explanation).where(Explanation.mover_id == mover_id)
                       .order_by(Explanation.created_at.desc()).limit(1))
    return {"mover": analytics.mover_dict(m, inst.name, inst.industry),
            "explanation": {**latest.report, "id": latest.id, "created_at": latest.created_at} if latest else None}


@app.post("/api/v1/movers/{mover_id}/explain")
def explain(request: Request, db: DB, mover_id: int):
    rate_limit(request, "explain", 5, 3600)
    if not db.get(Mover, mover_id):
        raise HTTPException(404, "Mover not found")
    return sse(agents.explain_events(mover_id))


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=12)


@app.post("/api/v1/chat")
def chat(request: Request, body: ChatIn):
    rate_limit(request, "chat", 15, 3600)
    return sse(agents.chat_events(body.question, [h.model_dump() for h in body.history]))


# ---------- LLM providers ----------

class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    preset: str = Field(max_length=40)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)


class ProviderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)   # "" removes the key


class SettingIn(BaseModel):
    scope: Literal["default", "relevance", "draft", "chat", "brief"]
    provider_id: int
    model: str = Field(min_length=1, max_length=200)


class TestIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)


def get_provider(db: Session, provider_id: int) -> LLMProvider:
    p = db.get(LLMProvider, provider_id)
    if not p:
        raise HTTPException(404, "Provider not found")
    return p


@app.get("/api/v1/llm/presets")
def presets():
    return [{k: p.get(k) for k in ("id", "name", "type", "base_url", "needs_key", "docs")} for p in llm.PRESETS.values()]


@app.get("/api/v1/llm/providers")
def providers(db: DB):
    return [llm.provider_dict(p) for p in db.scalars(select(LLMProvider).order_by(LLMProvider.id))]


@app.post("/api/v1/llm/providers", status_code=201, dependencies=[Depends(require_admin)])
def add_provider(db: DB, body: ProviderIn):
    preset = llm.PRESETS.get(body.preset)
    if not preset:
        raise HTTPException(400, "Unknown preset")
    if db.scalar(select(LLMProvider).where(LLMProvider.name == body.name)):
        raise HTTPException(409, "A provider with this name already exists")
    p = LLMProvider(name=body.name.strip(), preset=preset["id"], type=preset["type"],
                    base_url=llm.check_base_url(body.base_url or preset["base_url"]),
                    api_key_enc=llm.encrypt(body.api_key.strip()) if body.api_key else None)
    db.add(p)
    db.commit()
    return llm.provider_dict(p)


@app.patch("/api/v1/llm/providers/{provider_id}", dependencies=[Depends(require_admin)])
def update_provider(db: DB, provider_id: int, body: ProviderPatch):
    p = get_provider(db, provider_id)
    if body.name:
        p.name = body.name.strip()
    if body.base_url:
        p.base_url = llm.check_base_url(body.base_url)
    if body.api_key is not None:
        p.api_key_enc = llm.encrypt(body.api_key.strip()) if body.api_key.strip() else None
    db.commit()
    llm._model_cache.pop(p.id, None)
    return llm.provider_dict(p)


@app.delete("/api/v1/llm/providers/{provider_id}", status_code=204, dependencies=[Depends(require_admin)])
def delete_provider(db: DB, provider_id: int):
    db.delete(get_provider(db, provider_id))
    db.commit()


@app.get("/api/v1/llm/providers/{provider_id}/models", dependencies=[Depends(require_admin)])
def provider_models(db: DB, provider_id: int):
    return llm.list_models(get_provider(db, provider_id))


@app.post("/api/v1/llm/providers/{provider_id}/test", dependencies=[Depends(require_admin)])
def test_provider(db: DB, provider_id: int, body: TestIn):
    return llm.test(get_provider(db, provider_id), body.model)


@app.get("/api/v1/llm/settings")
def llm_settings(db: DB):
    rows = db.execute(select(LLMSetting, LLMProvider.name).join(LLMProvider)).all()
    return [{"scope": s.scope, "provider_id": s.provider_id, "provider": name, "model": s.model} for s, name in rows]


@app.put("/api/v1/llm/settings", dependencies=[Depends(require_admin)])
def set_llm(db: DB, body: SettingIn):
    get_provider(db, body.provider_id)
    s = db.get(LLMSetting, body.scope) or LLMSetting(scope=body.scope)
    s.provider_id, s.model = body.provider_id, body.model
    db.add(s)
    db.commit()
    return {"scope": s.scope, "provider_id": s.provider_id, "model": s.model}


@app.delete("/api/v1/llm/settings/{scope}", status_code=204, dependencies=[Depends(require_admin)])
def clear_llm(db: DB, scope: Literal["relevance", "draft", "chat", "brief"]):
    if s := db.get(LLMSetting, scope):
        db.delete(s)
        db.commit()


# ---------- intraday, events, portfolio ----------

@app.get("/api/v1/live")
def live(db: DB):
    return analytics.live(db) or {"as_of": None}


@app.get("/api/v1/stocks/{symbol}/intraday")
def stock_intraday(db: DB, symbol: Symbol, day: date | None = None):
    return analytics.intraday_path(db, symbol, day)


@app.get("/api/v1/stocks/{symbol}/events")
def stock_events(db: DB, symbol: Symbol):
    h = insights.event_history(db, symbol)
    if not h:
        raise HTTPException(404, "Not enough history")
    return h


class Holding(BaseModel):
    symbol: str = Field(pattern=r"^[A-Za-z0-9&\-]{1,32}$")
    qty: float = Field(gt=0, le=1e9)


class XrayIn(BaseModel):
    holdings: list[Holding] = Field(min_length=1, max_length=100)


@app.post("/api/v1/portfolio/xray")
def portfolio_xray(db: DB, body: XrayIn):
    return insights.xray(db, [h.model_dump() for h in body.holdings])



# ---------- watchlist and alerts ----------

@app.get("/api/v1/watchlist")
def watchlist(db: DB):
    symbols = list(db.scalars(select(WatchItem.symbol).order_by(WatchItem.added_at)))
    day = analytics.latest_day(db)
    today = {r["symbol"]: r for r in analytics.day_returns(db, day)} if day else {}
    movers = {m["symbol"]: m for m in analytics.movers_for(db, day)} if day else {}
    out = []
    for s in symbols:
        path = analytics.intraday_path(db, s)
        out.append({"symbol": s, "name": today.get(s, {}).get("name"), "close": today.get(s, {}).get("close"),
                    "ret": today.get(s, {}).get("ret"), "mover": movers.get(s),
                    "live": path[-1] if path else None})
    return {"date": day, "items": out}


class WatchIn(BaseModel):
    symbol: str = Field(pattern=r"^[A-Z0-9&\-]{1,32}$")


@app.post("/api/v1/watchlist", status_code=201, dependencies=[Depends(require_admin)])
def watch_add(db: DB, body: WatchIn):
    if not db.get(Instrument, body.symbol):
        raise HTTPException(404, f"{body.symbol} is not in the universe")
    if db.scalar(select(func.count()).select_from(WatchItem)) >= 50:
        raise HTTPException(400, "Watchlist is limited to 50 stocks")
    db.merge(WatchItem(symbol=body.symbol))
    db.commit()
    return {"symbol": body.symbol}


@app.delete("/api/v1/watchlist/{symbol}", status_code=204, dependencies=[Depends(require_admin)])
def watch_remove(db: DB, symbol: Symbol):
    if item := db.get(WatchItem, symbol):
        db.delete(item)
        db.commit()


class ChannelIn(BaseModel):
    kind: Literal["telegram", "email"]
    label: str = Field(min_length=1, max_length=100)
    config: dict[str, str]


@app.get("/api/v1/alerts/channels", dependencies=[Depends(require_admin)])
def alert_channels(db: DB):
    return [alerts.channel_dict(c) for c in db.scalars(select(AlertChannel).order_by(AlertChannel.id))]


@app.post("/api/v1/alerts/channels", status_code=201, dependencies=[Depends(require_admin)])
def alert_channel_add(db: DB, body: ChannelIn):
    fields = alerts.KINDS[body.kind]
    cfg = {k: body.config.get(k, "").strip()[:300] for k in fields}
    if missing := [k for k in fields if not cfg[k]]:
        raise HTTPException(400, f"Missing: {', '.join(missing)}")
    ch = AlertChannel(kind=body.kind, label=body.label, config_enc=llm.encrypt(json.dumps(cfg)))
    db.add(ch)
    db.commit()
    return alerts.channel_dict(ch)


@app.patch("/api/v1/alerts/channels/{channel_id}", dependencies=[Depends(require_admin)])
def alert_channel_toggle(db: DB, channel_id: int, enabled: bool):
    ch = db.get(AlertChannel, channel_id)
    if not ch:
        raise HTTPException(404, "Channel not found")
    ch.enabled = enabled
    db.commit()
    return alerts.channel_dict(ch)


@app.delete("/api/v1/alerts/channels/{channel_id}", status_code=204, dependencies=[Depends(require_admin)])
def alert_channel_delete(db: DB, channel_id: int):
    if ch := db.get(AlertChannel, channel_id):
        db.delete(ch)
        db.commit()


@app.post("/api/v1/alerts/channels/{channel_id}/test", dependencies=[Depends(require_admin)])
def alert_channel_test(db: DB, channel_id: int):
    ch = db.get(AlertChannel, channel_id)
    if not ch:
        raise HTTPException(404, "Channel not found")
    ok, detail = alerts.send(ch, "MarketPulse AI test alert", "Alerts are working. You'll get watchlist alerts here.")
    return {"ok": ok, "detail": detail}


@app.get("/api/v1/alerts/log", dependencies=[Depends(require_admin)])
def alert_log(db: DB):
    return alerts.recent(db)


# ---------- app settings ----------

class AppSettingsIn(BaseModel):
    intraday_alert_pct: float | None = Field(default=None, ge=1, le=20)


@app.get("/api/v1/admin/check")
def admin_check(request: Request):
    return {"protected": bool(settings.admin_token), "admin": is_admin(request)}


@app.get("/api/v1/settings/app")
def app_settings(db: DB):
    return {"intraday_alert_pct": get_setting(db, "intraday_alert_pct", 4.0),
            "mcp_url": "/mcp/"}


@app.put("/api/v1/settings/app", dependencies=[Depends(require_admin)])
def app_settings_set(db: DB, body: AppSettingsIn):
    for key, value in body.model_dump(exclude_none=True).items():
        set_setting(db, key, value)
    return app_settings(db)
