"""Deterministic analytics. No LLM here: every number the app shows is computed in this file."""
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

import numpy as np
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from .config import settings
from .db import (CorporateAction, DailyBar, IndexBar, Instrument, IntradaySnapshot, MarketDay, Mover, NewsItem,
                 NewsLink, upsert)

IST = timezone(timedelta(hours=5, minutes=30))
OPEN, CLOSE = time(9, 15), time(15, 30)
WINDOW = 60                     # sessions used for beta and volatility
CA_CHECK_ABOVE = 0.15           # moves this large get a live corporate-action check (split/bonus look like crashes)

HIGH_IMPACT = ("financial result", "outcome of board", "acquisition", "amalgamation", "merger", "scheme of arrangement",
               "award", "order", "contract", "press release", "credit rating", "fund raising", "buyback",
               "bonus", "split", "dividend", "resignation", "insolvency", "litigation", "fraud", "default")
LOW_IMPACT = ("investor meet", "analyst", "con. call", "postal ballot", "trading window", "certificate", "esop",
              "esos", "newspaper", "copy of", "shareholders meeting", "book closure", "record date", "compliance")


# ---------- pure helpers (unit tested) ----------

def stock_stats(r: np.ndarray, m: np.ndarray, v: np.ndarray) -> dict | None:
    """Abnormal-return stats for the LAST element, using up to WINDOW prior sessions as the baseline."""
    if len(r) < 31:
        return None
    hr = np.clip(r[-WINDOW - 1:-1], -0.2, 0.2)   # clip so one bad print can't distort beta/volatility
    hm = np.clip(m[-WINDOW - 1:-1], -0.2, 0.2)
    var = hm.var()
    beta = float(np.cov(hr, hm, ddof=0)[0, 1] / var) if var > 0 else 1.0
    sd = float((hr - beta * hm).std(ddof=1))
    abnormal = float(r[-1] - beta * m[-1])
    base_vol = float(np.median(v[-21:-1]))
    return {"ret": float(r[-1]), "beta": beta, "abnormal": abnormal, "z": abnormal / sd if sd > 0 else 0.0,
            "vol_ratio": float(v[-1] / base_vol) if base_vol > 0 else 0.0, "mkt_part": float(beta * m[-1])}


def is_event(s: dict) -> bool:
    return (abs(s["z"]) >= settings.mover_min_z and abs(s["ret"]) >= settings.mover_min_ret
            and s["vol_ratio"] >= settings.mover_min_vol_ratio)


def session_for(ts: datetime, trading_days: list[date]) -> date | None:
    """Which trading session can a piece of news affect? After 15:30 IST (or on a holiday) it is the next one."""
    local = ts.astimezone(IST)
    d = local.date()
    if local.time() < CLOSE and d in set(trading_days):
        return d
    i = bisect_right(trading_days, d)
    return trading_days[i] if i < len(trading_days) else None


UNRESOLVED = "same session (exact timing vs. the move unresolved)"


def intraday_timing(published: datetime, path: list[tuple[datetime, float]], day_ret: float) -> tuple[str, float]:
    """From 5-minute snapshots (time, return so far): had most of the day's move happened before the news?

    Returns (timing label, timing fit). News that came after most of the move can't have caused it.
    """
    before = [r for ts, r in path if ts <= published]
    if not before or abs(day_ret) < 1e-6:
        return UNRESOLVED, 1.0
    share = before[-1] / day_ret
    if share < 0.5:
        return f"published before most of the move ({max(share, 0):.0%} of it had happened)", 1.0
    return f"published after most of the move ({min(share, 9.99):.0%} had already happened)", 0.3


def announcement_weight(category: str | None) -> float:
    c = (category or "").lower()
    if any(k in c for k in LOW_IMPACT):
        return 0.2
    return 1.0 if any(k in c for k in HIGH_IMPACT) else 0.6


def strength(score: float) -> str:
    return "strong" if score >= 0.7 else "moderate" if score >= 0.4 else "weak"


def pct(x: float) -> str:
    return f"{x * 100:+.2f}%"


# ---------- data access ----------

def latest_day(db: Session) -> date | None:
    return db.scalar(select(func.max(MarketDay.date)))


def trading_days(db: Session, since: date) -> list[date]:
    return list(db.scalars(select(IndexBar.date).where(
        IndexBar.index_name == settings.benchmark_index, IndexBar.date >= since).order_by(IndexBar.date)))


