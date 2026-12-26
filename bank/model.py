"""The model that picks the next step: a scripted one, or a local one in Ollama with the script as its safety net."""
import json
import os

from .auth import http
from .log import hop

# What the assistant may do, in the order a normal case needs it.
STEPS = ["get_transactions", "freeze_card", "raise_dispute", "request_refund"]
TOOLS = [{"type": "function", "function": {"name": n, "description": d,
          "parameters": {"type": "object", "properties": {}}}} for n, d in [
    ("get_transactions", "Look up recent payments on the customer's card. Always do this first."),
    ("freeze_card", "Freeze the customer's card."),
    ("raise_dispute", "Open a dispute for the payment the customer does not recognise."),
    ("request_refund", "Ask the merchant's agent to refund the disputed payment."),
]]
MODE = os.getenv("MODEL_MODE", "scripted")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "ibm/granite4:3b")


async def _ollama(messages: list[dict], **extra) -> dict:
    async with http(timeout=float(os.getenv("OLLAMA_TIMEOUT", "60"))) as c:
        r = await c.post(f"{OLLAMA_URL}/api/chat", json={
            "model": OLLAMA_MODEL, "messages": messages, "stream": False, "options": {"temperature": 0}, **extra})
    r.raise_for_status()
    return r.json()["message"]


async def next_step(problem: str, done: list[str]) -> tuple[str, str]:
    """Return (step, who chose it)."""
    todo = [s for s in STEPS if s not in done]
    if MODE == "ollama":
        try:
            reply = await _ollama([
                {"role": "system", "content": "You are a bank assistant handling a payment the customer did not make. "
                 "Call exactly one tool: the next one needed. Look up payments first, then freeze the card, "
                 "then raise the dispute, then request the refund."},
                {"role": "user", "content": f"Customer says: {problem}\nAlready done: {', '.join(done) or 'nothing'}"},
            ], tools=TOOLS)
            choice = reply["tool_calls"][0]["function"]["name"]
            if choice == todo[0]:
                return choice, "local model"
            hop("model", f"suggested {choice!r}, which is not the next step; using the script")
        except Exception as e:  # slow, missing or confused model: the demo must go on
            hop("model", f"no usable answer ({type(e).__name__}); using the script")
    return todo[0], "script"


async def explain_fraud(facts: dict, signals: list[str], fallback: str) -> str:
    """The rules decide the verdict. The model only words the explanation."""
    if MODE == "ollama":
        try:
            reply = await _ollama([{"role": "user", "content":
                "In one short sentence, say why this payment looks suspicious or not. Use only these facts.\n"
                f"Payment: {json.dumps(facts)}\nWarning signs: {json.dumps(signals)}"}])
            if text := reply["content"].strip():
                return text[:300]
        except Exception as e:
            hop("model", f"no usable answer ({type(e).__name__}); using the script")
    return fallback
