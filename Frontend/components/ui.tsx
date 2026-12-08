"use client";
import Link from "next/link";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, num, pct } from "@/lib/api";

/** Fetch JSON from the backend. Pass null to skip. */
export function useApi<T>(path: string | null) {
  const [tick, setTick] = useState(0);
  const key = path ? `${path}#${tick}` : null;
  const [res, setRes] = useState<{ key: string | null; data?: T; error?: string }>({ key: null });
  const reload = useCallback(() => setTick((t) => t + 1), []);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    api.get<T>(path).then(
      (data) => alive && setRes({ key, data }),
      (e: Error) => alive && setRes((r) => ({ key, data: r.data, error: e.message })),
    );
    return () => { alive = false; };
  }, [path, key]);
  // Previous data stays visible while a reload is in flight.
  return { data: res.data, error: res.key === key ? res.error : undefined, loading: !!key && res.key !== key, reload };
}

export function Card({ title, action, children, className = "" }: {
  title?: ReactNode; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-xl border border-slate-200 bg-white p-4 shadow-sm ${className}`}>
      {(title || action) && (
        <header className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">{title}</h2>
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

export function Stat({ label, value, sub }: { label: string; value: ReactNode; sub?: ReactNode }) {
  return (
    <div>
      <div className="text-xs text-slate-500">{label}</div>
      <div className="text-xl font-semibold tabular-nums">{value}</div>
      {sub && <div className="text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

export function Delta({ value, digits = 2 }: { value: number | null | undefined; digits?: number }) {
  const color = value == null ? "text-slate-400" : value > 0 ? "text-emerald-600" : value < 0 ? "text-rose-600" : "";
  return <span className={`tabular-nums ${color}`}>{pct(value, digits)}</span>;
}

const STRENGTH = {
  strong: "bg-emerald-100 text-emerald-800",
  moderate: "bg-amber-100 text-amber-800",
  weak: "bg-slate-100 text-slate-600",
} as const;

export function Badge({ children, tone }: { children: ReactNode; tone?: string }) {
  const cls = STRENGTH[tone as keyof typeof STRENGTH] ?? "bg-slate-100 text-slate-700";
  return <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${cls}`}>{children}</span>;
}

export function Button({ children, onClick, disabled, kind = "primary", type = "button" }: {
  children: ReactNode; onClick?: () => void; disabled?: boolean; kind?: "primary" | "ghost" | "danger";
  type?: "button" | "submit";
}) {
  const styles = {
    primary: "bg-slate-900 text-white hover:bg-slate-700",
    ghost: "border border-slate-300 bg-white text-slate-700 hover:bg-slate-50",
    danger: "border border-rose-300 bg-white text-rose-700 hover:bg-rose-50",
  }[kind];
  return (
    <button type={type} onClick={onClick} disabled={disabled}
      className={`rounded-lg px-3 py-1.5 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${styles}`}>
      {children}
    </button>
  );
}

export const Loading = ({ label = "Loading…" }: { label?: string }) => (
  <p className="animate-pulse text-sm text-slate-500">{label}</p>
);

export const ErrorBox = ({ message }: { message: string }) => (
  <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{message}</p>
);

/** Tiny renderer for the backend's brief: headings, bullets, **bold**, _italic_. No HTML injection possible. */
export function Markdown({ text }: { text: string }) {
  const inline = (s: string) =>
    s.split(/(\*\*[^*]+\*\*|_[^_]+_)/g).map((part, i) =>
      part.startsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong>
        : part.startsWith("_") && part.endsWith("_") ? <em key={i} className="text-slate-500">{part.slice(1, -1)}</em>
        : part);
  return (
    <div className="space-y-1 text-sm leading-relaxed">
      {text.split("\n").map((line, i) =>
        line.startsWith("# ") ? <h3 key={i} className="text-base font-semibold">{line.slice(2)}</h3>
          : line.startsWith("## ") ? <h4 key={i} className="pt-2 font-semibold">{line.slice(3)}</h4>
          : line.startsWith("- ") ? <p key={i} className="pl-3">• {inline(line.slice(2))}</p>
          : line.trim() ? <p key={i}>{inline(line)}</p> : null)}
    </div>
  );
}

/** Compact ranked list: symbol with a muted subtitle, then value and change in fixed right-aligned columns. */
export function StockList({ rows, header, picked, onPick }: {
  rows: { symbol: string; sub?: string | null; value?: number | null; change: number | null; extra?: ReactNode }[];
  header?: [string, string];
  /** Optional selection (e.g. to add a stock to a chart): symbol -> colour of the selected marker. */
  picked?: Record<string, string>;
  onPick?: (symbol: string) => void;
}) {
  const cols = onPick ? "grid-cols-[1.75rem_minmax(0,1fr)_5.5rem_5rem]" : "grid-cols-[minmax(0,1fr)_5.5rem_5rem]";
  return (
    <div className="text-sm">
      {header && (
        <div className={`grid ${cols} gap-3 pb-1 text-xs text-slate-500`}>
          {onPick && <span />}
          <span>Stock</span><span className="text-right">{header[0]}</span><span className="text-right">{header[1]}</span>
        </div>
      )}
      <ul className="divide-y divide-slate-100">
        {rows.map((r) => (
          <li key={r.symbol} className={`grid ${cols} items-center gap-3 py-1.5`}>
            {onPick && (
              <button onClick={() => onPick(r.symbol)} aria-pressed={!!picked?.[r.symbol]}
                aria-label={`${picked?.[r.symbol] ? "Remove" : "Add"} ${r.symbol} ${picked?.[r.symbol] ? "from" : "to"} chart`}
                title={picked?.[r.symbol] ? "Remove from chart" : "Add to chart"}
                className="flex h-6 w-6 items-center justify-center rounded-md border border-slate-300 hover:bg-slate-100">
                {picked?.[r.symbol]
                  ? <span className="h-3 w-3 rounded-full" style={{ background: picked[r.symbol] }} />
                  : <span className="text-slate-400">+</span>}
              </button>
            )}
            <div className="min-w-0">
              <Link href={`/stocks/${encodeURIComponent(r.symbol)}`} className="font-medium hover:underline">{r.symbol}</Link>
              {r.sub && <div className="truncate text-xs text-slate-500" title={r.sub}>{r.sub}</div>}
            </div>
            <span className="text-right tabular-nums text-slate-700">{r.extra ?? num(r.value)}</span>
            <span className="text-right"><Delta value={r.change} /></span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Whether this browser may change settings (always true locally, where no admin token is configured). */
export function useAdmin() {
  const check = useApi<{ protected: boolean; admin: boolean }>("/api/v1/admin/check");
  return { admin: check.data?.admin ?? false, protected: check.data?.protected ?? false, reload: check.reload };
}

export const inputCls =
  "w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm outline-none focus:border-slate-500 focus:ring-2 focus:ring-slate-200";
