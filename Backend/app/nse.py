"""Minimal MCP client for NSE's two public servers (streamable HTTP, JSON-RPC).

ponytail: ~60 lines of httpx instead of the full MCP SDK. We only need initialize + tools/call,
and this keeps the whole stack synchronous. Swap in the official SDK if NSE adds auth or streaming tools.
"""
import itertools
import json
import threading
import time

import httpx

from .config import settings

USER_AGENT = "MarketPulseAI/0.1 (personal educational research)"
_limit = threading.BoundedSemaphore(settings.nse_concurrency)


class NSEError(RuntimeError):
    pass


def parse_message(body: str) -> dict:
    """A response is either plain JSON or SSE frames ("data: {...}"). Return the JSON-RPC message."""
    body = body.strip()
    if body.startswith("{"):
        return json.loads(body)
    for line in reversed(body.splitlines()):
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise NSEError("Empty MCP response")


class MCPClient:
    def __init__(self, url: str):
        self.url = url
        self.session_id: str | None = None
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._http = httpx.Client(timeout=60, headers={"User-Agent": USER_AGENT})

    def _post(self, payload: dict) -> httpx.Response:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return self._http.post(self.url, json=payload, headers=headers)

    def _initialize(self) -> None:
        with self._lock:
            if self.session_id:
                return
            r = self._post({"jsonrpc": "2.0", "id": next(self._ids), "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "marketpulse", "version": "0.1"}}})
            r.raise_for_status()
            self.session_id = r.headers.get("mcp-session-id")
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool: str, **arguments) -> dict:
        """Call a tool and return its JSON payload. Retries on expired sessions and transient errors."""
        for attempt in range(4):
            if not self.session_id:
                self._initialize()
            with _limit:
                try:
                    r = self._post({"jsonrpc": "2.0", "id": next(self._ids), "method": "tools/call",
                                    "params": {"name": tool, "arguments": arguments}})
                except httpx.TransportError:
                    time.sleep(2 ** attempt)
                    continue
            if r.status_code in (400, 404) and self.session_id:   # session expired on the server
                self.session_id = None
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            msg = parse_message(r.text)
            if "error" in msg:
                raise NSEError(f"{tool}: {msg['error'].get('message')}")
            result = msg["result"]
            text = result["content"][0]["text"] if result.get("content") else "{}"
            data = json.loads(text)
            if result.get("isError") or (isinstance(data, dict) and data.get("error")):
                raise NSEError(f"{tool}: {data.get('error') if isinstance(data, dict) else text}")
            return data
        raise NSEError(f"{tool}: NSE MCP unavailable after retries")


bhavcopy = MCPClient(settings.nse_bhavcopy_url)   # end-of-day data, 5 years
live = MCPClient(settings.nse_live_url)           # 1-3 min delayed snapshots
