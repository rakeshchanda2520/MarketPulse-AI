"use client";
import { useEffect, useMemo, useState } from "react";
import { Badge, Button, Card, ErrorBox, inputCls, Loading, useApi } from "@/components/ui";
import { aiChoice, API, api, type AlertChannel, type LLMOptions } from "@/lib/api";

type TestResult = { ok: boolean; json: boolean; latency_ms: number; model: string; own_key: boolean; error?: string };

/** Each visitor picks their own AI. Shared key: free (★) models only, rate-limited. Own key: any model. */
function YourAI() {
  const opts = useApi<LLMOptions>("/api/v1/llm/options");
  const [mode, setMode] = useState<"shared" | "own">("shared");
  const [key, setKey] = useState("");
  const [model, setModel] = useState("");
  const [filter, setFilter] = useState("");
  const [saved, setSaved] = useState("");
  const [test, setTest] = useState<TestResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {                        // load this browser's saved choice
    const c = aiChoice.get();
    setMode(c.key ? "own" : "shared");     // eslint-disable-line react-hooks/set-state-in-effect
    setKey(c.key ?? "");
    setModel(c.model ?? "");
  }, []);

  const shared = opts.data?.default;
  const sharedIsOpenRouter = shared?.openrouter ?? true;
  const models = useMemo(() => (opts.data?.models ?? [])
    .filter((m) => (mode === "own" || !sharedIsOpenRouter || m.free) && m.id.toLowerCase().includes(filter.toLowerCase()))
    .slice(0, 300), [opts.data, mode, filter, sharedIsOpenRouter]);

  const save = () => {
    if (mode === "own" && !key.trim().startsWith("sk-")) return setError("Paste an OpenRouter key (it starts with sk-).");
    aiChoice.set(mode === "own" ? { key: key.trim(), model: model || undefined } : { model: model || undefined });
    setError(""); setSaved("Saved in this browser."); setTest(null);
  };
  const runTest = async () => {
    save();
    setBusy(true); setError("");
    try { setTest(await api.ai<TestResult>("/api/v1/llm/test")); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  return (
    <Card title="Your AI">
      <div className="grid gap-3 md:grid-cols-2">
        {([["shared", "Use MarketPulse's free AI", `Shared key, free (★) models only, limited to 5 explanations and 15 chat messages an hour.${shared ? ` Default: ${shared.model}` : ""}`],
           ["own", "Use my own OpenRouter key", "Any model, no limits, billed to your OpenRouter account. Your key stays in this browser and is sent only with your AI requests; the server never stores it."]] as const)
          .map(([value, title, hint]) => (
            <label key={value} className={`cursor-pointer rounded-xl border p-3 text-sm ${mode === value ? "border-slate-900 bg-slate-50" : "border-slate-200"}`}>
              <input type="radio" name="mode" className="mr-2" checked={mode === value} onChange={() => { setMode(value); setSaved(""); }} />
              <b>{title}</b>
              <p className="mt-1 text-xs text-slate-500">{hint}</p>
            </label>
          ))}
      </div>

      {mode === "own" && (
        <label className="mt-3 block text-sm">OpenRouter API key
          <input className={inputCls} type="password" autoComplete="off" placeholder="sk-or-v1-…" value={key}
            onChange={(e) => { setKey(e.target.value); setSaved(""); }} />
          <span className="text-xs text-slate-500">Get one free at <a className="underline" href="https://openrouter.ai/keys" target="_blank" rel="noreferrer">openrouter.ai/keys</a>.</span>
        </label>
      )}

      <div className="mt-3">
        <div className="mb-1 flex items-center justify-between text-sm">
          <span>Model {mode === "shared" && sharedIsOpenRouter && <span className="text-slate-500">(free models)</span>}</span>
          <span className="text-xs text-slate-500">{model ? <>Selected: <span className="font-mono">{model}</span></> : "Using the default"}</span>
        </div>
        {opts.loading && !opts.data ? <Loading label="Loading models…" /> : (
          <>
            <input className={inputCls} placeholder={`Filter ${models.length} models…`} value={filter} onChange={(e) => setFilter(e.target.value)} />
            <select className={`${inputCls} mt-2`} size={7} value={model} onChange={(e) => { setModel(e.target.value); setSaved(""); }} aria-label="Models">
              <option value="">Default{shared ? ` (${shared.model})` : ""}</option>
              {models.map((m) => <option key={m.id} value={m.id}>{m.free ? "★ " : ""}{m.id}{m.context ? ` · ${Math.round(m.context / 1000)}k` : ""}</option>)}
            </select>
          </>
        )}
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-2">
        <Button onClick={save}>Save</Button>
        <Button kind="ghost" onClick={runTest} disabled={busy}>{busy ? "Testing…" : "Save & test"}</Button>
        {mode === "own" && key && <Button kind="danger" onClick={() => { setKey(""); setMode("shared"); aiChoice.set({ model: undefined }); setSaved("Key removed from this browser."); }}>Forget my key</Button>}
        {saved && <span className="text-sm text-emerald-700">{saved}</span>}
      </div>
      {test && (test.ok
        ? <p className="mt-2 text-sm text-emerald-700">{test.model} answered in {test.latency_ms} ms{test.json ? "" : " (its JSON output is unreliable, so explanations may fall back to rule-based reports)"}.</p>
        : <div className="mt-2"><ErrorBox message={test.error ?? "Test failed"} /></div>)}
      {error && <div className="mt-2"><ErrorBox message={error} /></div>}
    </Card>
  );
}

const CHANNEL_FIELDS = {
  telegram: [["bot_token", "Bot token (from @BotFather)", "password"], ["chat_id", "Chat ID (send /start to your bot, then use @userinfobot)", "text"]],
  email: [["api_key", "Resend API key (resend.com, free tier)", "password"], ["sender", "From, e.g. MarketPulse <onboarding@resend.dev>", "text"], ["to", "Your email", "email"]],
} as const;

function Alerts() {
  const channels = useApi<AlertChannel[]>("/api/v1/alerts/channels");
  const [kind, setKind] = useState<"telegram" | "email">("telegram");
  const [config, setConfig] = useState<Record<string, string>>({});
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const add = async () => {
    try {
      await api.post("/api/v1/alerts/channels", { kind, label: kind === "telegram" ? "Telegram" : `Email ${config.to ?? ""}`, config });
      setConfig({}); setMsg({ ok: true, text: "Channel added. Send a test to check it." }); channels.reload();
    } catch (e) { setMsg({ ok: false, text: (e as Error).message }); }
  };
  const test = async (id: number) => {
    const r = await api.post<{ ok: boolean; detail: string }>(`/api/v1/alerts/channels/${id}/test`);
    setMsg({ ok: r.ok, text: r.ok ? "Test alert sent." : `Test failed: ${r.detail}` });
  };

  return (
    <Card title={<span id="alerts">Your alert channels</span>}>
      <ul className="mb-4 divide-y divide-slate-100 text-sm">
        {channels.data?.map((c) => (
          <li key={c.id} className="flex flex-wrap items-center gap-2 py-2">
            <Badge tone={c.enabled ? "strong" : undefined}>{c.kind}</Badge>
            <span className="flex-1">{c.label} <span className="text-xs text-slate-500">{Object.values(c.target).join(" · ")}</span></span>
            <Button kind="ghost" onClick={() => test(c.id)}>Send test</Button>
            <Button kind="ghost" onClick={() => api.patch(`/api/v1/alerts/channels/${c.id}?enabled=${!c.enabled}`, {}).then(channels.reload)}>{c.enabled ? "Pause" : "Resume"}</Button>
            <Button kind="danger" onClick={() => api.del(`/api/v1/alerts/channels/${c.id}`).then(channels.reload)}>Remove</Button>
          </li>
        ))}
        {!channels.data?.length && <li className="py-2 text-slate-500">No channels yet.</li>}
      </ul>
      <form className="grid gap-3 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); add(); }}>
        <label className="text-sm">Channel
          <select className={inputCls} value={kind} onChange={(e) => { setKind(e.target.value as "telegram" | "email"); setConfig({}); }}>
            <option value="telegram">Telegram (recommended, instant and free)</option><option value="email">Email via Resend</option>
          </select>
        </label>
        {CHANNEL_FIELDS[kind].map(([key, label, type]) => (
          <label key={key} className="text-sm">{label}
            <input className={inputCls} type={type} autoComplete="off" required value={config[key] ?? ""}
              onChange={(e) => setConfig({ ...config, [key]: e.target.value })} />
          </label>
        ))}
        <div className="md:col-span-2"><Button type="submit">Add channel</Button>
          <span className="ml-3 text-xs text-slate-500">Tokens are encrypted on the server and never shown again.</span></div>
      </form>
      {msg && <p className={`mt-3 text-sm ${msg.ok ? "text-emerald-700" : "text-rose-700"}`}>{msg.text}</p>}
    </Card>
  );
}

function McpInfo() {
  const url = `${API}/mcp/`;
  return (
    <Card title="Use MarketPulse from Claude or ChatGPT (MCP)">
      <p className="text-sm text-slate-600">MarketPulse reads NSE through NSE&apos;s MCP server and also <b>serves its own analysis over MCP</b>.
        Add this URL as a custom connector (Claude: Settings → Connectors → Add custom connector) and ask things like
        &quot;Why did APL Apollo fall?&quot; or &quot;Show today&apos;s abnormal movers&quot;.</p>
      <code className="mt-2 block rounded-lg bg-slate-900 px-3 py-2 text-sm text-emerald-300">{url}</code>
      <p className="mt-2 text-xs text-slate-500">Tools: market_overview, abnormal_movers, explain_move, stock_profile, stock_event_history,
        industry_trend, search_stocks. Read-only. Claude needs a public URL, so this works once the backend is deployed.</p>
    </Card>
  );
}

export default function SettingsPage() {
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Settings</h1>
        <p className="text-sm text-slate-500">Everything here belongs to this browser only: your AI choice, your alert channels and your watchlist.</p>
      </div>
      <YourAI />
      <Alerts />
      <McpInfo />
    </div>
  );
}
