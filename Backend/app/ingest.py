"""Ingestion jobs and the scheduler.

CLI:  uv run python -m app.ingest setup   # first run: universe + 12-month backfill + EOD + news (~10-15 min)
      uv run python -m app.ingest eod|news|movers|backfill
"""
import csv
import io
import logging
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import delete, func, select, update

from . import agents, alerts, analytics, insights, news
from .config import UNIVERSE_FILES, settings
from .db import (CorporateAction, DailyBar, IndexBar, IngestRun, Instrument, IntradaySnapshot, MarketDay,
                 SessionLocal, init_db, upsert, utcnow)
from .nse import NSEError, bhavcopy, live

log = logging.getLogger("marketpulse.ingest")


# ---------- NSE -> rows ----------

def to_bar(d: dict, final_day: date) -> dict:
    day = date.fromisoformat(d["date"])
    return {"symbol": d["symbol"], "date": day, "open": d["open"], "high": d["high"], "low": d["low"],
            "close": d["close"], "prev_close": d.get("prevClose", d.get("prev_close")),
            "volume": int(d.get("volume") or 0), "is_final": day <= final_day, "fetched_at": utcnow()}


def to_ca(symbol: str, a: dict) -> dict:
    return {"symbol": symbol, "ex_date": date.fromisoformat(a["exDate"]), "purpose": (a.get("purpose") or "")[:300],
            "action_type": a.get("actionType") or "OTHER", "factor": float(a.get("adjustmentFactor") or 1.0)}


def final_day() -> date:
    """Latest trading day whose end-of-day file NSE has published."""
    return date.fromisoformat(bhavcopy.call("get_market_breadth", date="today")["date"])


def universe_symbols(db) -> list[str]:
    return list(db.scalars(select(Instrument.symbol).where(Instrument.in_universe).order_by(Instrument.symbol)))


# ---------- jobs ----------

def load_universe(db) -> int:
    url = f"https://nsearchives.nseindia.com/content/indices/{UNIVERSE_FILES[settings.universe]}"
    reader = csv.DictReader(io.StringIO(news.fetch(url).decode("utf-8-sig")))
    rows = []
    for r in reader:
        symbol, name = r["Symbol"].strip(), r["Company Name"].strip()
        if r.get("Series", "EQ").strip() == "EQ":
            rows.append({"symbol": symbol, "name": name, "industry": r["Industry"].strip(), "isin": r["ISIN Code"].strip(),
                         "aliases": news.aliases_for(symbol, name), "in_universe": True})
    if not rows:
        raise RuntimeError("Universe file was empty")
    db.execute(update(Instrument).values(in_universe=False))
    upsert(db, Instrument, rows, ["symbol"])
    db.commit()
    return len(rows)


def backfill_symbol(symbol: str, months: int, final: date, end: date | None = None) -> int:
    """Fetch history newest-first from `end` back to `months` before `final`.

    NSE's archive has holes (most of 2023 is missing), so an empty or failed chunk is skipped, not treated as
    the listing date. Six empty chunks in a row (18 months) means there is nothing older.
    """
    target = final - timedelta(days=31 * months)
    resuming = end is not None
    end = end or date.today()
    rows, misses = [], 0
    while end > target and misses < 6:
        try:
            data = bhavcopy.call("get_stock_history", symbol=symbol, months=3, endDate=end.isoformat())
        except NSEError:
            data = {}
        got = [to_bar(d, final) for d in data.get("data", []) if d.get("series", "EQ") == "EQ"]
        rows += got
        misses = 0 if got else misses + 1
        nxt = data.get("next_end_date")
        end = date.fromisoformat(nxt) if nxt else end - timedelta(days=92)
    if not rows and misses and not resuming:
        raise NSEError(f"no history returned for {symbol}")   # resuming with nothing older is normal
    start = target.isoformat()
    actions = bhavcopy.call("get_corporate_actions", symbol=symbol, fromDate=start, toDate=date.today().isoformat())
    with SessionLocal() as db:
        upsert(db, DailyBar, rows, ["symbol", "date"])
        if cas := [to_ca(symbol, a) for a in actions.get("actions", [])]:
            upsert(db, CorporateAction, cas, ["symbol", "ex_date", "purpose"])
        db.commit()
    return len(rows)


def backfill(db, months: int, symbols: list[str] | None = None) -> dict:
    final = final_day()
    ends: dict[str, date | None] = {}
    if symbols is None:
        # Full backfill: only fetch what is older than what we already store, so re-runs are cheap and resumable.
        target = final - timedelta(days=31 * months)
        earliest = dict(db.execute(select(DailyBar.symbol, func.min(DailyBar.date)).group_by(DailyBar.symbol)).all())
        for s in universe_symbols(db):
            first = earliest.get(s)
            if first is None or first > target + timedelta(days=10):
                ends[s] = first - timedelta(days=1) if first else None
        symbols = list(ends)
    backfill_index(db, months)
    done, failed = 0, []

    def work(sym):
        try:
            return backfill_symbol(sym, months, final, ends.get(sym))
        except (NSEError, KeyError, ValueError) as e:
            failed.append(f"{sym}: {e}")
            return 0

    with ThreadPoolExecutor(max_workers=settings.nse_concurrency) as pool:
        for i, _ in enumerate(pool.map(work, symbols), 1):
            done = i
            if i % 25 == 0:
                log.info("backfill %d/%d symbols", i, len(symbols))
    return {"symbols": done, "failed": failed[:20], "failed_count": len(failed)}


