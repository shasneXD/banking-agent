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
