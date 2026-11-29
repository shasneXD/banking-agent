"""Translate the advisory workflow's Converse requests to Bedrock Mantle Responses."""

from contextlib import closing
from http.client import HTTPSConnection
import json
import re

from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.exceptions import NoCredentialsError

from .diagnostics import trace_enabled, trace_stage


RESPONSES_PATH = "/v1/responses"
MAX_RESPONSE_BYTES = 1024 * 1024


class MantleError(RuntimeError):
    """A Mantle transport or response failure without provider message content."""


class MantleConverse:
    def __init__(self, session, region):
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-\d+", region):
            raise ValueError("Use an AWS Region for the Bedrock Mantle endpoint")
        self.session = session
        self.region = region
        self.host = f"bedrock-mantle.{region}.api.aws"

    def converse(self, *, modelId, system, messages, inferenceConfig, toolConfig=None):
        max_tokens = inferenceConfig["maxTokens"]
        if type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError("Mantle requires a positive output token limit")
        payload = {
            "model": modelId,
            "instructions": _text(system),
            "input": [{"role": message["role"], "content": _text(message["content"])} for message in messages],
            "max_output_tokens": max_tokens,
            "reasoning": {"effort": "low"},
            "store": False,
        }
        allowed_tools = set()
        if toolConfig:
            if toolConfig.get("toolChoice", {"auto": {}}) != {"auto": {}}:
                raise ValueError("Mantle advisory tools support only automatic tool choice")
            tools = []
            for tool in toolConfig["tools"]:
                spec = tool["toolSpec"]
                name = spec["name"]
                if name in allowed_tools:
                    raise ValueError("Duplicate advisory tool name")
                allowed_tools.add(name)
                tools.append({
                    "type": "function", "name": name, "description": spec["description"],
                    "parameters": {"additionalProperties": False, **spec["inputSchema"]["json"]},
                })
            payload.update(tools=tools, tool_choice="auto")

        with trace_stage("bedrock_mantle") as details:
            return _as_converse(self._post(payload, details), allowed_tools)

    def _post(self, payload, details):
        credentials = self.session.get_credentials()
        if credentials is None:
            raise NoCredentialsError()
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        request = AWSRequest(
            method="POST", url=f"https://{self.host}{RESPONSES_PATH}", data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        SigV4Auth(credentials.get_frozen_credentials(), "bedrock", self.region).add_auth(request)
        with closing(HTTPSConnection(self.host, timeout=12)) as connection:
            connection.request("POST", RESPONSES_PATH, body=body, headers=dict(request.headers))
            response = connection.getresponse()
            if trace_enabled():
                details["http_status"] = response.status
                details["aws_request_id"] = response.getheader("x-amzn-requestid") or response.getheader("x-request-id")
            if response.status != 200:
                raise MantleError(f"Bedrock Mantle request failed (HTTP {response.status})")
            data = response.read(MAX_RESPONSE_BYTES + 1)

        if len(data) > MAX_RESPONSE_BYTES:
            raise MantleError("Bedrock Mantle response exceeded the size limit")
        try:
            result = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_unsupported_constant)
        except ValueError:
            raise MantleError("Bedrock Mantle returned invalid JSON") from None
        if not isinstance(result, dict):
            raise MantleError("Bedrock Mantle returned an invalid response")
        return result


def _text(parts):
    return "\n\n".join(part["text"] for part in parts)


def _response(reason, content=()):
    return {"stopReason": reason, "output": {"message": {"role": "assistant", "content": list(content)}}}


def _as_converse(result, allowed_tools):
    status = result.get("status")
    if result.get("error") is not None:
        raise MantleError("Bedrock Mantle reported a response failure")
    if status == "incomplete":
        details = result.get("incomplete_details")
        if isinstance(details, dict) and details.get("reason") == "content_filter":
            return _response("content_filtered")
        return _response("max_tokens")
    if status != "completed" or not isinstance(result.get("output"), list):
        raise MantleError("Bedrock Mantle did not complete the response")

    content = []
    tool_ids = set()
    for item in result["output"]:
        if not isinstance(item, dict):
            raise MantleError("Bedrock Mantle returned an invalid output item")
        if item.get("type") == "function_call":
            tool = _function_call(item, allowed_tools, tool_ids)
            if tool is None:
                return _response("malformed_model_output")
            content.append({"toolUse": tool})
        if item.get("type") == "message" and item.get("role") == "assistant":
            parts = item.get("content")
            if not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts):
                raise MantleError("Bedrock Mantle returned invalid assistant content")
            for part in parts:
                if part.get("type") == "refusal":
                    return _response("content_filtered")
                if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                    content.append({"text": part["text"]})
    return _response("tool_use" if tool_ids else "end_turn", content)


def _function_call(item, allowed_tools, tool_ids):
    call_id, name, arguments = item.get("call_id"), item.get("name"), item.get("arguments")
    if (item.get("status") not in (None, "completed") or not isinstance(call_id, str) or not call_id
            or call_id in tool_ids or not isinstance(name, str) or name not in allowed_tools
            or not isinstance(arguments, str)):
        return None
    try:
        inputs = json.loads(arguments, object_pairs_hook=_unique_object, parse_constant=_unsupported_constant)
    except ValueError:
        return None
    if not isinstance(inputs, dict):
        return None
    tool_ids.add(call_id)
    return {"toolUseId": call_id, "name": name, "input": inputs}


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _unsupported_constant(_):
    raise ValueError("Nonstandard JSON constant")
