"""RideCare Coordinator web server.

Run:  uvicorn app:app --port 8000   then open http://localhost:8000
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import agent
import tools

BASE = Path(__file__).parent
log = logging.getLogger("ridecare")

app = FastAPI(title="RideCare Coordinator")


class ChatIn(BaseModel):
    message: str
    history: list[dict] = []


@app.get("/api/health")
def health():
    return {"status": "ok", "ai_key_set": agent.key_is_set(), "model": agent.model_name()}


@app.post("/api/chat")
def chat(body: ChatIn):
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Please type a message.")
    try:
        return agent.run_agent(message, body.history)
    except agent.MissingKeyError:
        return {
            "reply": "The AI key is missing, so I can't chat yet. Copy .env.example to .env, put your "
                     "GEMINI_API_KEY in it, and restart the app. The Today's Rides board still works.",
            "tools_used": [],
            "error": "missing_key",
        }
    except agent.AIServiceError as e:
        log.warning("AI service error: %s", e)
        return {"reply": f"Sorry, the AI service had a problem, please try again in a moment. ({e})",
                "tools_used": [], "error": "ai_error"}


@app.get("/api/board")
def board(date: str = "today"):
    try:
        return tools.board(date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/reset")
def reset():
    tools.get_store().reset()
    return {"reset": True}


@app.get("/")
def index():
    return FileResponse(BASE / "static" / "index.html")


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
