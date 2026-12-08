"use client";
import { useMemo, useState } from "react";
import { Badge, Button, Card, ErrorBox, inputCls, Loading, useAdmin, useApi } from "@/components/ui";
import { API, adminToken, api, type AlertChannel, type Job, type LLMSetting, type Model, type Preset, type Provider } from "@/lib/api";

const TASKS = [
  { scope: "default", label: "Default", hint: "Used whenever a task has no model of its own" },
  { scope: "relevance", label: "News relevance", hint: "Short classification; a small or local model is fine" },
  { scope: "draft", label: "Explanations", hint: "Cited move explanations; benefits from a stronger model" },
  { scope: "chat", label: "Research chat", hint: "" },
  { scope: "brief", label: "Daily brief", hint: "" },
];

function AddProvider({ presets, onAdded }: { presets: Preset[]; onAdded: () => void }) {
  const [presetId, setPresetId] = useState("openrouter");
  const preset = presets.find((p) => p.id === presetId);
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true); setError("");
    try {
      await api.post("/api/v1/llm/providers", {
        name: name.trim() || preset?.name, preset: presetId, base_url: baseUrl.trim() || null, api_key: key.trim() || null,
      });
      setName(""); setKey(""); setBaseUrl(""); onAdded();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  return (
    <Card title="Add a provider">
      <form className="grid gap-3 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <label className="text-sm">Type
          <select className={inputCls} value={presetId} onChange={(e) => { setPresetId(e.target.value); setBaseUrl(""); }}>
            {presets.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <label className="text-sm">Display name
          <input className={inputCls} placeholder={preset?.name} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />
        </label>
        <label className="text-sm">Base URL
          <input className={inputCls} placeholder={preset?.base_url || "https://host/v1"} value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)} required={presetId === "custom"} />
        </label>
        <label className="text-sm">API key {preset && !preset.needs_key && <span className="text-slate-400">(optional)</span>}
          <input className={inputCls} type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)}
            required={preset?.needs_key} placeholder={preset?.needs_key ? "Paste your key" : "Not needed"} />
        </label>
        <div className="flex items-center gap-3 md:col-span-2">
          <Button type="submit" disabled={busy}>{busy ? "Adding…" : "Add provider"}</Button>
          {preset?.docs && <a className="text-sm text-slate-500 underline" href={preset.docs} target="_blank" rel="noreferrer">Model list ↗</a>}
          <span className="text-xs text-slate-500">Keys are encrypted on your machine and never shown again.</span>
        </div>
        {error && <div className="md:col-span-2"><ErrorBox message={error} /></div>}
      </form>
    </Card>
  );
}

