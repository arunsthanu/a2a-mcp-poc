"""Core Banking MCP server. One of its tools calls an agent, which is the MCP to agent flow."""
import json
import os
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from .a2a_kit import call_agent
from .auth import BadToken, TokenClient, Verifier, bearer, scopes
from .config import CORE, CORE_URL, FRAUD_URL, ISSUER
from .log import hop

TOOL_SCOPE = {"get_transactions": "tx:read", "freeze_card": "card:freeze", "raise_dispute": "dispute:write"}
PAYMENTS = {"demo-card": [
    {"id": "tx-0204", "merchant": "Nova Electronics", "amount": 85000, "time": "02:04", "new_device": True},
    {"id": "tx-0191", "merchant": "Green Grocer", "amount": 1240, "time": "18:22", "new_device": False},
]}
USUAL_AMOUNT = 8500
FROZEN: set[str] = set()
DISPUTES: dict[str, dict] = {}

verifier = Verifier(CORE)
own_tokens = TokenClient(CORE, os.getenv("CORE_SECRET", ""))


class McpTokens:
    """Plugs our token check into the MCP SDK, which then answers 401 and publishes the discovery document."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            c = await verifier.check(token)
        except BadToken as e:
            hop(CORE, f"401 refused: {e}")
            return None
        return AccessToken(token=token, client_id=c.get("azp", "unknown"), scopes=scopes(c), expires_at=c["exp"])


mcp = MCPServer("Core Banking", log_level="WARNING", token_verifier=McpTokens(), auth=AuthSettings(
    issuer_url=ISSUER, resource_server_url=f"{CORE_URL}/mcp", scopes_supported=sorted(TOOL_SCOPE.values()),
    validate_token_resource=False))  # our verifier checks the audience itself


def allow(tool: str) -> None:
    """Second lock: the tool checks too, in case the HTTP check is ever bypassed."""
    token = get_access_token()
    if token is None or TOOL_SCOPE[tool] not in token.scopes:
        raise PermissionError(f"{tool} needs {TOOL_SCOPE[tool]}")


@mcp.tool()
async def get_transactions(card: str) -> dict[str, Any]:
    """Recent payments on a card."""
    allow("get_transactions")
    if card not in PAYMENTS:
        raise ValueError("unknown card")
    return {"payments": PAYMENTS[card]}


@mcp.tool()
async def freeze_card(card: str) -> dict[str, Any]:
    """Freeze a card so it can't be used."""
    allow("freeze_card")
    if card not in PAYMENTS:
        raise ValueError("unknown card")
    FROZEN.add(card)
    hop(CORE, f"{card} frozen")
    return {"card": card, "frozen": True}


@mcp.tool()
async def raise_dispute(transaction: str) -> dict[str, Any]:
    """Open a dispute. Asks the Fraud Agent for its judgement first."""
    allow("raise_dispute")
    if transaction in DISPUTES:
        return DISPUTES[transaction]
    p = next((p for ps in PAYMENTS.values() for p in ps if p["id"] == transaction), None)
    if not p:
        raise ValueError("unknown transaction")
    # The caller's token stops here. This server uses its own identity for the next hop.
    opinion = await call_agent(FRAUD_URL, own_tokens, "fraud:assess", {
        "amount": p["amount"], "usual_amount": USUAL_AMOUNT, "hour": int(p["time"][:2]), "new_device": p["new_device"]})
    DISPUTES[transaction] = {"dispute": f"D-{1042 + len(DISPUTES)}", "transaction": transaction, **opinion}
    hop(CORE, f"dispute {DISPUTES[transaction]['dispute']} opened")
    return DISPUTES[transaction]


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_):
    return PlainTextResponse("ok")


class ToolPermission:
    """Answers 403 when a valid token doesn't allow the tool named in the request body."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/mcp" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        token = bearer(request.headers)
        try:
            claims = await verifier.check(token) if token else None
        except BadToken:
            claims = None
        if claims is None:  # the SDK gives the 401
            if not token:
                hop(CORE, "401 refused: no token")
            return await self.app(scope, receive, send)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > 1_000_000:
                return await JSONResponse({"error": "too large"}, 413)(scope, receive, send)
        try:
            call = json.loads(body)
        except ValueError:
            call = None
        if isinstance(call, dict) and call.get("method") == "tools/call":
            params = call.get("params")
            tool = params.get("name") if isinstance(params, dict) else None
            need = TOOL_SCOPE.get(tool) if isinstance(tool, str) else None
            if need and need not in scopes(claims):
                hop(CORE, f"403 refused: {tool} needs {need}")
                return await JSONResponse(
                    {"error": "insufficient_scope", "error_description": f"{tool} needs {need}"}, 403,
                    {"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{need}", '
                     f'resource_metadata="{CORE_URL}/.well-known/oauth-protected-resource/mcp"'})(scope, receive, send)
            hop(CORE, f"200 token accepted from {claims.get('azp', '?')} for {tool}")
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


app = ToolPermission(mcp.streamable_http_app(stateless_http=True, json_response=True,
    transport_security=TransportSecuritySettings(allowed_hosts=["127.0.0.1:*", "localhost:*", "core-banking:*"])))