def ca_factors(db: Session, start: date, end: date) -> dict[tuple[str, date], float]:
    rows = db.execute(select(CorporateAction.symbol, CorporateAction.ex_date, CorporateAction.factor).where(
        CorporateAction.ex_date.between(start, end), CorporateAction.factor != 1.0)).all()
    out: dict[tuple[str, date], float] = {}
    for sym, ex, f in rows:
        out[(sym, ex)] = out.get((sym, ex), 1.0) * f
    return out


def adj_ret(close: float, prev_close: float, factor: float = 1.0) -> float:
    """NSE prices are unadjusted: on a 1:1 bonus ex-date prev_close must be scaled by 0.5."""
    base = prev_close * factor
    return close / base - 1 if base > 0 else 0.0


# ---------- mover detection ----------

def detect_movers(db: Session, day: date, check_ca=None) -> int:
    """Find abnormal moves on `day` and store them in `movers`. `check_ca(symbol, day)` returns CA rows."""
    start = day - timedelta(days=150)
    rows = db.execute(
        select(DailyBar.symbol, DailyBar.date, DailyBar.close, DailyBar.prev_close, DailyBar.volume, Instrument.industry)
        .join(Instrument, Instrument.symbol == DailyBar.symbol)
        .where(Instrument.in_universe, DailyBar.is_final, DailyBar.date.between(start, day))
        .order_by(DailyBar.symbol, DailyBar.date)).all()
    market = {d: pct_ / 100 for d, pct_ in db.execute(select(IndexBar.date, IndexBar.pct_change).where(
        IndexBar.index_name == settings.benchmark_index, IndexBar.date.between(start, day))).all()}
    factors = ca_factors(db, start, day)

    # NSE's index history only starts in Oct 2024. Before that, the market return is proxied by the average
    # (clipped) return of all universe stocks that day: an equal-weighted Nifty 500.
    by_day: dict[date, list[float]] = defaultdict(list)
    for sym, d, close, prev, _, _ in rows:
        by_day[d].append(max(-0.2, min(0.2, adj_ret(close, prev, factors.get((sym, d), 1.0)))))
    for d, rets in by_day.items():
        if d not in market and len(rets) >= 100:
            market[d] = float(np.mean(rets))

    series: dict[str, list] = defaultdict(list)
    industry: dict[str, str] = {}
    for sym, d, close, prev, vol, ind in rows:
        if d in market:
            series[sym].append((d, close, prev, vol))
            industry[sym] = ind or "Other"

    # Large raw moves today: confirm with NSE whether a split/bonus explains them.
    if check_ca:
        for sym, s in series.items():
            if s[-1][0] == day and (sym, day) not in factors and abs(adj_ret(s[-1][1], s[-1][2])) >= CA_CHECK_ABOVE:
                for ca in check_ca(sym, day):
                    if ca["factor"] != 1.0:
                        factors[(sym, day)] = factors.get((sym, day), 1.0) * ca["factor"]

    stats: dict[str, dict] = {}
    for sym, s in series.items():
        if s[-1][0] != day:
            continue
        r = np.array([adj_ret(c, p, factors.get((sym, d), 1.0)) for d, c, p, _ in s])
        m = np.array([market[d] for d, *_ in s])
        v = np.array([vol for *_, vol in s], dtype=float)
        if (st := stock_stats(r, m, v)) is not None:
            stats[sym] = st

    by_industry: dict[str, list[str]] = defaultdict(list)
    for sym in stats:
        by_industry[industry[sym]].append(sym)

    found = []
    for sym, st in stats.items():
        peers = [stats[p]["abnormal"] for p in by_industry[industry[sym]] if p != sym]
        sector_part = float(np.mean(peers)) if len(peers) >= 3 else 0.0
        if is_event(st):
            found.append({"symbol": sym, "date": day, "ret": st["ret"], "abnormal": st["abnormal"], "z": st["z"],
                          "vol_ratio": st["vol_ratio"], "mkt_part": st["mkt_part"], "sector_part": sector_part,
                          "idio_part": st["abnormal"] - sector_part})

    if found:
        upsert(db, Mover, found, ["symbol", "date"])
    db.execute(delete(Mover).where(Mover.date == day, Mover.symbol.notin_([f["symbol"] for f in found] or [""])))
    db.commit()
    return len(found)


# ---------- read models for the API ----------

