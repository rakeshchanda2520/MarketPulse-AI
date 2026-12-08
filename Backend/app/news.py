"""News and announcement collector: free RSS feeds -> news_items, linked to stock symbols.

Only title, link, source, time and category are stored. No article text is copied.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import feedparser
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Instrument, NewsItem, NewsLink, upsert

IST = timezone(timedelta(hours=5, minutes=30))
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MarketPulseAI/0.1"

# (source, kind, url). Verified live 2026-11-23. Moneycontrol's feed is stale and NewsAPI is delayed: both dropped.
FEEDS = [
    ("NSE", "announcement", "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"),
    ("RBI", "macro", "https://www.rbi.org.in/pressreleases_rss.xml"),
    ("Economic Times", "headline", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Business Standard", "headline", "https://www.business-standard.com/rss/markets-106.rss"),
    ("Mint", "headline", "https://www.livemint.com/rss/markets"),
    ("BusinessLine", "headline", "https://www.thehindubusinessline.com/markets/feeder/default.rss"),
]

# NSE filing PDFs are named SYMBOL_ddmmyyyyHHMMSS_*.pdf, which gives an exact symbol link.
FILENAME_SYMBOL = re.compile(r"/corporate/([A-Z0-9&%\-]+)_\d{14}")
SUBJECT = re.compile(r"\|\s*SUBJECT:\s*(.+)$", re.I)
NAME_SUFFIX = re.compile(r"\b(ltd|limited|co|corporation|company)\.?$", re.I)
# Single-word aliases that are too generic to link on their own.
GENERIC = {"india", "bank", "power", "energy", "capital", "finance", "gold", "steel", "life", "global",
           "industries", "infra", "metro", "united", "national", "star"}


def clean_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name.replace("&amp;", "&")).strip(" .")
    for _ in range(2):
        name = NAME_SUFFIX.sub("", name).strip(" .,")
    return name


def aliases_for(symbol: str, name: str) -> list[str]:
    short = clean_name(name)
    return [a for a in {short, symbol} if len(a) >= 3 and a.lower() not in GENERIC]


def _alternation(words: list[str], flags: int):
    """One compiled regex for all aliases; longest first so "HDFC Bank" wins over "HDFC"."""
    if not words:
        return None
    return re.compile(r"\b(" + "|".join(sorted(set(words), key=len, reverse=True)) + r")\b", flags)


class Linker:
    """Matches headline text to symbols by company name (case-insensitive) or ticker (exact case)."""

    def __init__(self, instruments: list[tuple[str, list[str]]]):
        self.by_alias: dict[str, str] = {}
        names, tickers = [], []
        for symbol, aliases in instruments:
            for a in aliases:
                if a == symbol:
                    tickers.append(re.escape(a))
                else:
                    names.append(re.escape(a))
                self.by_alias[a.lower()] = symbol
        self.name_re = _alternation(names, re.I)
        self.ticker_re = _alternation(tickers, 0)

    def find(self, text: str) -> dict[str, str]:
        found: dict[str, str] = {}
        for regex, method in ((self.name_re, "name"), (self.ticker_re, "symbol")):
            if regex:
                for m in regex.finditer(text):
                    found.setdefault(self.by_alias[m.group(1).lower()], method)
        return found


def clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\ufffd", " ")).strip()   # \s also matches non-breaking spaces


def parse_time(entry) -> datetime:
    if entry.get("published_parsed"):
        return datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
    raw = entry.get("published", "")
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):   # NSE format has no timezone: it is IST
        try:
            return datetime.strptime(raw.strip(), fmt).replace(tzinfo=IST)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def fetch(url: str) -> bytes:
    r = httpx.get(url, timeout=20, follow_redirects=True, headers={"User-Agent": BROWSER_UA})
    r.raise_for_status()
    return r.content


def parse_feed(source: str, kind: str, content: bytes) -> list[dict]:
    items = []
    for e in feedparser.parse(content).entries:
        title, link = clean_text(e.get("title") or ""), (e.get("link") or "").strip()
        if not title or not link.startswith("http"):
            continue
        desc = clean_text(re.sub(r"<[^>]+>", " ", e.get("description") or ""))
        category = None
        if kind == "announcement":
            m = SUBJECT.search(desc)
            category = m.group(1).strip()[:200] if m else None
            body = desc.split("|")[0].strip()
            title = (body if body.startswith(title.split(" ")[0]) else f"{title}: {body}")[:600] if body else title
        items.append({"source": source, "kind": kind, "url": link[:1000], "title": title,
                      "category": category, "published_at": parse_time(e)})
    return items


def collect(db: Session) -> dict:
    """Fetch every feed (in parallel), store new items, link them to symbols. Safe to run repeatedly."""
    def safe_fetch(feed):
        try:
            return feed, fetch(feed[2])
        except httpx.HTTPError:
            return feed, None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(safe_fetch, FEEDS))

    rows = [item for (source, kind, _), body in results if body for item in parse_feed(source, kind, body)]
    failed = [source for (source, _, _), body in results if body is None]
    if rows:
        upsert(db, NewsItem, rows, ["url"], update=False)
        db.flush()

    # Link items that have no links yet (new ones, plus any from before the universe was loaded).
    instruments = db.execute(select(Instrument.symbol, Instrument.aliases)).all()
    linker = Linker([(s, a or []) for s, a in instruments])
    known = {s for s, _ in instruments}
    since = datetime.now(timezone.utc) - timedelta(days=3)
    unlinked = db.scalars(select(NewsItem).where(
        NewsItem.published_at >= since, NewsItem.kind != "macro",
        ~NewsItem.id.in_(select(NewsLink.news_id)))).all()
    links = []
    for item in unlinked:
        if item.kind == "announcement" and (m := FILENAME_SYMBOL.search(item.url)):
            symbol = unquote(m.group(1))
            if symbol in known:
                links.append({"news_id": item.id, "symbol": symbol, "method": "filename"})
                continue
        links += [{"news_id": item.id, "symbol": s, "method": how} for s, how in linker.find(item.title).items()]
    if links:
        upsert(db, NewsLink, links, ["news_id", "symbol"], update=False)
    db.commit()
    return {"fetched": len(rows), "linked": len(links), "failed_feeds": failed}
