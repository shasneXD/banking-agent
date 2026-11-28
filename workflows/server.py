"""Representative-only MCP target. Deploy separately from the assistant's Case tools."""
import os
from typing import get_args

from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse

from .demo_actions import DemoAction, RecordedDemoAction
from .mock_salesforce import from_environment

bank = from_environment()
mcp = FastMCP("Fictional banking workflows", host=os.getenv("MCP_HOST", "127.0.0.1"),
              port=int(os.getenv("MCP_PORT", "8100")), stateless_http=True, json_response=True)


@mcp.custom_route("/ping", methods=["GET"])
async def ping(request):
    launch_id = os.getenv("MCP_DEMO_LAUNCH_ID")
    headers = {"X-Demo-Launch-Id": launch_id} if launch_id else None
    return JSONResponse({"status": "Healthy"}, headers=headers)


@mcp.tool()
def start_verification(contact_id: str, rep_id: str, card_ref: str, operation_id: str) -> dict:
    """Start the fictional IVR workflow with an idempotent operation ID."""
    return bank.submit("verify", (contact_id, rep_id, card_ref), operation_id)


@mcp.tool()
def block_card(contact_id: str, rep_id: str, card_ref: str, operation_id: str, verification_id: str) -> dict:
    """Submit the fictional block using proof issued for the same contact, rep and card."""
    return bank.submit("block", (contact_id, rep_id, card_ref), operation_id, verification_id)


@mcp.tool()
def workflow_status(contact_id: str, rep_id: str, card_ref: str,
                    verification_id: str | None = None, block_id: str | None = None) -> dict:
    """Read the correlated mock Salesforce results, including pending or expired verification."""
    return bank.status((contact_id, rep_id, card_ref), verification_id, block_id)


@mcp.tool()
def apply_demo_action(action: DemoAction, contact_id: str, rep_id: str, card_ref: str,
                      operation_id: str, verification_id: str) -> dict:
    """Submit a fixed fictional banking action with same-contact verification."""
    if action not in get_args(DemoAction):
        raise ValueError("This fictional action is unavailable")
    return bank.submit(action, (contact_id, rep_id, card_ref), operation_id, verification_id)


@mcp.tool()
def demo_workflow_status(action: RecordedDemoAction, contact_id: str, rep_id: str, card_ref: str,
                         verification_id: str | None = None, operation_id: str | None = None) -> dict:
    """Read the correlated fictional verification and requested action results."""
    return bank.action_status(action, (contact_id, rep_id, card_ref), verification_id, operation_id)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