def day_returns(db: Session, day: date) -> list[dict]:
    """Every universe stock's CA-adjusted return on `day` (final or provisional bar)."""
    factors = ca_factors(db, day, day)
    rows = db.execute(
        select(DailyBar.symbol, Instrument.name, Instrument.industry, DailyBar.close, DailyBar.prev_close, DailyBar.volume)
        .join(Instrument, Instrument.symbol == DailyBar.symbol)
        .where(Instrument.in_universe, DailyBar.date == day)).all()
    return [{"symbol": s, "name": n, "industry": i or "Other", "close": c, "volume": v,
             "ret": adj_ret(c, p, factors.get((s, day), 1.0))} for s, n, i, c, p, v in rows]


def overview(db: Session, day: date | None = None) -> dict | None:
    day = day or latest_day(db)
    md = db.get(MarketDay, day) if day else None
    if not md:
        return None
    rets = day_returns(db, day)
    ranked = sorted(rets, key=lambda x: x["ret"])

    sectors: dict[str, list[float]] = defaultdict(list)
    for x in rets:
        sectors[x["industry"]].append(x["ret"])
    sector_rows = sorted(({"industry": k, "avg_ret": float(np.mean(v)), "up": sum(r > 0 for r in v),
                           "down": sum(r < 0 for r in v), "count": len(v)} for k, v in sectors.items()),
                         key=lambda s: s["avg_ret"], reverse=True)

    movers = movers_for(db, day)
    last_news = db.scalar(select(func.max(NewsItem.fetched_at)))
    return {
        "date": day.isoformat(),
        "breadth": {"advances": md.advances, "declines": md.declines, "unchanged": md.unchanged, "ad_ratio": md.ad_ratio},
        "mood": md.mood,
        "gainers": ranked[::-1][:10], "losers": ranked[:10],
        "sectors": sector_rows, "movers": movers,
        "universe": {"name": settings.universe, "count": len(rets)},
        "freshness": {"eod": day.isoformat(), "news": last_news.isoformat() if last_news else None},
    }


def movers_for(db: Session, day: date) -> list[dict]:
    rows = db.execute(select(Mover, Instrument.name, Instrument.industry)
                      .join(Instrument, Instrument.symbol == Mover.symbol)
                      .where(Mover.date == day).order_by(func.abs(Mover.z).desc())).all()
    return [mover_dict(m, name, ind) for m, name, ind in rows]


def mover_dict(m: Mover, name: str | None = None, industry: str | None = None) -> dict:
    return {"id": m.id, "symbol": m.symbol, "name": name, "industry": industry, "date": m.date.isoformat(),
            "ret": m.ret, "abnormal": m.abnormal, "z": m.z, "vol_ratio": m.vol_ratio,
            "mkt_part": m.mkt_part, "sector_part": m.sector_part, "idio_part": m.idio_part}


def search(db: Session, q: str, limit: int = 10) -> list[dict]:
    q = q.strip()
    rows = db.execute(select(Instrument.symbol, Instrument.name, Instrument.industry).where(
        Instrument.in_universe, or_(Instrument.symbol.ilike(f"{q}%"), Instrument.name.ilike(f"%{q}%")))
        .order_by(func.length(Instrument.symbol)).limit(limit)).all()
    return [{"symbol": s, "name": n, "industry": i} for s, n, i in rows]


GAP_DAYS = 7   # longer than any weekend + holiday run; a bigger jump between stored bars is a hole in NSE's data


def chain_returns(rows, factors: dict) -> list[float]:
    """Daily returns for rows[1:] from (date, close, prev_close) rows, split/bonus-safe.

    Across a hole in NSE's archive (most of 2023 is missing) prev_close belongs to a day we don't have,
    so the return is taken from the last stored close, applying every adjustment factor inside the hole.
    """
    out = []
    for (d0, c0, _), (d, close, prev) in zip(rows, rows[1:], strict=False):
        if (d - d0).days > GAP_DAYS:
            f = float(np.prod([v for k, v in factors.items() if d0 < k <= d] or [1.0]))
            out.append(adj_ret(close, c0, f))
        else:
            out.append(adj_ret(close, prev, factors.get(d, 1.0)))
    return out


def adjusted_closes(rows, factors) -> list[float]:
    """Chain split-safe daily returns into a price index ending at the latest close."""
    if not rows:
        return []
    out = [1.0]
    for r in chain_returns(rows, factors):
        out.append(out[-1] * (1 + r))
    scale = rows[-1][1] / out[-1]
    return [x * scale for x in out]


