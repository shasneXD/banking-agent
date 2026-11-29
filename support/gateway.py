import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .diagnostics import trace_enabled, trace_stage


_TRACE_TOOL_NAMES = {"start_verification", "block_card", "workflow_status", "apply_demo_action", "demo_workflow_status"}


def _trace_tool_response(details, *, gateway):
    async def record(response):
        if response.request.method != "POST":
            return
        try:
            message = json.loads(response.request.content)
        except (httpx.RequestNotRead, UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(message, dict) or message.get("method") != "tools/call":
            return
        details["http_status"] = response.status_code
        if gateway and (request_id := response.headers.get("x-amzn-requestid")):
            details["aws_request_id"] = request_id

    return record


class GatewayAuth(httpx.Auth):
    requires_request_body = True

    def __init__(self, region, *, profile=None):
        import boto3
        self.session = boto3.Session(region_name=region, profile_name=profile)
        self.region = region

    def auth_flow(self, request):
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        creds = self.session.get_credentials()
        if creds is None:
            raise RuntimeError("Gateway credentials unavailable")
        signed = AWSRequest(method=request.method, url=str(request.url), data=request.content,
                            headers=dict(request.headers))
        SigV4Auth(creds.get_frozen_credentials(), "bedrock-agentcore", self.region).add_auth(signed)
        request.headers.update(dict(signed.headers))
        yield request


class WorkflowTools:
    def __init__(self, *, use_gateway=False):
        self.url = os.environ["GATEWAY_URL"] if use_gateway else os.getenv("LOCAL_MCP_URL", "http://127.0.0.1:8100/mcp")
        self.prefix = ""
        self.auth = None
        endpoint = urlsplit(self.url)
        if use_gateway:
            if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None:
                raise ValueError("Use an HTTPS gateway URL without user credentials")
            target = os.environ["WORKFLOW_TARGET"].strip()
            if not target:
                raise ValueError("WORKFLOW_TARGET must name the gateway target")
            self.prefix = target + "___"
            profile = os.getenv("WORKFLOW_GATEWAY_AWS_PROFILE") or os.getenv("AWS_PROFILE")
            self.auth = GatewayAuth(os.environ["AWS_REGION"], profile=profile)
        elif endpoint.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Direct MCP transport must use loopback")

    async def call(self, tool, arguments):
        gateway = bool(self.prefix)
        stage = "agentcore_gateway" if gateway else "loopback_mcp"
        trace_tool = tool if isinstance(tool, str) and tool in _TRACE_TOOL_NAMES else "unknown"
        with trace_stage(stage, tool=trace_tool, target=self.prefix.removesuffix("___") if gateway else None) as details:
            # Native Lambda target schemas represent absent optional IDs by omitting them.
            if gateway:
                arguments = {name: value for name, value in arguments.items() if value is not None}
            client_options = {}
            if trace_enabled():
                client_options["event_hooks"] = {"response": [_trace_tool_response(details, gateway=gateway)]}
            async with asyncio.timeout(12):
                async with httpx.AsyncClient(auth=self.auth, timeout=10, trust_env=False, **client_options) as client:
                    async with streamable_http_client(self.url, http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            result = await session.call_tool(self.prefix + tool, arguments)
            if result.isError:
                raise RuntimeError("Workflow did not return a usable response")
            data = result.structuredContent
            if data is None and len(result.content) == 1 and result.content[0].type == "text":
                data = json.loads(result.content[0].text)
            if not isinstance(data, dict):
                raise ValueError("Invalid workflow result")
            return data
