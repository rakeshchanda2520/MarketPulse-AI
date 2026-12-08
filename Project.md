# MarketPulse AI

> **An evidence-grounded AI analyst for the Indian stock market.**
> It answers two questions: **what happened today?** and **what plausible, cited catalysts explain it, and how strong is the evidence?**

| | |
|---|---|
| **Status** | POC · non-commercial · portfolio project · **free public read-only demo is a priority** (§12.1) |
| **Objective** | Advanced full-stack AI engineering portfolio piece |
| **Backend** | Python 3.11+ · FastAPI · LangGraph |
| **Database** | PostgreSQL (Docker) |
| **LLM** | Pluggable providers managed **in the UI**: add a router (e.g. OpenRouter) by name + API key + model, or switch to local Ollama (§9) |
| **Frontend** | Next.js (App Router) + TradingView Lightweight Charts |
| **Data cost** | ₹0 (free official NSE MCP + free RSS feeds) |
| **Spec verified** | 2026-11-23 against the live NSE MCP servers and live feeds (see §2) |

---

## 1. Concept in one paragraph

Most "stock AI" demos are chatbots that guess. MarketPulse AI is a **pipeline that gathers evidence first and lets the LLM only write it up**. Deterministic Python detects *which* stocks moved abnormally (after removing market and sector effects). A news/announcement index supplies *candidate catalysts*. A LangGraph workflow assembles an **evidence bundle**, an LLM drafts a structured explanation that may cite only items in that bundle, and a **verifier** rejects anything uncited. When the evidence is weak, the system says **"no identifiable catalyst"**. That honesty is the differentiator.

---

## 2. Reality check: what was wrong or missing in the original plan

The earlier chat plan was a good start but several parts would not have worked as written. I tested the NSE MCP servers and the feeds directly. Corrections are folded into the rest of this document.

| # | Original assumption | What I found | Resolution in this spec |
|---|---|---|---|
| 1 | "Click any stock that rose >3% and explain why", including past dates | RSS feeds keep only the **latest 35–50 items (≈1–3 days)**. Historical news cannot be backfilled for free. | Start a **news collector on day 1** and archive. Explainer works for **dates since collector start**. Historical explain is out of MVP (§5.4). |
| 2 | NSE MCP gives "real-time market data" | **EOD (Bhavcopy)** + **1–3 min delayed snapshots**, crawled server-side every ~5 min. No tick, no order book, **no intraday history**. | Run our own **5-min snapshot recorder** during market hours. Without it, "news came *before* the move" can't be tested. |
| 3 | 5 years of history is available | Each `get_stock_history` call returns **≤3 months**. 5y = ~20 calls/stock; ~3,700 stocks = ~74k calls. | Universe = **Nifty 500**, lazy/bounded backfill (default 1y), polite rate limiting. |
| 4 | Detect movers by raw % change | Prices are **not adjusted for splits/bonuses** (NSE says so). A 1:5 split looks like −80% and would top every "mover" list. | Corporate-action filter/adjustment is **mandatory before** detection. |
| 5 | Raw % change = "stock-specific move" | On a +1.1% Nifty day, most stocks rise. Raw moves are mostly market beta. | Detect on **abnormal return**: residual vs. index/sector beta, z-scored against its own volatility (§5.1). |
| 6 | Sector analysis from NSE MCP | **No tool returns sector/constituents.** `get_index_movers` ranks *indices*, not stocks, despite NSE's marketing copy. | Sector map from NSE's free `ind_nifty500list.csv` (has an `Industry` column). |
| 7 | LLM + tools do the analysis ("MCP tool-calling for everything") | Small local models are unreliable at multi-step tool calling and arithmetic. | **Deterministic ingestion** → Postgres. Agents read our DB via a few typed tools. LLM only classifies and narrates (§6). |
| 8 | FII/DII, GIFT Nifty, Fed, MoSPI as MVP sources | No clean, free, ToS-safe API for FII/DII or GIFT Nifty. NSE's site endpoints need cookie tricks. | **Deferred.** Macro context = RBI feed (live) + optional FRED series. |
| 9 | Free feeds: NSE, RBI, Mint, BS, NewsAPI, Moneycontrol | Verified live: **NSE announcements, RBI, ET, Business Standard, Mint, BusinessLine ✅**. **Moneycontrol feed is stale (newest item Apr 2024) ❌.** NewsAPI free tier is 24h-delayed, dev-only, 100 req/day. | Drop Moneycontrol and NewsAPI. Add ET + BusinessLine. |
| 10 | Redis, pgvector, MongoDB, Timescale "maybe" | Not needed at POC scale. | **Dropped.** Postgres FTS + in-process cache. Add later only when measured. |
| 11 | "Commercial later" on NSE MCP | NSE terms: informational use only, **no commercial products, no training/fine-tuning**. | Data source behind an **adapter interface**. A paid licence swap is the enterprise path (§14). |
| 12 | 6 features + 6 modules + 6 phases | Too wide to finish well. | Cut to **4 core features** (§4). |
| 13 | LLM may recommend or comment on stocks freely | Investment advice in India is regulated (SEBI). | Output guardrail: **no buy/sell/target**, always a disclaimer (§12). |
| 14 | Timing: "news before the move" | NSE announcements arrive after 15:30 constantly (e.g., 17:16 IST). | **Session alignment rules** (§5.3). |
| 15 | Local Ollama as the default LLM | This laptop: i3-10110U (2 cores), **7.8 GB RAM, no GPU, ~10 GB free on C:**. A local model is slow and tool-calling is shaky. | **Router model is the default**, Ollama is an offline/dev fallback for narrow tasks; Docker runs Postgres only; Docker and Ollama data on D: (§9.4). |
| 16 | "Local-first, video demo" | You want a **public demo** as the priority. NSE's terms say informational only / not commercial; public display is broader exposure than personal use. Mint-style feeds are personal-use only. | **Public read-only demo plan** with risk controls, a kill switch and a video fallback (§12.1). |

---

## 3. NSE MCP: verified facts (tested 2026-11-23)

- Two servers, **no auth, no API key**, streamable-HTTP MCP. A plain JSON-RPC client connected and listed tools.
  - `https://mcp.nseindia.in/bhavcopy/cm/mcp` → **21 tools**, EOD data, ~3,500+ equities, 5y.
  - `https://mcp.nseindia.in/cmmkt/mcp` → **15 tools**, live (delayed) quotes, gainers/losers, indices, SME, bonds.
