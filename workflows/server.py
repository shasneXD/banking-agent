"""Representative-only MCP target. Deploy separately from the assistant's Case tools."""
import os
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse
from .mock_salesforce import from_environment

bank = from_environment()
mcp = FastMCP("Fictional banking workflows", host=os.getenv("MCP_HOST", "127.0.0.1"),
              port=int(os.getenv("MCP_PORT", "8100")), stateless_http=True, json_response=True)


@mcp.custom_route("/ping", methods=["GET"])
async def ping(request):
    return JSONResponse({"status": "Healthy"})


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


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
