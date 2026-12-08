"""Higher-level analysis built on the stored data: event history and portfolio X-ray.

Everything here is descriptive statistics of the past. None of it is a forecast or a recommendation.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from .analytics import adj_ret, adjusted_closes, ca_factors, chain_returns, latest_day, mover_dict, news_dict
from .config import settings
from .db import DailyBar, IndexBar, Instrument, Mover, NewsItem, NewsLink, get_setting, set_setting

TRADING_YEAR = 248


# ---------- historical movers (fills the movers table for every past day) ----------

def detect_history(db: Session, detect) -> dict:
    """Run mover detection for every stored trading day not yet processed. Resumable via an app setting."""
    days = list(db.scalars(select(DailyBar.date).where(DailyBar.is_final).distinct().order_by(DailyBar.date)))
    last = latest_day(db)
    done = get_setting(db, "movers_history_until")
    todo = [d for d in days[45:] if (not done or d > date.fromisoformat(done)) and (not last or d < last)]
    found = 0
    for i, d in enumerate(todo, 1):
        found += detect(db, d)          # corporate actions are already stored from the backfill: no live checks
        if i % 20 == 0 or i == len(todo):
            set_setting(db, "movers_history_until", d.isoformat())
    return {"days": len(todo), "movers": found}


# ---------- event history for one stock ----------

def event_history(db: Session, symbol: str) -> dict | None:
    bars = db.execute(select(DailyBar.date, DailyBar.close, DailyBar.prev_close).where(
        DailyBar.symbol == symbol, DailyBar.is_final).order_by(DailyBar.date)).all()
    if len(bars) < 60:
        return None
    factors = {d: f for (s, d), f in ca_factors(db, bars[0][0], bars[-1][0]).items() if s == symbol}
    adj = adjusted_closes(bars, factors)
    pos = {d: i for i, (d, *_) in enumerate(bars)}
    events = db.scalars(select(Mover).where(Mover.symbol == symbol).order_by(Mover.date)).all()

    rows = []
    for m in events:
        i = pos.get(m.date)
        if i is None:
            continue
        after = {f"d{n}": adj[i + n] / adj[i] - 1 for n in (1, 5, 20) if i + n < len(adj)}
        rows.append({**mover_dict(m), **after})

    def drift(group: list[dict]) -> dict:
        out = {"count": len(group)}
        for n in ("d1", "d5", "d20"):
            vals = [r[n] for r in group if n in r]
            out[n] = float(np.mean(vals)) if vals else None
        sign = 1 if group and group[0]["ret"] > 0 else -1
        cont = [r for r in group if "d20" in r]
        out["continued_20d"] = (sum(np.sign(r["d20"]) == sign for r in cont) / len(cont)) if cont else None
        return out

    years = max((bars[-1][0] - bars[0][0]).days / 365, 0.25)
    per_symbol = Counter(db.scalars(select(Mover.symbol)))
    universe_rate = float(np.median([c / years for c in per_symbol.values()])) if per_symbol else None
    by_year = Counter(r["date"][:4] for r in rows)
    return {
        "symbol": symbol, "from": bars[0][0].isoformat(), "to": bars[-1][0].isoformat(), "years": round(years, 1),
        "count": len(rows), "per_year": round(len(rows) / years, 1), "universe_median_per_year": universe_rate,
        "by_year": dict(sorted(by_year.items())),
        "avg_abs_move": float(np.mean([abs(r["ret"]) for r in rows])) if rows else None,
        "after_up": drift([r for r in rows if r["ret"] > 0]),
        "after_down": drift([r for r in rows if r["ret"] < 0]),
        "biggest": sorted(rows, key=lambda r: abs(r["z"]), reverse=True)[:8],
        "note": "Past behaviour after unusual moves, for understanding only. It does not predict future moves.",
    }


# ---------- portfolio X-ray ----------

def xray(db: Session, holdings: list[dict]) -> dict:
    """Describe a portfolio: value, weights, industry exposure, concentration, risk and recent events."""
    qty = defaultdict(float)
    for h in holdings:
        qty[h["symbol"].upper().strip()] += float(h["qty"])
    known = {s: (n, i) for s, n, i in db.execute(select(Instrument.symbol, Instrument.name, Instrument.industry)
                                                  .where(Instrument.symbol.in_(list(qty))))}
    unknown = [s for s in qty if s not in known]
    last = latest_day(db)
    start = (last or date.today()) - timedelta(days=366)
    bars = db.execute(select(DailyBar.symbol, DailyBar.date, DailyBar.close, DailyBar.prev_close).where(
        DailyBar.symbol.in_(list(known)), DailyBar.is_final, DailyBar.date >= start)
        .order_by(DailyBar.symbol, DailyBar.date)).all()
    series: dict[str, list] = defaultdict(list)
    for s, d, c, p in bars:
        series[s].append((d, c, p))
    factors = ca_factors(db, start, last or date.today())

    rows, value = [], 0.0
    for s in known:
        if not series.get(s):
            unknown.append(s)
            continue
        d, close, prev = series[s][-1]
        v = close * qty[s]
        value += v
        rets = chain_returns(series[s], {k: f for (sym, k), f in factors.items() if sym == s})
        highs = max(c for _, c, _ in series[s])
        rows.append({"symbol": s, "name": known[s][0], "industry": known[s][1] or "Other", "qty": qty[s],
                     "price": close, "value": v, "day": adj_ret(close, prev, factors.get((s, d), 1.0)),
                     "ret_1y": float(np.prod([1 + r for r in rets]) - 1) if rets else None,
                     "from_high": close / highs - 1, "_rets": dict(zip([b[0] for b in series[s][1:]], rets, strict=True))})
    if not rows or value <= 0:
        return {"holdings": [], "unknown": unknown, "value": 0}
    for r in rows:
        r["weight"] = r["value"] / value
    rows.sort(key=lambda r: r["value"], reverse=True)

    # Portfolio daily return with today's weights held constant (a "what this basket did" view, no trading).
    dates = sorted({d for r in rows for d in r["_rets"]})
    daily = []
    for d in dates:
        got = [(r["weight"], r["_rets"][d]) for r in rows if d in r["_rets"]]
        w = sum(x for x, _ in got)
        daily.append(sum(x * ret for x, ret in got) / w if w else 0.0)
    daily_arr = np.array(daily)
    level, curve = 100.0, []
    for d, r in zip(dates, daily, strict=True):
        level *= 1 + r
        curve.append({"time": d.isoformat(), "value": level})
    peak, mdd = 100.0, 0.0
    for p in curve:
        peak = max(peak, p["value"])
        mdd = min(mdd, p["value"] / peak - 1)

    bench = dict(db.execute(select(IndexBar.date, IndexBar.close).where(
        IndexBar.index_name == settings.benchmark_index, IndexBar.date >= start)).all())
    bdays = [d for d in dates if d in bench]
    bench_curve = [{"time": d.isoformat(), "value": 100 * bench[d] / bench[bdays[0]]} for d in bdays] if bdays else []
    bench_rets = {d: bench[b] / bench[a] - 1 for a, b, d in zip(bdays, bdays[1:], bdays[1:], strict=False)}
    pairs = [(r, bench_rets[d]) for d, r in zip(dates, daily, strict=True) if d in bench_rets]
    beta = None
    if len(pairs) > 30:
        x, y = np.array([b for _, b in pairs]), np.array([p for p, _ in pairs])
        beta = float(np.cov(y, x, ddof=0)[0, 1] / x.var()) if x.var() > 0 else None

    def period(days: int) -> float | None:
        cut = (last or date.today()) - timedelta(days=days)
        sub = [r for d, r in zip(dates, daily, strict=True) if d > cut]
        return float(np.prod([1 + r for r in sub]) - 1) if sub else None

    exposure = defaultdict(float)
    for r in rows:
        exposure[r["industry"]] += r["weight"]
    weights = np.array([r["weight"] for r in rows])
    held = [r["symbol"] for r in rows]
    movers = db.execute(select(Mover).where(Mover.date == last, Mover.symbol.in_(held))).scalars().all() if last else []
    since = datetime.combine((last or date.today()) - timedelta(days=7), datetime.min.time(), timezone.utc)
    filings = db.execute(select(NewsItem, NewsLink.symbol).join(NewsLink, NewsLink.news_id == NewsItem.id).where(
        NewsLink.symbol.in_(held), NewsItem.published_at >= since)
        .order_by(NewsItem.published_at.desc()).limit(20)).all()
    for r in rows:
        r.pop("_rets")
    return {
        "as_of": last.isoformat() if last else None, "value": value, "holdings": rows, "unknown": sorted(set(unknown)),
        "exposure": sorted(({"industry": k, "weight": v} for k, v in exposure.items()), key=lambda e: -e["weight"]),
        "concentration": {"top1": float(weights[0]), "top3": float(weights[:3].sum()),
                          "effective_stocks": float(1 / (weights ** 2).sum())},
        "risk": {"volatility": float(daily_arr.std(ddof=1) * np.sqrt(TRADING_YEAR)) if len(daily) > 20 else None,
                 "max_drawdown": mdd, "beta": beta},
        "returns": {"1M": period(30), "3M": period(91), "1Y": period(365)},
        "curve": curve, "benchmark": {"name": settings.benchmark_index, "series": bench_curve},
        "movers": [mover_dict(m) for m in movers],
        "news": [{**news_dict(n), "symbol": s} for n, s in filings],
        "note": "Uses today's weights throughout the year. Descriptive only, not investment advice.",
    }

