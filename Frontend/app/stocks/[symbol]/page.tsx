"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { CompareChart, IntradayChart, PriceChart, seriesColor } from "@/components/charts";
import { Badge, Button, Card, Delta, ErrorBox, inputCls, Loading, Stat, useAdmin, useApi } from "@/components/ui";
import { api, num, when, type EventHistory, type LivePoint, type Profile, type WatchRow } from "@/lib/api";

type Comparison = Record<string, { series: { time: string; value: number }[]; return: number; max_drawdown: number }>;

function Compare({ symbol }: { symbol: string }) {
  const [input, setInput] = useState("");
  const [symbols, setSymbols] = useState<string>(symbol);
  const [sessions, setSessions] = useState(126);
  const data = useApi<Comparison>(`/api/v1/stocks/compare?symbols=${encodeURIComponent(symbols)}&sessions=${sessions}`);
  const add = () => {
    const extra = input.toUpperCase().split(/[\s,]+/).filter((s) => /^[A-Z0-9&-]{1,32}$/.test(s));
    setSymbols([...new Set([symbol, ...extra])].slice(0, 10).join(","));
  };
  return (
    <Card title="Compare (split-adjusted, rebased to 100)" action={
      <select aria-label="Period" className="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm" value={sessions}
        onChange={(e) => setSessions(Number(e.target.value))}>
        {[["6M", 126], ["1Y", 248], ["3Y", 745], ["5Y", 1240]].map(([label, n]) => <option key={label} value={n}>{label}</option>)}
      </select>}>
      <div className="mb-3 flex gap-2">
        <input className={inputCls} placeholder="Add symbols, e.g. TCS, WIPRO" value={input}
          onChange={(e) => setInput(e.target.value)} onKeyDown={(e) => e.key === "Enter" && add()} />
        <Button kind="ghost" onClick={add}>Compare</Button>
      </div>
      {data.error && <ErrorBox message={data.error} />}
      {data.data && Object.keys(data.data).length > 0 && (
        <>
          <CompareChart data={data.data} />
          <div className="mt-2 flex flex-wrap gap-4 text-sm">
            {Object.entries(data.data).map(([s, d], i) => (
              <span key={s} className="flex items-center gap-1.5">
                <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: seriesColor(i) }} />
                <strong>{s}</strong> <Delta value={d.return} />
                <span className="text-xs text-slate-500">max drawdown <Delta value={d.max_drawdown} digits={1} /></span>
              </span>
            ))}
          </div>
        </>
      )}
    </Card>
  );
}

function WatchButton({ symbol }: { symbol: string }) {
  const { admin } = useAdmin();
  const list = useApi<{ items: WatchRow[] }>("/api/v1/watchlist");
  const watching = list.data?.items.some((w) => w.symbol === symbol);
  const toggle = () => (watching
    ? api.del(`/api/v1/watchlist/${encodeURIComponent(symbol)}`)
    : api.post("/api/v1/watchlist", { symbol })).then(list.reload);
  if (!admin) return null;
  return <Button kind={watching ? "primary" : "ghost"} onClick={toggle}>{watching ? "★ Watching" : "☆ Watch & alert"}</Button>;
}

function Intraday({ symbol }: { symbol: string }) {
  const path = useApi<LivePoint[]>(`/api/v1/stocks/${encodeURIComponent(symbol)}/intraday`);
  if (!path.data?.length) return null;
  const last = path.data.at(-1)!;
  return (
    <Card title="Today, every 5 minutes (delayed 1–3 min)" action={<span className="text-sm">₹{num(last.ltp)} <Delta value={last.ret} /> · {when(last.time)}</span>}>
      <IntradayChart points={path.data} />
    </Card>
  );
}

function Events({ symbol }: { symbol: string }) {
  const h = useApi<EventHistory>(`/api/v1/stocks/${encodeURIComponent(symbol)}/events`);
  if (!h.data) return null;
  const e = h.data;
  const row = (label: string, d: EventHistory["after_up"]) => (
    <tr className="border-t border-slate-100"><td className="py-1.5">{label} <span className="text-xs text-slate-400">({d.count})</span></td>
      <td className="text-right"><Delta value={d.d1} /></td><td className="text-right"><Delta value={d.d5} /></td>
      <td className="text-right"><Delta value={d.d20} /></td>
      <td className="text-right tabular-nums">{d.continued_20d == null ? "–" : `${(d.continued_20d * 100).toFixed(0)}%`}</td></tr>
  );
  return (
    <Card title={`Event history (${e.from.slice(0, 4)}–${e.to.slice(0, 4)})`}>
      <div className="grid gap-4 md:grid-cols-3">
        <div className="space-y-1 text-sm">
          <p><b className="text-2xl">{e.count}</b> abnormal moves in {e.years} years</p>
          <p className="text-slate-600">{e.per_year} per year vs {e.universe_median_per_year?.toFixed(1) ?? "–"} for the typical Nifty 500 stock
            {e.universe_median_per_year && e.per_year > e.universe_median_per_year * 1.5 ? ": an eventful stock." : "."}</p>
          <p className="text-slate-600">Average size of those moves: {e.avg_abs_move ? `${(e.avg_abs_move * 100).toFixed(1)}%` : "–"}</p>
          <div className="flex flex-wrap gap-1 pt-1">{Object.entries(e.by_year).map(([y, n]) => <Badge key={y}>{y}: {n}</Badge>)}</div>
        </div>
        <div className="md:col-span-2">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-slate-500"><tr><th>What happened next, on average</th><th className="text-right">+1 day</th>
              <th className="text-right">+5 days</th><th className="text-right">+20 days</th><th className="text-right">Kept going (20d)</th></tr></thead>
            <tbody>{row("After abnormal rises", e.after_up)}{row("After abnormal falls", e.after_down)}</tbody>
          </table>
          <p className="mt-2 text-xs text-slate-500">{e.note}</p>
        </div>
      </div>
      {e.biggest.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2 text-xs">
          <span className="text-slate-500">Biggest:</span>
          {e.biggest.map((m) => <Link key={m.id} href={`/movers/${m.id}`} className="rounded-full border border-slate-200 px-2 py-0.5 hover:bg-slate-50">
            {m.date} <Delta value={m.ret} /></Link>)}
        </div>
      )}
    </Card>
  );
}

