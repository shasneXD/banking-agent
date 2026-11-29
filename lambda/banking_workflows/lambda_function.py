"""Native AgentCore Gateway target for the fictional banking workflows."""

from functools import cache
import os
from typing import get_args

from workflows.demo_actions import DemoAction, RecordedDemoAction
from workflows.mock_salesforce import from_environment


TARGET_NAME = "bank-workflows-lambda"
SCOPE_FIELDS = ("contact_id", "rep_id", "card_ref")
TOOL_FIELDS = {
    "start_verification": (("operation_id",), ()),
    "block_card": (("operation_id", "verification_id"), ()),
    "workflow_status": ((), ("verification_id", "block_id")),
    "apply_demo_action": (("action", "operation_id", "verification_id"), ()),
    "demo_workflow_status": (("action",), ("verification_id", "operation_id")),
}


@cache
def _bank():
    if not os.environ.get("MOCK_JOBS_TABLE", "").strip():
        raise RuntimeError("MOCK_JOBS_TABLE must name the shared fictional workflow table")
    return from_environment()


def _tool_name(context):
    custom = getattr(getattr(context, "client_context", None), "custom", None)
    full_name = custom.get("bedrockAgentCoreToolName") if isinstance(custom, dict) else None
    if not isinstance(full_name, str):
        raise ValueError("An AgentCore Gateway tool context is required")
    target, _, tool = full_name.partition("___")
    if target != TARGET_NAME or tool not in TOOL_FIELDS:
        raise ValueError("Unsupported banking workflow tool")
    return tool


def _validate_fields(tool, event):
    tool_required, optional = TOOL_FIELDS[tool]
    required = set(SCOPE_FIELDS + tool_required)
    if not isinstance(event, dict) or not required <= event.keys() <= required.union(optional):
        raise ValueError("Unexpected banking workflow arguments")
    for field, value in event.items():
        if field in optional and value is None:
            continue
        if not isinstance(value, str) or not 0 < len(value) <= 150 or value != value.strip():
            raise ValueError("Banking workflow arguments must be non-empty strings of at most 150 characters")
    if tool == "apply_demo_action" and event["action"] not in get_args(DemoAction):
        raise ValueError("This fictional action is unavailable")
    if tool == "demo_workflow_status" and event["action"] not in get_args(RecordedDemoAction):
        raise ValueError("Unknown fictional action status")


def lambda_handler(event, context):
    tool = _tool_name(context)
    _validate_fields(tool, event)
    scope = tuple(event[field] for field in SCOPE_FIELDS)
    bank = _bank()
    if tool == "workflow_status":
        return bank.status(scope, event.get("verification_id"), event.get("block_id"))
    if tool == "demo_workflow_status":
        return bank.action_status(event["action"], scope, event.get("verification_id"), event.get("operation_id"))
    if tool == "apply_demo_action":
        kind = event["action"]
    else:
        kind = {"start_verification": "verify", "block_card": "block"}[tool]
    return bank.submit(kind, scope, event["operation_id"], event.get("verification_id"))