def stock_profile(db: Session, symbol: str) -> dict | None:
    inst = db.get(Instrument, symbol)
    if not inst:
        return None
    bars = db.execute(select(DailyBar).where(DailyBar.symbol == symbol).order_by(DailyBar.date.desc()).limit(1300)).scalars().all()[::-1]   # ~5 years
    if not bars:
        return {"symbol": symbol, "name": inst.name, "industry": inst.industry, "bars": []}
    factors = {ex: f for (s, ex), f in ca_factors(db, bars[0].date, bars[-1].date).items() if s == symbol}
    adj = np.array(adjusted_closes([(b.date, b.close, b.prev_close) for b in bars], factors))
    vols = np.array([b.volume for b in bars], dtype=float)
    last = bars[-1]
    mkt = dict(db.execute(select(IndexBar.date, IndexBar.close).where(
        IndexBar.index_name == settings.benchmark_index, IndexBar.date >= bars[0].date)).all())

    def period_ret(days: int) -> dict | None:
        target = last.date - timedelta(days=days)
        if bars[0].date > target + timedelta(days=7):          # not enough history for this period
            return None
        # Nearest stored day to the target: if it falls in a data hole we still measure close to the right span.
        i = min(range(len(bars)), key=lambda k: abs((bars[k].date - target).days))
        d0 = bars[i].date
        stock = adj[-1] / adj[i] - 1
        bench = (mkt[last.date] / mkt[d0] - 1) if last.date in mkt and d0 in mkt else None
        return {"stock": float(stock), "benchmark": bench, "from": d0.isoformat()}

    sma = {f"sma{n}": float(adj[-n:].mean()) for n in (20, 50, 200) if len(adj) >= n}
    year = [b for b in bars if b.date > last.date - timedelta(days=365)]
    news = recent_news(db, symbol, days=30)
    movers = db.execute(select(Mover).where(Mover.symbol == symbol).order_by(Mover.date.desc()).limit(10)).scalars().all()
    actions = db.execute(select(CorporateAction).where(CorporateAction.symbol == symbol)
                         .order_by(CorporateAction.ex_date.desc()).limit(10)).scalars().all()
    return {
        "symbol": symbol, "name": inst.name, "industry": inst.industry, "isin": inst.isin,
        "last": {"date": last.date.isoformat(), "close": last.close, "final": last.is_final,
                 "ret": adj_ret(last.close, last.prev_close, factors.get(last.date, 1.0)), "volume": last.volume},
        "range_52w": {"high": max(b.high for b in year), "low": min(b.low for b in year), "sessions": len(year)},
        **sma,
        "returns": {"1M": period_ret(30), "3M": period_ret(91), "6M": period_ret(182), "1Y": period_ret(365),
                    "3Y": period_ret(3 * 365), "5Y": period_ret(5 * 365)},
        "volume": {"avg20": float(vols[-21:-1].mean()) if len(vols) > 21 else None,
                   "ratio": float(vols[-1] / np.median(vols[-21:-1])) if len(vols) > 21 else None},
        "bars": [{"time": b.date.isoformat(), "open": b.open, "high": b.high, "low": b.low, "close": b.close,
                  "volume": b.volume} for b in bars],
        "news": news, "movers": [mover_dict(m) for m in movers],
        "corporate_actions": [{"ex_date": a.ex_date.isoformat(), "type": a.action_type, "purpose": a.purpose,
                               "factor": a.factor} for a in actions],
    }


def compare(db: Session, symbols: list[str], sessions: int = 126) -> dict:
    """Split-safe performance of several stocks, rebased to 100 at the start of the window."""
    out = {}
    window = trading_window(db, sessions)
    if not window:
        return out
    for sym in symbols:
        rows = db.execute(select(DailyBar.date, DailyBar.close, DailyBar.prev_close).where(
            DailyBar.symbol == sym, DailyBar.date >= window[0]).order_by(DailyBar.date)).all()
        if len(rows) < 2:
            continue
        factors = {ex: f for (s, ex), f in ca_factors(db, rows[0][0], rows[-1][0]).items() if s == sym}
        adj = adjusted_closes(rows, factors)
        series = [{"time": d.isoformat(), "value": 100 * a / adj[0]} for (d, *_), a in zip(rows, adj, strict=True)]
        peak, max_dd = adj[0], 0.0
        for a in adj:
            peak = max(peak, a)
            max_dd = min(max_dd, a / peak - 1)
        out[sym] = {"series": series, "return": adj[-1] / adj[0] - 1, "max_drawdown": max_dd}
    return out


