"""FastAPI app. Run: uv run uvicorn app.main:app --host 127.0.0.1 --port 8010

There are no accounts and no admin. Every browser is equal:
  - X-Client-Id    an anonymous random ID kept in the browser; it scopes the private watchlist, alerts and settings.
  - X-LLM-Model    the model the visitor picked (free models only on the site's shared key).
  - X-LLM-Key      the visitor's own OpenRouter key, used for that one request and never stored or logged.
Data jobs are started by the scheduler or by an external cron that sends JOBS_TOKEN.
"""
import hmac
import json
import logging
import re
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
from .config import settings
from .db import (AlertChannel, Brief, Explanation, Instrument, IngestRun, MarketDay, Mover, NewsItem, SessionLocal,
                 WatchItem, get_db, get_setting, init_db, set_setting)
from .mcp_server import server as mcp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("marketpulse")
logging.getLogger("httpx").setLevel(logging.WARNING)

Symbol = Annotated[str, Path(pattern=r"^[A-Z0-9&\-]{1,32}$")]
DB = Annotated[Session, Depends(get_db)]
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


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
app = FastAPI(title="MarketPulse AI", version="0.3.0", lifespan=lifespan)
app.mount("/mcp", mcp_app)
origins = {o.strip().rstrip("/") for o in settings.frontend_origin.split(",") if o.strip()}
origins |= {o.replace("localhost", "127.0.0.1") for o in origins}
app.add_middleware(CORSMiddleware, allow_origins=sorted(origins), allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Content-Type", "X-Client-Id", "X-LLM-Model", "X-LLM-Key"])


# ---------- who is asking ----------

def client_id(x_client_id: Annotated[str | None, Header()] = None) -> str:
    """The browser's anonymous ID. It only scopes private data; it is not a login."""
    if not x_client_id or not UUID.match(x_client_id):
        raise HTTPException(400, "Missing browser ID. Reload the page.")
    return x_client_id


Client = Annotated[str, Depends(client_id)]


def ai_choice(x_llm_model: Annotated[str | None, Header(max_length=200)] = None,
              x_llm_key: Annotated[str | None, Header(max_length=300)] = None) -> llm.Choice:
    return llm.Choice(model=(x_llm_model or "").strip() or None, api_key=(x_llm_key or "").strip() or None)


AI = Annotated[llm.Choice, Depends(ai_choice)]
_hits: dict[tuple[str, str], deque] = defaultdict(deque)


def rate_limit(request: Request, choice: llm.Choice, bucket: str, limit: int, per_seconds: int) -> None:
    """The shared key is the site owner's, so AI use on it is limited per IP. Visitors with their own key aren't.

    ponytail: in-memory, per process; fine for one free instance, use Redis if it ever runs on several.
    """
    if choice.own_key:
        return
    forwarded = request.headers.get("x-forwarded-for", "")
    ip = forwarded.split(",")[0].strip() or (request.client.host if request.client else "?")
    now, hits = time.time(), _hits[(bucket, ip)]
    while hits and hits[0] < now - per_seconds:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(429, f"Free limit reached ({limit} per {per_seconds // 60} min on the shared AI). "
                                 "Add your own OpenRouter key in Settings for unlimited use.")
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
        except Exception as e:  # keep the stream well-formed; details go to the log (never the user's key)
            log.error("stream failed: %s", type(e).__name__)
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
    return {"ok": True, "latest_eod": analytics.latest_day(db),
            "instruments": db.scalar(select(func.count()).select_from(Instrument).where(Instrument.in_universe)),
            "news_items": db.scalar(select(func.count()).select_from(NewsItem)), "jobs": last_runs}


JobName = Literal["setup", "eod", "news", "movers", "universe", "backfill", "snapshot", "history", "explain"]


@app.post("/api/v1/jobs/{name}", status_code=202)
def start_job(name: JobName, x_jobs_token: Annotated[str | None, Header()] = None,
              token: Annotated[str | None, Query(max_length=200)] = None):
    """Start a data job. With JOBS_TOKEN set (cloud), only the external cron, which sends it, may do this."""
    if settings.jobs_token and not hmac.compare_digest(x_jobs_token or token or "", settings.jobs_token):
        raise HTTPException(401, "Missing or wrong jobs token")

    def run():
        try:
            ingest.run_job(name, record=name != "snapshot")
        except Exception:
            log.exception("job %s failed", name)
    threading.Thread(target=run, daemon=True, name=f"job-{name}").start()
    return {"started": name}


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


@app.post("/api/v1/market/brief")
def market_brief_generate(request: Request, db: DB, choice: AI, day: date | None = None):
    rate_limit(request, choice, "brief", 3, 3600)
    ov = analytics.overview(db, day)
    if not ov:
        raise HTTPException(404, "No market data yet.")
    narrative, meta = agents.generate_brief(db, ov, choice)
    d = date.fromisoformat(ov["date"])
    brief = db.get(Brief, d) or Brief(date=d)
    brief.narrative, brief.model = narrative, meta["model"]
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


@app.get("/api/v1/stocks/{symbol}/intraday")
def stock_intraday(db: DB, symbol: Symbol, day: date | None = None):
    return analytics.intraday_path(db, symbol, day)


@app.get("/api/v1/stocks/{symbol}/events")
def stock_events(db: DB, symbol: Symbol):
    h = insights.event_history(db, symbol)
    if not h:
        raise HTTPException(404, "Not enough history")
    return h


@app.get("/api/v1/live")
def live(db: DB):
    return analytics.live(db) or {"as_of": None}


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


# ---------- movers, explanations, chat ----------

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
def explain(request: Request, db: DB, mover_id: int, choice: AI):
    rate_limit(request, choice, "explain", 5, 3600)
    if not db.get(Mover, mover_id):
        raise HTTPException(404, "Mover not found")
    llm.resolve(db, "draft", choice)                 # fail fast (e.g. a paid model on the shared key)
    return sse(agents.explain_events(mover_id, choice))


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=12)


