from importlib import import_module
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import get_args
import unittest
from unittest.mock import patch

from workflows.demo_actions import DEMO_ACTION_SUMMARIES, DemoAction

try:
    from moto import mock_aws
except ImportError:
    mock_aws = None


handler = import_module("lambda.banking_workflows.lambda_function")


def gateway_context(tool, target=handler.TARGET_NAME):
    return SimpleNamespace(client_context=SimpleNamespace(custom={
        "bedrockAgentCoreToolName": f"{target}___{tool}",
    }))


class BankingLambdaContractTests(unittest.TestCase):
    def test_tool_template_matches_accepted_arguments(self):
        path = Path(__file__).resolve().parents[1] / "gateway/banking-lambda-target.json"
        target = json.loads(path.read_text())
        self.assertEqual(target["name"], handler.TARGET_NAME)
        payload = target["targetConfiguration"]["mcp"]["lambda"]["toolSchema"]["inlinePayload"]
        self.assertEqual(len(payload), len(handler.TOOL_FIELDS))
        self.assertEqual({item["name"] for item in payload}, set(handler.TOOL_FIELDS))
        for item in payload:
            required, optional = handler.TOOL_FIELDS[item["name"]]
            schema = item["inputSchema"]
            self.assertEqual(set(schema["required"]), set(handler.SCOPE_FIELDS + required))
            self.assertEqual(set(schema["properties"]), set(handler.SCOPE_FIELDS + required + optional))

    def test_invalid_inputs_are_rejected_before_opening_receipt_store(self):
        scope = {"contact_id": "contact", "rep_id": "rep", "card_ref": "card"}
        verification = {**scope, "operation_id": "verify-1"}
        mutation = {**verification, "verification_id": "proof", "action": "CANCEL_CREDIT_CARD"}
        cases = (
            (verification, None),
            (verification, gateway_context("start_verification", "other-target")),
            (verification, gateway_context("unknown_tool")),
            ({**verification, "tool": "block_card"}, gateway_context("start_verification")),
            ({**verification, "operation_id": None}, gateway_context("start_verification")),
            ({**verification, "rep_id": " "}, gateway_context("start_verification")),
            ({**verification, "contact_id": "x" * 151}, gateway_context("start_verification")),
            (verification, gateway_context("block_card")),
            (mutation, gateway_context("apply_demo_action")),
        )
        with patch.object(handler, "_bank") as bank:
            for event, context in cases:
                with self.subTest(event=event, context=context), self.assertRaises(ValueError):
                    handler.lambda_handler(event, context)
            bank.assert_not_called()

    def test_valid_event_requires_shared_store_configuration(self):
        handler._bank.cache_clear()
        with patch.dict(os.environ, {"MOCK_JOBS_TABLE": ""}), patch.object(handler, "from_environment") as bank:
            with self.assertRaisesRegex(RuntimeError, "MOCK_JOBS_TABLE"):
                handler.lambda_handler({"contact_id": "contact", "rep_id": "rep", "card_ref": "card"},
                                       gateway_context("workflow_status"))
            bank.assert_not_called()


@unittest.skipIf(mock_aws is None, "install requirements-test.txt for the DynamoDB emulator")
class BankingLambdaDynamoTests(unittest.TestCase):
    def setUp(self):
        import boto3

        self.enterContext(patch.dict(os.environ, {
            "AWS_DEFAULT_REGION": "ap-southeast-2", "MOCK_JOBS_TABLE": "receipts", "MOCK_DELAY_SECONDS": "0",
            "MOCK_VERIFICATION_RESULT": "authenticated", "MOCK_BLOCK_RESULT": "confirmed",
            "MOCK_ACTION_RESULT": "confirmed",
        }))
        self.enterContext(mock_aws())
        handler._bank.cache_clear()
        self.addCleanup(handler._bank.cache_clear)
        boto3.client("dynamodb").create_table(
            TableName="receipts", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        )

    def call(self, tool, scope, **arguments):
        return handler.lambda_handler({**scope, **arguments}, gateway_context(tool))

    def test_all_four_workflows_keep_scoped_receipts_across_invocations(self):
        for action in ("BLOCK_CARD", *get_args(DemoAction)):
            with self.subTest(action=action):
                scope = {"contact_id": f"contact-{action}", "rep_id": "rep", "card_ref": "card"}
                verification, operation = f"verify-{action}", f"action-{action}"
                if action == "BLOCK_CARD":
                    submit, status, status_key = "block_card", "workflow_status", "block"
                    selection, lookup = {}, {"block_id": operation}
                else:
                    submit, status, status_key = "apply_demo_action", "demo_workflow_status", "action"
                    selection, lookup = {"action": action}, {"action": action, "operation_id": operation}
                args = {**selection, "operation_id": operation, "verification_id": verification}

                with self.assertRaises(ValueError):
                    self.call(submit, scope, **args)
                self.assertEqual(self.call("start_verification", scope, operation_id=verification),
                                 {"id": verification, "status": "authenticated"})
                verified = self.call(status, scope, **selection, verification_id=verification)
                self.assertEqual(verified["verification"], {"id": verification, "status": "authenticated"})
                self.assertEqual(verified[status_key]["status"], "unknown")
                for field in scope:
                    with self.assertRaises(ValueError):
                        self.call(submit, {**scope, field: "outside-scope"}, **args)

                receipt = self.call(submit, scope, **args)
                self.assertEqual(receipt["id"], operation)
                self.assertEqual(receipt["status"], "confirmed")
                if selection:
                    self.assertEqual(receipt["action"], action)
                    self.assertEqual(receipt["summary"], DEMO_ACTION_SUMMARIES[action])
                handler._bank.cache_clear()
                self.assertEqual(self.call(submit, scope, **args), receipt)
                result = self.call(status, scope, **lookup, verification_id=verification)
                self.assertEqual(result, {**scope, "mock": True, "verification": verified["verification"],
                                          status_key: receipt})

    def test_failed_mock_verification_cannot_create_a_block_receipt(self):
        scope = {"contact_id": "failed-contact", "rep_id": "rep", "card_ref": "card"}
        with patch.dict(os.environ, {"MOCK_VERIFICATION_RESULT": "failed"}):
            self.call("start_verification", scope, operation_id="failed-proof")
            with self.assertRaises(ValueError):
                self.call("block_card", scope, operation_id="unverified-block", verification_id="failed-proof")
            status = self.call("workflow_status", scope, verification_id="failed-proof", block_id="unverified-block")
        self.assertTrue(status["mock"])
        self.assertEqual(status["verification"]["status"], "failed")
        self.assertEqual(status["block"]["status"], "unknown")