function ProviderCard({ p, settings, onChange }: { p: Provider; settings: LLMSetting[]; onChange: () => void }) {
  const [open, setOpen] = useState(false);
  const models = useApi<Model[]>(open ? `/api/v1/llm/providers/${p.id}/models` : null);
  const [filter, setFilter] = useState("");
  const [freeOnly, setFreeOnly] = useState(p.preset === "openrouter");
  const used = settings.filter((s) => s.provider_id === p.id);
  const [model, setModel] = useState(used[0]?.model ?? "");
  const [scope, setScope] = useState("default");
  const [test, setTest] = useState<{ ok: boolean; json: boolean; latency_ms: number; error?: string } | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [newKey, setNewKey] = useState("");

  const visible = useMemo(() => (models.data ?? [])
    .filter((m) => (!freeOnly || m.free) && m.id.toLowerCase().includes(filter.toLowerCase())).slice(0, 200),
  [models.data, filter, freeOnly]);

  const act = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label); setError("");
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(""); }
  };

  return (
    <Card title={<span className="normal-case tracking-normal text-slate-900">{p.name}</span>}
      action={<span className="flex gap-1">{used.map((s) => <Badge key={s.scope} tone="strong">{s.scope}: {s.model}</Badge>)}</span>}>
      <p className="text-xs text-slate-500">{p.type === "ollama" ? "Local Ollama" : "OpenAI-compatible"} · {p.base_url} · key {p.key_hint ?? "none"}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button kind="ghost" onClick={() => setOpen(!open)}>{open ? "Hide models" : "Choose model"}</Button>
        <Button kind="danger" disabled={!!busy} onClick={() => confirm(`Remove ${p.name}?`) && act("del", async () => { await api.del(`/api/v1/llm/providers/${p.id}`); onChange(); })}>Remove</Button>
      </div>
      {open && (
        <div className="mt-4 space-y-3">
          {models.loading && <Loading label="Fetching models from the provider…" />}
          {models.error && <ErrorBox message={models.error} />}
          {models.data && (
            <>
              <div className="flex gap-2">
                <input className={inputCls} placeholder={`Filter ${models.data.length} models…`} value={filter} onChange={(e) => setFilter(e.target.value)} />
                {p.type !== "ollama" && (
                  <label className="flex items-center gap-1 whitespace-nowrap text-sm">
                    <input type="checkbox" checked={freeOnly} onChange={(e) => setFreeOnly(e.target.checked)} /> Free only
                  </label>
                )}
              </div>
              <select className={inputCls} size={Math.min(8, Math.max(visible.length, 2))} value={model} onChange={(e) => { setModel(e.target.value); setTest(null); }} aria-label="Models">
                {visible.map((m) => <option key={m.id} value={m.id}>{m.free ? "★ " : ""}{m.id}{m.context ? ` · ${Math.round(m.context / 1000)}k ctx` : ""}</option>)}
              </select>
              <div className="flex flex-wrap items-center gap-2">
                <Button kind="ghost" disabled={!model || !!busy} onClick={() => act("test", async () =>
                  setTest(await api.post(`/api/v1/llm/providers/${p.id}/test`, { model })))}>{busy === "test" ? "Testing…" : "Test"}</Button>
                <select className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm" value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Use for">
                  {TASKS.map((t) => <option key={t.scope} value={t.scope}>Use for: {t.label}</option>)}
                </select>
                <Button disabled={!model || !!busy} onClick={() => act("use", async () => {
                  await api.put("/api/v1/llm/settings", { scope, provider_id: p.id, model }); onChange();
                })}>Save</Button>
              </div>
              {test && (test.ok
                ? <p className="text-sm text-emerald-700">Connected in {test.latency_ms} ms · {test.json ? "returns valid JSON" : "JSON output unreliable, so explanations may fall back to rule-based reports"}</p>
                : <ErrorBox message={test.error ?? "Test failed"} />)}
            </>
          )}
        </div>
      )}
      {p.type !== "ollama" && (
        <form className="mt-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); act("key", async () => {
          await api.patch(`/api/v1/llm/providers/${p.id}`, { api_key: newKey }); setNewKey(""); onChange(); }); }}>
          <input className={inputCls} type="password" autoComplete="off" placeholder="Replace API key" value={newKey} onChange={(e) => setNewKey(e.target.value)} />
          <Button kind="ghost" type="submit" disabled={!newKey || !!busy}>Update key</Button>
        </form>
      )}
      {error && <div className="mt-3"><ErrorBox message={error} /></div>}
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
    <Card title={<span id="alerts">Alert channels</span>}>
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