@app.post("/api/v1/chat")
def chat(request: Request, db: DB, body: ChatIn, choice: AI):
    rate_limit(request, choice, "chat", 15, 3600)
    llm.resolve(db, "chat", choice)
    return sse(agents.chat_events(body.question, [h.model_dump() for h in body.history], choice))


# ---------- AI model choice (per browser) ----------

@app.get("/api/v1/llm/options")
def llm_options(db: DB):
    """The site's shared model, and the OpenRouter models a visitor can pick (free ones with the shared key)."""
    try:
        p, model = llm.shared(db)
        default = {"provider": p.name, "model": model, "openrouter": p.preset == "openrouter"}
    except llm.LLMError:
        default = None
    return {"default": default, "models": llm.openrouter_models()}


@app.post("/api/v1/llm/test")
def llm_test(request: Request, db: DB, choice: AI):
    rate_limit(request, choice, "test", 10, 3600)
    p, model = llm.resolve(db, "default", choice)
    return {"model": model, "own_key": choice.own_key, **llm.test(p, model)}


# ---------- portfolio ----------

class Holding(BaseModel):
    symbol: str = Field(pattern=r"^[A-Za-z0-9&\-]{1,32}$")
    qty: float = Field(gt=0, le=1e9)


class XrayIn(BaseModel):
    holdings: list[Holding] = Field(min_length=1, max_length=100)


@app.post("/api/v1/portfolio/xray")
def portfolio_xray(db: DB, body: XrayIn):
    return insights.xray(db, [h.model_dump() for h in body.holdings])


# ---------- private watchlist and alerts (per browser) ----------

@app.get("/api/v1/watchlist")
def watchlist(db: DB, cid: Client):
    symbols = list(db.scalars(select(WatchItem.symbol).where(WatchItem.client_id == cid).order_by(WatchItem.added_at)))
    day = analytics.latest_day(db)
    today = {r["symbol"]: r for r in analytics.day_returns(db, day)} if day and symbols else {}
    movers_today = {m["symbol"]: m for m in analytics.movers_for(db, day)} if day and symbols else {}
    out = []
    for s in symbols:
        path = analytics.intraday_path(db, s)
        out.append({"symbol": s, "name": today.get(s, {}).get("name"), "close": today.get(s, {}).get("close"),
                    "ret": today.get(s, {}).get("ret"), "mover": movers_today.get(s),
                    "live": path[-1] if path else None})
    return {"date": day, "items": out}


