# MarketPulse AI

An evidence-grounded AI analyst for the Indian stock market, built on **NSE's free MCP servers**.
It answers two questions: *what happened today?* and *what plausible, cited catalysts explain a move, and how strong is the evidence?*

Deterministic Python finds the abnormal moves. Filings and news supply candidate catalysts. A LangGraph workflow lets an LLM
write a short explanation that **must cite evidence IDs**, and a verifier rejects anything uncited, invented or advisory.
The full design and its reasoning are in [Project.md](Project.md).

## Features

| Feature | What it does |
|---|---|
| **Market overview** | Indices, breadth, India VIX, industry moves, gainers/losers, daily brief (+ AI summary on hover) |
| **Abnormal-move detection** | Beta-adjusted, z-scored, volume-confirmed, split/bonus-safe; split into market / industry / stock-specific parts |
| **"Why?" explainer** | LangGraph: rule-scored evidence → AI draft citing evidence IDs → verifier → or an honest "no identifiable catalyst" |
| **Live intraday** | 5-minute snapshots of all Nifty 500 stocks during market hours; resolves whether news came *before* or *after* a move |
| **Watchlist alerts** | Telegram or email alerts for abnormal moves, important NSE filings and intraday threshold crossings |
| **Portfolio X-ray** | Paste holdings: value, industry exposure, concentration, volatility, drawdown, beta, events (kept in your browser) |
| **Event history** | Every abnormal move of a stock over ~5 years and what happened 1/5/20 sessions later |
| **Industry trends** | Equal-weighted industry index vs Nifty 500 (1M–5Y), stocks ranked, overlay up to 3 companies |
| **MCP server** | MarketPulse serves its own analysis over MCP at `/mcp/`: Claude or ChatGPT can ask "why did X move?" |
| **Pluggable LLMs** | Ollama, OpenRouter or any OpenAI-compatible API, chosen in the UI, model per task |

```
Frontend/  Next.js 16 + Tailwind + TradingView Lightweight Charts   (http://localhost:3010)
Backend/   FastAPI + PostgreSQL + LangGraph + APScheduler          (http://127.0.0.1:8010, docs at /docs)
```

## Run it locally