- **Official MCP Python SDK / `langchain-mcp-adapters` handle the SSE framing**; do not hand-roll HTTP.
- Tool results are **JSON strings inside `content[0].text`**. Parse and validate with Pydantic.
- **All tool arguments are `required`** in the schemas (e.g., `get_stock_history{symbol, months, endDate}`). Pass `0` / `"today"` as "default" placeholders.
- `get_stock_history`: ≤3 months per call, paginate via `endDate`; the response includes `next_end_date`.
- Observed **data quirks to guard against**: rows with `ch52WeekHigh=0.0`, `deliveryQty=0`; history `to_date` may include **today's provisional bar** (it matched the live LTP) → treat a bar as **final only after** the EOD day is confirmed (e.g., `get_market_breadth(date)` returns that date). Date requests on non-trading days silently resolve to the **previous trading day**; always read the returned `date`.
- Live data freshness: `cm_get_data_status` reports `crawlIntervalMinutes: 5`, `redisTtlMinutes: 15`. Polling faster than 5 min is pointless.
- **Terms (from NSE's disclaimer):** data is for informational purposes, **not for commercial purposes**; access grants **no right to commercially exploit, train or fine-tune** AI models. Inference on the data is not training, but **re-read the full Terms of Use before publishing anything** (Phase 0 task).

### Tool inventory (names confirmed from the live `tools/list`)

| Server | Tools |
|---|---|
| **bhavcopy** | `get_stock_history` `get_ltp_by_date` `get_bulk_quote`(≤50) `get_52_week_high_low` `moving_average` `get_volume_analysis` `compare_stocks`(≤10) `get_stock_vs_index` `get_corporate_actions` `get_top_movers` `get_top_by_volume` `get_market_breadth` `get_market_mood`(includes **India VIX**) `get_index_history` `get_index_performance` `get_index_snapshot` `get_index_valuation`(P/E, P/B) `get_index_movers`(ranks *indices*) `compare_indices` `search_symbols` `nse_lookup_symbol` |
| **cm-market** | `cm_get_stock_quote` `cm_get_index_quote` `cm_get_live_indices` `cm_get_equity_stocks` `cm_get_sme_stocks` `cm_get_bond_stocks` `cm_get_call_auction_stocks` `nse_get_gainers` `nse_get_losers` `nse_get_market_movers` `cm_get_live_gainers` `cm_get_live_losers` `cm_get_live_market_data` `cm_get_data_status` `cm_get_allstocks_status` |

(21 + 15 = 36 tools counted from the live `tools/list`; NSE's page says "35+". Re-snapshot in Phase 0 and commit as `docs/nse-mcp-tools.md`.)

---

## 4. Scope

### MVP: 4 core features

| # | Feature | What it does |
|---|---|---|
| 1 | **Market Overview + Daily Brief** | Index closes, breadth (A/D), India VIX mood, sector/theme rotation, abnormal-mover counts. One generated narrative. The "daily report" is this, exported as Markdown/PDF. |
| 2 | **Stock Explorer** | Search any Nifty 500 stock: chart, 52w range, SMA 50/200, volume spikes, corporate actions, relative strength vs index and sector, recent announcements/news. Comparison of up to 10 stocks is a view here. |
| 3 | **Mover Scanner** | Stocks with abnormal moves today (z-score + volume ratio), split/bonus-safe, with sector context. Entry point to feature 4. |
| 4 | **Event Explainer (flagship)** | For one abnormal move: evidence bundle → cited, graded explanation with alternatives and an explicit "unexplained" share. Streams progress to the UI. |

Plus a **thin Research Chat** (LangGraph tool-calling agent over our own DB tools) as a convenience, not a pillar, and **LLM Settings** (§9): add a router by name + API key, pick a model from its live list, or switch to Ollama and a local model, all from the UI.

### Non-goals (explicitly out)
Trading signals, buy/sell/target outputs, portfolio advice, order execution, tick data, F&O, full-article scraping, historical "explain any past date", multi-user auth, payments, bulk data export or redistribution of NSE data.

### Stretch (only after MVP is solid)
- **TimesFM 2.5 baseline experiment** (post-Phase 2; see §5.5): forecast-based "expected range" for volume / abnormal return / breadth / VIX, benchmarked against classical baselines.
- Expose **MarketPulse's own MCP server** (FastMCP) so Claude/ChatGPT can query explanations. Strong portfolio signal: consumer *and* producer of MCP.
- FRED macro series (US 10y, USD/INR, WTI, S&P 500) as extra context evidence.
- Portfolio X-ray, FII/DII via manual CSV import.

---

## 5. How "why did it move?" actually works

### 5.1 Step 1: Detect abnormal moves (pure Python, no LLM)
```
ret_t        = close_t / adj_prev_close_t - 1             # corporate-action adjusted
beta         = OLS slope of stock daily returns vs benchmark over last 60 sessions
               (benchmark = stock's sector index if available, else Nifty 500)
abnormal_t   = ret_t - beta * benchmark_ret_t
z_t          = abnormal_t / std(abnormal over last 60 sessions, excluding t)
vol_ratio_t  = volume_t / median(volume, last 20 sessions)
event        = |z| >= 2.5  AND  |ret| >= 2%  AND  vol_ratio >= 1.5     # all configurable
```
- Universe: Nifty 500 for MVP, series `EQ` only (skip BE/BL/BT: trade-to-trade, illiquid). **Configurable (`UNIVERSE=nifty500`) and built to expand:** cost scales with symbols × 3-month history chunks, so going wider is a bigger backfill window and a longer job, not a redesign. Rate limits are the only real ceiling.
- Skip or adjust any stock with a **corporate action ex-date** in the window.
- Each event stores its **decomposition**: market part, sector part, idiosyncratic part. If idiosyncratic is small, the right answer is *"the market/sector did it"*, with **no LLM call needed**.

### 5.2 Step 2: Gather candidate evidence (SQL + rules)
- Company announcements (NSE) for the symbol in the lookback window, **categorised by the `SUBJECT:` tag** (results, board outcome, acquisition, order win, investor meet, postal ballot, …). Routine categories are down-weighted.
- Headlines linked to the symbol by **entity linking** (§7.3).
- Sector and index peers' co-movement; India VIX change; RBI releases that day.
- Volume spike and 52-week proximity.

### 5.3 Step 3: Align to trading sessions (IST)
NSE session ≈ 09:15–15:30 IST, Mon–Fri excluding holidays.

| Item published | Attributed to |
|---|---|
| Before 09:15 | That day's session |
| 09:15–15:30 | That day's session; **only** claim "before the move" if our 5-min snapshots support it, otherwise say "same day, timing unresolved" |
| After 15:30 (many NSE announcements land ~17:00) | **Next** session |
| Weekend/holiday | Next trading session |

Store timestamps in UTC with explicit IST conversion; the NSE feed uses `dd-Mon-yyyy hh:mm:ss` with **no timezone**, so assume IST.

### 5.4 Step 4: LLM explains, verifier polices (LangGraph)
- The LLM receives only the **evidence bundle** with IDs (`E1…En`) and the numeric decomposition. It never computes numbers.
- Output schema (Pydantic):
  ```
  ExplanationReport {
    headline, move: {ret, abnormal_ret, z, vol_ratio},
    drivers: [{claim, evidence_ids[], strength: strong|moderate|weak}],
    alternatives: [str], unexplained: bool, caveats: [str]
  }
  ```
- **Verifier node** (deterministic): every `evidence_id` exists; every number in prose appears in the bundle; no advisory wording. One retry, then fall back to a **template-rendered** explanation. A weak local model degrades gracefully instead of hallucinating.
- **Evidence strength is rule-scored, not LLM-scored:** source type weight × timing fit × stance agreement × sector corroboration. The LLM only judges *relevance* and *stance* of each headline (structured, cheap, batched).
- **Abstention is a first-class output**: `unexplained: true` with "no identifiable catalyst in collected sources".
- Language rule: *"coincided with / may have contributed"*, never *"caused"*. Correlation ≠ causation is shown in the UI.

### 5.5 Optional experiment: forecast-based baselines (TimesFM 2.5)

**Idea:** replace "normal = trailing 60-day stats" with "normal = a forecast band" for series that have real structure (volume has weekday, expiry-day and results-season patterns).

- **Use it for:** expected band of volume, abnormal return, market breadth and India VIX; later, the typical intraday volume curve from our own 5-min snapshots ("unusual by 11:00").
- **Detector change:** flag when the actual value falls outside the 80–90% predictive interval. The distance outside the band becomes a **"surprise" input** to the rule-based evidence scorer (§5.4). The LLM never sees or produces forecasts.
- **Not for:** price forecasting or anything user-facing that reads like a prediction. Equity prices are close to a random walk, and forecasts conflict with the no-advice rule (§12). UI wording: **"expected range"**, never "forecast".
- **Interface:** `BaselineModel` with `fit_predict(series, horizon) -> {median, q10, q90}`. Implementations: `RollingMedianBaseline` (**MVP default**), `SeasonalBaseline` (day-of-week, EWMA), `TimesFMBaseline` (experiment).
- **Gate:** ship TimesFM only if it **beats the classical baselines** on a backtest over our own history. Metrics: false-positive rate at fixed recall, interval coverage (does the 90% band contain ~90% of actuals?), and stability around expiry days and results season. Publish the ablation table in the README whichever model wins.
- **Constraints:**
  - **Inference only, zero-shot.** NSE terms forbid training/fine-tuning on their data (§3, §12). Do not fine-tune.
  - Optional dependency group (`uv sync --extra timesfm`); the model is CPU-capable but pulls in torch. Verify the current model card, licence and API before pinning (Phase 0 note).
  - Cache forecasts per (series, date); never block the API on inference.

---

## 6. Architecture

```
                        ┌──────────────────────────── Next.js UI ───────────────────────────┐
                        │ Overview │ Explorer │ Scanner │ Explainer (SSE) │ Chat │ Reports  │
                        └──────────────────────────────┬─────────────────────────────────────┘
                                                       │ REST + SSE
┌──────────────────────────────────────────────────────▼──────────────────────────────────────┐
│ FastAPI                                                                                       │
│  routes → services → ┌──────────────────────┐   ┌────────────────────────────────────────┐  │
│                      │ LangGraph agents      │   │ Analytics (pandas/numpy, deterministic) │  │
│                      │  • explainer graph    │◄──┤ returns · beta/z · breadth · movers     │  │
│                      │  • chat graph         │   │ corp-action adj · attribution scoring   │  │
│                      │  • verifier           │   └─────────────────▲──────────────────────┘  │
│                      └──────────┬───────────┘                      │                          │
│                                 │ typed tools (read our DB)        │                          │
│                      ┌──────────▼───────────┐          ┌───────────┴──────────┐              │
│                      │ LLM factory          │          │ PostgreSQL            │              │
│                      │ Ollama│OpenRouter│…  │          │ bars·news·events·…    │              │
│                      └──────────────────────┘          └───────────▲──────────┘              │
│                                                                    │ upserts (idempotent)     │
│  Scheduler (APScheduler, IST market calendar)                      │                          │
│   • EOD ingest      • 5-min snapshot recorder      • news/announcement collector              │
└─────────────┬──────────────────────┬──────────────────────────────┬──────────────────────────┘
              │ MCP client            │ MCP client                   │ HTTP/RSS
     NSE Bhavcopy MCP         NSE CM-Market MCP          NSE announcements · RBI · ET · BS · Mint · BL
```

**Principles**
1. **Two paths to data.** *Ingestion* (deterministic code calls MCP, writes to Postgres) and *agents* (LLM reads Postgres via typed tools; at most one live tool, `get_live_quote`, goes straight to MCP). The UI stays fast and works when NSE is slow.
2. **Adapters everywhere:** `MarketDataProvider`, `NewsProvider`, `LLM` factory. Swap NSE MCP for a licensed feed without touching analytics.
3. **LangGraph only where it earns its keep:** one explicit `StateGraph` for the explainer (parallel evidence fan-out → score → draft → verify → retry/fallback), one small tool-calling graph for chat. Ingestion is plain scheduled jobs, not a graph.
4. **Idempotent, replayable ingestion.** Every write is an upsert keyed naturally; every raw MCP/RSS payload hash is stored so a run can be reproduced.
5. **Graceful degradation.** Provider down → serve stale data with a "last updated" badge. LLM down → analytics-only, template summaries.

### Explainer graph
```
START → load_event → [ fetch_announcements ‖ fetch_headlines ‖ fetch_sector_peers ‖ fetch_macro ]
      → score_evidence (rules) → judge_relevance (LLM, batched, structured)
      → draft_report (LLM, structured) → verify ──ok──► END
                                          └─fail (≤1 retry)─► draft_report
                                          └─fail again──► template_report → END
```
State and runs persisted with the **LangGraph Postgres checkpointer**; final reports also stored in `explanations`.

---

## 7. Data sources and ingestion

### 7.1 Sources (status verified 2026-11-23)

| Source | Use | Access | Cost | Notes |
|---|---|---|---|---|
| NSE MCP, bhavcopy | EOD OHLCV, breadth, indices, corp actions | MCP | Free | Core. ≤3 mo/call. |
| NSE MCP, cm-market | Delayed quotes, gainers/losers, live indices | MCP | Free | Snapshot every ≥5 min. |
| **NSE announcements RSS** | Company filings/results/orders | `https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml` (~640 items, ttl 5 min) | Free | Best catalyst source. Title is **company name**; the PDF filename prefix is the **symbol** (e.g. `NAZARA_…pdf`). |
| **RBI press releases RSS** | Policy/regulatory context | `https://www.rbi.org.in/pressreleases_rss.xml` | Free | Live. |
| Economic Times markets RSS | Headlines | `economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms` | Free, personal use | ~50 items. |
| Business Standard markets RSS | Headlines | `business-standard.com/rss/markets-106.rss` | Free, personal use | ~35 items. |
| Mint markets RSS | Headlines | `livemint.com/rss/markets` | Free, **personal non-commercial only** | |
| BusinessLine markets RSS | Headlines | `thehindubusinessline.com/markets/feeder/default.rss` | Free | |
| NSE `ind_nifty500list.csv` | Universe + industry/sector | `nsearchives.nseindia.com/content/indices/` | Free | Cols: Company, Industry, Symbol, Series, ISIN. |
| FRED (optional) | US10Y, USD/INR, WTI, S&P500 | API key (free) | Free | Daily, 1-day lag; context only. |
| ~~Moneycontrol RSS~~ | ~~Headlines~~ | | | **Dead feed (2024). Dropped.** |
| ~~NewsAPI free~~ | ~~Search~~ | | | 24h delay, dev-only. **Dropped.** |
| Google News RSS (optional, off by default) | Per-symbol headline search | | Free | Grey-area terms; personal experimentation only. |

### 7.2 Schedules (IST, market-calendar aware, all jobs idempotent)
| Job | When |
|---|---|
| **News + announcements collector** | Every 5 min, 24×7 (**start in Phase 1**: history can't be backfilled) |
| Snapshot recorder | Every 5 min, 09:15–15:35 on trading days |
| EOD ingest | Poll from ~18:00 until `get_market_breadth(date)` returns *that* date; then mark bars `is_final=true`; retry with backoff |
| Analytics + mover detection | After EOD finalise |
| Daily brief generation | After analytics |
| Universe refresh | Weekly |

NSE holiday calendar is maintained as data (`holidays` table), with a fallback to "previous trading day" detection from tool responses.

### 7.3 News entity linking (the hard part)
1. **Alias table** per instrument: legal name, short name, symbol, ISIN, manual aliases ("HDFC Bank" ↔ `HDFCBANK`).
2. NSE announcements: take the **symbol from the PDF filename prefix**, fall back to company-name match.
3. Headlines: word-boundary full-name/symbol match. **Never match generic tokens** ("Tata", "Bank", "India") alone.
4. Ambiguous candidates → LLM relevance judge (structured: `{symbol, relevant: bool, stance: positive|negative|neutral|unclear}`).
5. Prefer **precision over recall**; a missed link yields "unexplained", a wrong link yields a false story.
6. Dedupe by normalised-title hash + URL.

Store **only**: title, link, source, published_at, category, hash, entity links. No full-article text and no copying of publisher content. Sending headline text to an LLM is fine; republishing it isn't.

---

## 8. Technology decisions

| Area | Choice | Why / notes |
|---|---|---|
| Language/runtime | Python 3.11+, `uv` | Requested; fast env management. |
| API | FastAPI + SSE | Streams LangGraph events to the UI. |
| Agents | **LangGraph** | Requested; fits parallel evidence fan-out + verify/retry. |
| MCP client | Official `mcp` SDK + `langchain-mcp-adapters` | Streamable-HTTP supported. |
| DB | **PostgreSQL 16** via Docker | Free, relational data, FTS built in, LangGraph checkpointer exists. SQLite only for throwaway unit tests. MongoDB rejected (SSPL, relational data). |
| ORM/migrations | SQLAlchemy 2 + Alembic, `psycopg` 3 | Migrations from day one. |
| Scheduler | APScheduler (in-process) | No Celery/Redis at POC scale. |
| Analytics | pandas, numpy, statsmodels or plain numpy OLS | Deterministic, testable. |
| Baselines (optional) | `BaselineModel` interface; TimesFM 2.5 as opt-in extra | Experiment only, gated by backtest (§5.5). |
| News parsing | `feedparser`, `httpx` | |
| Frontend | Next.js, TypeScript, Tailwind, TanStack Query | |
| Charts | TradingView **Lightweight Charts** (Apache-2.0; keep its required attribution) | |
| Testing | pytest, respx/recorded fixtures, Playwright (smoke) | |
| Tooling | ruff, mypy, pre-commit, GitHub Actions | CI must **never** call NSE live. |
| Packaging | Docker Compose for demo/prod. **In dev on this laptop only Postgres runs in Docker**; backend and frontend run natively (§9.4). Ollama stays on the host | |

**Pin versions after a Phase 0 smoke test.** On 2026-11-23 PyPI showed: `langgraph 1.2.x`, `langchain-mcp-adapters 0.3.x`, `mcp 2.x` (major bump; verify API vs. older tutorials), `langchain-ollama 1.1.x`, `langchain-openai 1.8.x`, `fastapi 0.165.x`.

---

## 9. Pluggable LLM layer and in-app provider settings

**Your requirements:** model/provider definitions in their own file; new connections addable independently ("plugin type"); a UI where you type a router name (e.g. OpenRouter), paste an API key, pick a model, and can also switch to Ollama.

### 9.1 Design

| Piece | What it is |
|---|---|
| **Adapter** (code, one small file each, `llm/adapters/`) | `ollama`, `openai_compat` (covers **OpenRouter, Groq, Together, OpenAI, LM Studio, vLLM**, i.e. any `/v1` endpoint). Later, optional native `anthropic`, `gemini`. Interface: `build(model, params) -> chat model`, `list_models()`, `test()`. **New provider type = one new file.** |
| **Presets file** `backend/config/llm_providers.yaml` (checked in, **no secrets**) | Known providers: id, display name, adapter type, default `base_url`, models endpoint, docs link, capability hints. Adding a well-known router = a YAML entry. |
| **Provider instances** (DB `llm_providers`) | What *you* configure in the UI: name, preset or "Custom", base URL, **encrypted API key**, enabled. |
| **Model list** | Fetched live from the provider (`/models`, or Ollama `/api/tags`) when you open the picker. |
| **Active selection** (DB `llm_settings`) | One default `(provider, model)` plus optional per-task overrides: `relevance`, `draft`, `chat`, `brief`. Header dropdown switches it live; applies to new runs only. Every stored explanation records provider + model. |
| **Capability probe** | "Test" runs a tiny smoke test: reachability, tool-calling, JSON-schema output. Results cached per `(provider, model)` in `llm_models.capabilities` and editable. Graph nodes read **capabilities**, never provider names. |
| **Bootstrap** | `LLM_*` env vars seed one provider on first run (handy for CI/headless). |

```yaml
# backend/config/llm_providers.yaml (shape)
presets:
  - {id: ollama,     name: Ollama (local), type: ollama,        base_url: "http://localhost:11434"}
  - {id: openrouter, name: OpenRouter,     type: openai_compat, base_url: "https://openrouter.ai/api/v1"}
  - {id: groq,       name: Groq,           type: openai_compat, base_url: "https://api.groq.com/openai/v1"}
  - {id: custom,     name: Custom OpenAI-compatible, type: openai_compat, base_url: ""}
```

**UX flow:** Settings → LLM providers → *Add provider* → pick preset (or Custom) → name → paste key → **Test connection** → choose model from the fetched list → *Save* → optionally *Use as default* or assign to a task. For Ollama: pick `Ollama`, no key, choose from installed models.

### 9.2 Secrets and safety
- Keys **encrypted at rest** (Fernet; master key `APP_SECRET_KEY` from env, never in the DB or repo). **Write-only:** the API never returns a key, only `••••1234`. Never logged; redacted in error traces.
- **SSRF control for custom base URLs:** in local mode any URL is allowed; in public mode only allowlisted preset hosts, and private/loopback IP ranges are blocked.
- **Public demo mode:** keys are **bring-your-own and not stored server-side**. The browser holds the key and sends it per request in a header; the backend uses it for that request only. The `Ollama` option is hidden (our server cannot reach a visitor's localhost). Say plainly in the UI that the key transits our server.
- OpenRouter: use its **provider-routing option to deny data collection/training on prompts** (verify the current parameter name). Free models are heavily rate-limited and change.

### 9.3 Behaviour rules
- **Narrow tasks by design:** (1) per-headline relevance/stance, (2) schema-bound explanation draft, (3) short brief narrative. Multi-step tool use exists only in the chat graph and may need a stronger model.
- **Never** let the LLM do arithmetic or invent identifiers; numbers come from the evidence bundle and the verifier checks them.
- Fallbacks by capability: no tool-calling → prompt + parsed JSON; no structured output → JSON-schema prompt + Pydantic repair; repeated failure → template report.
- **Provider benchmark** (portfolio artefact): same ~20 fixture events × each model → schema-valid rate, citation validity, abstention correctness, latency, cost. Publish the table.

### 9.4 This laptop: resource plan
Measured: Lenovo 81WB, **i3-10110U (2 cores/4 threads), 7.8 GB RAM, Intel UHD (no GPU), C: ~10 GB free, D: ~186 GB free**. Installed: Docker 29.x, Ollama with `gemma4:e2b` (4.6 GB) and `embeddinggemma`.

- **Local LLM is a fallback, not the default.** Expect a few tokens/s and weak tool-calling. Use it for short, narrow tasks (relevance batches, templated brief) and for offline demos of the pluggability. Router models do explainer drafting and chat.
- **Memory budget:** Windows ~3 GB + Docker/WSL2 + Postgres + backend + browser leaves little. Cap WSL2 in `%UserProfile%\.wslconfig` (`[wsl2] memory=2GB`), **run only Postgres in Docker**, run backend and frontend natively, and never load an Ollama model while running heavy builds.
- **Disk:** C: is nearly full. Move **Docker Desktop's disk image** to D: (Settings → Resources → Advanced) and set **`OLLAMA_MODELS=D:\ollama\models`**.
- **Heavy optional pieces** (TimesFM/torch, §5.5) stay off on this laptop unless there is headroom; run them on the demo VM or skip.

---

## 10. Data model (PostgreSQL)

| Table | Key columns |
|---|---|
| `instruments` | `symbol` PK, `name`, `isin`, `industry`, `in_universe`, `aliases` (text[]) |
| `daily_bars` | PK(`symbol`,`date`): o,h,l,c,prev_close,volume,value, `is_final`, `fetched_at`, `raw_hash` |
| `intraday_snapshots` | PK(`symbol`,`ts`): ltp, change_pct, volume, source_updated_at |
| `index_daily` | PK(`index_name`,`date`): ohlc, change_pct, pe, pb, div_yield |
| `market_breadth_daily` | `date` PK: advances, declines, unchanged, ad_ratio, total_volume, vix, vix_chg |
| `corporate_actions` | `symbol`, `ex_date`, `type`, `ratio`, `raw` |
| `news_items` | `id`, `source`, `url` UNIQUE, `title`, `published_at` (UTC), `fetched_at`, `category`, `title_hash`, `tsv` (FTS) |
| `news_entities` | `news_id`, `symbol`, `method` (filename/name/llm), `confidence`, `stance` |
| `movers` | `id`, `symbol`, `date`, `ret`, `abnormal_ret`, `z`, `vol_ratio`, `mkt_part`, `sector_part`, `idio_part`, `status` |
| `explanations` | `id`, `mover_id`, `model`, `prompt_version`, `report` jsonb, `evidence` jsonb, `verified`, `fallback_used`, `created_at` |
| `reports` | `date`, `kind`, `markdown`, `created_at` |
| `holidays` | `date`, `description` |
| `ingest_runs` | `job`, `started_at`, `ok`, `rows`, `error` |
| `llm_providers` | `id`, `name`, `preset_id`, `type`, `base_url`, `api_key_enc`, `enabled`, `params` jsonb |
| `llm_models` | PK(`provider_id`,`model_id`): `capabilities` jsonb, `probed_at` |
| `llm_settings` | `scope` (default/relevance/draft/chat/brief), `provider_id`, `model_id` |
| LangGraph checkpoint tables | managed by `langgraph-checkpoint-postgres` |

Indexes: `(symbol, date)`, `news_items(published_at)`, GIN on `tsv`, `news_entities(symbol, news_id)`.

---

## 11. API (v1)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/health` | DB, NSE MCP reachability, LLM reachability, last ingest times |
| GET | `/api/v1/market/overview?date=` | Indices, breadth, VIX mood, sector rotation, mover counts |
| GET | `/api/v1/market/brief?date=` | Stored/generated daily brief |
| GET | `/api/v1/stocks/search?q=` | Symbol search |
| GET | `/api/v1/stocks/{symbol}` | Profile, 52w, SMAs, volume analysis, relative strength |
| GET | `/api/v1/stocks/{symbol}/bars?range=` | Chart series |
| GET | `/api/v1/stocks/{symbol}/news` | Linked announcements + headlines |
| GET | `/api/v1/stocks/compare?symbols=` | ≤10 stocks, same window |
| GET | `/api/v1/movers?date=&min_z=` | Abnormal movers |
| POST | `/api/v1/movers/{id}/explain` | Start explanation; returns `run_id` |
| GET | `/api/v1/explain/{run_id}/stream` | **SSE** progress + final `ExplanationReport` |
| GET | `/api/v1/explanations/{id}` | Stored report |
| POST | `/api/v1/chat` | Chat turn (SSE) |
| GET | `/api/v1/llm/info` | Active provider/model + capabilities |
| GET | `/api/v1/llm/presets` | Presets from `llm_providers.yaml` |
| GET / POST | `/api/v1/llm/providers` | List / add a provider (key is write-only) |
| PATCH / DELETE | `/api/v1/llm/providers/{id}` | Edit, rotate key, disable, remove |
| POST | `/api/v1/llm/providers/{id}/test` | Connectivity + capability probe |
| GET | `/api/v1/llm/providers/{id}/models` | Live model list |
| PUT | `/api/v1/llm/settings` | Default + per-task provider/model |

**Local mode:** no auth (single user, CORS limited to the frontend origin). **Public mode (`DEMO_MODE=public`):** data endpoints are read-only and rate-limited; provider-management endpoints are disabled; `explain`/`chat` accept a per-request BYO key via headers and never persist it.

---

## 12. Compliance, licensing and safety rules

**Non-negotiables for this POC**
1. **Non-commercial, always.** Free, no ads, no sign-up fee, no monetisation. A **public read-only demo is allowed only under the controls in §12.1**; a video is the fallback.
2. **Do not commit NSE data to the repo** (no dumps, no large fixtures). Test fixtures are **small synthetic or minimal-trimmed** payloads.
3. **No training/fine-tuning** on NSE data. No embedding it into a distributed model artefact.
4. **Attribution + freshness labels** in the UI: "Source: NSE · delayed 1–3 min / end-of-day · as of <timestamp>".
5. **Not investment advice.** The output guardrail blocks buy/sell/hold, price targets, and forecasts; a fixed disclaimer is shown on every explanation and report.
6. **Publisher content:** store headline/link/timestamp only; honour each feed's terms (Mint is personal non-commercial); no article scraping.
7. **Polite client:** concurrency ≤3, exponential backoff, local caching, identifiable `User-Agent`. NSE's MCP is a free shared service.
8. **Privacy:** don't send personal data to LLM providers. Prefer Ollama for anything sensitive.

### 12.1 Public demo plan (priority)

**Honest position:** NSE's disclaimer says the data is for informational purposes and not for commercial use or commercial products. A free, non-monetised, educational demo is plausibly within that, but the interpretation is NSE's, and public display is wider exposure than personal use. I can't promise it is permitted. So we reduce risk and keep an off switch.

1. **Ask NSE first** (Phase 0): short email describing a free, non-commercial portfolio demo showing derived analytics on end-of-day data, with attribution. Save the reply in `docs/decisions/0002-public-demo.md`.
2. **Derived, delayed, read-only.** Public mode shows **end-of-day** data and our analytics/explanations. No live-delayed snapshots, no raw bulk API, no CSV/download, no tick-like dumps, chart windows capped (≈6 months), rate limits.
3. **Official news sources only, in full.** Per-source flag `public_display`: **true for NSE announcements and RBI**; false for commercial publisher feeds (ET, BS, Mint, BL) until their terms are checked. For those, public mode shows source name + link-out only and uses them internally for scoring.
4. **Precompute everything.** The owner's pipeline generates overview, movers and explanations once after EOD; public visitors **trigger zero LLM calls** (no cost, no abuse). Live features (re-explain, chat) need **bring-your-own key** (§9.2).
5. **Visible compliance:** "Source: NSE, end-of-day, as of <date>", not-investment-advice disclaimer, attribution for Lightweight Charts, link to NSE terms.
6. **Kill switch:** `PUBLIC_DEMO_ENABLED=false` swaps the site for the video/sample page within one deploy. Test it before launch.
7. **Hosting (verify current free-tier limits, they change often):**
   - Frontend: Vercel or Cloudflare Pages.
   - Backend + collector + Postgres: one small always-on VM with Docker Compose (e.g. a free-tier VM) **or** a container host. Beware free tiers that **sleep**, because they would break the 5-minute collector.
   - Fallback: GitHub Actions cron as collector writing to a free managed Postgres (cron granularity ~5 min, can lag).
   - Early demo only: this laptop + a tunnel (laptop must stay on; RAM is tight, see §9.4).

**Phase 0 task:** read NSE's full *Terms of Use*, *Disclaimer* and *Privacy Policy* (linked from the MCP page) and record conclusions in `docs/decisions/0001-licensing.md`. I only read the MCP disclaimer, not the full ToU.

---

## 13. Folder structure

```
marketpulse-ai/
├─ README.md                  # pitch, GIF/video, benchmark table, how to run
├─ Project.md                 # this file
├─ docker-compose.yml         # postgres, backend, frontend
├─ .env.example
├─ docs/
│  ├─ architecture.md
│  ├─ nse-mcp-tools.md        # snapshot of tools/list + gotchas
│  └─ decisions/              # ADRs: 0001-licensing, 0002-db, 0003-llm-layer, 0004-baseline-models, …
├─ scripts/
│  └─ spike_nse_mcp.py        # Phase 0 probe
├─ backend/
│  ├─ pyproject.toml
│  ├─ alembic/
│  ├─ config/llm_providers.yaml   # provider presets, no secrets
│  ├─ src/marketpulse/
│  │  ├─ config.py            # pydantic-settings
│  │  ├─ db.py  models.py
│  │  ├─ providers/
│  │  │  ├─ market/  base.py  nse_mcp.py
│  │  │  └─ news/    base.py  rss.py  nse_announcements.py
│  │  ├─ ingest/              # scheduler.py calendar.py eod.py snapshots.py news.py universe.py
│  │  ├─ analytics/           # returns.py corp_actions.py anomalies.py breadth.py attribution.py
│  │  ├─ news/                # entity_linking.py dedupe.py categorize.py
│  │  ├─ llm/                 # registry.py secrets.py factory.py capabilities.py schemas.py prompts/
│  │  │  └─ adapters/         # ollama.py openai_compat.py  (add new provider types here)
│  │  ├─ agents/              # explainer_graph.py chat_graph.py tools.py verifier.py guardrails.py
│  │  ├─ reports/             # daily_brief.py
│  │  └─ api/                 # main.py routes/{market,stocks,movers,explain,chat,health}.py
│  └─ tests/                  # unit/ contract/ golden/ eval/
└─ frontend/
   ├─ app/                    # overview, stocks/[symbol], movers, explain/[id], chat, reports, settings/llm
   ├─ components/             # charts, evidence-card, strength-badge, sse-timeline
   └─ lib/api.ts
```
Keep it flat until a module outgrows its file.

---

## 14. Roadmap and exit criteria

**Current focus: Phases 0 to 6 running locally, then the demo video. Phase 7's public deployment is deferred.**

Effort: S ≈ days, M ≈ 1–2 weeks, L ≈ 2+ weeks (part-time). Do them in order.

| Phase | Deliverable | Exit criteria | Size |
|---|---|---|---|
| **0. Spike and decisions** | `spike_nse_mcp.py` connects via official MCP SDK **and** `langchain-mcp-adapters`; snapshot of both `tools/list`; probe `cm_get_equity_stocks(limit)` max (could it return the whole market in one call?); confirm provisional-bar behaviour; measure latency/rate tolerance; verify one real LangGraph run on Ollama and one on OpenRouter; read NSE ToU **and email NSE about the public demo**; pick demo hosting; ADRs | Written gotchas list; pinned versions; go/no-go on snapshot recorder | S |
| **1. Foundations + collectors** | Repo, Docker Postgres, Alembic, config, universe load (Nifty 500 CSV), market calendar, **news + announcements collector running continuously**, EOD ingest with 90-day backfill into `daily_bars` | Collector has run ≥24h without duplicates; EOD job idempotent; `ingest_runs` populated | M |
| **2. Analytics engine** | Returns, corp-action adjustment, beta/z, volume ratio, breadth, mover detection, sector map; decomposition | Unit tests: a synthetic split is **not** flagged; known synthetic spike **is**; decomposition sums to total | M |
| **3. Entity linking + scoring** | Alias table, linking rules, announcement categories, rule-based evidence scorer, session alignment | Labelled set of ≥50 headlines/announcements: precision ≥ 0.9 on links; scorer unit tests | M |
| **4. LLM layer + explainer graph** | **Provider registry (adapters, presets file, encrypted keys, capability probe)**, factory, relevance judge, drafter, verifier, template fallback, LangGraph Postgres checkpointer, **eval harness** | Citation validity 100% on eval set (post-verifier); abstention triggers on no-evidence fixtures; schema-valid ≥ 95% on at least one local model | L |
| **5. API + chat** | FastAPI routes, SSE streaming, chat graph over DB tools, guardrails | Contract tests; chat answers a question using **only** tool results; advisory prompts refused | M |
| **6. Frontend** | Overview, Explorer, Scanner, Explainer page with live evidence timeline, Chat, **Settings → LLM providers (add router by name + key, test, pick model, switch to Ollama)** | Playwright smoke; Lighthouse sanity; freshness/attribution labels shown | L |
| **7. Reports + hardening + showcase** | Daily brief (MD/PDF), snapshot recorder polish, CI, README, 2-min demo video, **provider benchmark table**, **public demo deployment + kill switch (§12.1)**, optional MarketPulse MCP server | Fresh clone → `docker compose up` works; demo recorded; benchmark published | M |

**Why collectors in Phase 1:** news history can't be bought back later, and every day the collector runs is a day of explainable moves.

### MVP acceptance criteria
- [ ] On a trading day, Overview, Scanner and Daily Brief are generated automatically after EOD.
- [ ] A stock split/bonus never appears as a mover.
- [ ] ≥ 80% of detected movers get either a cited explanation **or** an explicit "no identifiable catalyst"; **0%** uncited claims.
- [ ] Every number in generated text is traceable to the bundle (verifier-enforced).
- [ ] **From the UI**, add OpenRouter (name + key), pick a model, run an explanation; switch to Ollama and run again, with no restart and no code change. Keys are never shown back or logged.
- [ ] Public demo URL serves precomputed EOD data with **zero LLM calls** for read-only visitors; provider-management endpoints are disabled; the kill switch works.
- [ ] App works read-only (stale-badged) if NSE MCP or the LLM is down.
- [ ] CI is green without network access to NSE.
- [ ] No advisory output in a 30-prompt red-team set.

---

## 15. Testing and evaluation

| Layer | How |
|---|---|
| Analytics | Pure-function unit tests on synthetic series (splits, gaps, holidays, low-volume) |
| Providers | **Contract tests** against recorded, minimal payloads; plus one opt-in `--live` smoke test run manually |
| Entity linking | Labelled set; precision/recall tracked per release |
| LLM graphs | Fixed-seed (`temperature=0`) golden cases, run per provider; metrics: schema-valid rate, citation validity, numeric-faithfulness, abstention correctness, latency, tokens |
| Verifier | Adversarial fixtures (fake evidence IDs, invented numbers, "buy now") must fail |
| API/UI | pytest + Playwright smoke |

Ground truth accrues from the collector: label ~20 real events by hand (announcement-driven earnings/orders are the easiest) to seed a regression set.

---

## 16. Risk register

| Risk | Impact | Mitigation |
|---|---|---|
| NSE changes tool names/schemas or goes down (new, no SLA) | Ingest breaks | Contract tests, provider adapter, stale-data mode, daily `tools/list` diff job |
| NSE terms interpreted as forbidding persistent storage or a public demo | Demo must come down | §12.1: ask NSE first, EOD-only derived view, no bulk export, kill switch, video fallback |
| LLM narrates a false cause | Credibility | Evidence-bundle + verifier + abstention + "coincided with" language |
| Weak local model fails tool-calling/structured output | Chat/explainer flaky | Capabilities flags, constrained JSON, template fallback, benchmark to pick model |
| RSS windows too short / feeds change | Fewer explainable events | Continuous collector from day 1; multiple sources; Google News RSS optional |
| Entity-linking false positives | Wrong stories | Precision-first rules, LLM judge, labelled set |
| Provisional bars stored as final | Wrong analytics | `is_final` flag; finalise only after breadth-date confirmation |
| Scope creep | Never ships | 4 core features; stretch only after MVP |
| Local LLM too slow on this laptop (2 cores, 7.8 GB RAM, no GPU) | Poor UX, OOM | Router default; Ollama for narrow tasks; Docker = Postgres only; WSL2 memory cap; data on D: |
| Prompt/data leakage to third-party LLM hosts | Privacy/ToS | Deny-training routing, Ollama for sensitive, ADR |
| API key leakage (UI-stored or BYO keys) | Account abuse | Fernet at rest, write-only, never logged; public mode doesn't persist keys |
| SSRF through user-supplied base URL | Server pivot | Allowlist + private-IP block in public mode |
| Public demo abuse / cost | Bills, bans | Precomputed data, rate limits, BYO key for live LLM features |
| Forecast baseline looks smart but doesn't beat simple stats; or reads as a "prediction" | Wasted effort / advice risk | Classical baseline is the default; backtest gate; "expected range" wording; no price forecasts |

---

## 17. Path to "enterprise" (decide later)

Everything NSE-specific sits behind `MarketDataProvider`. To go commercial:
1. **Market data:** obtain an NSE data licence or use a licensed vendor; implement a new adapter; analytics and agents are unchanged.
2. **News:** licensed provider (replace RSS adapter).
3. **LLM:** hosted provider under a data-processing agreement, or self-hosted open-weight model; review model licences.
4. **Platform:** managed Postgres, queue/worker (Celery/Arq/Temporal) in place of in-process APScheduler, auth/multi-tenancy, observability (OpenTelemetry/LangSmith or Langfuse), rate limiting.
5. **Legal:** assess SEBI implications of presenting analytical output as a product (disclaimers aren't a safe harbour for advice); engage counsel.

---

## 18. Decisions recorded (your answers)

| # | Question | Decision | Consequence |
|---|---|---|---|
| 1 | Hardware / LLM | Laptop (i3-10110U, 7.8 GB, no GPU). Models and providers must be **separately defined and pluggable**; UI to add a router by name + key + model, or pick Ollama. | §9: adapters + presets file + DB registry + Settings UI; router default, Ollama fallback; resource plan §9.4 |
| 2 | Public demo | **High priority**; video acceptable as fallback. | §12.1: ask NSE, EOD-only derived read-only site, precompute, BYO key, kill switch |
| 3 | Docker Desktop | OK (v29 already installed). | Postgres in Docker; SQLite fallback dropped; move Docker data to D: |
| 4 | Nifty 500 universe | Yes, **expand later**. | `UNIVERSE` config; backfill window is the scaling knob (§5.1) |

### Open items (none block local work)
1. ~~Router accounts~~ **Resolved: OpenRouter only.** It is the default preset and the only hosted provider in the MVP; the Groq preset stays in the YAML but unused. The provider benchmark (§9.3) runs OpenRouter models plus local `gemma4:e2b`, and the Phase 0 LangGraph check uses OpenRouter and Ollama.
2. ~~NSE email~~ **Owner will send it personally** (not blocking local work).
3. ~~Hosting budget~~ **Deferred** until local works. Original question: strictly ₹0, or is a small paid VM acceptable if free tiers prove unreliable for the collector?

---

## 19. Implementation status (built 2026-11-23)

Phases 0–6 are built and run locally (`Backend/` + `Frontend/`, see [README.md](README.md)). Verified on this laptop:
first load of 496 Nifty 500 stocks with 12 months of history, 706 news/filing items, 9 abnormal movers on 2026-11-23;
explainer produced a verified, cited report with local `gemma4:e2b` (~5 min on CPU); chat grounded answers (~70 s);
OpenRouter provider add/list/test/delete through the UI flow; 9 backend checks pass; frontend typechecks, lints and builds.

**Where the build deliberately differs from the plan above (simpler, same outcome):**

| Plan | Built | Why |
|---|---|---|
| Official MCP SDK / `langchain-mcp-adapters` | ~60-line JSON-RPC client over httpx (`nse.py`) | Only `initialize` + `tools/call` needed; keeps the stack synchronous; no SDK-version risk |
| Alembic migrations | `create_all` | No live data to migrate yet; add Alembic before the first breaking schema change |
| Sector index as beta benchmark | Market beta vs Nifty 500; industry part = mean abnormal return of industry peers | Needs no sector-index mapping or extra NSE calls |
| Chat as tool-calling agent | Retrieve facts from our DB → grounded answer | Works with small local models that can't call tools |
| LangGraph Postgres checkpointer | Reports stored in `explanations` | Graph runs are short and single-pass |
| Holiday table | Trading days taken from NSE index data | One less thing to maintain |
| Capability flags per model | "Test" reports reachability + JSON reliability; all calls use validated JSON with one retry and a rule-based fallback | Same safety, less config |

**Not built yet:** 5-minute intraday snapshot recorder (in-session news is flagged "timing unresolved"), public demo mode and
bring-your-own-key (§12.1), TimesFM experiment (§5.5), provider benchmark table, PDF export of the brief.

### Showcase features (built 2026-12-08)

Intraday 5-minute recorder (live NSE server; timing resolution for in-session news), watchlist alerts (Telegram +
Resend email), event history (abnormal moves since 2022 and what followed), portfolio X-ray,
MarketPulse MCP server at `/mcp/`, nightly precompute of explanations, missed-day catch-up.

### Free-tier deployment plan (next phase)

| Piece | Free option | Note |
|---|---|---|
| Frontend | Vercel (or Render static) | `NEXT_PUBLIC_API_URL` → backend URL |
| Backend | Render free web service | Sleeps when idle: set `SCHEDULER_ENABLED=false` and `JOBS_TOKEN` |
| Jobs | cron-job.org or GitHub Actions | Call `POST /api/v1/jobs/{news,snapshot,eod,explain}` with `X-Jobs-Token`; also keeps Render awake |
| Database | Neon or Supabase free Postgres | Render's free Postgres expires; data is ~100 MB, intraday kept 30 days |
| LLM | OpenRouter free models | No Ollama in the cloud; explanations precomputed nightly |
| Alerts | Telegram bot, Resend | Free hosts often block SMTP, so email uses HTTPS |

**Verify first after deploying:** whether NSE's servers (MCP and nsearchives RSS/CSV) answer requests from cloud IPs.

## 20. Immediate next steps

1. Add an OpenRouter key in Settings and pick a free model for explanations; keep Ollama for news relevance.
2. Let the collector run for a few days (explanations improve as news history accumulates), then record the demo video.
3. Next build items in order: intraday snapshot recorder → provider benchmark → public demo mode (after NSE replies).

*Not investment advice. Educational and informational use only. Data © NSE; accessed under NSE's MCP terms.*
