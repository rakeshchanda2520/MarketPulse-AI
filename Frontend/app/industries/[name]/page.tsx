"use client";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useState } from "react";
import { CompareChart, seriesColor } from "@/components/charts";
import { Card, Delta, ErrorBox, Loading, Stat, StockList, useApi } from "@/components/ui";

type Point = { time: string; value: number };
type Trend = {
  industry: string; from: string; to: string; sessions: number;
  series: Point[]; benchmark: { name: string; series: Point[]; from: string | null };
  ret: number; benchmark_ret: number | null; up: number; down: number;
  stocks: { symbol: string; name: string; ret: number; day: number | null; partial: boolean }[];
};

const PERIODS = [["1M", 21], ["3M", 63], ["6M", 126], ["1Y", 248], ["3Y", 745], ["5Y", 1240]] as const;

export default function IndustryPage() {
  const router = useRouter();
  const name = decodeURIComponent(useParams<{ name: string }>().name);
  const [sessions, setSessions] = useState(248);
  const trend = useApi<Trend>(`/api/v1/industries/${encodeURIComponent(name)}?sessions=${sessions}`);
  const all = useApi<string[]>("/api/v1/industries");
  const t = trend.data;

  // Up to 3 companies overlaid on the chart; the selection resets when the industry changes.
  const [pick, setPick] = useState<{ industry: string; symbols: string[] }>({ industry: name, symbols: [] });
  const symbols = pick.industry === name ? pick.symbols : [];
  const toggle = (sym: string) => setPick({
    industry: name,
    symbols: symbols.includes(sym) ? symbols.filter((s) => s !== sym) : [...symbols, sym].slice(-3),
  });
  const compare = useApi<Record<string, { series: Point[]; return: number }>>(symbols.length
    ? `/api/v1/stocks/compare?symbols=${encodeURIComponent(symbols.join(","))}&sessions=${sessions}` : null);
  const colors = Object.fromEntries(symbols.map((s, i) => [s, seriesColor(i + 2)]));
  const lines = t ? [
    { label: name, series: t.series, ret: t.ret },
    { label: t.benchmark.name, series: t.benchmark.series, ret: t.benchmark_ret },
    ...symbols.flatMap((s) => compare.data?.[s] ? [{ label: s, series: compare.data[s].series, ret: compare.data[s].return }] : []),
  ] : [];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-sm text-slate-500"><Link href="/" className="hover:underline">Overview</Link> / industry</p>
          <h1 className="text-2xl font-semibold">{name}</h1>
          <p className="text-sm text-slate-500">Equal-weighted index of its Nifty 500 stocks, adjusted for splits and bonuses</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="Industry" className="rounded-md border border-slate-300 bg-white px-2 py-1 text-sm" value={name}
            onChange={(e) => router.push(`/industries/${encodeURIComponent(e.target.value)}`)}>
            {(all.data ?? [name]).map((i) => <option key={i}>{i}</option>)}
          </select>
          <div className="flex overflow-hidden rounded-md border border-slate-300" role="group" aria-label="Period">
            {PERIODS.map(([label, n]) => (
              <button key={label} onClick={() => setSessions(n)} aria-pressed={sessions === n}
                className={`px-2.5 py-1 text-sm ${sessions === n ? "bg-slate-900 text-white" : "bg-white text-slate-600 hover:bg-slate-50"}`}>
                {label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {trend.error && <ErrorBox message={trend.error} />}
      {!t ? <Loading /> : (
        <>
          <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
            <Card><Stat label={`${name} index`} value={<Delta value={t.ret} />} sub={`${t.from} → ${t.to}`} /></Card>
            <Card><Stat label={t.benchmark.name} value={<Delta value={t.benchmark_ret} />}
              sub={t.benchmark_ret == null ? `NSE index data only from ${t.benchmark.from ?? "n/a"}` : "Benchmark, same window"} /></Card>
            <Card><Stat label="Relative performance" value={<Delta value={t.benchmark_ret == null ? null : t.ret - t.benchmark_ret} />}
              sub={t.benchmark_ret == null ? "Needs benchmark for the full window" : "Industry minus benchmark"} /></Card>
            <Card><Stat label="Stocks up / down" value={`${t.up} / ${t.down}`} sub={`${t.stocks.length} stocks in the universe`} /></Card>
          </div>

          <Card title="Trend (rebased to 100)" className={trend.loading ? "opacity-60" : ""}>
            <CompareChart data={Object.fromEntries(lines.map((l) => [l.label, { series: l.series }]))} />
            <div className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-sm">
              {lines.map((l, i) => (
                <span key={l.label} className="flex items-center gap-1.5">
                  <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: seriesColor(i) }} />
                  {l.label} <Delta value={l.ret} />
                </span>
              ))}
              {symbols.length === 0 && <span className="text-slate-500">Tip: press + next to a company below to add it to this chart.</span>}
            </div>
            {t.benchmark_ret == null && t.benchmark.from && (
              <p className="mt-2 text-xs text-slate-500">The {t.benchmark.name} line starts on {t.benchmark.from} (the start of NSE&apos;s index history) at the industry line&apos;s level, so you can compare from there.</p>
            )}
            {t.sessions < sessions * 0.6 && (
              <p className="mt-2 text-xs text-amber-700">Only {t.sessions} sessions of history are stored so far; longer periods fill in as the 5-year load completes.</p>
            )}
          </Card>

          <Card title="Stocks ranked by return over the period" action={symbols.length > 0 &&
            <button className="text-xs text-slate-500 hover:underline" onClick={() => setPick({ industry: name, symbols: [] })}>Clear chart</button>}>
            <StockList header={["Last day", "Period"]} picked={colors} onPick={toggle} rows={t.stocks.map((s) => ({
              symbol: s.symbol, sub: s.partial ? `${s.name} · shorter history` : s.name, change: s.ret,
              extra: <Delta value={s.day} />,
            }))} />
          </Card>
        </>
      )}
    </div>
  );
}
