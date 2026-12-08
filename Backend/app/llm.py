"""Pluggable LLM providers.

presets (llm_providers.yaml)  ->  providers you add in the UI (DB, key encrypted)  ->  model chosen per task.
Two adapters cover everything: Ollama, and any OpenAI-compatible endpoint (OpenRouter, Groq, OpenAI, LM Studio...).
"""
import json
import re
import time
from dataclasses import dataclass
from functools import lru_cache

import httpx
import yaml
from cryptography.fernet import Fernet, InvalidToken
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import BACKEND_DIR, settings
from .db import LLMProvider, LLMSetting

PRESETS: dict[str, dict] = {p["id"]: p for p in
                            yaml.safe_load((BACKEND_DIR / "llm_providers.yaml").read_text(encoding="utf8"))["presets"]}
TASKS = ("default", "relevance", "draft", "chat", "brief")
_model_cache: dict[int, tuple[float, list[dict]]] = {}


class LLMError(RuntimeError):
    pass


# ---------- secrets ----------

@lru_cache
def _fernet() -> Fernet:
    key = settings.app_secret_key
    if not key:
        path = BACKEND_DIR / ".secret_key"          # gitignored; generated once per machine
        if not path.exists():
            path.write_text(Fernet.generate_key().decode())
        key = path.read_text().strip()
    return Fernet(key.encode())


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise LLMError("Stored API key cannot be decrypted (secret key changed). Re-enter it in Settings.") from None



def api_key(p: LLMProvider) -> str | None:
    """A visitor's own key travels on the provider object for one request only; the default key is stored encrypted."""
    return getattr(p, "plain_key", None) or (decrypt(p.api_key_enc) if p.api_key_enc else None)


def redact(message: str, p: LLMProvider) -> str:
    try:
        if key := api_key(p):
            message = message.replace(key, "••••")
    except LLMError:
        pass
    return message[:500]


# ---------- adapters ----------

def build(p: LLMProvider, model: str, json_schema: dict | None = None, temperature: float = 0.0):
    if p.type == "ollama":
        # ponytail: 4k context keeps a small model inside 8 GB RAM; raise num_ctx on bigger machines
        return ChatOllama(model=model, base_url=p.base_url, temperature=temperature, format=json_schema,
                          num_ctx=4096, keep_alive="10m")
    return ChatOpenAI(model=model, base_url=p.base_url, api_key=api_key(p) or "none",
                      temperature=temperature, timeout=120, max_retries=2,
                      default_headers=PRESETS.get(p.preset, {}).get("headers"))


def list_models(p: LLMProvider) -> list[dict]:
    cached = _model_cache.get(p.id)
    if cached and time.time() - cached[0] < 600:
        return cached[1]
    try:
        if p.type == "ollama":
            r = httpx.get(f"{p.base_url}/api/tags", timeout=10)
            r.raise_for_status()
            models = [{"id": m["name"], "name": m["name"], "free": True} for m in r.json().get("models", [])
                      if "embed" not in m["name"]]
        else:
            headers = {"Authorization": f"Bearer {key}"} if (key := api_key(p)) else {}
            r = httpx.get(f"{p.base_url}/models", headers=headers, timeout=20)
            r.raise_for_status()
            models = [{"id": m["id"], "name": m.get("name") or m["id"], "context": m.get("context_length"),
                       "free": str((m.get("pricing") or {}).get("prompt", "")) in ("0", "0.0")}
                      for m in r.json().get("data", [])]
    except httpx.HTTPError as e:
        raise LLMError(redact(f"Could not list models: {e}", p)) from None
    models.sort(key=lambda m: (not m["free"], m["id"]))
    _model_cache[p.id] = (time.time(), models)
    return models


# ---------- selection ----------

@dataclass
class Choice:
    """A visitor's AI choice, sent with each AI request from their browser and never stored."""
    model: str | None = None        # a model on the shared provider (free models only), or any model with own key
    api_key: str | None = None      # the visitor's own OpenRouter key

    @property
    def own_key(self) -> bool:
        return bool(self.api_key)


def is_free(model: str) -> bool:
    """Free on OpenRouter: the ':free' variants, the free router, or a zero price in the (cached) model list."""
    if model.endswith(":free") or model == "openrouter/free":
        return True
    cached = _model_cache.get(-1)
    return bool(cached) and any(m["id"] == model and m["free"] for m in cached[1])


def shared(db: Session, task: str = "default") -> tuple[LLMProvider, str]:
    """The site's own provider and model, configured once (env LLM_* on first start, or the database)."""
    for scope in (task, "default"):
        s = db.get(LLMSetting, scope)
        if s and (p := db.get(LLMProvider, s.provider_id)):
            return p, s.model
    raise LLMError("No shared AI model is configured on this server. Add your own OpenRouter key in Settings.")


