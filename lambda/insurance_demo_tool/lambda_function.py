"""Demo-only read-only Lambda. Returns fictional training data; never changes coverage."""
import json

DEMO = {
    "request_id": "DEMO-REQ-014",
    "data_status": "fictional_training_data",
    "product_name": "Northstar Auto",
    "state": "Example",
    "configuration": {
        "roadside_assistance": "Add as an optional endorsement",
        "rental_reimbursement": "Keep available and unchanged",
    },
    "approval_guardrail": "A human implementation lead must review and approve any draft before it is applied.",
    "activation_guardrail": "This tool only returns demo information. It cannot publish, activate, or change coverage.",
}


def lambda_handler(event, context):
    question = event.get("question", "") if isinstance(event, dict) else ""
    if not isinstance(question, str):
        return {"error": "question must be a string", "read_only": True}
    return {**DEMO, "question": question.strip(), "read_only": True}
