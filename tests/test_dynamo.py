import os
import unittest
from unittest.mock import patch

try:
    from moto import mock_aws
except ImportError:
    mock_aws = None


@unittest.skipIf(mock_aws is None, "install requirements-test.txt for the DynamoDB emulator")
class DynamoTests(unittest.TestCase):
    def test_shared_mock_receipt_and_scope(self):
        import boto3
        from workflows.dynamo import DynamoMock
        with patch.dict(os.environ, {"AWS_DEFAULT_REGION":"us-east-1","AWS_ACCESS_KEY_ID":"test","AWS_SECRET_ACCESS_KEY":"test"}), mock_aws():
            boto3.client("dynamodb").create_table(TableName="receipts", BillingMode="PAY_PER_REQUEST",
                AttributeDefinitions=[{"AttributeName":"pk","AttributeType":"S"}],KeySchema=[{"AttributeName":"pk","KeyType":"HASH"}])
            bank = DynamoMock("receipts", 0, "authenticated", "confirmed")
            scope = ("contact", "rep", "card")
            bank.submit("verify", scope, "op1")
            with self.assertRaises(ValueError): bank.submit("block", ("other","rep","card"), "op2", "op1")
            self.assertEqual(bank.submit("block", scope, "op2", "op1")["status"], "confirmed")
            fresh = DynamoMock("receipts", 0, "authenticated", "confirmed")
            self.assertEqual(fresh.submit("block", scope, "op2", "op1")["status"], "confirmed")
            self.assertEqual(fresh.status(scope, "op1", "op2")["verification"]["status"], "authenticated")
            with self.assertRaises(ValueError):
                fresh.submit("BLOCK_ACCOUNT", scope, "op3", "op1")

    def test_new_actions_require_correlated_proof_and_keep_receipts(self):
        import boto3
        from workflows.demo_actions import DEMO_CREDIT_CARD_REF
        from workflows.dynamo import DynamoMock

        with patch.dict(os.environ, {
            "AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
        }), mock_aws():
            boto3.client("dynamodb").create_table(
                TableName="receipts", BillingMode="PAY_PER_REQUEST",
                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            )
            bank = DynamoMock("receipts", 0, "authenticated", "confirmed")
            scope = ("contact", "rep", DEMO_CREDIT_CARD_REF)
            with self.assertRaises(ValueError):
                bank.submit("CANCEL_CREDIT_CARD", scope, "op1", "unknown")
            bank.submit("verify", scope, "proof1")
            bank.submit("verify", scope, "proof2")
            receipt = bank.submit("CANCEL_CREDIT_CARD", scope, "op1", "proof1")
            self.assertEqual(receipt["status"], "confirmed")
            self.assertEqual(receipt["action"], "CANCEL_CREDIT_CARD")
            self.assertIn(f"{DEMO_CREDIT_CARD_REF} was permanently cancelled", receipt["summary"])

            fresh = DynamoMock("receipts", 0, "authenticated", "confirmed", action="failed")
            self.assertEqual(fresh.submit("CANCEL_CREDIT_CARD", scope, "op1", "proof1"), receipt)
            with self.assertRaisesRegex(ValueError, "Verification receipt mismatch"):
                fresh.action_status("CANCEL_CREDIT_CARD", scope, "proof2", "op1")
            with self.assertRaises(ValueError):
                fresh.submit("CHANGE_PHONE", scope, "another-op", "proof1")
            with self.assertRaises(ValueError):
                fresh.submit("block", scope, "legacy-block", "proof1")
            another_scope = ("another-contact", *scope[1:])
            fresh.submit("verify", another_scope, "proof3")
            with self.assertRaises(ValueError):
                fresh.submit("CHANGE_PHONE", another_scope, "op1", "proof3")
            failed = fresh.submit("CHANGE_PHONE", another_scope, "op2", "proof3")
            self.assertEqual(failed, {"id": "op2", "status": "failed", "action": "CHANGE_PHONE"})
            self.assertEqual(fresh.action_status("CHANGE_PHONE", another_scope, "proof3", "op2")["action"], failed)
