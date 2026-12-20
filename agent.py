"""The RideCare agent: sends the conversation to Gemini, runs the tools it asks
for, and repeats until it has an answer (at most MAX_TOOL_ROUNDS tool rounds).

The agent's rules live in instructions.md. The key is read from .env and is
never printed or logged.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import load_dotenv

import tools

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")

MAX_TOOL_ROUNDS = 10
MAX_HISTORY = 12
DEFAULT_MODEL = "gemini-flash-lite-latest"
RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRY_WAITS = [2, 5]  # seconds to wait before each retry
GEMINI_URL ="https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class MissingKeyError(Exception):
    """No GEMINI_API_KEY was found."""


class AIServiceError(Exception):
    """Gemini returned an error or could not be reached."""


def model_name() -> str:
    if os.environ.get("RIDECARE_MODEL"):
        return os.environ["RIDECARE_MODEL"]
    try:
        cfg = json.loads((Path.home() / ".claude" / "genai-builder-config.json").read_text())
        return cfg.get("model") or DEFAULT_MODEL
    except (OSError, ValueError):
        return DEFAULT_MODEL


def key_is_set() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())


def system_prompt(now: datetime | None = None) -> str:
    now = now or tools.get_store().now()
    rules = (BASE / "instructions.md").read_text(encoding="utf-8")
    return f"{rules}\n\n## Right now\nToday is {now:%A, %d %B %Y} ({now:%Y-%m-%d}). The time is {now:%H:%M}."


class GeminiClient:
    """Talks to the Gemini REST API with httpx (no extra SDK needed)."""

    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = (api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
        if not self.api_key:
            raise MissingKeyError()
        self.model = model or model_name()

    def generate(self, system: str, messages: list[dict], tool_specs: list[dict]) -> dict:
        contents = []
        for m in messages:
            if m["role"] == "user":
                contents.append({"role": "user", "parts": [{"text": m["text"]}]})
            elif m["role"] == "assistant":
                # Send the model's own turn back unchanged when we have it
                # (keeps Gemini's thought signatures for function calls).
                contents.append(m.get("raw") or {"role": "model", "parts": [{"text": m.get("text") or ""}]})
            elif m["role"] == "tool":
                contents.append({"role": "user", "parts": [
                    {"functionResponse": {"name": r["name"], "response": {"result": r["result"]}}}
                    for r in m["results"]
                ]})
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "tools": [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["parameters"]}
                for t in tool_specs
            ]}],
            "generationConfig": {"temperature": 0.2},
        }
        resp = None
        for attempt, wait in enumerate(RETRY_WAITS + [None]):
            try:
                resp = httpx.post(
                    GEMINI_URL.format(model=self.model),
                    headers={"x-goog-api-key": self.api_key},
                    json=body,
                    timeout=60,
                )
            except httpx.HTTPError as e:
                if wait is None:
                    raise AIServiceError(f"Could not reach Gemini ({type(e).__name__}).") from None
                time.sleep(wait)
                continue
            if resp.status_code in RETRY_STATUSES and wait is not None:
                time.sleep(wait)  # Gemini is busy or rate-limited: wait and try again
                continue
            break
        if resp.status_code != 200:
            try:
                msg = resp.json().get("error", {}).get("message", "")
            except ValueError:
                msg = ""
            raise AIServiceError(f"Gemini returned {resp.status_code}. {msg}".strip())

        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            return {"text": "", "tool_calls": [], "raw": None}
        content = candidates[0].get("content") or {"role": "model", "parts": []}
        content.setdefault("role", "model")
        parts = content.get("parts") or []
        text = "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
        calls = [{"name": p["functionCall"]["name"], "args": p["functionCall"].get("args") or {}}
                 for p in parts if "functionCall" in p]
        return {"text": text, "tool_calls": calls, "raw": content}


def make_client():
    return GeminiClient()


def run_agent(message: str, history: list[dict] | None = None, client=None) -> dict:
    """Answer one user message. history: earlier turns as [{"role": "user"|"assistant", "text": ...}]."""
    client = client or make_client()
    messages = [
        {"role": "assistant" if h.get("role") == "assistant" else "user", "text": str(h.get("text", ""))}
        for h in (history or [])[-MAX_HISTORY:]
        if str(h.get("text", "")).strip()
    ]
    messages.append({"role": "user", "text": message})
    system = system_prompt()
    used = []

    for round_no in range(MAX_TOOL_ROUNDS + 1):
        out = client.generate(system, messages, tools.TOOL_SPECS)
        if not out["tool_calls"]:
            reply = (out["text"] or "").strip() or "Sorry, I couldn't come up with an answer. Could you rephrase that?"
            return {"reply": reply, "tools_used": used}
        if round_no == MAX_TOOL_ROUNDS:
            break
        messages.append({"role": "assistant", "text": out["text"], "tool_calls": out["tool_calls"], "raw": out.get("raw")})
        results = []
        for call in out["tool_calls"]:
            result = tools.call_tool(call["name"], call["args"])
            used.append({"name": call["name"], "args": call["args"], "ok": "error" not in result})
            results.append({"name": call["name"], "result": result})
        messages.append({"role": "tool", "results": results})

    return {"reply": "That took too many steps for me to finish. Could you ask a more specific question?",
            "tools_used": used}