Prerequisites: Docker Desktop, [uv](https://docs.astral.sh/uv/), Node 20+, and optionally [Ollama](https://ollama.com).

```powershell
cd Backend
docker compose up -d                 # PostgreSQL on 127.0.0.1:5432
uv sync                              # Python dependencies
uv run uvicorn app.main:app --host 127.0.0.1 --port 8010
```

```powershell
cd Frontend
npm install
npm run dev                          # open http://localhost:3010
```

On first open, click **Load market data**, or run `uv run python -m app.ingest setup` in `Backend/`. It loads the Nifty 500
universe, 12 months of end-of-day history, today's filings and news, and detects abnormal movers (about 10–15 minutes,
because NSE's tools return 3 months per call and we keep requests polite).

After that, everything runs by itself while the backend is up:

| Job | When |
|---|---|
| News + NSE filings (+ filing alerts) | every 5 minutes |
| Intraday snapshots (+ intraday alerts) | every 5 minutes, 09:15–15:35 IST on weekdays |
| End-of-day ingest + mover detection (+ mover alerts) | weekdays 18:10, 19:10, 20:10, 22:10 IST, and 30 s after startup (catches up missed days) |
| Explain the day's movers (precompute "Why?") | weekdays 22:40 IST |

Jobs can also be triggered from **Settings → Data jobs**, with `uv run python -m app.ingest <job>`, or over HTTP:
`POST /api/v1/jobs/{setup|eod|news|snapshot|movers|history|explain|backfill}`. When `JOBS_TOKEN` is set, the call
needs the header `X-Jobs-Token`. That lets a free external cron run the jobs on a host that sleeps.

Run **Compute historical movers** once (Settings) to fill the event history for all past days.

## Choosing an LLM

Open **Settings**:

1. **Add a provider:** pick a type (OpenRouter, Groq, OpenAI, LM Studio, Ollama, or any OpenAI-compatible URL), give it a
   name and paste the API key. Keys are encrypted with a local key (`Backend/.secret_key`) and never shown again.
2. **Choose model:** the list is fetched live from the provider (OpenRouter's free models are marked ★). Click *Test*.
3. **Save** it as the default or for one task (news relevance, explanations, chat, daily brief).

The header has a quick switcher for the default model. A local Ollama model is detected and set as default on first start.
New provider types are one entry in `Backend/llm_providers.yaml`; anything OpenAI-compatible needs no code.

On this laptop (2-core CPU, 8 GB RAM, no GPU) a local model works but is slow: about 5 minutes per explanation and
about 1 minute per chat answer. An OpenRouter model is much faster.

## What's where

| File | Purpose |
|---|---|
| `Backend/app/nse.py` | Minimal MCP client for NSE's two servers (JSON-RPC over streamable HTTP, retries, polite concurrency) |
| `Backend/app/ingest.py` | Universe, backfill, end-of-day ingest, scheduler, CLI |
| `Backend/app/news.py` | RSS collector (NSE filings, RBI, ET, Business Standard, Mint, BusinessLine) and symbol linking |
| `Backend/app/analytics.py` | Abnormal-return detection, split/bonus adjustment, overview, stock profile, evidence scoring |
| `Backend/app/llm.py` | Provider presets, encrypted keys, Ollama + OpenAI-compatible adapters, JSON-validated calls |
| `Backend/app/agents.py` | LangGraph explainer (gather → judge → draft → verify → finalize/template) and grounded chat |
| `Backend/app/alerts.py` | Watchlist alerts over Telegram and email (Resend), sent once per channel |
| `Backend/app/insights.py` | Event history and portfolio X-ray |
| `Backend/app/mcp_server.py` | MarketPulse's own MCP server (7 read-only tools), mounted at `/mcp/` |
| `Backend/app/main.py` | FastAPI routes and Server-Sent Events |
| `Backend/app/db.py` | Tables and idempotent bulk upsert |
| `Backend/tests/test_core.py` | Checks for detection maths, split safety, session timing, linking, the verifier, MCP parsing |
| `Frontend/app/*` | Overview, watchlist, portfolio X-ray, stock, industry, mover explainer, chat, settings |
| `Frontend/lib/api.ts` | Typed API client and SSE reader |
| `Frontend/components/*` | Header (search + model switcher), charts, small UI kit |

## Checks

```powershell
cd Backend;  uv run pytest -q
cd Frontend; npx tsc --noEmit; npx eslint .; npm run build
```

## Good to know

- **Data limits:** NSE MCP gives end-of-day data plus 1–3 minute delayed live quotes, with no intraday history. MarketPulse
  records its own 5-minute snapshots (kept 30 days). News published during market hours is placed before or after the
  move using them; before the recorder has data, the explainer says the timing is unresolved.
- **Ports:** the backend runs on 8010 and the frontend on 3010, so they don't clash with other local projects on 8000/3000.
- **Raw prices:** NSE prices are not adjusted for splits or bonuses. Detection and returns use NSE's adjustment factors.
  Large moves are checked live against NSE corporate actions; the candlestick chart shows raw prices.
- **History depth:** NSE MCP returns stock data from Aug–Nov 2021, but its archive is missing most of 2023, and its
  Nifty 500 index history only starts Oct 2024. Long-range returns bridge the 2023 hole; "vs Nifty 500" shows "–"
  where the index doesn't cover the period. Set `BACKFILL_MONTHS=60` in `Backend/.env` and run *Load full history*.
- **Guide:** [docs/MarketPulse-Guide.html](docs/MarketPulse-Guide.html) explains every number and chart, with interactive labs.
- **News history:** free RSS feeds only keep 1–3 days of items. Explanations get better the longer the collector has been running.
- **Licensing:** NSE's MCP data is for informational, non-commercial use and may not be used to train models. Keep this a
  local, educational project. Publisher feeds are stored as headline + link only.
- **Not investment advice.** The app refuses buy/sell/target questions and the verifier blocks advisory wording.
