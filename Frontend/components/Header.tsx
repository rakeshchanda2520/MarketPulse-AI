"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { aiChoice, api, type AiChoice, type LLMOptions } from "@/lib/api";
import { inputCls, useApi } from "./ui";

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
/** Shows which AI this browser uses; click to change it in Settings. */
function AiBadge() {
  const [choice, setChoice] = useState<AiChoice>({});
  const opts = useApi<LLMOptions>("/api/v1/llm/options");
  useEffect(() => {
    const read = () => setChoice(aiChoice.get());
    read();
    window.addEventListener("marketpulse-ai", read);
    return () => window.removeEventListener("marketpulse-ai", read);
  }, []);
  const model = choice.model ?? opts.data?.default?.model ?? "not set";
  return (
    <Link href="/settings" title="Choose the AI model, or use your own OpenRouter key"
      className="flex items-center gap-1.5 rounded-md border border-slate-300 bg-white px-2 py-1 text-xs hover:bg-slate-50">
      <span className={`h-2 w-2 rounded-full ${choice.key ? "bg-emerald-500" : "bg-sky-500"}`} />
      <span className="max-w-44 truncate font-mono">{model}</span>
      <span className="text-slate-500">{choice.key ? "your key" : "shared"}</span>
    </Link>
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
          <AiBadge />
          <StockSearch />
        </div>
      </div>
    </header>
  );
}