export default function StockPage() {
  const symbol = decodeURIComponent(useParams<{ symbol: string }>().symbol);
  const p = useApi<Profile>(`/api/v1/stocks/${encodeURIComponent(symbol)}`);
  if (p.error) return <ErrorBox message={p.error} />;
  if (!p.data) return <Loading />;
  const s = p.data;
  if (!s.bars.length) return <ErrorBox message={`No price history for ${symbol} yet.`} />;
  const r = s.returns;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">{s.symbol} <span className="text-base font-normal text-slate-500">{s.name}</span></h1>
          <p className="text-sm text-slate-500">{s.industry} · ISIN {s.isin}</p>
        </div>
        <div className="flex items-end gap-4 text-right">
          <WatchButton symbol={s.symbol} />
          <div>
          <div className="text-3xl font-semibold tabular-nums">₹{num(s.last.close)}</div>
          <div className="text-sm"><Delta value={s.last.ret} /> · {s.last.date}{" "}
            {!s.last.final && <Badge tone="moderate">provisional (delayed intraday)</Badge>}</div>
          </div>
        </div>
      </div>

      <Intraday symbol={s.symbol} />

      <Card>
        <PriceChart bars={s.bars} />
        <p className="mt-1 text-xs text-slate-500">Raw NSE prices (not adjusted for splits/bonuses). Blue: SMA 50 · Purple: SMA 200.</p>
      </Card>

      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <Card><Stat label="52-week range" value={`${num(s.range_52w.low)} – ${num(s.range_52w.high)}`}
          sub={`${((s.last.close / s.range_52w.high - 1) * 100).toFixed(1)}% from high`} /></Card>
        <Card><Stat label="SMA 50 / 200" value={`${num(s.sma50)} / ${num(s.sma200)}`}
          sub={s.sma200 ? (s.last.close > s.sma200 ? "Above 200-day average" : "Below 200-day average") : "Needs more history"} /></Card>
        <Card><Stat label="Volume vs 20-day median" value={s.volume.ratio ? `${s.volume.ratio.toFixed(1)}×` : "–"}
          sub={`Avg ${num(s.volume.avg20, 0)} shares`} /></Card>
        <Card>
          <div className="text-xs text-slate-500">Return vs Nifty 500</div>
          <table className="mt-1 w-full text-sm">
            <tbody>
              {(["1M", "3M", "6M", "1Y", "3Y", "5Y"] as const).map((k) => (
                <tr key={k} title={r[k]?.from ? `Measured from ${r[k]?.from}` : "Not enough history"}><td className="text-slate-500">{k}</td><td className="text-right"><Delta value={r[k]?.stock} /></td>
                  <td className="text-right text-slate-500"><Delta value={r[k]?.benchmark} /></td></tr>
              ))}
            </tbody>
          </table>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="News and filings (30 days)">
          {s.news.length === 0 ? <p className="text-sm text-slate-500">No linked items yet. The collector keeps adding them every 5 minutes.</p> : (
            <ul className="space-y-2 text-sm">
              {s.news.map((n) => (
                <li key={n.id}>
                  <a href={n.url} target="_blank" rel="noreferrer" className="hover:underline">{n.title}</a>
                  <div className="text-xs text-slate-500">{n.source} · {when(n.published_at)}{n.category ? ` · ${n.category}` : ""}</div>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <div className="space-y-4">
          <Card title="Abnormal moves">
            {s.movers.length === 0 ? <p className="text-sm text-slate-500">None detected in the stored history.</p> : (
              <ul className="space-y-1 text-sm">
                {s.movers.map((m) => (
                  <li key={m.id} className="flex justify-between">
                    <span>{m.date} · <Delta value={m.ret} /> · z {m.z.toFixed(1)}</span>
                    <Link className="text-emerald-700 hover:underline" href={`/movers/${m.id}`}>Explain →</Link>
                  </li>
                ))}
              </ul>
            )}
          </Card>
          <Card title="Corporate actions">
            {s.corporate_actions.length === 0 ? <p className="text-sm text-slate-500">None recorded.</p> : (
              <ul className="space-y-1 text-sm">
                {s.corporate_actions.map((a) => <li key={a.ex_date + a.purpose}>{a.ex_date} · {a.purpose}</li>)}
              </ul>
            )}
          </Card>
        </div>
      </div>

      <Events symbol={s.symbol} />
      <Compare symbol={s.symbol} />
    </div>
  );
}
