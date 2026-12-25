"""FastAPI app: demo sign-in, text chat, voice chat, tickets. Run: uvicorn app.main:app"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import time
import wave
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent.graph import build_graph
from .agent.llm import GeminiLLM, OfflineLLM
from .agent.tools import MCPToolbox
from .config import ROOT, get_settings
from .rag.embeddings import GeminiEmbedder, HashingEmbedder
from .rag.store import PolicyStore

log = logging.getLogger("sahayak")
COOKIE = "sahayak_session"


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    pool = await asyncpg.create_pool(s.database_url, min_size=1, max_size=8)
    async with pool.acquire() as c:
        await c.execute(s.seed_sql.read_text())
    client = httpx.AsyncClient()
    if s.use_gemini:
        llm = GeminiLLM(s.gemini_api_key, s.gemini_model, s.gemini_guard_model, s.gemini_stt_model,
                        s.gemini_thinking_level, client)
        embedder = GeminiEmbedder(s.gemini_api_key, s.gemini_embed_model, s.embed_dim, client)
    else:
        llm, embedder = OfflineLLM(), HashingEmbedder(s.embed_dim)
    store = PolicyStore(pool, embedder)
    await store.ensure_schema()
    try:
        n = await store.ingest(s.docs_dir)
    except Exception as e:
        if not isinstance(embedder, GeminiEmbedder):
            raise
        log.warning("Gemini embeddings failed (%s); falling back to hashing embedder", e)
        store = PolicyStore(pool, HashingEmbedder(s.embed_dim))
        await store.ensure_schema()
        n = await store.ingest(s.docs_dir)
    mcp = MCPToolbox(s.database_url)
    await mcp.start()
    rows = await pool.fetch("SELECT id, full_name, title, department FROM employees ORDER BY id")
    app.state.employees = {r["id"]: dict(r) for r in rows}
    directory = {r["id"]: r["full_name"] for r in rows}
    app.state.graph = build_graph(llm, store, mcp, directory, max_input_chars=s.max_input_chars,
                                  max_steps=s.max_agent_steps, top_k=s.top_k)
    app.state.llm, app.state.pool, app.state.store = llm, pool, store
    app.state.history = defaultdict(lambda: deque(maxlen=8))
    app.state.hits = defaultdict(deque)
    log.info("ready: llm=%s embedder=%s chunks=%d mcp_tools=%d", llm.name, store.embedder.name, n,
             len(mcp.llm_schemas))
    yield
    await mcp.close()
    await client.aclose()
    await pool.close()


app = FastAPI(title="Sahayak HR/IT helpdesk", lifespan=lifespan)


# ------------------------------------------------------------------ sessions

def _sign(payload: str) -> str:
    key = get_settings().session_secret.encode()
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()[:32]


def make_token(employee_id: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"e": employee_id, "t": int(time.time())}).encode()).decode()
    return f"{payload}.{_sign(payload)}"


def read_token(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(payload)):
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(payload))["e"]
    except Exception:
        return None


def current_employee(request: Request) -> dict:
    emp_id = read_token(request.cookies.get(COOKIE))
    emp = request.app.state.employees.get(emp_id) if emp_id else None
    if not emp:
        raise HTTPException(401, "Sign in first")
    return emp


def rate_limit(request: Request) -> None:
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]
    q, now = request.app.state.hits[ip], time.time()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= get_settings().requests_per_ip_per_minute:
        raise HTTPException(429, "Too many requests, wait a minute")
    q.append(now)


# ----------------------------------------------------------------------- API

class LoginIn(BaseModel):
    employee_id: str


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    source: str = "text"


@app.get("/health")
async def health():
    return {"ok": True, "llm": app.state.llm.name, "embedder": app.state.store.embedder.name}


@app.get("/api/employees")
async def employees():
    # Demo sign-in list: names and titles only (in production identity comes from SSO).
    return [{k: e[k] for k in ("id", "full_name", "title", "department")} for e in app.state.employees.values()]


@app.post("/api/login")
async def login(body: LoginIn, response: Response):
    if body.employee_id not in app.state.employees:
        raise HTTPException(404, "Unknown employee")
    response.set_cookie(COOKIE, make_token(body.employee_id), httponly=True, samesite="lax", max_age=8 * 3600)
    return app.state.employees[body.employee_id]


@app.get("/api/me")
async def me(request: Request):
    return current_employee(request)


async def run_turn(request: Request, text: str, source: str) -> dict:
    emp = current_employee(request)
    token = request.cookies.get(COOKIE, "")
    history = request.app.state.history[token]
    t0 = time.perf_counter()
    try:
        out = await request.app.state.graph.ainvoke({
            "text": text, "source": source,
            "employee": {"id": emp["id"], "name": emp["full_name"], "title": emp["title"],
                         "department": emp["department"]},
            "history": list(history),
        })
    except Exception as e:
        log.exception("turn failed")
        busy = "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e)
        msg = ("The AI service is busy right now (rate limit). Please try again in a minute."
               if busy else "Something went wrong on my side. Please try again.")
        return {"status": "error", "answer": msg, "speak": msg, "error": "rate_limited" if busy else type(e).__name__,
                "sources": [], "trace": [], "tool_calls": [], "redactions": []}
    if out.get("status") == "ok":
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": out["answer"]})
    return {
        "status": out.get("status"), "answer": out.get("answer"), "speak": out.get("speak"),
        "sources": [{k: s[k] for k in ("n", "title", "section", "doc", "text", "score")} for s in out.get("sources", [])],
        "tool_calls": out.get("tool_calls", []), "redactions": out.get("redactions", []),
        "reasons": out.get("reasons", []), "trace": out.get("trace", []),
        "latency_ms": round((time.perf_counter() - t0) * 1000), "source": source,
    }


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    rate_limit(request)
    return await run_turn(request, body.message, "voice" if body.source == "voice" else "text")


@app.post("/api/voice")
async def voice(request: Request, audio: UploadFile = File(...)):
    """Speech in: a 16 kHz mono WAV recorded in the browser. Same graph, same guardrails as text."""
    rate_limit(request)
    current_employee(request)
    data = await audio.read()
    s = get_settings()
    if len(data) > s.max_audio_bytes:
        raise HTTPException(413, "Recording too long (max ~60 s)")
    try:
        with wave.open(io.BytesIO(data)) as w:
            seconds = w.getnframes() / float(w.getframerate())
    except Exception:
        raise HTTPException(400, "Send a WAV recording")
    if seconds < 0.3:
        raise HTTPException(400, "Recording too short")
    llm = request.app.state.llm
    if not hasattr(llm, "transcribe"):
        raise HTTPException(503, "Server speech-to-text needs a Gemini key; the page falls back to browser speech")
    t0 = time.perf_counter()
    transcript = await llm.transcribe(data)
    stt_ms = round((time.perf_counter() - t0) * 1000)
    if not transcript:
        return {"status": "no_speech", "transcript": "", "answer": "I didn't catch that. Please try again.",
                "speak": "I didn't catch that. Please try again.", "stt_ms": stt_ms,
                "sources": [], "trace": [], "tool_calls": [], "redactions": []}
    result = await run_turn(request, transcript, "voice")
    return {**result, "transcript": transcript, "stt_ms": stt_ms}


@app.get("/api/tickets")
async def tickets(request: Request):
    emp = current_employee(request)
    rows = await request.app.state.pool.fetch(
        "SELECT id, category, summary, priority, status, created_at FROM tickets WHERE employee_id=$1 "
        "ORDER BY created_at DESC LIMIT 10", emp["id"])
    return [{**dict(r), "id": f"TKT-{r['id']:05d}", "created_at": r["created_at"].isoformat()} for r in rows]


@app.get("/api/capabilities")
async def capabilities():
    return {"server_stt": hasattr(app.state.llm, "transcribe"), "llm": app.state.llm.name}


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(ROOT / "static" / "index.html")
