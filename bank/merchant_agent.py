"""Merchant Agent (A2A). Stands in for a different company, Nova Electronics (made up)."""
from a2a.types.a2a_pb2 import AgentSkill

from .a2a_kit import agent_app
from .config import MERCHANT, MERCHANT_URL
from .log import hop

ORDERS = {"tx-0204": {"order": "NE-7781", "amount": 85000, "shipped": False, "refunded": False}}


async def refund(data: dict) -> dict:
    order = ORDERS.get(str(data.get("transaction")))
    if not order:
        raise ValueError("no order for that transaction")
    if order["shipped"]:
        raise ValueError("already shipped, so a person has to look at it")
    order["refunded"] = True  # asking twice gives the same refund, not a second one
    hop(MERCHANT, f"order {order['order']} cancelled, refund of ₹{order['amount']:,} started")
    # The refund always goes back to the card that paid. A destination in the message is ignored.
    return {"order": order["order"], "status": "refund started", "amount": order["amount"],
            "to": "original payment card"}


app = agent_app(name=MERCHANT, title="Nova Electronics Agent", about="Checks orders and starts refunds",
                url=MERCHANT_URL, scope="refund:request", work=refund,
                skill=AgentSkill(id="request_refund", name="Request refund", tags=["refund"],
                                 description="Cancels an unshipped order and refunds the original card"))
