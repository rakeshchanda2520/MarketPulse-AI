// Typed access to the MarketPulse backend. The browser calls FastAPI directly (CORS allows this origin).
export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8010";

export type Mover = {
  id: number; symbol: string; name: string | null; industry: string | null; date: string;
  ret: number; abnormal: number; z: number; vol_ratio: number;
  mkt_part: number; sector_part: number; idio_part: number;
};
export type StockRow = { symbol: string; name: string; industry: string; close: number; volume: number; ret: number };
export type Overview = {
  date: string;
  breadth: { advances: number; declines: number; unchanged: number; ad_ratio: number };
  mood: {
    benchmarks?: Record<string, { close: number; change_pct: number }>;
    india_vix?: { level: number; change_1d_pct: number };
    stock_breadth?: { reading: string };
  };
  gainers: StockRow[]; losers: StockRow[];
  sectors: { industry: string; avg_ret: number; up: number; down: number; count: number }[];
  movers: Mover[];
  universe: { name: string; count: number };
  freshness: { eod: string; news: string | null };
};
export type News = { id: number; source: string; kind: string; title: string; url: string; category: string | null; published_at: string };
export type Bar = { time: string; open: number; high: number; low: number; close: number; volume: number };
export type Period = { stock: number; benchmark: number | null; from: string } | null;
export type Profile = {
  symbol: string; name: string; industry: string | null; isin: string | null;
  last: { date: string; close: number; final: boolean; ret: number; volume: number };
  range_52w: { high: number; low: number; sessions: number };
  sma20?: number; sma50?: number; sma200?: number;
  returns: Record<"1M" | "3M" | "6M" | "1Y" | "3Y" | "5Y", Period>;
  volume: { avg20: number | null; ratio: number | null };
  bars: Bar[]; news: News[]; movers: Mover[];
  corporate_actions: { ex_date: string; type: string; purpose: string; factor: number }[];
};
export type Evidence = {
  id: string; kind: string; source: string; title: string; url?: string; category?: string | null;
  published_at?: string; timing?: string; score: number; strength: "strong" | "moderate" | "weak"; stance?: string;
};
export type Report = {
  id: number; created_at: string; headline: string;
  drivers: { claim: string; evidence_ids: string[]; strength: string }[];
  alternatives: string[]; caveats: string[]; unexplained: boolean;
  move: Mover; evidence: Evidence[]; fallback: boolean; notes: string[];
  provider: string | null; model: string | null; disclaimer: string;
};
export type Preset = { id: string; name: string; type: string; base_url: string; needs_key: boolean; docs: string };
export type Provider = { id: number; name: string; preset: string; type: string; base_url: string; key_hint: string | null };
export type Model = { id: string; name: string; free: boolean; context?: number | null };
export type LLMSetting = { scope: string; provider_id: number; provider: string; model: string };
export type Job = { id: number; job: string; started_at: string; finished_at: string | null; ok: boolean | null; detail: string | null };

const ADMIN_KEY = "marketpulse.adminToken";

/** The owner's admin token lives only in this browser (localStorage) and is sent as a header. */
export const adminToken = {
  get: () => (typeof window === "undefined" ? "" : localStorage.getItem(ADMIN_KEY) ?? ""),
  set: (value: string) => (value ? localStorage.setItem(ADMIN_KEY, value) : localStorage.removeItem(ADMIN_KEY)),
};

function headers(extra?: HeadersInit): HeadersInit {
  const token = adminToken.get();
  return { "Content-Type": "application/json", ...(token ? { "X-Admin-Token": token } : {}), ...extra };
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    ...init,
    headers: headers(init?.headers),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : `Request failed (${res.status})`;
    throw new Error(detail);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown) => request<T>(path, { method: "POST", body: JSON.stringify(body ?? {}) }),
  put: <T>(path: string, body: unknown) => request<T>(path, { method: "PUT", body: JSON.stringify(body) }),
  patch: <T>(path: string, body: unknown) => request<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  del: (path: string) => request<void>(path, { method: "DELETE" }),
};

/** POST and read a Server-Sent Events stream, calling onEvent for each event. */
export async function stream(
  path: string,
  body: unknown,
  onEvent: (event: string, data: unknown) => void,
  signal?: AbortSignal,
) {
  const res = await fetch(`${API}${path}`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(body ?? {}),
    signal,
  });
  if (!res.ok || !res.body) {
    const err = await res.json().catch(() => ({}));
    throw new Error(typeof err.detail === "string" ? err.detail : `Request failed (${res.status})`);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let split;
    while ((split = buffer.indexOf("\n\n")) >= 0) {
      const frame = buffer.slice(0, split);
      buffer = buffer.slice(split + 2);
      const event = /^event: (.*)$/m.exec(frame)?.[1] ?? "message";
      const data = /^data: (.*)$/m.exec(frame)?.[1];
      if (data !== undefined) onEvent(event, JSON.parse(data));
    }
  }
}

export const pct = (x: number | null | undefined, digits = 2) =>
  x == null ? "–" : `${x >= 0 ? "+" : ""}${(x * 100).toFixed(digits)}%`;
export const num = (x: number | null | undefined, digits = 2) =>
  x == null ? "–" : x.toLocaleString("en-IN", { maximumFractionDigits: digits });
export const when = (iso: string) =>
  new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });

// ---------- intraday, events, portfolio, watchlist, alerts ----------
export type LivePoint = { time: string; ltp: number; ret: number };
export type LiveMove = { symbol: string; name: string; industry: string; ltp: number; ret: number };
export type Live = { as_of: string | null; count?: number; up?: number; down?: number; gainers?: LiveMove[]; losers?: LiveMove[] };
export type EventRow = Mover & { d1?: number; d5?: number; d20?: number };
export type Drift = { count: number; d1: number | null; d5: number | null; d20: number | null; continued_20d: number | null };
export type EventHistory = {
  symbol: string; from: string; to: string; years: number; count: number; per_year: number;
  universe_median_per_year: number | null; by_year: Record<string, number>; avg_abs_move: number | null;
  after_up: Drift; after_down: Drift; biggest: EventRow[]; note: string;
};
export type XrayHolding = {
  symbol: string; name: string; industry: string; qty: number; price: number; value: number; weight: number;
  day: number; ret_1y: number | null; from_high: number;
};
export type Xray = {
  as_of: string | null; value: number; holdings: XrayHolding[]; unknown: string[];
  exposure: { industry: string; weight: number }[];
  concentration?: { top1: number; top3: number; effective_stocks: number };
  risk?: { volatility: number | null; max_drawdown: number; beta: number | null };
  returns?: Record<"1M" | "3M" | "1Y", number | null>;
  curve?: { time: string; value: number }[]; benchmark?: { name: string; series: { time: string; value: number }[] };
  movers?: Mover[]; news?: (News & { symbol: string })[]; note?: string;
};
export type WatchRow = { symbol: string; name: string | null; close: number | null; ret: number | null; mover: Mover | null; live: LivePoint | null };
export type AlertChannel = { id: number; kind: "telegram" | "email"; label: string; enabled: boolean; target: Record<string, string> };
export type AlertLogItem = { id: number; kind: string; symbol: string; ok: boolean; detail: string | null; message: string; sent_at: string };
export type AppSettings = { intraday_alert_pct: number; mcp_url: string };
