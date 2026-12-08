"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, num, when, type Job, type Live, type Overview } from "@/lib/api";
import { Badge, Button, Card, Delta, ErrorBox, Loading, Markdown, Stat, StockList, useAdmin, useApi } from "@/components/ui";

type Brief = { date: string; markdown: string; narrative: string | null; model: string | null };

/** Shown while the intraday recorder has data for today (market hours). */
function LiveCard() {
  const live = useApi<Live>("/api/v1/live");
  const { reload } = live;
  useEffect(() => {
    const t = setInterval(reload, 60_000);           // snapshots arrive every 5 minutes; a 1-minute refresh is plenty
    return () => clearInterval(t);
  }, [reload]);
  const l = live.data;
  if (!l?.as_of) return null;
  const rows = (xs: Live["gainers"]) => xs?.slice(0, 5).map((m) => ({ symbol: m.symbol, sub: m.industry, value: m.ltp, change: m.ret })) ?? [];
  return (
    <Card title={<span className="flex items-center gap-2"><span className="h-2 w-2 animate-pulse rounded-full bg-rose-500" />Live now</span>}
      action={<span className="text-xs text-slate-500">{l.up} up / {l.down} down · as of {when(l.as_of)} (delayed 1–3 min)</span>}>
      <div className="grid gap-6 md:grid-cols-2">
        <StockList rows={rows(l.gainers)} header={["Price", "Today"]} />
        <StockList rows={rows(l.losers)} header={["Price", "Today"]} />
      </div>
    </Card>
  );
}

/** Shown until the first data load has finished. Starts the setup job and polls its status. */
function SetupPanel({ onDone }: { onDone: () => void }) {
  const jobs = useApi<Job[]>("/api/v1/jobs");
  const running = jobs.data?.find((j) => j.job === "setup" && j.ok === null);
  const failed = jobs.data?.find((j) => j.job === "setup" && j.ok === false);
  const { reload } = jobs;
  useEffect(() => {
    if (!running) return;
    const t = setInterval(reload, 5000);
    return () => clearInterval(t);
  }, [running, reload]);
  useEffect(() => { if (jobs.data?.[0]?.job === "setup" && jobs.data[0].ok) onDone(); }, [jobs.data, onDone]);

  return (
    <Card title="Welcome">
      <p className="mb-3 text-sm text-slate-600">
        No market data yet. The first load pulls the Nifty 500 universe, 12 months of end-of-day history from NSE&apos;s
        MCP server, today&apos;s news and filings, then detects abnormal moves. It takes about 10–15 minutes.
      </p>
      {running ? <Loading label={`Loading data… started ${new Date(running.started_at).toLocaleTimeString()}`} />
        : <Button onClick={() => api.post("/api/v1/jobs/setup").then(() => setTimeout(reload, 800))}>Load market data</Button>}
      {failed && !running && <div className="mt-3"><ErrorBox message={`Last attempt failed: ${failed.detail}`} /></div>}
    </Card>
  );
}

