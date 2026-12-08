"""LangGraph workflows.

Explainer:  gather -> judge -> (draft -> verify)* -> finalize | template
  Evidence is gathered and scored by rules. The LLM only judges relevance and writes text that must cite evidence IDs.
  The verifier rejects unknown IDs, invented numbers and advice; after two failures a deterministic template is used.
Chat:       retrieve facts from our own DB for the symbols mentioned, then stream an answer grounded in them.
            No tool-calling needed, so it also works with small local models.
"""
import json
import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import analytics, llm
from .analytics import pct
from .db import Explanation, Instrument, Mover, SessionLocal
from .news import Linker

DISCLAIMER = "Educational analysis of NSE data. Not investment advice. Co-occurrence is not proof of cause."
ADVICE = re.compile(r"\b(buy|sell|accumulate|target price|price target|stop[- ]?loss|should invest|undervalued|"
                    r"overvalued|recommend(ed|s|ation)?)\b", re.I)
CAUSAL = re.compile(r"\b(caused|causing|was driven by|is driven by)\b", re.I)
ADVICE_QUESTION = re.compile(r"\b(should i (buy|sell|hold|invest)|buy or sell|target price|price target|"
                             r"will .{0,40}\b(go up|rise|fall|crash)|predict|forecast|tips?)\b", re.I)
NUMBER = re.compile(r"\d+(?:\.\d+)?")



# ---------- schemas the LLM must return ----------

class Judgement(BaseModel):
    id: str
    relevant: bool
    stance: str = Field(description="positive | negative | neutral | unclear, for the company")


class Judgements(BaseModel):
    items: list[Judgement]


class Driver(BaseModel):
    claim: str
    evidence_ids: list[str]


class Draft(BaseModel):
    headline: str = Field(description="One cautious sentence summarising the move")
    drivers: list[Driver] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    unexplained: bool = False


# ---------- pure checks (unit tested) ----------

def numbers_in(text: str) -> list[float]:
    return [float(n) for n in NUMBER.findall(text.replace(",", ""))]


def verify_draft(draft: dict, evidence: list[dict], facts: str) -> list[str]:
    """Return a list of problems; empty means the draft is grounded."""
    errors = []
    ids = {e["id"] for e in evidence}
    for d in draft.get("drivers", []):
        cited = d.get("evidence_ids") or []
        if not cited:
            errors.append(f"Claim has no evidence ID: {d.get('claim', '')[:80]}")
        elif unknown := [i for i in cited if i not in ids]:
            errors.append(f"Unknown evidence IDs {unknown}")
    prose = " ".join([draft.get("headline", "")] + [d.get("claim", "") for d in draft.get("drivers", [])]
                     + draft.get("alternatives", []))
    allowed = numbers_in(facts + " " + " ".join(e["title"] + " " + e.get("published_at", "") for e in evidence))
    for n in numbers_in(prose):
        if not (n <= 10 and n.is_integer()) and not any(abs(n - a) <= 0.05 for a in allowed):
            errors.append(f"Number {n:g} is not in the evidence")
    if m := ADVICE.search(prose):
        errors.append(f"Advice wording is not allowed: '{m.group(0)}'")
    if m := CAUSAL.search(prose):
        errors.append(f"Do not assert causation ('{m.group(0)}'); say 'coincided with' or 'may have contributed'")
    return errors


def move_facts(m: dict) -> str:
    return (f"{m['symbol']} ({m.get('name') or ''}, {m.get('industry') or 'n/a'}) moved {pct(m['ret'])} on {m['date']}. "
            f"Abnormal return after market beta {pct(m['abnormal'])} (z-score {m['z']:+.1f}). "
            f"Market part {pct(m['mkt_part'])}, industry part {pct(m['sector_part'])}, "
            f"stock-specific part {pct(m['idio_part'])}. Volume {m['vol_ratio']:.1f}x normal.")


def evidence_lines(evidence: list[dict]) -> str:
    return "\n".join(f"{e['id']} [{e['kind']}, {e['source']}, {e.get('timing', 'same day')}, strength {e['strength']}] "
                     f"{e['title']}" for e in evidence)


# ---------- explainer graph ----------

