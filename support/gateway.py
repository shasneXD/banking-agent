import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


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
        async with asyncio.timeout(12):
            async with httpx.AsyncClient(auth=self.auth, timeout=10, trust_env=False) as client:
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
