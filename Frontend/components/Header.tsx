"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, type LLMSetting, type Model, type Provider } from "@/lib/api";
import { inputCls, useAdmin, useApi } from "./ui";

const NAV = [
  { href: "/", label: "Overview" },
  { href: "/watchlist", label: "Watchlist" },
  { href: "/portfolio", label: "Portfolio X-ray" },
  { href: "/chat", label: "Research chat" },
  { href: "/settings", label: "Settings" },
];


function StockSearch() {
  const router = useRouter();
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<{ symbol: string; name: string }[]>([]);
  useEffect(() => {
    if (!q.trim()) return;
    const t = setTimeout(() => api.get<typeof hits>(`/api/v1/stocks/search?q=${encodeURIComponent(q)}`)
      .then(setHits, () => setHits([])), 200);
    return () => clearTimeout(t);
  }, [q]);
  const shown = q.trim() ? hits : [];
  const go = (symbol: string) => { setQ(""); router.push(`/stocks/${encodeURIComponent(symbol)}`); };
  return (
    <div className="relative w-56">
      <input aria-label="Search stocks" placeholder="Search stock…" value={q} className={inputCls}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && shown[0] && go(shown[0].symbol)} />
      {shown.length > 0 && (
        <ul className="absolute z-20 mt-1 w-80 overflow-hidden rounded-lg border border-slate-200 bg-white shadow-lg">
          {shown.map((h) => (
            <li key={h.symbol}>
              <button onClick={() => go(h.symbol)} className="flex w-full gap-2 px-3 py-2 text-left text-sm hover:bg-slate-50">
                <span className="font-semibold">{h.symbol}</span><span className="truncate text-slate-500">{h.name}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Quick switch of the default LLM: pick a configured provider (Ollama, OpenRouter, ...) and one of its models. */
function ModelSwitcher() {
  const { admin } = useAdmin();
  if (!admin) return null;
  return <ModelPicker />;
}

function ModelPicker() {
  const providers = useApi<Provider[]>("/api/v1/llm/providers");
  const settings = useApi<LLMSetting[]>("/api/v1/llm/settings");
  const current = settings.data?.find((s) => s.scope === "default");
  const [providerId, setProviderId] = useState<number | null>(null);
  const pid = providerId ?? current?.provider_id ?? null;
  const models = useApi<Model[]>(pid ? `/api/v1/llm/providers/${pid}/models` : null);
  const [error, setError] = useState("");

  const choose = async (model: string) => {
    if (!pid || !model) return;
    try {
      await api.put("/api/v1/llm/settings", { scope: "default", provider_id: pid, model });
      setError("");
      settings.reload();
    } catch (e) { setError((e as Error).message); }
  };

  if (!providers.data?.length) return null;
  return (
    <div className="flex items-center gap-1 text-xs" title={error || "Default model for explanations, chat and briefs"}>
      <select aria-label="LLM provider" className="rounded-md border border-slate-300 bg-white px-1.5 py-1"
        value={pid ?? ""} onChange={(e) => setProviderId(Number(e.target.value))}>
        {!pid && <option value="">Choose LLM…</option>}
        {providers.data.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
      </select>
      <select aria-label="Model" className="max-w-48 rounded-md border border-slate-300 bg-white px-1.5 py-1"
        value={current?.provider_id === pid ? current?.model : ""} onChange={(e) => choose(e.target.value)}>
        <option value="">{models.loading ? "Loading…" : models.error ? "Unavailable" : "Pick model"}</option>
        {models.data?.map((m) => <option key={m.id} value={m.id}>{m.free ? "★ " : ""}{m.id}</option>)}
      </select>
    </div>
  );
}

export default function Header() {
  const path = usePathname();
  return (
    <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/90 backdrop-blur">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-4 px-4 py-2">
        <Link href="/" className="text-lg font-bold tracking-tight">Market<span className="text-emerald-600">Pulse</span> AI</Link>
        <nav className="flex flex-wrap gap-1">
          {NAV.map((n) => (
            <Link key={n.href} href={n.href}
              className={`rounded-md px-2.5 py-1 text-sm ${path === n.href ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"}`}>
              {n.label}
            </Link>
          ))}
        </nav>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <ModelSwitcher />
          <StockSearch />
        </div>
      </div>
    </header>
  );
}