def trading_window(db: Session, sessions: int) -> list[date]:
    """Stored trading days covering roughly `sessions` sessions of calendar time (248 ≈ one year).

    Measured in calendar time, not stored rows, so a hole in NSE's data doesn't stretch "3Y" into 4 years.
    """
    last = db.scalar(select(func.max(DailyBar.date)).where(DailyBar.is_final))
    if not last:
        return []
    start = last - timedelta(days=round(sessions * 365 / 248))
    return list(db.scalars(select(DailyBar.date).where(DailyBar.is_final, DailyBar.date >= start)
                           .distinct().order_by(DailyBar.date)))


def industries(db: Session) -> list[str]:
    return list(db.scalars(select(Instrument.industry).where(Instrument.in_universe, Instrument.industry.is_not(None))
                           .distinct().order_by(Instrument.industry)))


def industry_trend(db: Session, industry: str, sessions: int = 248) -> dict | None:
    """Equal-weighted, split-safe index of an industry's stocks vs the benchmark, plus each stock's return."""
    dates = trading_window(db, sessions)
    if len(dates) < 2:
        return None
    start = dates[0]
    rows = db.execute(
        select(DailyBar.symbol, DailyBar.date, DailyBar.close, DailyBar.prev_close, Instrument.name)
        .join(Instrument, Instrument.symbol == DailyBar.symbol)
        .where(Instrument.in_universe, Instrument.industry == industry, DailyBar.is_final, DailyBar.date >= start)
        .order_by(DailyBar.symbol, DailyBar.date)).all()
    if not rows:
        return None
    factors = ca_factors(db, start, dates[-1])

    grouped: dict[str, list] = defaultdict(list)
    names: dict[str, str] = {}
    for sym, d, close, prev, name in rows:
        grouped[sym].append((d, close, prev))
        names[sym] = name

    by_date: dict[date, list[float]] = defaultdict(list)
    per_stock: dict[str, dict] = {}
    for sym, bars in grouped.items():
        own = {d: f for (s, d), f in factors.items() if s == sym}
        rets = chain_returns(bars, own)              # first bar is the base: its own return lies before the window
        for (d0, *_), (d, *_), r in zip(bars, bars[1:], rets, strict=False):
            bridged = (d - d0).days > GAP_DAYS          # return across a data hole: months of real movement
            # ponytail: clip single days so one unadjusted event can't skew the index
            by_date[d].append(r if bridged else max(-0.4, min(0.4, r)))
        growth = float(np.prod([1 + r for r in rets])) if rets else 1.0
        per_stock[sym] = {"symbol": sym, "name": names[sym], "growth": growth, "first": bars[0][0],
                          "day": rets[-1] if rets and bars[-1][0] == dates[-1] else None}

    level, series = 100.0, [{"time": start.isoformat(), "value": 100.0}]
    for d in dates[1:]:
        if by_date.get(d):
            level *= 1 + float(np.mean(by_date[d]))
            series.append({"time": d.isoformat(), "value": level})

    # NSE's index history is shorter than its stock history (it starts Oct 2024). When it doesn't cover the
    # window, start the benchmark line on the industry line where it begins, and don't claim a full-window return.
    bench = dict(db.execute(select(IndexBar.date, IndexBar.close).where(
        IndexBar.index_name == settings.benchmark_index, IndexBar.date >= start)).all())
    first = next((d for d in dates if d in bench), None)
    level_at = {p["time"]: p["value"] for p in series}
    anchor = level_at.get(first.isoformat(), 100.0) if first else 100.0
    bench_series = [{"time": d.isoformat(), "value": anchor * bench[d] / bench[first]}
                    for d in dates if d in bench] if first else []
    covers = first is not None and (first - start).days <= 10

    stocks = sorted(({"symbol": s["symbol"], "name": s["name"], "ret": s["growth"] - 1, "day": s["day"],
                      "partial": s["first"] > dates[1]} for s in per_stock.values()),
                    key=lambda x: x["ret"], reverse=True)
    return {
        "industry": industry, "from": start.isoformat(), "to": dates[-1].isoformat(), "sessions": len(dates) - 1,
        "series": series,
        "benchmark": {"name": settings.benchmark_index, "series": bench_series, "from": first.isoformat() if first else None},
        "ret": series[-1]["value"] / 100 - 1,
        "benchmark_ret": bench_series[-1]["value"] / bench_series[0]["value"] - 1 if covers else None,
        "up": sum(s["ret"] > 0 for s in stocks), "down": sum(s["ret"] < 0 for s in stocks), "stocks": stocks,
    }


