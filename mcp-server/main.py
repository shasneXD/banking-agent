"""Read-only Salesforce MCP tools for the banking support assistant.

Mock mode is the safe default. Live mode only queries Salesforce Case records.
Run locally with Python 3.10+ and mcp>=2.3,<3.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from typing import Any

import boto3
from mcp.server import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

mcp = MCPServer()
MODE = os.getenv("SALESFORCE_MODE", "mock").strip().lower()
API_VERSION = os.getenv("SALESFORCE_API_VERSION", "v62.0")
SECRET_ARN = os.getenv("SALESFORCE_SECRET_ARN", "").strip()

# Entirely fictional sample records. Never use real customer data in this file.
MOCK_CASES = [
    {"case_number": "00001001", "subject": "Card replacement status", "status": "In Progress", "priority": "Normal", "type": "Request", "reason": "New Card"},
    {"case_number": "00001002", "subject": "Online banking access support", "status": "New", "priority": "Normal", "type": "Problem", "reason": "User access"},
]


def _validate_term(term: str) -> str:
    value = (term or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,78}[A-Za-z0-9]", value) and not re.fullmatch(r"[A-Za-z0-9]{1,80}", value):
        raise ValueError("term must be 1-80 letters, numbers, spaces, or hyphens")
    return value


def _validate_case_number(case_number: str) -> str:
    value = (case_number or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{1,20}", value):
        raise ValueError("case_number must contain 1-20 letters or numbers")
    return value


@lru_cache(maxsize=1)
def _salesforce_credentials() -> dict[str, str]:
    if not SECRET_ARN:
        raise RuntimeError("SALESFORCE_SECRET_ARN is required when SALESFORCE_MODE=live")
    client = boto3.client("secretsmanager")
    result = client.get_secret_value(SecretId=SECRET_ARN)
    secret = json.loads(result["SecretString"])
    for key in ("login_url", "client_id", "client_secret"):
        if not isinstance(secret.get(key), str) or not secret[key].strip():
            raise RuntimeError(f"Salesforce secret is missing required key: {key}")
    return {key: secret[key].strip().rstrip("/") if key == "login_url" else secret[key].strip() for key in ("login_url", "client_id", "client_secret")}


def _http_json(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Do not return response bodies; they may contain sensitive details.
        raise RuntimeError(f"Salesforce request failed with HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError("Salesforce is temporarily unreachable") from None


def _access_token() -> tuple[str, str]:
    creds = _salesforce_credentials()
    body = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
    }).encode("ascii")
    token = _http_json(f"{creds['login_url']}/services/oauth2/token", data=body,
                       headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    access_token, instance_url = token.get("access_token"), token.get("instance_url")
    if not isinstance(access_token, str) or not isinstance(instance_url, str):
        raise RuntimeError("Salesforce OAuth response did not contain an access token and instance URL")
    return access_token, instance_url.rstrip("/")


def _soql(query: str) -> list[dict[str, Any]]:
    token, instance = _access_token()
    url = f"{instance}/services/data/{API_VERSION}/query?{urllib.parse.urlencode({'q': query})}"
    result = _http_json(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    records = result.get("records", [])
    fields = ("CaseNumber", "Subject", "Status", "Priority", "Type", "Reason")
    return [{key.lower(): record.get(key) for key in fields} for record in records]


def _require_mode() -> str:
    if MODE not in {"mock", "live"}:
        raise RuntimeError("SALESFORCE_MODE must be either 'mock' or 'live'")
    return MODE


@mcp.tool()
def search_salesforce_cases(term: str, limit: int = 5) -> dict[str, Any]:
    """Read matching Salesforce support cases by case number or subject keyword.

    Returns only case number, subject, status, priority, type, and reason.
    Do not use this tool to authenticate a caller or authorize a transaction.
    """
    safe_term = _validate_term(term)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer from 1 to 10")
    mode = _require_mode()
    if mode == "mock":
        matches = [c for c in MOCK_CASES if safe_term.casefold() in c["subject"].casefold() or safe_term.casefold() == c["case_number"].casefold()]
        return {"mode": "mock", "fictional_data": True, "records": matches[:limit]}
    # Inputs are strictly allowlisted above; field names and query shape are fixed.
    term_like = safe_term.replace(" ", "%")
    query = ("SELECT CaseNumber, Subject, Status, Priority, Type, Reason FROM Case "
             f"WHERE Subject LIKE '%{term_like}%' OR CaseNumber = '{safe_term}' "
             f"ORDER BY LastModifiedDate DESC LIMIT {limit}")
    return {"mode": "live", "fictional_data": False, "records": _soql(query)}


@mcp.tool()
def get_salesforce_case(case_number: str) -> dict[str, Any]:
    """Read one Salesforce support case using its exact case number."""
    safe_number = _validate_case_number(case_number)
    mode = _require_mode()
    if mode == "mock":
        record = next((c for c in MOCK_CASES if c["case_number"].casefold() == safe_number.casefold()), None)
        return {"mode": "mock", "fictional_data": True, "record": record}
    records = _soql("SELECT CaseNumber, Subject, Status, Priority, Type, Reason FROM Case "
                    f"WHERE CaseNumber = '{safe_number}' LIMIT 1")
    return {"mode": "live", "fictional_data": False, "record": records[0] if records else None}


@mcp.custom_route("/ping", methods=["GET"])
async def ping(request: Request) -> JSONResponse:
    return JSONResponse({"status": "Healthy"})


if __name__ == "__main__":
    if MODE not in {"mock", "live"}:
        raise SystemExit("SALESFORCE_MODE must be 'mock' or 'live'")
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), stateless_http=True)
