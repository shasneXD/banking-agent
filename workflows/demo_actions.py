"""Fixed synthetic values used by the demo-only banking workflows."""
import math
from typing import Literal


DemoAction = Literal["BLOCK_ACCOUNT", "CHANGE_PHONE", "CHANGE_EMAIL"]
RecordedDemoAction = Literal[DemoAction, "CANCEL_CREDIT_CARD"]
DEMO_ACCOUNT_REF = "training-account-0291"
DEMO_CREDIT_CARD_REF = "training-credit-card-0472"
DEMO_PHONE = "+1 202-555-0148"
DEMO_EMAIL = "updated-contact@example.com"
DEMO_ACTION_SUMMARIES = {
    "BLOCK_ACCOUNT": f"The fictional account {DEMO_ACCOUNT_REF} was blocked.",
    "CHANGE_PHONE": f"The fictional phone number was changed to {DEMO_PHONE}.",
    "CHANGE_EMAIL": f"The fictional email address was changed to {DEMO_EMAIL}.",
    "CANCEL_CREDIT_CARD": f"The fictional credit card {DEMO_CREDIT_CARD_REF} was permanently cancelled.",
}
UNSPECIFIED_PROOF = object()
ACTION_OUTCOMES = {"confirmed", "failed", "pending"}


def workflow_outcomes(delay, verify, block, action):
    if not math.isfinite(delay) or delay < 0:
        raise ValueError("Mock delay must be finite and nonnegative")
    if verify not in {"authenticated", "failed", "pending"} or block not in ACTION_OUTCOMES or action not in ACTION_OUTCOMES:
        raise ValueError("Invalid fictional workflow outcome")
    return {"verify": verify, "block": block, **dict.fromkeys(DEMO_ACTION_SUMMARIES, action)}


def demo_action_receipt(action, receipt):
    result = {**receipt, "action": action}
    if receipt["status"] == "confirmed":
        result["summary"] = DEMO_ACTION_SUMMARIES[action]
    return result
