"""Watchlist alerts over Telegram and email (Resend HTTPS API, works on free hosts that block SMTP).

Triggers, each sent at most once per channel (alert_log has a unique key):
  mover     a watchlist stock is an abnormal mover today, with the top evidence attached
  filing    a new high-impact NSE filing for a watchlist stock
  intraday  a watchlist stock crosses +/-X% during the session (from the 5-minute snapshots)
"""
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import analytics, llm
from .config import settings
from .db import AlertChannel, AlertLog, Mover, NewsItem, NewsLink, WatchItem, get_setting

log = logging.getLogger("marketpulse.alerts")
KINDS = {"telegram": ("bot_token", "chat_id"), "email": ("api_key", "sender", "to")}


# ---------- channels ----------

def channel_config(ch: AlertChannel) -> dict:
    return json.loads(llm.decrypt(ch.config_enc))


def channel_dict(ch: AlertChannel) -> dict:
    cfg = channel_config(ch)
    shown = {"chat_id": cfg.get("chat_id"), "to": cfg.get("to"), "sender": cfg.get("sender")}   # never secrets
    return {"id": ch.id, "kind": ch.kind, "label": ch.label, "enabled": ch.enabled,
            "target": {k: v for k, v in shown.items() if v}}


def send(ch: AlertChannel, subject: str, text: str) -> tuple[bool, str]:
    cfg = channel_config(ch)
    try:
        if ch.kind == "telegram":
            r = httpx.post(f"https://api.telegram.org/bot{cfg['bot_token']}/sendMessage", timeout=15,
                           json={"chat_id": cfg["chat_id"], "text": f"{subject}\n\n{text}",
                                 "disable_web_page_preview": True})
        else:
            r = httpx.post("https://api.resend.com/emails", timeout=15,
                           headers={"Authorization": f"Bearer {cfg['api_key']}"},
                           json={"from": cfg["sender"], "to": [cfg["to"]], "subject": subject, "text": text})
        r.raise_for_status()
        return True, "sent"
    except httpx.HTTPError as e:
        detail = str(e)
        for secret in (cfg.get("bot_token"), cfg.get("api_key")):
            if secret:
                detail = detail.replace(secret, "••••")         # tokens can appear in the URL of an error
        return False, detail[:300]


def deliver(db: Session, client_id: str, kind: str, ref: str, symbol: str, subject: str, text: str) -> int:
    """Send one alert on each of this browser's enabled channels that hasn't sent it yet."""
    sent = 0
    for ch in db.scalars(select(AlertChannel).where(AlertChannel.enabled, AlertChannel.client_id == client_id)):
        if db.scalar(select(AlertLog.id).where(AlertLog.kind == kind, AlertLog.ref == ref,
                                               AlertLog.channel_id == ch.id)):
            continue
        ok, detail = send(ch, subject, text)
        db.add(AlertLog(kind=kind, ref=ref, symbol=symbol, channel_id=ch.id, message=f"{subject}\n{text}",
                        ok=ok, detail=detail))
        try:
            db.commit()
        except IntegrityError:                                   # another worker sent it first
            db.rollback()
            continue
        sent += ok
    return sent


def link(path: str) -> str:
    return f"{settings.frontend_origin.split(',')[0].strip().rstrip('/')}{path}"


def watchers(db: Session) -> dict[str, set[str]]:
    """symbol -> browsers watching it, limited to browsers that have at least one enabled alert channel."""
    alerting = select(AlertChannel.client_id).where(AlertChannel.enabled)
    out: dict[str, set[str]] = {}
    for cid, sym in db.execute(select(WatchItem.client_id, WatchItem.symbol).where(WatchItem.client_id.in_(alerting))):
        out.setdefault(sym, set()).add(cid)
    return out


# ---------- triggers ----------

def notify_movers(db: Session, day) -> int:
    watched = watchers(db)
    if not watched:
        return 0
    sent = 0
    for m in db.scalars(select(Mover).where(Mover.date == day, Mover.symbol.in_(list(watched)))):
        top = [e for e in analytics.gather_evidence(db, m) if e["kind"] != "volume"][:2]
        lines = [f"{m.symbol} {analytics.pct(m.ret)} on {day} (stock-specific {analytics.pct(m.idio_part)}, "
                 f"z {m.z:+.1f}, volume {m.vol_ratio:.1f}x)", ""]
        lines += [f"• [{e['strength']}] {e['title'][:200]}" for e in top] or ["• No linked filings or news yet."]
        lines += ["", f"Evidence and AI explanation: {link(f'/movers/{m.id}')}", "Not investment advice."]
        for cid in watched[m.symbol]:
            sent += deliver(db, cid, "mover", str(m.id), m.symbol, f"MarketPulse: {m.symbol} abnormal move",
                            "\n".join(lines))
    return sent


def notify_filings(db: Session) -> int:
    watched = watchers(db)
    if not watched:
        return 0
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    rows = db.execute(select(NewsItem, NewsLink.symbol).join(NewsLink, NewsLink.news_id == NewsItem.id).where(
        NewsItem.kind == "announcement", NewsItem.published_at >= since, NewsLink.symbol.in_(list(watched)))).all()
    sent = 0
    for n, sym in rows:
        if analytics.announcement_weight(n.category) < 1.0:     # only results, deals, orders, ratings, ...
            continue
        text = f"{n.title[:400]}\n\nCategory: {n.category}\nFiling: {n.url}\nStock page: {link(f'/stocks/{sym}')}"
        for cid in watched[sym]:
            sent += deliver(db, cid, "filing", str(n.id), sym, f"MarketPulse: new filing from {sym}", text)
    return sent


def threshold_key(client_id: str) -> str:
    return f"intraday_alert_pct:{client_id}"


def notify_intraday(db: Session) -> int:
    watched = watchers(db)
    today = datetime.now(analytics.IST).date()
    sent = 0
    for sym, clients in watched.items():
        path = analytics.intraday_path(db, sym, today)
        if not path:
            continue
        p = path[-1]
        text = (f"{sym} is {analytics.pct(p['ret'])} today at ₹{p['ltp']:,.2f} "
                f"(data delayed 1-3 min, as of {datetime.fromisoformat(p['time']).astimezone(analytics.IST):%H:%M} IST)."
                f"\n\nStock page: {link(f'/stocks/{sym}')}\nNot investment advice.")
        for cid in clients:
            if abs(p["ret"]) >= float(get_setting(db, threshold_key(cid), 4.0)) / 100:
                sent += deliver(db, cid, "intraday", f"{sym}:{today}", sym,
                                f"MarketPulse: {sym} {analytics.pct(p['ret'])} today", text)
    return sent


def recent(db: Session, client_id: str, limit: int = 50) -> list[dict]:
    rows = db.scalars(select(AlertLog).join(AlertChannel, AlertChannel.id == AlertLog.channel_id)
                      .where(AlertChannel.client_id == client_id).order_by(AlertLog.sent_at.desc()).limit(limit))
    return [{"id": a.id, "kind": a.kind, "symbol": a.symbol, "ok": a.ok, "detail": a.detail,
             "message": a.message, "sent_at": a.sent_at.isoformat()} for a in rows]


def safely(fn, *args) -> int:
    """Alerts must never break a data job."""
    try:
        return fn(*args)
    except Exception:
        log.exception("alert dispatch failed")
        return 0

