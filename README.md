# The 2 am payment

A local POC of three ways AI agents and tools talk to each other, with authentication on every hop. A customer says "I didn't make this ₹85,000 payment", and agents sort it out. The bank, shop and payments are made up.

![Architecture](docs/architecture.png)

| Flow | Where it happens | Code |
|---|---|---|
| Agent → MCP | Bank Assistant uses the Core Banking tools | `bank/assistant.py`, `bank/core_banking.py` |
| MCP → Agent | The `raise_dispute` tool asks the Fraud Agent | `raise_dispute` in `bank/core_banking.py` |
| Agent → Agent (A2A) | Bank Assistant asks the merchant's agent for a refund | `bank/a2a_kit.py`, `bank/merchant_agent.py` |

## Run it without containers

You need Python 3.13. A small stand-in issues the tokens, and a script plays the model. In cmd.exe:

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_local.py --demo
```

That plays the normal run and four attacks, then stops. To chat yourself, run `python run_local.py` and open http://127.0.0.1:8000. Type "I didn't make this payment", then "yes".

Run the tests with `python -m pytest` while nothing else is using the ports.

## Run it with Podman and Keycloak

You need WSL 2, the Podman engine and a compose provider (Podman Desktop can install one).

```bat
copy .env.example .env
notepad .env
podman compose up --build
```

Change the three secrets in `.env` first. Keycloak takes a little while to start. Then:

- Chat: http://127.0.0.1:8000
- Attacks: `podman compose --profile demo run --rm demo`
- Keycloak admin: http://127.0.0.1:8080, user `admin`

**This path has not been run yet.** Keycloak reads `keycloak/realm-bank.json` only when the realm does not exist. After changing that file or a secret, run `podman compose down` and start again.

## Use the local model

Set `MODEL_MODE=ollama` in `.env`, then:

```bat
podman compose --profile llm up --build -d
podman compose --profile llm exec ollama ollama pull ibm/granite4:3b
```

The model picks the next step and words the fraud explanation. If it is slow, missing or picks a wrong step, the script takes over and the log says so. This path has not been run with a real model yet.

## Learn it in this order

1. **How a token is checked:** `Verifier` in `bank/auth.py`. Signature, issuer, expiry, then audience.
2. **Agent → MCP:** `call_tool` in `bank/assistant.py`, then `ToolPermission` in `bank/core_banking.py`. The first gets the token. The second answers 403 when a tool isn't allowed.
3. **A2A:** `agent_app` and `call_agent` in `bank/a2a_kit.py`. The Agent Card says which login is needed.
4. **MCP → Agent:** `raise_dispute`. The caller's token stops there, and the server uses its own.
5. **The attacks:** `demo.py`. Change a permission or audience and watch the result change.

## Good answers to audience questions

**What if the stolen token is used at Core Banking itself?** It works until it expires, which is 5 minutes here. Audience limits the damage; it does not stop theft. The next steps would be tokens bound to the sender (DPoP or mTLS).

**Can the model be tricked into freezing a card?** It can ask, but plain code waits for the customer's yes, and the token limits what is possible.

**Does Core Banking know which customer is asking?** Not yet. It knows which agent is calling. Passing on the customer's identity needs a login and OAuth token exchange.

## Known limits

- For a local demo only: plain HTTP, data kept in memory, one demo card and no customer login.
- The audience is a short name such as `core-banking`. MCP asks for the server's full address through the `resource` parameter (RFC 8707). The code sends it, but relies on Keycloak audience mappers because Keycloak's own support is still experimental.
- Jaeger is in the diagram but not built yet. The console log shows each hop.