class ExplainState(TypedDict, total=False):
    mover_id: int
    mover: dict
    evidence: list[dict]
    draft: dict | None
    errors: list[str]
    attempts: int
    notes: list[str]
    meta: dict
    report: dict
    llm: dict              # the visitor's AI choice (model, own key); never saved


def gather(state: ExplainState) -> dict:
    with SessionLocal() as db:
        m = db.get(Mover, state["mover_id"])
        inst = db.get(Instrument, m.symbol)
        return {"mover": analytics.mover_dict(m, inst.name, inst.industry), "evidence": analytics.gather_evidence(db, m)}


def judge(state: ExplainState) -> dict:
    evidence = [dict(e) for e in state["evidence"]]
    text = [e for e in evidence if e["kind"] in ("announcement", "headline")]
    if not text:
        return {}
    direction = "up" if state["mover"]["ret"] > 0 else "down"
    try:
        with SessionLocal() as db:
            result, meta = llm.structured(
                db, "relevance", Judgements,
                "You classify whether news items are about a specific listed company and whether they are "
                "positive or negative for it. Judge only from the text given.",
                f"Company: {state['mover']['name']} ({state['mover']['symbol']}).\n"
                f"Items:\n" + "\n".join(f"{e['id']}: {e['title']}" for e in text),
                llm.Choice(**state.get("llm", {})))
    except llm.LLMError as e:
        return {"notes": state.get("notes", []) + [f"Relevance check skipped: {e}"]}
    verdicts = {j.id: j for j in result.items}
    for e in text:
        j = verdicts.get(e["id"])
        if not j:
            continue
        stance = j.stance.lower()
        agrees = (stance == "positive" and direction == "up") or (stance == "negative" and direction == "down")
        opposes = (stance == "positive" and direction == "down") or (stance == "negative" and direction == "up")
        factor = 0.0 if not j.relevant else 1.0 if agrees else 0.3 if opposes else 0.7
        e["score"] = round(e["score"] * factor, 2)
        e["strength"] = analytics.strength(e["score"])
        e["stance"] = stance if j.relevant else "not relevant"
    return {"evidence": evidence, "meta": meta}


def after_judge(state: ExplainState) -> str:
    useful = [e for e in state["evidence"] if e["kind"] in ("announcement", "headline") and e["score"] >= 0.25]
    return "draft" if useful else "template"


def draft(state: ExplainState) -> dict:
    facts = move_facts(state["mover"])
    fix = ("\nYour previous draft was rejected:\n- " + "\n- ".join(state["errors"])) if state.get("errors") else ""
    try:
        with SessionLocal() as db:
            result, meta = llm.structured(
                db, "draft", Draft,
                "You are a careful market analyst. Explain a stock move using ONLY the numbered evidence. "
                "Every driver must cite evidence IDs like E1. Use only numbers that appear in the facts or evidence. "
                "Never give advice (no buy/sell/targets) and never claim proof of cause: write 'coincided with' or "
                "'may have contributed'. Drivers are possible catalysts (filings, news, industry or market moves): do not "
                "restate the move size or volume as a driver. At most 4 drivers, strongest first, one sentence each. "
                "If the evidence is weak, set unexplained=true.",
                f"FACTS: {facts}\n\nEVIDENCE:\n{evidence_lines(state['evidence'])}{fix}",
                llm.Choice(**state.get("llm", {})))
        return {"draft": result.model_dump(), "attempts": state.get("attempts", 0) + 1, "meta": meta}
    except llm.LLMError as e:
        return {"draft": None, "attempts": 99, "notes": state.get("notes", []) + [str(e)]}


def verify(state: ExplainState) -> dict:
    if not state.get("draft"):
        return {"errors": ["No draft"]}
    facts = move_facts(state["mover"])
    return {"errors": verify_draft(state["draft"], state["evidence"], facts)}


def after_verify(state: ExplainState) -> str:
    if not state["errors"]:
        return "finalize"
    return "draft" if state.get("attempts", 0) < 2 else "template"


