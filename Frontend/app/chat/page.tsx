"use client";
import { useEffect, useRef, useState } from "react";
import { Button, Card, ErrorBox, inputCls } from "@/components/ui";
import { stream } from "@/lib/api";

type Msg = { role: "user" | "assistant"; content: string };

const EXAMPLES = [
  "How did the market close on the latest day?",
  "How has Infosys done over the last 3 months?",
  "Any recent filings from HDFC Bank?",
];

export default function ChatPage() {
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth" });   // newer browsers return a Promise here; don't return it
  }, [messages]);

  const ask = async (question: string) => {
    if (!question.trim() || busy) return;
    const history = messages.slice(-6);
    setMessages((m) => [...m, { role: "user", content: question }, { role: "assistant", content: "" }]);
    setInput(""); setBusy(true); setError("");
    const append = (text: string) => setMessages((m) => {
      const copy = [...m];
      copy[copy.length - 1] = { role: "assistant", content: copy[copy.length - 1].content + text };
      return copy;
    });
    try {
      await stream("/api/v1/chat", { question, history }, (event, data) => {
        if (event === "token") append(String(data));
        if (event === "notice") append(`\n\n_${String(data)}_`);
        if (event === "error") setError(String(data));
      });
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  return (
    <div className="mx-auto max-w-3xl space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Research chat</h1>
        <p className="text-sm text-slate-500">Answers come only from MarketPulse&apos;s stored NSE data and linked news. No advice or predictions.</p>
      </div>
      <Card>
        <div className="min-h-64 space-y-3">
          {messages.length === 0 && (
            <div className="flex flex-wrap gap-2">
              {EXAMPLES.map((q) => (
                <button key={q} onClick={() => ask(q)} className="rounded-full border border-slate-300 px-3 py-1 text-sm hover:bg-slate-50">{q}</button>
              ))}
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={m.role === "user" ? "text-right" : ""}>
              <div className={`inline-block max-w-[90%] whitespace-pre-wrap rounded-xl px-3 py-2 text-left text-sm ${m.role === "user" ? "bg-slate-900 text-white" : "bg-slate-100"}`}>
                {m.content || (busy && i === messages.length - 1
                  ? <span className="animate-pulse text-slate-500">Reading the data and thinking… local models can take a minute.</span>
                  : "")}
              </div>
            </div>
          ))}
          <div ref={end} />
        </div>
        {error && <div className="mt-3"><ErrorBox message={error} /></div>}
        <form className="mt-4 flex gap-2" onSubmit={(e) => { e.preventDefault(); ask(input); }}>
          <input className={inputCls} value={input} maxLength={1000} onChange={(e) => setInput(e.target.value)}
            placeholder="Ask about a stock, sector or the latest session…" aria-label="Question" />
          <Button type="submit" disabled={busy || !input.trim()}>{busy ? "…" : "Ask"}</Button>
        </form>
      </Card>
    </div>
  );
}
