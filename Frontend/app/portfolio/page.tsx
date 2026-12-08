"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { CompareChart, seriesColor } from "@/components/charts";
import { Badge, Button, Card, Delta, ErrorBox, Loading, Stat } from "@/components/ui";
import { api, num, pct, when, type Xray } from "@/lib/api";

const STORE = "marketpulse.portfolio";
const SAMPLE = "INFY 50\nTCS 20\nHDFCBANK 100\nTATASTEEL 400\nRELIANCE 30\nITC 200";

/** "SYMBOL QTY" per line; commas, tabs or spaces all work (paste from a broker's CSV). */
function parse(text: string) {
  return text.split(/\n/).map((l) => l.trim().split(/[\s,;\t]+/)).filter((p) => p.length >= 2 && Number(p[1]) > 0)
    .map(([symbol, qty]) => ({ symbol: symbol.toUpperCase(), qty: Number(qty) }));
}

export default function PortfolioPage() {
  const [text, setText] = useState("");
  const [data, setData] = useState<Xray | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => { setText(localStorage.getItem(STORE) ?? ""); }, []);   // eslint-disable-line react-hooks/set-state-in-effect

  const analyse = async (input = text) => {
    const holdings = parse(input);
    if (!holdings.length) return setError("Enter at least one line like: INFY 50");
    localStorage.setItem(STORE, input);
    setBusy(true); setError("");
    try { setData(await api.post<Xray>("/api/v1/portfolio/xray", { holdings: holdings.slice(0, 100) })); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const d = data;
  const maxExp = Math.max(...(d?.exposure.map((e) => e.weight) ?? [1]));

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Portfolio X-ray</h1>
        <p className="text-sm text-slate-500">See what you really own: industry exposure, concentration, risk and what happened to your holdings.
          Your list stays in this browser and is never stored on the server.</p>
      </div>

      <Card title="Holdings">
        <div className="grid gap-3 md:grid-cols-[1fr_auto]">
          <textarea className="h-36 w-full rounded-lg border border-slate-300 p-3 font-mono text-sm outline-none focus:border-slate-500"
            placeholder={"One per line: SYMBOL QUANTITY\n" + SAMPLE} value={text} onChange={(e) => setText(e.target.value)} aria-label="Holdings" />
          <div className="flex flex-col gap-2">
            <Button onClick={() => analyse()} disabled={busy}>{busy ? "Analysing…" : "Analyse"}</Button>
            <Button kind="ghost" onClick={() => { setText(SAMPLE); analyse(SAMPLE); }}>Try a sample</Button>
          </div>
        </div>
        {error && <div className="mt-3"><ErrorBox message={error} /></div>}
        {d?.unknown.length ? <p className="mt-2 text-xs text-amber-700">Not in the Nifty 500 universe (skipped): {d.unknown.join(", ")}</p> : null}
      </Card>

      {busy && !d && <Loading label="Crunching a year of prices…" />}
      {d && d.holdings.length > 0 && (
        <>
          <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
            <Card><Stat label="Value" value={`₹${num(d.value, 0)}`} sub={`${d.holdings.length} holdings · prices of ${d.as_of}`} /></Card>
            <Card><Stat label="1-year return" value={<Delta value={d.returns?.["1Y"]} />}
              sub={<>1M <Delta value={d.returns?.["1M"]} /> · 3M <Delta value={d.returns?.["3M"]} /></>} /></Card>
            <Card><Stat label="Risk (1 year)" value={d.risk?.volatility != null ? `${(d.risk.volatility * 100).toFixed(1)}% vol` : "–"}
              sub={<>Max drawdown <Delta value={d.risk?.max_drawdown} digits={1} /> · beta {d.risk?.beta?.toFixed(2) ?? "–"}</>} /></Card>
            <Card><Stat label="Concentration" value={`${d.concentration?.effective_stocks.toFixed(1)} effective stocks`}
              sub={`Top holding ${pct(d.concentration?.top1, 0).replace("+", "")} · top 3 ${pct(d.concentration?.top3, 0).replace("+", "")}`} /></Card>
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <Card title="This basket vs Nifty 500 (rebased to 100)" className="lg:col-span-2">
              <CompareChart data={{ Portfolio: { series: d.curve ?? [] }, [d.benchmark?.name ?? "Benchmark"]: { series: d.benchmark?.series ?? [] } }} />
              <div className="mt-2 flex gap-4 text-sm">
                {["Portfolio", d.benchmark?.name].map((l, i) => (
                  <span key={l} className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full" style={{ background: seriesColor(i) }} />{l}</span>
                ))}
              </div>
              <p className="mt-1 text-xs text-slate-500">{d.note}</p>
            </Card>
            <Card title="Industry exposure">
              <ul className="space-y-1.5 text-sm">
                {d.exposure.map((e) => (
                  <li key={e.industry} className="grid grid-cols-[1fr_4.5rem_3rem] items-center gap-2">
                    <Link href={`/industries/${encodeURIComponent(e.industry)}`} className="truncate hover:underline">{e.industry}</Link>
                    <span className="h-2 rounded bg-slate-100"><span className="block h-2 rounded bg-slate-700" style={{ width: `${(e.weight / maxExp) * 100}%` }} /></span>
                    <span className="text-right tabular-nums">{(e.weight * 100).toFixed(0)}%</span>
                  </li>
                ))}
              </ul>
              {d.exposure[0]?.weight > 0.4 && <p className="mt-3 text-xs text-amber-700">Over 40% in one industry: a single sector event moves most of the portfolio.</p>}
            </Card>
          </div>

          <Card title="Holdings">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-slate-500">
                <tr><th className="py-1">Stock</th><th className="text-right">Qty</th><th className="text-right">Price</th><th className="text-right">Value</th>
                  <th className="text-right">Weight</th><th className="text-right">Day</th><th className="text-right">1Y</th><th className="text-right">From 1Y high</th></tr>
              </thead>
              <tbody>
                {d.holdings.map((h) => (
                  <tr key={h.symbol} className="border-t border-slate-100">
                    <td className="py-1.5"><Link href={`/stocks/${encodeURIComponent(h.symbol)}`} className="font-medium hover:underline">{h.symbol}</Link>
                      <div className="text-xs text-slate-500">{h.industry}</div></td>
                    <td className="text-right tabular-nums">{num(h.qty, 0)}</td>
                    <td className="text-right tabular-nums">{num(h.price)}</td>
                    <td className="text-right tabular-nums">{num(h.value, 0)}</td>
                    <td className="text-right tabular-nums">{(h.weight * 100).toFixed(1)}%</td>
                    <td className="text-right"><Delta value={h.day} /></td>
                    <td className="text-right"><Delta value={h.ret_1y} /></td>
                    <td className="text-right"><Delta value={h.from_high} digits={1} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>

          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="Abnormal moves in your holdings (latest day)">
              {!d.movers?.length ? <p className="text-sm text-slate-500">None. Your holdings moved within their normal ranges.</p> : (
                <ul className="space-y-1 text-sm">{d.movers.map((m) => (
                  <li key={m.id} className="flex justify-between"><span><b>{m.symbol}</b> <Delta value={m.ret} /> · z {m.z.toFixed(1)}</span>
                    <Link className="text-emerald-700 hover:underline" href={`/movers/${m.id}`}>Why? →</Link></li>))}</ul>
              )}
            </Card>
            <Card title="Filings and news (7 days)">
              {!d.news?.length ? <p className="text-sm text-slate-500">Nothing linked to your holdings this week.</p> : (
                <ul className="space-y-2 text-sm">{d.news.slice(0, 10).map((n) => (
                  <li key={n.id}><Badge>{n.symbol}</Badge> <a href={n.url} target="_blank" rel="noreferrer" className="hover:underline">{n.title}</a>
                    <div className="text-xs text-slate-500">{n.source} · {when(n.published_at)}</div></li>))}</ul>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