def _save(state: ExplainState, body: dict, fallback: bool) -> dict:
    meta = state.get("meta") or {}
    report = {**body, "move": state["mover"], "evidence": state["evidence"], "fallback": fallback,
              "notes": state.get("notes", []), "provider": meta.get("provider"), "model": meta.get("model"),
              "disclaimer": DISCLAIMER}
    with SessionLocal() as db:
        row = Explanation(mover_id=state["mover_id"], provider=meta.get("provider"), model=meta.get("model"),
                          report=report, fallback=fallback)
        db.add(row)
        db.commit()
        report["id"], report["created_at"] = row.id, row.created_at.isoformat()
    return {"report": report}


def finalize(state: ExplainState) -> dict:
    d = state["draft"]
    by_id = {e["id"]: e for e in state["evidence"]}
    rank = {"weak": 0, "moderate": 1, "strong": 2}
    drivers = []
    for drv in d["drivers"]:
        cited = [by_id[i] for i in drv["evidence_ids"]]
        best = max((e["strength"] for e in cited), key=rank.get)   # strength comes from rules, not the LLM
        drivers.append({"claim": drv["claim"], "evidence_ids": drv["evidence_ids"], "strength": best})
    caveats = list(d.get("caveats", []))
    if any("unresolved" in by_id[i].get("timing", "") for drv in drivers for i in drv["evidence_ids"]):
        caveats.append("Some cited items were published during market hours; without intraday data we cannot "
                       "tell whether they came before or after the move.")
    return _save(state, {"headline": d["headline"], "drivers": drivers, "alternatives": d.get("alternatives", []),
                         "caveats": caveats, "unexplained": d.get("unexplained", False) or not drivers}, fallback=False)


def template(state: ExplainState) -> dict:
    """Deterministic report: used when there is no usable news, or the LLM failed verification twice."""
    m, ev = state["mover"], state["evidence"]
    structural = [e for e in ev if e["kind"] in ("sector", "market") and e["score"] >= 0.5]
    text = [e for e in ev if e["kind"] in ("announcement", "headline") and e["score"] >= 0.25][:3]
    drivers = [{"claim": e["title"], "evidence_ids": [e["id"]], "strength": e["strength"]} for e in structural + text]
    if structural and not text:
        headline = f"{m['symbol']}'s {pct(m['ret'])} move was largely in line with its industry or the broad market."
    elif text:
        headline = f"{m['symbol']} moved {pct(m['ret'])}; the items below coincided with the move."
    else:
        headline = f"{m['symbol']} moved {pct(m['ret'])} with no identifiable catalyst in the collected sources."
    return _save(state, {"headline": headline, "drivers": drivers, "alternatives": [],
                         "caveats": ["Generated by rules, without an LLM narrative."],
                         "unexplained": not drivers}, fallback=True)


def _explainer():
    g = StateGraph(ExplainState)
    for name, fn in (("gather", gather), ("judge", judge), ("draft", draft), ("verify", verify),
                     ("finalize", finalize), ("template", template)):
        g.add_node(name, fn)
    g.add_edge(START, "gather")
    g.add_edge("gather", "judge")
    g.add_conditional_edges("judge", after_judge, ["draft", "template"])
    g.add_edge("draft", "verify")
    g.add_conditional_edges("verify", after_verify, ["draft", "finalize", "template"])
    g.add_edge("finalize", END)
    g.add_edge("template", END)
    return g.compile()


EXPLAINER = _explainer()
STEP_LABELS = {"gather": "Collected evidence", "judge": "Checked news relevance", "draft": "Drafted explanation",
               "verify": "Verified citations and numbers", "finalize": "Saved report",
               "template": "Built rule-based report"}


def explain_events(mover_id: int, choice: "llm.Choice | None" = None):
    """Yield (event, data) pairs while the graph runs. Used for Server-Sent Events."""
    init: ExplainState = {"mover_id": mover_id, "attempts": 0, "errors": [], "notes": [],
                          "llm": vars(choice) if choice else {}}
    for update in EXPLAINER.stream(init, stream_mode="updates"):
        for node, out in update.items():
            out = out or {}
            info = {"node": node, "label": STEP_LABELS[node]}
            if "evidence" in out:
                info["evidence"] = len(out["evidence"])
            if node == "verify":
                info["errors"] = out.get("errors", [])
            yield "step", info
            if "report" in out:
                yield "report", out["report"]


# ---------- chat graph ----------

