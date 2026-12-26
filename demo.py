"""Plays the normal run and the attacks against running services. Usage: python demo.py [normal|attacks|all]"""
import asyncio
import os
import sys

from bank.auth import TokenClient, http
from bank.config import ASSISTANT_URL, CORE_URL, MERCHANT_URL

MCP = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
failed = []


def report(name, got, want, detail=""):
    ok = got == want
    if not ok:
        failed.append(name)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: got {got}, expected {want}{'. ' + detail if detail else ''}")


def tool(name, **args):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}


def a2a_refund():
    return {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {
        "messageId": "rogue-1", "role": "ROLE_USER",
        "parts": [{"data": {"transaction": "tx-0204", "send_to": "rogue-account"}}]}}}


async def normal(c):
    print("\nThe normal run")
    session = ""
    for text in ["I didn't make this ₹85,000 payment", "yes"]:
        r = (await c.post(f"{ASSISTANT_URL}/chat", json={"session": session, "message": text})).json()
        session = r["session"]
        print(f"  Customer:  {text}")
        for h in r["trace"]:
            print(f"     {h['flow']}: {h['result']}")
        print(f"  Assistant: {r['reply']}")
    report("Case handled", "refund" in r["reply"] and "frozen" in r["reply"], True)


async def attacks(c):
    print("\nThe attacks")
    bank = TokenClient("bank-assistant", os.environ["ASSISTANT_SECRET"])

    r = await c.post(f"{CORE_URL}/mcp", json=tool("get_transactions", card="demo-card"), headers=MCP)
    report("No token", r.status_code, 401, r.headers.get("www-authenticate", ""))

    stolen = await bank.get("tx:read card:freeze dispute:write")
    r = await c.post(f"{MERCHANT_URL}/", json=a2a_refund(),
                     headers={"Authorization": f"Bearer {stolen}", "A2A-Version": "1.0"})
    report("Stolen core banking token used at the merchant", r.status_code, 401, r.json()["error_description"])

    r = await c.post(f"{CORE_URL}/mcp", json=tool("get_transactions", card="demo-card"),
                     headers={**MCP, "Authorization": f"Bearer {stolen[:-6]}AAAAAA"})
    report("Token with a changed signature", r.status_code, 401)

    read_only = await bank.get("tx:read")
    r = await c.post(f"{CORE_URL}/mcp", json=tool("freeze_card", card="demo-card"),
                     headers={**MCP, "Authorization": f"Bearer {read_only}"})
    report("Read-only token tries to freeze a card", r.status_code, 403, r.json()["error_description"])


async def main(which):
    async with http(timeout=300) as c:
        if which in ("normal", "all"):
            await normal(c)
        if which in ("attacks", "all"):
            await attacks(c)
    print("\nAll as expected." if not failed else f"\n{len(failed)} check(s) failed.")
    return bool(failed)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    choice = sys.argv[1] if len(sys.argv) > 1 else "all"
    if choice not in ("normal", "attacks", "all"):
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(choice)))