def recent_news(db: Session, symbol: str, days: int) -> list[dict]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = db.execute(select(NewsItem).join(NewsLink, NewsLink.news_id == NewsItem.id).where(
        NewsLink.symbol == symbol, NewsItem.published_at >= since).order_by(NewsItem.published_at.desc()).limit(30)).scalars()
    return [news_dict(n) for n in rows]


def news_dict(n: NewsItem) -> dict:
    return {"id": n.id, "source": n.source, "kind": n.kind, "title": n.title, "url": n.url,
            "category": n.category, "published_at": n.published_at.isoformat()}


# ---------- intraday (from our own 5-minute snapshots) ----------

def live(db: Session, top: int = 8) -> dict | None:
    """Latest snapshot round of today: breadth and biggest movers so far. None outside a recorded session."""
    today_open = datetime.combine(datetime.now(IST).date(), OPEN, IST)
    stamp = db.scalar(select(func.max(IntradaySnapshot.ts)).where(IntradaySnapshot.ts >= today_open))
    if not stamp:
        return None
    rows = db.execute(select(IntradaySnapshot.symbol, Instrument.name, Instrument.industry, IntradaySnapshot.ltp,
                             IntradaySnapshot.prev_close)
                      .join(Instrument, Instrument.symbol == IntradaySnapshot.symbol)
                      .where(IntradaySnapshot.ts == stamp, IntradaySnapshot.prev_close > 0)).all()
    moves = sorted(({"symbol": s, "name": n, "industry": i, "ltp": ltp, "ret": ltp / prev - 1}
                    for s, n, i, ltp, prev in rows), key=lambda x: x["ret"])
    return {"as_of": stamp.isoformat(), "count": len(moves),
            "up": sum(m["ret"] > 0 for m in moves), "down": sum(m["ret"] < 0 for m in moves),
            "gainers": moves[::-1][:top], "losers": moves[:top]}


def intraday_path(db: Session, symbol: str, day: date | None = None) -> list[dict]:
    """Today's (or `day`'s) 5-minute path for one stock, as % change from the previous close."""
    day = day or datetime.now(IST).date()
    rows = db.execute(select(IntradaySnapshot.ts, IntradaySnapshot.ltp, IntradaySnapshot.prev_close).where(
        IntradaySnapshot.symbol == symbol,
        IntradaySnapshot.ts.between(datetime.combine(day, OPEN, IST), datetime.combine(day, time(15, 40), IST)))
        .order_by(IntradaySnapshot.ts)).all()
    return [{"time": ts.isoformat(), "ltp": ltp, "ret": ltp / prev - 1} for ts, ltp, prev in rows if prev]


# ---------- evidence for the explainer ----------

