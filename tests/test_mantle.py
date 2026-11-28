import json
import unittest
from unittest.mock import Mock, patch

from botocore.credentials import Credentials
from botocore.exceptions import NoCredentialsError

from support.mantle import MantleConverse, MantleError


MODEL = "openai.gpt-oss-20b"
REGION = "ap-southeast-2"
TOOL_SCHEMA = {"type": "object", "properties": {}, "required": []}
TOOL = {
    "toolSpec": {"name": "block_card", "description": "Propose fictional card guidance.",
                 "inputSchema": {"json": TOOL_SCHEMA}},
}


class MantleConverseTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.get_credentials.return_value = Credentials("test-key", "test-secret", "test-token")
        self.adapter = MantleConverse(self.session, REGION)
        self.factory = self.enterContext(patch("support.mantle.HTTPSConnection"))
        self.connection = self.factory.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200

    def mock_result(self, items, status="completed", **kwargs):
        self.response.read.return_value = json.dumps({"status": status, "output": items, **kwargs}).encode()

    @staticmethod
    def function(arguments="{}", name="block_card", call_id="call_synthetic"):
        return {"type": "function_call", "call_id": call_id, "name": name,
                "arguments": arguments, "status": "completed"}

    @staticmethod
    def message(*parts):
        return {"type": "message", "role": "assistant", "content": list(parts)}

    def converse(self, *, tool_config=None):
        return self.adapter.converse(
            modelId=MODEL, system=[{"text": "Offer only fictional advisory guidance."}],
            messages=[{"role": "user", "content": [{"text": "I lost my debit card."}]}],
            inferenceConfig={"maxTokens": 256, "temperature": 0.0}, toolConfig=tool_config,
        )

    def test_signs_one_sydney_request_and_translates_the_proposal(self):
        self.mock_result([
            {"type": "reasoning", "summary": [{"text": "This must stay out of the advisory."}]},
            self.message({"type": "output_text", "text": "Verify the caller first."}),
            self.function(),
        ])
        result = self.converse(tool_config={"tools": [TOOL], "toolChoice": {"auto": {}}})

        self.factory.assert_called_once_with("bedrock-mantle.ap-southeast-2.api.aws", timeout=12)
        request = self.connection.request.call_args
        self.assertEqual(request.args, ("POST", "/v1/responses"))
        self.assertEqual(json.loads(request.kwargs["body"]), {
            "model": MODEL, "instructions": "Offer only fictional advisory guidance.",
            "input": [{"role": "user", "content": "I lost my debit card."}],
            "max_output_tokens": 256, "reasoning": {"effort": "low"}, "store": False,
            "tools": [{"type": "function", "name": "block_card",
                       "description": "Propose fictional card guidance.",
                       "parameters": {**TOOL_SCHEMA, "additionalProperties": False}}],
            "tool_choice": "auto",
        })
        headers = request.kwargs["headers"]
        self.assertIn("Credential=test-key/", headers["Authorization"])
        self.assertIn("/ap-southeast-2/bedrock/aws4_request", headers["Authorization"])
        self.assertEqual(headers["X-Amz-Security-Token"], "test-token")
        self.assertEqual(result, {
            "stopReason": "tool_use",
            "output": {"message": {"role": "assistant", "content": [
                {"text": "Verify the caller first."},
                {"toolUse": {"toolUseId": "call_synthetic", "name": "block_card", "input": {}}},
            ]}},
        })
        self.connection.request.assert_called_once()
        self.connection.close.assert_called_once()

    def test_post_verification_can_request_text_only(self):
        self.mock_result([self.message({"type": "output_text", "text": "Repeat the approved step."})])
        result = self.converse()
        sent = json.loads(self.connection.request.call_args.kwargs["body"])
        self.assertNotIn("tools", sent)
        self.assertNotIn("tool_choice", sent)
        self.assertEqual(result, {
            "stopReason": "end_turn",
            "output": {"message": {"role": "assistant", "content": [{"text": "Repeat the approved step."}]}},
        })

    def test_filters_and_incomplete_responses_drop_even_valid_proposals(self):
        for items, status, details, expected in (
            ([self.function()], "incomplete", {"reason": "max_output_tokens"}, "max_tokens"),
            ([self.function()], "incomplete", {"reason": "content_filter"}, "content_filtered"),
            ([self.function(), self.message({"type": "refusal", "refusal": "provider text"})],
             "completed", None, "content_filtered"),
        ):
            with self.subTest(status=status, details=details):
                self.mock_result(items, status, incomplete_details=details)
                result = self.converse(tool_config={"tools": [TOOL]})
                self.assertEqual(result["stopReason"], expected)
                self.assertEqual(result["output"]["message"]["content"], [])

    def test_malformed_or_unlisted_proposals_fail_closed(self):
        for items in (
            [self.function('{"action":1,"action":2}')],
            [self.function('{"x":NaN}')],
            [self.function("[]")],
            [self.function(), self.function(name="unknown_tool", call_id="call_second")],
            [self.function(), self.function()],
        ):
            with self.subTest(items=items):
                self.mock_result(items)
                result = self.converse(tool_config={"tools": [TOOL]})
                self.assertEqual(result["stopReason"], "malformed_model_output")
                self.assertEqual(result["output"]["message"]["content"], [])

    def test_http_errors_and_redirects_do_not_read_body_or_retry(self):
        for status in (307, 403, 429):
            with self.subTest(status=status):
                self.connection.reset_mock()
                self.response.status = status
                with self.assertRaisesRegex(MantleError, f"HTTP {status}"):
                    self.converse()
                self.response.read.assert_not_called()
                self.connection.request.assert_called_once()
                self.connection.close.assert_called_once()

    def test_timeout_and_missing_credentials_never_retry(self):
        self.connection.getresponse.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.converse()
        self.connection.request.assert_called_once()
        self.connection.close.assert_called_once()
        self.factory.reset_mock()
        self.session.get_credentials.return_value = None
        with self.assertRaises(NoCredentialsError):
            self.converse()
        self.factory.assert_not_called()

    def test_model_failures_and_malformed_envelopes_raise_without_details(self):
        self.mock_result([], status="failed", error={"message": "provider failure details"})
        with self.assertRaisesRegex(MantleError, "^Bedrock Mantle reported a response failure$"):
            self.converse()
        self.response.read.return_value = b'{"status":"completed","status":"incomplete","output":[]}'
        with self.assertRaisesRegex(MantleError, "invalid JSON"):
            self.converse()