def retrieve(state: dict) -> dict:
    """Build a compact, factual context from our database for the symbols the question mentions."""
    q = state["question"]
    parts = []
    with SessionLocal() as db:
        ov = analytics.overview(db)
        if ov:
            parts.append(analytics.brief_markdown(ov))
        instruments = db.execute(select(Instrument.symbol, Instrument.aliases).where(Instrument.in_universe)).all()
        symbols = list(Linker([(s, a or []) for s, a in instruments]).find(q))
        symbols += [t for t in re.findall(r"\b[A-Z][A-Z0-9&]{2,}\b", q.upper()) if t in {s for s, _ in instruments}]
        for sym in list(dict.fromkeys(symbols))[:3]:
            p = analytics.stock_profile(db, sym)
            if not p or not p.get("bars"):
                continue
            r = {k: pct(v["stock"]) if v else "n/a" for k, v in p["returns"].items()}
            parts.append(
                f"## {sym} ({p['name']}, {p['industry']})\nLast close {p['last']['close']} on {p['last']['date']} "
                f"({pct(p['last']['ret'])}). 52-week range {p['range_52w']['low']} to {p['range_52w']['high']}. "
                f"SMA50 {p.get('sma50', 0):.2f}, SMA200 {p.get('sma200', 0):.2f}. Returns 1M {r['1M']}, "
                f"3M {r['3M']}, 1Y {r['1Y']}.\nRecent news:\n" +
                "\n".join(f"- {n['published_at'][:10]} {n['source']}: {n['title']}" for n in p["news"][:6]))
    return {"context": "\n\n".join(parts) or "No market data has been loaded yet."}


CHAT_SYSTEM = ("You are MarketPulse AI, an educational assistant for the Indian stock market. Answer ONLY from the "
               "CONTEXT; if it does not contain the answer, say so. Quote dates. Never give buy/sell/hold advice, "
               "price targets or predictions. Keep answers short and plain.")


def chat_events(question: str, history: list[dict], choice: "llm.Choice | None" = None):
    """Yield (event, data) pairs: retrieved context summary, then streamed answer tokens."""
    if ADVICE_QUESTION.search(question):
        yield "token", ("I can't give buy/sell advice, targets or predictions. I can explain what happened, "
                        "compare stocks, or show the evidence around a move.")
        return
    state = retrieve({"question": question})
    yield "context", {"chars": len(state["context"])}
    convo = "\n".join(f"{h['role']}: {h['content']}" for h in history[-6:])
    answer = ""
    with SessionLocal() as db:
        for token in llm.stream_text(db, "chat", CHAT_SYSTEM,
                                     f"CONTEXT:\n{state['context']}\n\nCONVERSATION:\n{convo}\n\nQUESTION: {question}", choice):
            answer += token
            yield "token", token
    if ADVICE.search(answer):
        yield "notice", "Reminder: this is educational information, not investment advice."


def explain_pending(db) -> dict:
    """Explain every mover of the latest day that has no explanation yet (nightly precompute)."""
    day = analytics.latest_day(db)
    if not day:
        return {"explained": 0}
    done = select(Explanation.mover_id)
    ids = list(db.scalars(select(Mover.id).where(Mover.date == day, Mover.id.notin_(done))))
    for mover_id in ids:
        for _ in explain_events(mover_id):
            pass
    return {"date": day.isoformat(), "explained": len(ids)}


def generate_brief(db, ov: dict, choice: "llm.Choice | None" = None) -> tuple[str, dict]:
    """LLM narrative for the daily brief, checked for invented numbers like the explainer."""
    facts = analytics.brief_markdown(ov)
    p, model = llm.resolve(db, "brief", choice)
    system = ("Write a 4-6 sentence plain-English market summary from the FACTS only. Use only numbers in the "
              "FACTS. No advice, no predictions.")
    for _ in range(2):
        text = "".join(llm.stream_text(db, "brief", system, f"FACTS:\n{facts}", choice))
        problems = verify_draft({"headline": text}, [], facts)
        if not problems:
            return text, {"provider": p.name, "model": model}
        system += " Your previous answer used numbers not in the FACTS or advice wording; fix that."
    raise llm.LLMError("The model kept adding numbers that are not in the data. " + json.dumps(problems[:3]))
