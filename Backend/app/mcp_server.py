"""MarketPulse as an MCP server: Claude, ChatGPT or any MCP client can ask it about the Indian market.

MarketPulse consumes NSE's MCP servers and serves its own analysis over MCP at /mcp (streamable HTTP).
Tools are read-only and answer from the stored, already-verified data: no LLM calls happen here.
"""
from datetime import date

from mcp.server.mcpserver import MCPServer
from sqlalchemy import select

from . import analytics, insights
from .db import Explanation, Mover, SessionLocal

server = MCPServer(
    name="marketpulse",
    title="MarketPulse AI",
    instructions=("Evidence-grounded analysis of Indian stocks (Nifty 500) built on NSE end-of-day data. "
                  "Use abnormal_movers to find unusual moves, then explain_move for the cited evidence. "
                  "Educational only: never present results as investment advice."),
)


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


@server.tool()
def market_overview(day: str | None = None) -> dict:
    """Index levels, breadth (advances/declines), India VIX, industry moves and top gainers/losers.
    day: YYYY-MM-DD, default latest trading day."""
    with SessionLocal() as db:
        ov = analytics.overview(db, _day(day))
    if not ov:
        return {"error": "No data for that day"}
    return {k: ov[k] for k in ("date", "breadth", "mood", "sectors")} | {
        "gainers": ov["gainers"][:5], "losers": ov["losers"][:5], "abnormal_movers": len(ov["movers"])}


@server.tool()
def abnormal_movers(day: str | None = None) -> dict:
    """Stocks that moved far outside their own normal range after removing the market effect
    (|z| >= 2.5, |move| >= 2%, volume >= 1.5x). Returns, z-scores and the market/industry/stock-specific split."""
    with SessionLocal() as db:
        d = _day(day) or analytics.latest_day(db)
        return {"date": str(d), "movers": analytics.movers_for(db, d) if d else []}


@server.tool()
def explain_move(symbol: str, day: str | None = None) -> dict:
    """Why did a stock move on a day? Returns the stored, verified explanation if one exists, plus the
    rule-scored evidence (NSE filings, news, industry and market effects) with timing and strength."""
    with SessionLocal() as db:
        q = select(Mover).where(Mover.symbol == symbol.upper())
        q = q.where(Mover.date == _day(day)) if day else q.order_by(Mover.date.desc())
        m = db.scalars(q.limit(1)).first()
        if not m:
            return {"error": f"No abnormal move recorded for {symbol.upper()}" + (f" on {day}" if day else "")}
        exp = db.scalars(select(Explanation).where(Explanation.mover_id == m.id)
                         .order_by(Explanation.created_at.desc()).limit(1)).first()
        out = {"move": analytics.mover_dict(m), "evidence": analytics.gather_evidence(db, m)}
        if exp:
            out["explanation"] = {k: exp.report.get(k) for k in ("headline", "drivers", "alternatives", "caveats",
                                                                  "unexplained", "model")}
        out["disclaimer"] = "Co-occurrence is not proof of cause. Not investment advice."
        return out


@server.tool()
def stock_profile(symbol: str) -> dict:
    """Last close, 52-week range, moving averages, returns vs Nifty 500, volume and recent filings for one stock."""
    with SessionLocal() as db:
        p = analytics.stock_profile(db, symbol.upper())
    if not p:
        return {"error": f"{symbol.upper()} is not in the Nifty 500 universe"}
    p.pop("bars", None)
    p["news"] = p.get("news", [])[:8]
    return p


@server.tool()
def stock_event_history(symbol: str) -> dict:
    """Every abnormal move of a stock over ~5 years and what happened 1, 5 and 20 sessions later (descriptive)."""
    with SessionLocal() as db:
        h = insights.event_history(db, symbol.upper())
    return h or {"error": "Not enough history"}


@server.tool()
def industry_trend(industry: str, period: str = "1Y") -> dict:
    """Equal-weighted index of an NSE industry's Nifty 500 stocks vs the Nifty 500, plus its stocks ranked.
    period: 1M, 3M, 6M, 1Y, 3Y or 5Y."""
    sessions = {"1M": 21, "3M": 63, "6M": 126, "1Y": 248, "3Y": 745, "5Y": 1240}.get(period.upper(), 248)
    with SessionLocal() as db:
        if industry not in analytics.industries(db):
            return {"error": "Unknown industry", "industries": analytics.industries(db)}
        t = analytics.industry_trend(db, industry, sessions)
    if not t:
        return {"error": "No data"}
    t.pop("series"), t.pop("benchmark")
    return t


@server.tool()
def search_stocks(query: str) -> list[dict]:
    """Find Nifty 500 stocks by symbol or company name."""
    with SessionLocal() as db:
        return analytics.search(db, query)
