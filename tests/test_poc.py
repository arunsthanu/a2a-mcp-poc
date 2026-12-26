"""Starts the real services on local ports and checks the rules that matter."""
import asyncio
import os
import subprocess
import sys
import time
import urllib.request
import uuid

import pytest

os.environ.update(ASSISTANT_SECRET="test-a", CORE_SECRET="test-c")
from bank.a2a_kit import call_agent  # noqa: E402
from bank.auth import TokenClient, http  # noqa: E402
from bank.config import ASSISTANT_URL, CORE_URL, FRAUD_URL, ISSUER, MERCHANT_URL  # noqa: E402
from demo import MCP, a2a_refund, tool  # noqa: E402
from run_local import SERVICES  # noqa: E402

ALL = "tx:read card:freeze dispute:write"


@pytest.fixture(scope="session", autouse=True)
def services():
    procs = [subprocess.Popen([sys.executable, "-m", "uvicorn", f"bank.{n}:app", "--port", str(p), "--log-level",
                               "warning"]) for n, p in SERVICES]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _, port in SERVICES:
        for _ in range(100):
            try:
                opener.open(f"http://127.0.0.1:{port}/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
    yield
    for p in procs:
        p.terminate()
        p.wait()


def post(url, json=None, token=None, **kw):
    async def go():
        async with http() as c:
            headers = {**MCP, "A2A-Version": "1.0", **({"Authorization": f"Bearer {token}"} if token else {})}
            return await c.post(url, json=json, headers=headers, **kw)
    return asyncio.run(go())


def token(scope, client="bank-assistant", secret="test-a"):
    return asyncio.run(TokenClient(client, secret).get(scope))


def say(text, session=""):
    return post(f"{ASSISTANT_URL}/chat", {"session": session, "message": text}).json()


def test_normal_run_uses_all_three_flows():
    first = say("I didn't make this payment")
    assert [h["step"] for h in first["trace"]] == ["get_transactions"]
    second = say("yes", first["session"])
    assert [h["flow"] for h in second["trace"]] == ["Agent → MCP", "Agent → MCP → Agent", "Agent → Agent (A2A)"]
    assert "likely fraud" in second["trace"][1]["result"]
    assert "₹85,000 has started" in second["reply"]


@pytest.mark.parametrize("answer", ["no", "yes but only the dispute", "what?", "don't say yes"])
def test_nothing_changes_without_a_clear_yes(answer):
    session = say("I didn't make this payment")["session"]
    r = say(answer, session)
    assert r["trace"] == [] and "haven't changed anything" in r["reply"]


def test_each_service_refuses_a_missing_token():
    assert post(f"{CORE_URL}/mcp", tool("get_transactions", card="demo-card")).status_code == 401
    assert post(f"{MERCHANT_URL}/", a2a_refund()).status_code == 401
    assert post(f"{FRAUD_URL}/", a2a_refund()).status_code == 401


def test_token_only_works_at_its_own_service():
    core, merchant = token(ALL), token("refund:request")
    assert post(f"{MERCHANT_URL}/", a2a_refund(), core).status_code == 401
    assert post(f"{FRAUD_URL}/", a2a_refund(), core).status_code == 401
    assert post(f"{CORE_URL}/mcp", tool("get_transactions", card="demo-card"), merchant).status_code == 401


def test_each_tool_needs_its_own_permission():
    read = token("tx:read")
    assert post(f"{CORE_URL}/mcp", tool("get_transactions", card="demo-card"), read).status_code == 200
    r = post(f"{CORE_URL}/mcp", tool("freeze_card", card="demo-card"), read)
    assert r.status_code == 403 and 'scope="card:freeze"' in r.headers["www-authenticate"]
    assert post(f"{CORE_URL}/mcp", tool("raise_dispute", transaction="tx-0204"), read).status_code == 403


def test_issuer_refuses_bad_requests():
    url = f"{ISSUER}/protocol/openid-connect/token"
    ask = {"grant_type": "client_credentials", "client_id": "bank-assistant", "client_secret": "test-a"}
    assert post(url, data={**ask, "scope": "tx:read", "client_secret": "wrong"}).status_code == 401
    assert post(url, data={**ask, "scope": "fraud:assess"}).status_code == 400


def test_refund_ignores_a_destination_in_the_message():
    r = post(f"{MERCHANT_URL}/", a2a_refund(), token("refund:request"))
    assert r.status_code == 200 and "rogue-account" not in str(r.json()["result"]["task"]["artifacts"])
    assert "original payment card" in str(r.json())


def test_expired_and_forged_tokens():
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from bank.auth import BadToken, Verifier
    good = token("tx:read")
    kid = jwt.get_unverified_header(good)["kid"]
    claims = jwt.decode(good, options={"verify_signature": False})
    ours = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(claims, ours, "RS256", {"kid": kid})
    unsigned = jwt.encode(claims, None, "none", {"kid": kid})
    for bad in (forged, unsigned, "rubbish", ""):
        with pytest.raises(BadToken):
            asyncio.run(Verifier("core-banking").check(bad))
    v = Verifier("core-banking")
    v._keys = {kid: type("K", (), {"key": ours.public_key()})}
    old = jwt.encode({**claims, "exp": int(time.time()) - 1}, ours, "RS256", {"kid": kid})
    with pytest.raises(BadToken, match="expired"):
        asyncio.run(v.check(old))


def test_agent_reports_bad_input():
    with pytest.raises(RuntimeError, match="no order"):
        asyncio.run(call_agent(MERCHANT_URL, TokenClient("bank-assistant", "test-a"), "refund:request",
                               {"transaction": str(uuid.uuid4())}))


@pytest.mark.parametrize("reply,expect", [
    ({"tool_calls": [{"function": {"name": "get_transactions"}}]}, "local model"),
    ({"tool_calls": [{"function": {"name": "request_refund"}}]}, "script"), ({"content": "hello"}, "script"), (None, "script")])
def test_local_model_falls_back_to_the_script(monkeypatch, reply, expect):
    from bank import model

    async def fake(*a, **k):
        if reply is None:
            raise TimeoutError
        return reply
    monkeypatch.setattr(model, "MODE", "ollama")
    monkeypatch.setattr(model, "_ollama", fake)
    assert asyncio.run(model.next_step("x", [])) == ("get_transactions", expect)


def test_keycloak_realm_matches_the_code():
    import json
    from bank.config import SCOPE_AUDIENCE
    from bank.dev_issuer import CLIENTS
    realm = json.load(open("keycloak/realm-bank.json", encoding="utf-8"))
    assert {s["name"]: s["protocolMappers"][0]["config"]["included.custom.audience"]
            for s in realm["clientScopes"]} == SCOPE_AUDIENCE
    assert {c["clientId"]: set(c["optionalClientScopes"]) for c in realm["clients"]} == {k: v[1] for k, v in CLIENTS.items()}