def gather_evidence(db: Session, mover: Mover) -> list[dict]:
    """Candidate explanations for one move, each with a rule-based score. The LLM never invents evidence."""
    day = mover.date
    days = trading_days(db, day - timedelta(days=20))
    window_start = datetime.combine(day - timedelta(days=10), time(0), IST)
    window_end = datetime.combine(day, CLOSE, IST)
    prior = [d for d in days if d < day][-2:]                       # two sessions before the move
    timing_fit = {day: 1.0, **({prior[-1]: 0.6} if prior else {}), **({prior[0]: 0.3} if len(prior) == 2 else {})}

    # Our own intraday snapshots (if the recorder was running) resolve news published during the session.
    path = [(ts, ltp / prev - 1) for ts, ltp, prev in db.execute(
        select(IntradaySnapshot.ts, IntradaySnapshot.ltp, IntradaySnapshot.prev_close).where(
            IntradaySnapshot.symbol == mover.symbol,
            IntradaySnapshot.ts.between(datetime.combine(day, OPEN, IST), window_end + timedelta(minutes=5)))
        .order_by(IntradaySnapshot.ts)).all() if prev]

    items: list[dict] = []
    news = db.execute(select(NewsItem).join(NewsLink, NewsLink.news_id == NewsItem.id).where(
        NewsLink.symbol == mover.symbol, NewsItem.published_at.between(window_start, window_end))
        .order_by(NewsItem.published_at.desc()).limit(25)).scalars().all()
    for n in news:
        sess = session_for(n.published_at, days)
        if sess not in timing_fit:
            continue
        local = n.published_at.astimezone(IST)
        intraday = sess == day and local.date() == day and OPEN <= local.time() < CLOSE
        base = announcement_weight(n.category) if n.kind == "announcement" else 0.5
        timing, fit = "before this session" if sess == day else "earlier session", timing_fit[sess]
        if intraday:
            timing, intraday_fit = intraday_timing(n.published_at, path, mover.ret)
            fit *= intraday_fit
        items.append({"kind": n.kind, "source": n.source, "title": n.title, "url": n.url, "category": n.category,
                      "published_at": local.strftime("%d %b %Y %H:%M IST"), "timing": timing,
                      "score": round(base * fit, 2)})

    sign = np.sign(mover.abnormal)
    if mover.sector_part and np.sign(mover.sector_part) == sign:
        share = min(1.0, abs(mover.sector_part) / max(abs(mover.abnormal), 1e-9))
        items.append({"kind": "sector", "source": "MarketPulse analytics",
                      "title": f"Industry peers moved the same way: average abnormal return {pct(mover.sector_part)} "
                               f"versus this stock's {pct(mover.abnormal)}.", "score": round(share, 2)})
    if np.sign(mover.mkt_part) == np.sign(mover.ret) and abs(mover.mkt_part) > 0.001:
        share = min(1.0, abs(mover.mkt_part) / max(abs(mover.ret), 1e-9))
        items.append({"kind": "market", "source": "MarketPulse analytics",
                      "title": f"Broad market effect: beta-adjusted benchmark move explains {pct(mover.mkt_part)} "
                               f"of the {pct(mover.ret)} move.", "score": round(share, 2)})
    items.append({"kind": "volume", "source": "NSE Bhavcopy",
                  "title": f"Volume was {mover.vol_ratio:.1f}x its 20-session median.",
                  "score": 0.5 if mover.vol_ratio >= 2 else 0.3})

    macro = db.execute(select(NewsItem).where(NewsItem.kind == "macro",
                                              NewsItem.published_at.between(window_start, window_end))
                       .order_by(NewsItem.published_at.desc()).limit(10)).scalars().all()
    for n in macro:
        if session_for(n.published_at, days) == day:
            items.append({"kind": "macro", "source": n.source, "title": n.title, "url": n.url,
                          "published_at": n.published_at.astimezone(IST).strftime("%d %b %Y %H:%M IST"),
                          "timing": "before this session", "score": 0.2})

    items.sort(key=lambda e: e["score"], reverse=True)
    for i, e in enumerate(items, 1):
        e["id"] = f"E{i}"
        e["strength"] = strength(e["score"])
    return items


def brief_markdown(ov: dict) -> str:
    """Deterministic daily brief. Always available, no LLM required."""
    b, mood = ov["breadth"], ov.get("mood") or {}
    lines = [f"# Market brief: {ov['date']}", ""]
    for name, v in (mood.get("benchmarks") or {}).items():
        lines.append(f"- **{name}** {v.get('close')} ({v.get('change_pct'):+.2f}%)")
    lines.append(f"- **Breadth** {b['advances']} advances / {b['declines']} declines (A/D {b['ad_ratio']})")
    if vix := mood.get("india_vix"):
        lines.append(f"- **India VIX** {vix.get('level')} ({vix.get('change_1d_pct'):+.2f}% on the day)")
    if ov["sectors"]:
        top, bottom = ov["sectors"][0], ov["sectors"][-1]
        lines.append(f"- **Strongest industry** {top['industry']} ({pct(top['avg_ret'])}); "
                     f"**weakest** {bottom['industry']} ({pct(bottom['avg_ret'])})")
    lines += ["", f"## Abnormal movers ({len(ov['movers'])})"]
    for m in ov["movers"][:10]:
        lines.append(f"- **{m['symbol']}** {pct(m['ret'])} (z {m['z']:+.1f}, volume {m['vol_ratio']:.1f}x)")
    if not ov["movers"]:
        lines.append("- None today beyond what the market and sectors explain.")
    lines += ["", "_Source: NSE end-of-day data. Not investment advice._"]
    return "\n".join(lines)