function DataJobs() {
  const jobs = useApi<Job[]>("/api/v1/jobs");
  const start = (name: string) => api.post(`/api/v1/jobs/${name}`).then(() => setTimeout(jobs.reload, 1000));
  return (
    <Card title="Data jobs" action={<Button kind="ghost" onClick={jobs.reload}>Refresh</Button>}>
      <p className="mb-3 text-sm text-slate-600">These also run automatically: news every 5 minutes, end-of-day on weekdays from 18:10 IST.</p>
      <div className="mb-3 flex flex-wrap gap-2">
        <Button kind="ghost" onClick={() => start("eod")}>Fetch end-of-day now</Button>
        <Button kind="ghost" onClick={() => start("news")}>Fetch news now</Button>
        <Button kind="ghost" onClick={() => start("movers")}>Re-detect movers</Button>
        <Button kind="ghost" onClick={() => start("backfill")}>Load full history (BACKFILL_MONTHS)</Button>
        <Button kind="ghost" onClick={() => start("history")}>Compute historical movers</Button>
        <Button kind="ghost" onClick={() => start("explain")}>Explain today&apos;s movers</Button>
      </div>
      <ul className="divide-y divide-slate-100 text-sm">
        {jobs.data?.map((j) => (
          <li key={j.id} className="flex items-start gap-2 py-1.5">
            <Badge tone={j.ok ? "strong" : j.ok === false ? undefined : "moderate"}>{j.ok ? "ok" : j.ok === false ? "failed" : "running"}</Badge>
            <span className="w-16 font-medium">{j.job}</span>
            <span className="w-36 text-slate-500">{new Date(j.started_at).toLocaleString()}</span>
            <span className="flex-1 truncate text-xs text-slate-500" title={j.detail ?? ""}>{j.detail}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function AdminAccess({ onChange }: { onChange: () => void }) {
  const { admin, protected: isProtected, reload } = useAdmin();
  const [value, setValue] = useState("");
  if (!isProtected) return null;                       // local install: no token configured, everything is open
  const save = (v: string) => { adminToken.set(v.trim()); setValue(""); reload(); onChange(); };
  return (
    <Card title="Admin access">
      {admin ? (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <Badge tone="strong">Admin</Badge> This browser can change settings, the watchlist, alerts and jobs.
          <Button kind="ghost" onClick={() => save("")}>Sign out</Button>
        </div>
      ) : (
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); save(value); }}>
          <p className="w-full text-sm text-slate-600">This is a public demo: everything is read-only. The owner can paste the
            ADMIN_TOKEN here (stored only in this browser).</p>
          <input className={`${inputCls} max-w-md`} type="password" autoComplete="off" placeholder="Admin token"
            value={value} onChange={(e) => setValue(e.target.value)} aria-label="Admin token" />
          <Button type="submit" disabled={!value.trim()}>Unlock</Button>
        </form>
      )}
    </Card>
  );
}

export default function SettingsPage() {
  const { admin } = useAdmin();
  const presets = useApi<Preset[]>("/api/v1/llm/presets");
  const providers = useApi<Provider[]>("/api/v1/llm/providers");
  const settings = useApi<LLMSetting[]>("/api/v1/llm/settings");
  const refresh = () => { providers.reload(); settings.reload(); };

  const clearTask = (scope: string) => api.del(`/api/v1/llm/settings/${scope}`).then(settings.reload);

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Settings</h1>
        <p className="text-sm text-slate-500">Plug in any LLM: local Ollama, OpenRouter, or any OpenAI-compatible endpoint. Pick a model per task.</p>
      </div>
      {(presets.error || providers.error) && <ErrorBox message={presets.error ?? providers.error ?? ""} />}
      <AdminAccess onChange={refresh} />

      <Card title="Which model does what">
        <table className="w-full text-sm">
          <tbody>
            {TASKS.map((t) => {
              const s = settings.data?.find((x) => x.scope === t.scope);
              return (
                <tr key={t.scope} className="border-t border-slate-100">
                  <td className="py-2 font-medium">{t.label}<div className="text-xs font-normal text-slate-500">{t.hint}</div></td>
                  <td>{s ? <>{s.provider} · <span className="font-mono text-xs">{s.model}</span></> : <span className="text-slate-400">{t.scope === "default" ? "Not set: choose a model below" : "Uses default"}</span>}</td>
                  <td className="text-right">{admin && s && t.scope !== "default" && <Button kind="ghost" onClick={() => clearTask(t.scope)}>Use default</Button>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </Card>

      {admin && (
        <>
          <div className="grid gap-4 lg:grid-cols-2">
            {providers.data?.map((p) => <ProviderCard key={p.id} p={p} settings={settings.data ?? []} onChange={refresh} />)}
          </div>
          {presets.data && <AddProvider presets={presets.data} onAdded={refresh} />}
          <Alerts />
        </>
      )}
      <McpInfo />
      {admin && <DataJobs />}
    </div>
  );
}
