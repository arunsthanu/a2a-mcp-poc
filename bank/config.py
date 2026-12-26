"""Every address and name in one place. Containers override the addresses through environment variables."""
import os

ISSUER = os.getenv("ISSUER", "http://127.0.0.1:8080/realms/bank")
CORE_URL = os.getenv("CORE_URL", "http://127.0.0.1:8001")
FRAUD_URL = os.getenv("FRAUD_URL", "http://127.0.0.1:8002")
MERCHANT_URL = os.getenv("MERCHANT_URL", "http://127.0.0.1:8003")
ASSISTANT_URL = os.getenv("ASSISTANT_URL", "http://127.0.0.1:8000")

# Who a token can be made out to (the "aud" claim).
CORE, FRAUD, MERCHANT = "core-banking", "fraud-agent", "merchant-agent"

# Each permission belongs to exactly one service. Keycloak holds the same mapping in keycloak/realm-bank.json.
SCOPE_AUDIENCE = {
    "tx:read": CORE,
    "card:freeze": CORE,
    "dispute:write": CORE,
    "fraud:assess": FRAUD,
    "refund:request": MERCHANT,
}