def backfill_index(db, months: int) -> None:
    rows, end = [], date.today()
    for _ in range(-(-months // 12)):                      # 12 months per call, newest first
        try:
            data = bhavcopy.call("get_index_history", indexName=settings.benchmark_index,
                                 months=min(months, 12), endDate=end.isoformat())
        except NSEError as e:                              # NSE's index file has gaps (e.g. Nov 2022-Nov 2023)
            log.warning("index history gap before %s: %s", end, e)
            end -= timedelta(days=366)
            continue
        rows += [{"index_name": settings.benchmark_index, "date": date.fromisoformat(d["date"]), "close": d["close"],
                  "pct_change": d.get("pctChange") or 0.0, "pe": d.get("pe"), "pb": d.get("pb")} for d in data.get("data", [])]
        if not data.get("next_end_date"):
            break
        end = date.fromisoformat(data["next_end_date"])
    upsert(db, IndexBar, rows, ["index_name", "date"])
    db.commit()


def check_corporate_actions(symbol: str, day: date) -> list[dict]:
    """Live NSE check used for very large moves (a 1:1 bonus looks like a -50% crash in raw prices)."""
    try:
        data = bhavcopy.call("get_corporate_actions", symbol=symbol, fromDate=day.isoformat(), toDate=day.isoformat())
    except NSEError:
        return []
    cas = [to_ca(symbol, a) for a in data.get("actions", [])]
    if cas:
        with SessionLocal() as db:
            upsert(db, CorporateAction, cas, ["symbol", "ex_date", "purpose"])
            db.commit()
    return cas


def ingest_eod(db) -> dict:
    """Idempotent end-of-day ingest: breadth, mood, index, all universe bars, then mover detection."""
    final = final_day()
    last_final = db.scalar(select(func.max(DailyBar.date)).where(DailyBar.is_final))
    if last_final is None or (final - last_final).days > 20:     # laptop was off for weeks: refill properly
        backfill(db, 3 if last_final else settings.backfill_months)
    backfill_index(db, 1)

    # Trading days the app missed (backend not running at EOD time) since the last day it processed.
    last_day = db.scalar(select(func.max(MarketDay.date)))
    missed = [d for d in analytics.trading_days(db, last_day or final) if last_day and last_day < d < final]
    symbols = universe_symbols(db)
    if missed:
        backfill(db, 1, symbols)           # one call per stock refills the last month, including the missed days
    for day in missed + [final]:
        breadth = bhavcopy.call("get_market_breadth", date=day.isoformat())
        mood = bhavcopy.call("get_market_mood", date=day.isoformat())
        upsert(db, MarketDay, [{"date": day, "advances": breadth["advances"], "declines": breadth["declines"],
                                "unchanged": breadth["unchanged"], "ad_ratio": breadth["ad_ratio"], "mood": mood}],
               ["date"])
    db.commit()
    bars = [to_bar(q, final) for q in bulk_quotes(symbols) if q.get("date")]
    upsert(db, DailyBar, bars, ["symbol", "date"])
    db.commit()

    # Quotes can already be the next (provisional) session. Fill any symbol still missing a final bar for `final`.
    have = set(db.scalars(select(DailyBar.symbol).where(DailyBar.date == final, DailyBar.is_final)))
    missing = [s for s in symbols if s not in have]
    if missing:
        backfill(db, 1, missing)

    movers = {d.isoformat(): analytics.detect_movers(db, d, check_ca=check_corporate_actions) for d in missed + [final]}
    sent = sum(alerts.safely(alerts.notify_movers, db, d) for d in missed + [final])
    return {"date": final.isoformat(), "caught_up": [d.isoformat() for d in missed], "bars": len(bars),
            "refilled": len(missing), "movers": movers, "alerts": sent}


def bulk_quotes(symbols: list[str]) -> list[dict]:
    """Latest quote for many symbols, 50 per NSE call."""
    chunks = [symbols[i:i + 50] for i in range(0, len(symbols), 50)]
    with ThreadPoolExecutor(max_workers=settings.nse_concurrency) as pool:
        return [q for res in pool.map(lambda c: bhavcopy.call("get_bulk_quote", symbols=c), chunks)
                for q in res.get("quotes", [])]


SNAPSHOT_KEEP_DAYS = 30          # free-tier databases are small; 30 days is plenty for timing analysis


def record_snapshot(db) -> dict:
    """During market hours: store a 1-3 min delayed quote for every universe stock (run every 5 minutes)."""
    now = datetime.now(analytics.IST)
    if now.weekday() >= 5 or not (time(9, 15) <= now.time() <= time(15, 35)):
        return {"skipped": "market closed"}
    # The end-of-day server still returns yesterday's close during the session, so read the live server.
    # It caps a call at 500 stocks; one call per first character covers all ~3,000 equities in ~36 calls.
    universe = set(universe_symbols(db))
    with ThreadPoolExecutor(max_workers=settings.nse_concurrency) as pool:
        pages = list(pool.map(lambda ch: live.call("cm_get_equity_stocks", limit=500, symbolFilter=ch),
                              "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"))
    rows = {}
    for q in (q for page in pages for q in page.get("stocks", [])):
        ts = datetime.strptime(q["latestTimestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=analytics.IST)
        if q["symbol"] in universe and q.get("series") == "EQ" and ts.date() == now.date() and q.get("preClosePrice"):
            rows[q["symbol"]] = {"symbol": q["symbol"], "ts": ts.replace(second=0), "ltp": q["lastTradedPrice"],
                                 "prev_close": q["preClosePrice"], "volume": int(q.get("volume") or 0)}
    if rows:                                                     # holiday: timestamps belong to an earlier day
        upsert(db, IntradaySnapshot, list(rows.values()), ["symbol", "ts"])
    stamp = utcnow()
    db.execute(delete(IntradaySnapshot).where(IntradaySnapshot.ts < stamp - timedelta(days=SNAPSHOT_KEEP_DAYS)))
    db.commit()
    return {"stored": len(rows), "alerts": alerts.safely(alerts.notify_intraday, db)}


def collect_news(db) -> dict:
    out = news.collect(db)
    out["alerts"] = alerts.safely(alerts.notify_filings, db)
    return out


def setup(db) -> dict:
    init_db()
    out = {"universe": load_universe(db)}
    out["backfill"] = backfill(db, settings.backfill_months)
    out["news"] = news.collect(db)
    out["eod"] = ingest_eod(db)
    return out


def detect_latest_movers(db) -> dict:
    day = analytics.latest_day(db)
    return {"date": str(day), "movers": analytics.detect_movers(db, day, check_corporate_actions) if day else 0}


def backfill_history(db) -> dict:
    """Extend stored history to BACKFILL_MONTHS. Resumable: symbols already filled are skipped."""
    return backfill(db, settings.backfill_months)


JOBS = {"setup": setup, "eod": ingest_eod, "news": collect_news, "movers": detect_latest_movers,
        "universe": load_universe, "backfill": backfill_history, "snapshot": record_snapshot,
        "history": lambda db: insights.detect_history(db, analytics.detect_movers), "explain": agents.explain_pending}
_running: dict[str, threading.Lock] = {name: threading.Lock() for name in JOBS}


def run_job(name: str, record: bool = True) -> dict:
    """Run a job once, recording it in ingest_runs. Concurrent runs of the same job are skipped."""
    lock = _running[name]
    if not lock.acquire(blocking=False):
        return {"skipped": f"{name} is already running"}
    try:
        if not record:                     # frequent jobs (5-minute snapshots) would flood the run log
            with SessionLocal() as db:
                return JOBS[name](db)
        with SessionLocal() as db:
            run = IngestRun(job=name)
            db.add(run)
            db.commit()
            try:
                result = JOBS[name](db)
                run.ok, run.detail = True, str(result)[:4000]
                return result
            except Exception as e:  # recorded and re-raised: the scheduler logs it, the API returns 500
                db.rollback()
                run.ok, run.detail = False, f"{type(e).__name__}: {e}"[:4000]
                raise
            finally:
                run.finished_at = utcnow()
                db.add(run)
                db.commit()
    finally:
        lock.release()


def start_scheduler() -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone="Asia/Kolkata", job_defaults={"coalesce": True, "max_instances": 1})
    sched.add_job(run_job, "interval", args=["news"], minutes=settings.news_interval_min, next_run_time=utcnow())
    # NSE publishes the EOD file in the evening; retrying is cheap because the job is idempotent.
    sched.add_job(run_job, "cron", args=["eod"], day_of_week="mon-fri", hour="18,19,20,22", minute=10)
    sched.add_job(run_job, "cron", args=["snapshot", False], day_of_week="mon-fri", hour="9-15", minute="*/5")
    sched.add_job(run_job, "cron", args=["explain"], day_of_week="mon-fri", hour=22, minute=40)   # precompute "Why?"
    with SessionLocal() as db:
        if analytics.latest_day(db):       # after setup: catch up on anything missed while the backend was off
            sched.add_job(run_job, args=["eod"], next_run_time=utcnow() + timedelta(seconds=30), id="eod-catch-up")
    sched.start()
    return sched


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    job = sys.argv[1] if len(sys.argv) > 1 else "eod"
    if job not in JOBS:
        sys.exit(f"Unknown job {job!r}. Choose one of: {', '.join(JOBS)}")
    init_db()
    print(run_job(job))
