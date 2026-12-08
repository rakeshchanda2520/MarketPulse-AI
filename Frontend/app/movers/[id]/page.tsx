"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { Badge, Button, Card, Delta, ErrorBox, Loading, useApi } from "@/components/ui";
import { stream, type Mover, type Report } from "@/lib/api";

type Step = { node: string; label: string; evidence?: number; errors?: string[] };

function Decomposition({ m }: { m: Mover }) {
  const parts = [
    { label: "Market (beta-adjusted)", value: m.mkt_part },
    { label: "Industry peers", value: m.sector_part },
    { label: "Stock-specific", value: m.idio_part },
  ];
  return (
    <div className="grid grid-cols-3 gap-3 text-sm">
      {parts.map((p) => (
        <div key={p.label} className="rounded-lg bg-slate-50 p-3">
          <div className="text-xs text-slate-500">{p.label}</div>
          <div className="text-lg font-semibold"><Delta value={p.value} /></div>
        </div>
      ))}
    </div>
  );
}

function ReportView({ report }: { report: Report }) {
  const byId = Object.fromEntries(report.evidence.map((e) => [e.id, e]));
  return (
    <div className="space-y-4">
      <Card title="Explanation" action={report.fallback ? <Badge>rule-based</Badge> : <Badge tone="strong">verified AI draft</Badge>}>
        <p className="text-lg font-medium">{report.headline}</p>
        {report.unexplained && (
          <p className="mt-2 rounded-lg bg-amber-50 p-2 text-sm text-amber-800">
            No identifiable catalyst with solid evidence. That is a valid answer, not a failure.
          </p>
        )}
        <ul className="mt-4 space-y-3">
          {report.drivers.map((d, i) => (
            <li key={i} className="rounded-lg border border-slate-200 p-3">
              <div className="flex items-start justify-between gap-3">
                <p className="text-sm">{d.claim}</p>
                <Badge tone={d.strength}>{d.strength}</Badge>
              </div>
              <div className="mt-1 flex flex-wrap gap-2 text-xs text-slate-500">
                {d.evidence_ids.map((id) => <a key={id} href={`#${id}`} className="font-mono hover:underline">{id}: {byId[id]?.source}</a>)}
              </div>
            </li>
          ))}
        </ul>
        {report.alternatives.length > 0 && (
          <div className="mt-4 text-sm"><h3 className="font-semibold">Alternative explanations</h3>
            <ul className="list-disc pl-5">{report.alternatives.map((a, i) => <li key={i}>{a}</li>)}</ul></div>
        )}
        {report.caveats.length > 0 && (
          <div className="mt-3 text-sm text-slate-600"><h3 className="font-semibold text-slate-900">Caveats</h3>
            <ul className="list-disc pl-5">{report.caveats.map((c, i) => <li key={i}>{c}</li>)}</ul></div>
        )}
        <p className="mt-4 text-xs text-slate-500">
          {report.model ? `${report.provider} / ${report.model}` : "No LLM used"} · {new Date(report.created_at).toLocaleString()} · {report.disclaimer}
        </p>
        {report.notes?.length > 0 && <p className="mt-1 text-xs text-amber-700">{report.notes.join(" · ")}</p>}
      </Card>

      <Card title={`Evidence (${report.evidence.length})`}>
        <p className="mb-2 text-xs text-slate-500">Scores come from rules (source type × timing × stance), never from the LLM.</p>
        <ul className="divide-y divide-slate-100">
          {report.evidence.map((e) => (
            <li key={e.id} id={e.id} className="flex gap-3 py-2 text-sm">
              <span className="w-8 font-mono text-slate-400">{e.id}</span>
              <div className="flex-1">
                {e.url ? <a href={e.url} target="_blank" rel="noreferrer" className="hover:underline">{e.title}</a> : e.title}
                <div className="text-xs text-slate-500">
                  {e.source} · {e.kind}{e.published_at ? ` · ${e.published_at}` : ""}{e.timing ? ` · ${e.timing}` : ""}
                  {e.stance ? ` · ${e.stance}` : ""}{e.category ? ` · ${e.category}` : ""}
                </div>
              </div>
              <Badge tone={e.strength}>{e.score.toFixed(2)}</Badge>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

export default function MoverPage() {
  const id = useParams<{ id: string }>().id;
  const data = useApi<{ mover: Mover; explanation: Report | null }>(`/api/v1/movers/${id}`);
  const [steps, setSteps] = useState<Step[]>([]);
  const [report, setReport] = useState<Report | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);

  const run = async () => {
    abort.current = new AbortController();
    setRunning(true); setSteps([]); setError("");
    try {
      await stream(`/api/v1/movers/${id}/explain`, {}, (event, payload) => {
        if (event === "step") setSteps((s) => [...s, payload as Step]);
        if (event === "report") setReport(payload as Report);
        if (event === "error") setError(String(payload));
      }, abort.current.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError((e as Error).message);
    } finally { setRunning(false); }
  };

  if (data.error) return <ErrorBox message={data.error} />;
  if (!data.data) return <Loading />;
  const m = data.data.mover;
  const shown = report ?? data.data.explanation;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-sm text-slate-500"><Link href="/" className="hover:underline">Overview</Link> / abnormal move</p>
          <h1 className="text-2xl font-semibold">
            Why did <Link className="hover:underline" href={`/stocks/${encodeURIComponent(m.symbol)}`}>{m.symbol}</Link> move <Delta value={m.ret} /> on {m.date}?
          </h1>
          <p className="text-sm text-slate-500">{m.name} · {m.industry} · z-score {m.z.toFixed(1)} · volume {m.vol_ratio.toFixed(1)}× normal</p>
        </div>
        <Button onClick={run} disabled={running}>{running ? "Investigating…" : shown ? "Re-run explanation" : "Explain this move"}</Button>
      </div>

      <Card title="Where the move came from"><Decomposition m={m} /></Card>

      {(running || steps.length > 0) && (
        <Card title="Investigation steps">
          <ol className="space-y-1 text-sm" aria-live="polite">
            {steps.map((s, i) => (
              <li key={i} className="flex gap-2">
                <span className="text-emerald-600">✓</span>
                <span>{s.label}{s.evidence != null ? ` (${s.evidence} items)` : ""}</span>
                {s.errors && s.errors.length > 0 && <span className="text-amber-700">rejected: {s.errors.slice(0, 2).join("; ")}</span>}
              </li>
            ))}
            {running && <li className="animate-pulse text-slate-500">Working…</li>}
          </ol>
        </Card>
      )}
      {error && <ErrorBox message={error} />}
      {shown ? <ReportView report={shown} /> : !running && (
        <p className="text-sm text-slate-500">No explanation yet. MarketPulse gathers filings, news, industry and market evidence, then an LLM drafts a cited summary that a verifier checks.</p>
      )}
    </div>
  );
}