def resolve(db: Session, task: str, choice: Choice | None = None) -> tuple[LLMProvider, str]:
    if choice and choice.api_key:
        p = LLMProvider(name="Your OpenRouter key", preset="openrouter", type="openai_compat",
                        base_url=PRESETS["openrouter"]["base_url"])
        p.plain_key = choice.api_key
        return p, choice.model or "openrouter/free"
    p, model = shared(db, task)
    if choice and choice.model and choice.model != model:
        # The shared key is the site owner's: only free models, so nobody can run up a bill on it.
        if p.preset == "openrouter" and not is_free(choice.model):
            raise LLMError("With the shared key only free (★) models can be used. Add your own OpenRouter key "
                           "in Settings to use any model.")
        model = choice.model
    return p, model


def openrouter_models() -> list[dict]:
    """OpenRouter's public model list (no key needed), cached for 10 minutes."""
    p = LLMProvider(id=-1, name="OpenRouter", preset="openrouter", type="openai_compat",
                    base_url=PRESETS["openrouter"]["base_url"])
    return list_models(p)


def seed(db: Session) -> None:
    """First start: add local Ollama, plus the provider from .env if given. Pick a default if possible."""
    if db.scalar(select(LLMProvider.id).limit(1)):
        return
    ollama = LLMProvider(name="Ollama (local)", preset="ollama", type="ollama", base_url=PRESETS["ollama"]["base_url"])
    db.add(ollama)
    preset = PRESETS.get(settings.llm_provider)
    if preset and preset["id"] != "ollama":
        p = LLMProvider(name=preset["name"], preset=preset["id"], type=preset["type"], base_url=preset["base_url"],
                        api_key_enc=encrypt(settings.llm_api_key) if settings.llm_api_key else None)
        db.add(p)
        db.flush()
        if settings.llm_model:
            db.add(LLMSetting(scope="default", provider_id=p.id, model=settings.llm_model))
    db.flush()
    if not db.get(LLMSetting, "default"):
        try:
            models = list_models(ollama)
            if models:
                db.add(LLMSetting(scope="default", provider_id=ollama.id, model=settings.llm_model or models[0]["id"]))
        except LLMError:
            pass                                             # Ollama not running: user picks in Settings
    db.commit()


# ---------- calling ----------

def _text(content) -> str:
    if isinstance(content, list):                            # some providers return content parts
        content = "".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return re.sub(r"<think>.*?</think>", "", content or "", flags=re.S).strip()


def extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1])


def structured(db: Session, task: str, schema: type[BaseModel], system: str, user: str,
               choice: Choice | None = None) -> tuple[BaseModel, dict]:
    """Ask for JSON matching `schema`; validate; one corrective retry. Works without native tool/JSON support."""
    p, model = resolve(db, task, choice)
    json_schema = schema.model_json_schema()
    llm = build(p, model, json_schema=json_schema if p.type == "ollama" else None)
    messages = [SystemMessage(f"{system}\n\nReply with ONLY one JSON object that matches this JSON schema:\n"
                              f"{json.dumps(json_schema)}"), HumanMessage(user)]
    meta = {"provider": p.name, "model": model}
    error = ""
    for _ in range(2):
        try:
            reply = _text(llm.invoke(messages).content)
        except Exception as e:                               # network/provider errors: surface cleanly, no key leaks
            raise LLMError(redact(f"{p.name} / {model}: {e}", p)) from None
        try:
            return schema.model_validate(extract_json(reply)), meta
        except ValueError as e:                              # json + pydantic errors
            error = str(e)[:300]
            messages += [AIMessage(reply), HumanMessage(f"That reply was invalid ({error}). Return corrected JSON only.")]
    raise LLMError(f"{model} did not return valid JSON: {error}")


def stream_text(db: Session, task: str, system: str, user: str, choice: Choice | None = None):
    p, model = resolve(db, task, choice)
    llm = build(p, model, temperature=0.2)
    try:
        for chunk in llm.stream([SystemMessage(system), HumanMessage(user)]):
            text = chunk.content if isinstance(chunk.content, str) else _text(chunk.content)
            if text:
                yield text
    except Exception as e:
        raise LLMError(redact(f"{p.name} / {model}: {e}", p)) from None


def test(p: LLMProvider, model: str) -> dict:
    """Connectivity + JSON smoke test, shown in Settings."""
    start = time.time()
    try:
        llm = build(p, model, json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}}
                    if p.type == "ollama" else None)
        reply = _text(llm.invoke([HumanMessage('Reply with exactly this JSON and nothing else: {"ok": true}')]).content)
        try:
            json_ok = extract_json(reply).get("ok") is True
        except ValueError:
            json_ok = False
        return {"ok": True, "json": json_ok, "latency_ms": int((time.time() - start) * 1000), "reply": reply[:200]}
    except Exception as e:
        return {"ok": False, "json": False, "latency_ms": int((time.time() - start) * 1000),
                "error": redact(str(e), p)}
