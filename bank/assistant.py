"""Bank Assistant Agent. Talks to the customer, uses the MCP server and calls the merchant's agent."""
import os
import secrets
from pathlib import Path

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

from .a2a_kit import call_agent
from .auth import TokenClient
from .config import CORE_URL, MERCHANT_URL
from .log import hop
from .model import STEPS, next_step

ME = "bank-assistant"
CORE_SCOPES = "tx:read card:freeze dispute:write"
tokens = TokenClient(ME, os.getenv("ASSISTANT_SECRET", ""))
SESSIONS: dict[str, dict] = {}


async def call_tool(name: str, args: dict) -> dict:
    token = await tokens.get(CORE_SCOPES, resource=f"{CORE_URL}/mcp")
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=120) as c:
        async with Client(streamable_http_client(f"{CORE_URL}/mcp", http_client=c)) as core:
            result = await core.call_tool(name, args)
    if result.is_error:
        raise RuntimeError(f"{name} failed")
    return result.structured_content


async def do(step: str, s: dict) -> str:
    """Run one step. The model picks the step; the card and payment always come from the session."""
    if step == "get_transactions":
        payments = (await call_tool(step, {"card": s["card"]}))["payments"]
        s["payment"] = max(payments, key=lambda p: p["amount"])
        return f"₹{s['payment']['amount']:,} to {s['payment']['merchant']} at {s['payment']['time']}"
    if step == "freeze_card":
        await call_tool(step, {"card": s["card"]})
        return "Card frozen"
    if step == "raise_dispute":
        s["dispute"] = await call_tool(step, {"transaction": s["payment"]["id"]})
        return f"Dispute {s['dispute']['dispute']} opened: {s['dispute']['verdict']}. {s['dispute']['reason']}"
    s["refund"] = await call_agent(MERCHANT_URL, tokens, "refund:request",
                                   {"transaction": s["payment"]["id"], "dispute": s["dispute"]["dispute"]})
    return f"{s['payment']['merchant']}: {s['refund']['status']} to the {s['refund']['to']}"


FLOW = {"get_transactions": "Agent → MCP", "freeze_card": "Agent → MCP",
        "raise_dispute": "Agent → MCP → Agent", "request_refund": "Agent → Agent (A2A)"}


async def advance(s: dict, trace: list) -> None:
    step, chosen_by = await next_step(s["problem"], s["done"])
    hop(ME, f"next step: {step} (chosen by {chosen_by})")
    trace.append({"flow": FLOW[step], "step": step, "chosen_by": chosen_by, "result": await do(step, s)})
    s["done"].append(step)


async def chat(request):
    try:
        body = await request.json()
        text = str(body.get("message", "")).strip()[:500]
        sid = str(body.get("session") or "")
    except (ValueError, AttributeError):
        return JSONResponse({"error": "send JSON with a message"}, 400)
    if sid not in SESSIONS:
        if len(SESSIONS) > 200:
            SESSIONS.clear()
        sid = secrets.token_urlsafe(16)
        SESSIONS[sid] = {"card": "demo-card", "done": [], "problem": "", "waiting": False}
    s, trace = SESSIONS[sid], []
    try:
        if not text:
            reply = "Tell me what happened with your card."
        elif s["waiting"]:
            # Plain code, not the model, decides whether the customer said yes.
            if text.lower().strip(" .!") in {"yes", "y", "yes please", "ok", "go ahead"}:
                while len(s["done"]) < len(STEPS):
                    await advance(s, trace)
                s["waiting"] = False
                reply = (f"Your card is frozen, dispute {s['dispute']['dispute']} is open and a refund of "
                         f"₹{int(s['refund']['amount']):,} has started.")
            else:
                reply = "I haven't changed anything. Say yes if you want me to freeze the card and dispute the payment."
        elif len(s["done"]) == len(STEPS):
            reply = "This case is already handled."
        else:
            s["problem"] = text
            await advance(s, trace)
            p, s["waiting"] = s["payment"], True
            reply = (f"I found ₹{p['amount']:,} to {p['merchant']} at {p['time']}. "
                     "Shall I freeze your card, dispute it and ask for a refund?")
    except Exception as e:
        hop(ME, f"stopped: {type(e).__name__}: {e}")
        reply = "Something went wrong, so I stopped. Say yes to carry on from there." if s["waiting"] \
            else "I couldn't reach the bank's systems. Please try again."
    return JSONResponse({"session": sid, "reply": reply, "trace": trace})


app = Starlette(
    routes=[Route("/", lambda r: FileResponse(Path(__file__).with_name("chat.html"))),
            Route("/chat", chat, methods=["POST"]), Route("/healthz", lambda r: PlainTextResponse("ok"))],
    middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "bank-assistant"])])
