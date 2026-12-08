"""Database engine, tables and a bulk-upsert helper (PostgreSQL)."""
from datetime import date, datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Integer, String,
                        Text, UniqueConstraint, create_engine)
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import settings

# prepare_threshold=None: poolers such as Neon's (PgBouncer, transaction mode) don't keep prepared statements.
engine = create_engine(settings.database_url, pool_size=5, max_overflow=5, pool_pre_ping=True, pool_recycle=300,
                       connect_args={"prepare_threshold": None})
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Instrument(Base):
    __tablename__ = "instruments"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    isin: Mapped[str | None] = mapped_column(String(20))
    industry: Mapped[str | None] = mapped_column(String(100), index=True)
    aliases: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    in_universe: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class DailyBar(Base):
    __tablename__ = "daily_bars"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True, index=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    prev_close: Mapped[float] = mapped_column(Float)
    volume: Mapped[int] = mapped_column(BigInteger)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)   # False = provisional intraday bar
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IndexBar(Base):
    __tablename__ = "index_bars"
    index_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    close: Mapped[float] = mapped_column(Float)
    pct_change: Mapped[float] = mapped_column(Float)
    pe: Mapped[float | None] = mapped_column(Float)
    pb: Mapped[float | None] = mapped_column(Float)


class MarketDay(Base):
    """One row per finalised trading day: breadth plus NSE's market-mood payload (VIX, benchmarks)."""
    __tablename__ = "market_days"
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    advances: Mapped[int] = mapped_column(Integer)
    declines: Mapped[int] = mapped_column(Integer)
    unchanged: Mapped[int] = mapped_column(Integer)
    ad_ratio: Mapped[float] = mapped_column(Float)
    mood: Mapped[dict] = mapped_column(JSON, default=dict)


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ex_date: Mapped[date] = mapped_column(Date, primary_key=True)
    purpose: Mapped[str] = mapped_column(String(300), primary_key=True)
    action_type: Mapped[str] = mapped_column(String(40))
    factor: Mapped[float] = mapped_column(Float, default=1.0)   # price adjustment factor (0.5 = 1:1 bonus)


class NewsItem(Base):
    __tablename__ = "news_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(20))               # announcement | headline | macro
    url: Mapped[str] = mapped_column(String(1000), unique=True)
    title: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(200))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NewsLink(Base):
    __tablename__ = "news_links"
    news_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True, index=True)
    method: Mapped[str] = mapped_column(String(20))             # filename | name | symbol


class Mover(Base):
    __tablename__ = "movers"
    __table_args__ = (UniqueConstraint("symbol", "date"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32))
    date: Mapped[date] = mapped_column(Date, index=True)
    ret: Mapped[float] = mapped_column(Float)
    abnormal: Mapped[float] = mapped_column(Float)
    z: Mapped[float] = mapped_column(Float)
    vol_ratio: Mapped[float] = mapped_column(Float)
    mkt_part: Mapped[float] = mapped_column(Float)
    sector_part: Mapped[float] = mapped_column(Float)
    idio_part: Mapped[float] = mapped_column(Float)


class Explanation(Base):
    __tablename__ = "explanations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mover_id: Mapped[int] = mapped_column(ForeignKey("movers.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str | None] = mapped_column(String(100))
    model: Mapped[str | None] = mapped_column(String(200))
    report: Mapped[dict] = mapped_column(JSON)
    fallback: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Brief(Base):
    __tablename__ = "briefs"
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    narrative: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IngestRun(Base):
    __tablename__ = "ingest_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job: Mapped[str] = mapped_column(String(40), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool | None] = mapped_column(Boolean)
    detail: Mapped[str | None] = mapped_column(Text)


class LLMProvider(Base):
    __tablename__ = "llm_providers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    preset: Mapped[str] = mapped_column(String(40))
    type: Mapped[str] = mapped_column(String(20))               # ollama | openai_compat
    base_url: Mapped[str] = mapped_column(String(500))
    api_key_enc: Mapped[str | None] = mapped_column(Text)        # Fernet-encrypted, never returned by the API
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LLMSetting(Base):
    """Which provider/model each task uses. scope = default | relevance | draft | chat | brief."""
    __tablename__ = "llm_settings"
    scope: Mapped[str] = mapped_column(String(20), primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("llm_providers.id", ondelete="CASCADE"))
    model: Mapped[str] = mapped_column(String(200))


class IntradaySnapshot(Base):
    """Delayed (1-3 min) price snapshots every 5 minutes during market hours. Lets us tell whether news
    published during the session came before or after a move."""
    __tablename__ = "intraday_snapshots"
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True, index=True)
    ltp: Mapped[float] = mapped_column(Float)
    prev_close: Mapped[float] = mapped_column(Float)
    volume: Mapped[int] = mapped_column(BigInteger)


class WatchItem(Base):
    """Each browser has its own private watchlist (client_id is an anonymous random ID kept in the browser)."""
    __tablename__ = "watchlist"
    client_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AlertChannel(Base):
    __tablename__ = "alert_channels"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(20))               # telegram | email
    label: Mapped[str] = mapped_column(String(100))
    config_enc: Mapped[str] = mapped_column(Text)               # Fernet-encrypted JSON (tokens, SMTP password)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class AlertLog(Base):
    __tablename__ = "alert_log"
    __table_args__ = (UniqueConstraint("kind", "ref", "channel_id"),)   # each alert goes out once per channel
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))               # mover | filing | intraday
    ref: Mapped[str] = mapped_column(String(100))
    symbol: Mapped[str] = mapped_column(String(32), index=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("alert_channels.id", ondelete="CASCADE"))
    message: Mapped[str] = mapped_column(Text)
    ok: Mapped[bool] = mapped_column(Boolean)
    detail: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


def get_setting(session: Session, key: str, default=None):
    row = session.get(AppSetting, key)
    return row.value.get("v", default) if row else default


def set_setting(session: Session, key: str, value) -> None:
    upsert(session, AppSetting, [{"key": key, "value": {"v": value}}], ["key"])
    session.commit()


def init_db() -> None:
    # ponytail: create_all instead of Alembic; add migrations once the schema must change with live data
    from sqlalchemy import inspect, text
    cols = {c["name"] for c in inspect(engine).get_columns("watchlist")} if inspect(engine).has_table("watchlist") else set()
    if cols and "client_id" not in cols:              # one-off: watchlists became private per browser
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS alert_log, alert_channels, watchlist"))
    Base.metadata.create_all(engine)


def get_db():
    with SessionLocal() as session:
        yield session


def upsert(session: Session, model, rows: list[dict], keys: list[str], update: bool = True) -> int:
    """INSERT ... ON CONFLICT in chunks. Idempotent, so jobs can be re-run safely."""
    for i in range(0, len(rows), 1000):
        chunk = rows[i:i + 1000]
        stmt = insert(model).values(chunk)
        cols = {c: stmt.excluded[c] for c in chunk[0] if c not in keys}
        if update and cols:
            stmt = stmt.on_conflict_do_update(index_elements=keys, set_=cols)
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=keys)
        session.execute(stmt)
    return len(rows)