class WatchIn(BaseModel):
    symbol: str = Field(pattern=r"^[A-Z0-9&\-]{1,32}$")


@app.post("/api/v1/watchlist", status_code=201)
def watch_add(db: DB, cid: Client, body: WatchIn):
    if not db.get(Instrument, body.symbol):
        raise HTTPException(404, f"{body.symbol} is not in the universe")
    if db.scalar(select(func.count()).select_from(WatchItem).where(WatchItem.client_id == cid)) >= 50:
        raise HTTPException(400, "A watchlist can hold up to 50 stocks")
    db.merge(WatchItem(client_id=cid, symbol=body.symbol))
    db.commit()
    return {"symbol": body.symbol}


@app.delete("/api/v1/watchlist/{symbol}", status_code=204)
def watch_remove(db: DB, cid: Client, symbol: Symbol):
    if item := db.get(WatchItem, (cid, symbol)):
        db.delete(item)
        db.commit()


class ChannelIn(BaseModel):
    kind: Literal["telegram", "email"]
    label: str = Field(min_length=1, max_length=100)
    config: dict[str, str]


def own_channel(db: Session, cid: str, channel_id: int) -> AlertChannel:
    ch = db.get(AlertChannel, channel_id)
    if not ch or ch.client_id != cid:                  # someone else's channel looks the same as a missing one
        raise HTTPException(404, "Channel not found")
    return ch


@app.get("/api/v1/alerts/channels")
def alert_channels(db: DB, cid: Client):
    return [alerts.channel_dict(c) for c in db.scalars(select(AlertChannel).where(AlertChannel.client_id == cid)
                                                         .order_by(AlertChannel.id))]


@app.post("/api/v1/alerts/channels", status_code=201)
def alert_channel_add(db: DB, cid: Client, body: ChannelIn):
    fields = alerts.KINDS[body.kind]
    cfg = {k: body.config.get(k, "").strip()[:300] for k in fields}
    if missing := [k for k in fields if not cfg[k]]:
        raise HTTPException(400, f"Missing: {', '.join(missing)}")
    if db.scalar(select(func.count()).select_from(AlertChannel).where(AlertChannel.client_id == cid)) >= 5:
        raise HTTPException(400, "Up to 5 alert channels per browser")
    ch = AlertChannel(client_id=cid, kind=body.kind, label=body.label, config_enc=llm.encrypt(json.dumps(cfg)))
    db.add(ch)
    db.commit()
    return alerts.channel_dict(ch)


@app.patch("/api/v1/alerts/channels/{channel_id}")
def alert_channel_toggle(db: DB, cid: Client, channel_id: int, enabled: bool):
    ch = own_channel(db, cid, channel_id)
    ch.enabled = enabled
    db.commit()
    return alerts.channel_dict(ch)


@app.delete("/api/v1/alerts/channels/{channel_id}", status_code=204)
def alert_channel_delete(db: DB, cid: Client, channel_id: int):
    db.delete(own_channel(db, cid, channel_id))
    db.commit()


@app.post("/api/v1/alerts/channels/{channel_id}/test")
def alert_channel_test(db: DB, cid: Client, channel_id: int):
    ok, detail = alerts.send(own_channel(db, cid, channel_id), "MarketPulse AI test alert",
                             "Alerts are working. You'll get watchlist alerts here.")
    return {"ok": ok, "detail": detail}


@app.get("/api/v1/alerts/log")
def alert_log(db: DB, cid: Client):
    return alerts.recent(db, cid)


class PrefsIn(BaseModel):
    intraday_alert_pct: float = Field(ge=1, le=20)


@app.get("/api/v1/settings/app")
def app_settings(db: DB, cid: Client):
    return {"intraday_alert_pct": get_setting(db, alerts.threshold_key(cid), 4.0), "mcp_url": "/mcp/"}


@app.put("/api/v1/settings/app")
def app_settings_set(db: DB, cid: Client, body: PrefsIn):
    set_setting(db, alerts.threshold_key(cid), body.intraday_alert_pct)
    return app_settings(db, cid)
