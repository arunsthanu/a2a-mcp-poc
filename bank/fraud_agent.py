"""Fraud Agent (A2A). Called by the Core Banking MCP server."""
from a2a.types.a2a_pb2 import AgentSkill

from .a2a_kit import agent_app
from .config import FRAUD, FRAUD_URL
from .log import hop
from .model import explain_fraud


async def assess(data: dict) -> dict:
    try:
        amount, usual, hour, new_device = (float(data["amount"]), float(data["usual_amount"]),
                                           int(data["hour"]), bool(data["new_device"]))
    except (KeyError, TypeError, ValueError):
        raise ValueError("amount, usual_amount, hour and new_device are required")
    signals = [text for hit, text in [(new_device, "new device"), (hour < 5, "unusual hour"),
                                      (amount >= 5 * usual, "much larger than usual")] if hit]
    verdict = "likely fraud" if len(signals) >= 2 else "not clear"
    reason = await explain_fraud({"amount": amount, "usual_amount": usual, "hour": hour}, signals,
                                 "Warning signs: " + (", ".join(signals) or "none") + ".")
    hop(FRAUD, f"verdict: {verdict} ({', '.join(signals) or 'no signs'})")
    return {"verdict": verdict, "signals": signals, "reason": reason}


app = agent_app(name=FRAUD, title="Fraud Agent", about="Judges whether a payment looks fraudulent", url=FRAUD_URL,
                scope="fraud:assess", work=assess,
                skill=AgentSkill(id="assess_payment", name="Assess payment", tags=["fraud"],
                                 description="Looks at a payment and says whether it is likely fraud"))
