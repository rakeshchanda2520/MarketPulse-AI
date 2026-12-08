"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Button, Card, Delta, ErrorBox, inputCls, Loading, useAdmin, useApi } from "@/components/ui";
import { api, num, when, type AlertChannel, type AlertLogItem, type AppSettings, type WatchRow } from "@/lib/api";

export default function WatchlistPage() {
  const { admin } = useAdmin();
  const list = useApi<{ date: string | null; items: WatchRow[] }>("/api/v1/watchlist");
  const channels = useApi<AlertChannel[]>(admin ? "/api/v1/alerts/channels" : null);
  const log = useApi<AlertLogItem[]>(admin ? "/api/v1/alerts/log" : null);
  const app = useApi<AppSettings>("/api/v1/settings/app");
  const [symbol, setSymbol] = useState("");
  const [error, setError] = useState("");

  const add = async () => {
    const s = symbol.trim().toUpperCase();
    if (!s) return;
    try { await api.post("/api/v1/watchlist", { symbol: s }); setSymbol(""); setError(""); list.reload(); }
    catch (e) { setError((e as Error).message); }
  };
  const remove = (s: string) => api.del(`/api/v1/watchlist/${encodeURIComponent(s)}`).then(list.reload);
  const setThreshold = (v: number) => api.put("/api/v1/settings/app", { intraday_alert_pct: v }).then(app.reload);
  const active = channels.data?.filter((c) => c.enabled) ?? [];

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Watchlist and alerts</h1>
        <p className="text-sm text-slate-500">
          Get a Telegram or email alert when a stock you follow makes an abnormal move, files something important with NSE,
          or crosses your intraday threshold.
        </p>
      </div>

      {admin && active.length === 0 && (
        <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
          No alert channel yet. <Link href="/settings#alerts" className="font-medium underline">Add Telegram or email in Settings</Link> to receive alerts.
        </p>
      )}

      <Card title={`Watching ${list.data?.items.length ?? 0} stocks`} action={admin &&
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); add(); }}>
          <input className={inputCls} placeholder="Add symbol, e.g. RELIANCE" value={symbol} maxLength={32}
            onChange={(e) => setSymbol(e.target.value)} aria-label="Symbol to watch" />
          <Button type="submit">Add</Button>
        </form>}>
        {error && <div className="mb-3"><ErrorBox message={error} /></div>}
        {list.loading && !list.data ? <Loading /> : list.data?.items.length === 0 ? (
          <p className="text-sm text-slate-500">Nothing yet. Add a few stocks you care about.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-slate-500">
              <tr><th className="py-1">Stock</th><th className="text-right">Close ({list.data?.date})</th><th className="text-right">Day</th>
                <th className="text-right">Live (delayed)</th><th>Signal</th><th /></tr>
            </thead>
            <tbody>
              {list.data?.items.map((w) => (
                <tr key={w.symbol} className="border-t border-slate-100">
                  <td className="py-2"><Link href={`/stocks/${encodeURIComponent(w.symbol)}`} className="font-medium hover:underline">{w.symbol}</Link>
                    <div className="text-xs text-slate-500">{w.name}</div></td>
                  <td className="text-right tabular-nums">{num(w.close)}</td>
                  <td className="text-right"><Delta value={w.ret} /></td>
                  <td className="text-right">{w.live ? <><Delta value={w.live.ret} /> <span className="text-xs text-slate-400">{when(w.live.time)}</span></> : <span className="text-xs text-slate-400">market closed</span>}</td>
                  <td>{w.mover ? <Link href={`/movers/${w.mover.id}`}><Badge tone="moderate">abnormal move · z {w.mover.z.toFixed(1)}</Badge></Link> : <span className="text-xs text-slate-400">normal</span>}</td>
                  <td className="text-right">{admin && <button onClick={() => remove(w.symbol)} className="text-xs text-slate-500 hover:text-rose-600" aria-label={`Remove ${w.symbol}`}>Remove</button>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>

      {admin && <div className="grid gap-4 lg:grid-cols-3">
        <Card title="What triggers an alert">
          <ul className="space-y-2 text-sm">
            <li><b>Abnormal move</b>: after the evening end-of-day run, with the top evidence and a link to the full explanation.</li>
            <li><b>Important filing</b>: results, board outcomes, deals, orders or ratings filed with NSE (checked every 5 minutes).</li>
            <li><b>Intraday move</b>: the stock crosses ±
              <select className="mx-1 rounded border border-slate-300 px-1" value={app.data?.intraday_alert_pct ?? 4}
                onChange={(e) => setThreshold(Number(e.target.value))} aria-label="Intraday alert threshold">
                {[2, 3, 4, 5, 7, 10].map((v) => <option key={v} value={v}>{v}%</option>)}
              </select>
              during market hours (once per day).</li>
          </ul>
          <p className="mt-3 text-xs text-slate-500">Each alert is sent once per channel. Alerts describe what happened; they are not advice.</p>
        </Card>
        <Card title="Recent alerts" className="lg:col-span-2">
          {!log.data?.length ? <p className="text-sm text-slate-500">No alerts sent yet.</p> : (
            <ul className="divide-y divide-slate-100 text-sm">
              {log.data.slice(0, 15).map((a) => (
                <li key={a.id} className="py-2">
                  <div className="flex items-center gap-2">
                    <Badge tone={a.ok ? "strong" : undefined}>{a.ok ? a.kind : "failed"}</Badge>
                    <b>{a.symbol}</b><span className="text-xs text-slate-500">{when(a.sent_at)}</span>
                  </div>
                  <p className="mt-1 line-clamp-2 whitespace-pre-line text-slate-600">{a.ok ? a.message : a.detail}</p>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>}
    </div>
  );
}