function BriefCard({ day }: { day: string }) {
  const { admin } = useAdmin();
  const brief = useApi<Brief>(`/api/v1/market/brief?day=${day}`);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const generate = async () => {
    setBusy(true); setError("");
    try { await api.post(`/api/v1/market/brief?day=${day}`); brief.reload(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  const narrative = brief.data?.narrative;
  // The AI summary lives in a hover/focus popover so it doesn't push the brief down.
  const action = narrative ? (
    <div className="flex items-center gap-1">
      <div className="group relative">
        <button className="flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-800 hover:bg-emerald-100"
          aria-describedby="ai-summary">✦ AI summary</button>
        <div id="ai-summary" role="tooltip"
          className="invisible absolute right-0 top-full z-30 mt-2 w-80 rounded-xl border border-slate-200 bg-white p-3 text-sm leading-relaxed text-slate-700 opacity-0 shadow-xl transition group-focus-within:visible group-focus-within:opacity-100 group-hover:visible group-hover:opacity-100">
          <p>{narrative}</p>
          <p className="mt-2 text-xs text-slate-500">Checked against the data · {brief.data?.model}</p>
        </div>
      </div>
      {admin && <button onClick={generate} disabled={busy} title="Rewrite the AI summary" aria-label="Rewrite the AI summary"
        className="rounded-full px-2 py-1 text-xs text-slate-500 hover:bg-slate-100 disabled:opacity-50">{busy ? "…" : "↻"}</button>}
    </div>
  ) : admin ? (
    <Button kind="ghost" onClick={generate} disabled={busy}>{busy ? "Writing…" : "✦ AI summary"}</Button>
  ) : null;
  return (
    <Card title="Daily brief" action={action}>
      {error && <div className="mb-3"><ErrorBox message={error} /></div>}
      {brief.data ? <Markdown text={brief.data.markdown} /> : <Loading />}
    </Card>
  );
}

function StockTable({ rows }: { rows: Overview["gainers"] }) {
  return <StockList rows={rows.map((r) => ({ symbol: r.symbol, sub: r.industry, value: r.close, change: r.ret }))} />;
}

export default function OverviewPage() {
  const days = useApi<string[]>("/api/v1/market/days");
  const [day, setDay] = useState<string>("");
  const selected = day || days.data?.[0] || "";
  const ov = useApi<Overview>(selected ? `/api/v1/market/overview?day=${selected}` : null);

  if (days.loading) return <Loading />;
  if (days.error) return <ErrorBox message={`Backend not reachable: ${days.error}. Is it running on port 8010?`} />;
  if (!days.data?.length) return <SetupPanel onDone={days.reload} />;
  if (ov.error) return <ErrorBox message={ov.error} />;
  if (!ov.data) return <Loading />;

  const o = ov.data;
  const vix = o.mood.india_vix;
  const maxSector = Math.max(...o.sectors.map((s) => Math.abs(s.avg_ret)), 0.001);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-2xl font-semibold">Market overview</h1>
          <p className="text-sm text-slate-500">
            {o.universe.name.toUpperCase()} · {o.universe.count} stocks · NSE end-of-day {o.date}
            {o.freshness.news && ` · news updated ${new Date(o.freshness.news).toLocaleTimeString()}`}
          </p>
        </div>
        <label className="text-sm text-slate-600">Trading day{" "}
          <select className="rounded-md border border-slate-300 bg-white px-2 py-1" value={selected} onChange={(e) => setDay(e.target.value)}>
            {days.data.map((d) => <option key={d}>{d}</option>)}
          </select>
        </label>
      </div>

      <LiveCard />

      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        {Object.entries(o.mood.benchmarks ?? {}).slice(0, 2).map(([name, b]) => (
          <Card key={name}><Stat label={name} value={num(b.close)} sub={<Delta value={b.change_pct / 100} />} /></Card>
        ))}
        <Card><Stat label="Advances / declines" value={`${o.breadth.advances} / ${o.breadth.declines}`}
          sub={`A/D ratio ${o.breadth.ad_ratio}${o.mood.stock_breadth ? ` · ${o.mood.stock_breadth.reading}` : ""}`} /></Card>
        <Card><Stat label="India VIX" value={vix ? num(vix.level) : "–"} sub={vix ? <Delta value={vix.change_1d_pct / 100} /> : null} /></Card>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <Card title={`Abnormal movers (${o.movers.length})`} className="lg:col-span-2">
          <p className="mb-2 text-xs text-slate-500">
            Moves far outside each stock&apos;s normal range after removing the market effect (z-score ≥ 2.5, volume ≥ 1.5×).
            Split and bonus days are excluded.
          </p>
          {o.movers.length === 0 ? <p className="text-sm text-slate-500">No stock-specific abnormal moves on this day.</p> : (
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-slate-500">
                <tr><th className="py-1">Stock</th><th>Move</th><th>Stock-specific</th><th>z</th><th>Volume</th><th /></tr>
              </thead>
              <tbody>
                {o.movers.map((m) => (
                  <tr key={m.id} className="border-t border-slate-100">
                    <td className="py-1.5">
                      <Link className="font-medium hover:underline" href={`/stocks/${encodeURIComponent(m.symbol)}`}>{m.symbol}</Link>
                      <div className="max-w-56 truncate text-xs text-slate-500">{m.industry}</div>
                    </td>
                    <td><Delta value={m.ret} /></td>
                    <td><Delta value={m.idio_part} /></td>
                    <td className="tabular-nums">{m.z.toFixed(1)}</td>
                    <td className="tabular-nums">{m.vol_ratio.toFixed(1)}×</td>
                    <td className="text-right"><Link href={`/movers/${m.id}`} className="rounded-md bg-slate-900 px-2 py-1 text-xs text-white hover:bg-slate-700">Why?</Link></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
        <BriefCard day={o.date} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Top gainers"><StockTable rows={o.gainers} /></Card>
        <Card title="Top losers"><StockTable rows={o.losers} /></Card>
        <Card title="Industries (average move)" action={<span className="text-xs text-slate-500">click for trend</span>}>
          <ul className="space-y-1.5 text-sm">
            {o.sectors.map((s) => (
              <li key={s.industry} className="grid grid-cols-[1fr_5rem_4.5rem] items-center gap-2">
                <Link href={`/industries/${encodeURIComponent(s.industry)}`} className="truncate hover:underline"
                  title={`${s.up} up, ${s.down} down of ${s.count}. Click for the trend.`}>{s.industry}</Link>
                <span className="h-2 rounded bg-slate-100">
                  <span className={`block h-2 rounded ${s.avg_ret >= 0 ? "bg-emerald-500" : "bg-rose-500"}`}
                    style={{ width: `${(Math.abs(s.avg_ret) / maxSector) * 100}%` }} />
                </span>
                <span className="text-right"><Delta value={s.avg_ret} /></span>
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <p className="text-xs text-slate-500"><Badge>Note</Badge> Figures are computed from NSE data. Gainers and losers are adjusted for known splits and bonuses.</p>
    </div>
  );
}
