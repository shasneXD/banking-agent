"""Shared receipts for the fictional MCP target when Runtime scales to multiple instances."""
import hashlib
import json
import time

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError


def attributes(values):
    return {k: TypeSerializer().serialize(v) for k, v in values.items()}


class DynamoMock:
    def __init__(self, table, delay, verify, block):
        self.table = table
        self.db = boto3.client("dynamodb")
        self.delay = int(delay * 1000)
        self.outcomes = {"verify": verify, "block": block}

    def key(self, kind, scope, operation_id):
        parts = [kind, operation_id] if kind == "verify" else [kind, scope[0], scope[2]]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()

    def lookup(self, kind, scope, operation_id):
        if operation_id is None:
            return {"id": None, "status": "unknown"}
        key = self.key(kind, scope, operation_id)
        item = self.db.get_item(TableName=self.table, Key=attributes({"pk": key}), ConsistentRead=True).get("Item")
        if not item:
            return {"id": operation_id, "status": "unknown"}
        row = {k: TypeDeserializer().deserialize(v) for k, v in item.items()}
        if (row["contact"], row["rep"], row["card"], row["id"]) != (*scope, operation_id):
            raise ValueError("Workflow scope mismatch")
        now = int(time.time() * 1000)
        status = "pending" if now < row["ready"] else row["outcome"]
        if status == "authenticated" and now >= row["expires"]:
            status = "expired"
        return {"id": operation_id, "status": status}

    def submit(self, kind, scope, operation_id, verification_id=None):
        prior = self.lookup(kind, scope, operation_id)
        if prior["status"] != "unknown":
            return prior
        now = int(time.time() * 1000)
        ready = now + self.delay
        item = {"pk": self.key(kind, scope, operation_id), "id": operation_id, "contact": scope[0],
                "rep": scope[1], "card": scope[2], "outcome": self.outcomes[kind], "ready": ready,
                "expires": ready + 300_000}
        writes = [{"Put": {"TableName": self.table, "Item": attributes(item), "ConditionExpression": "attribute_not_exists(pk)"}}]
        if kind == "block":
            writes.append({"ConditionCheck": {
                "TableName": self.table, "Key": attributes({"pk": self.key("verify", scope, verification_id)}),
                "ConditionExpression": "contact = :c AND rep = :r AND card = :k AND outcome = :v AND ready <= :n AND expires > :n",
                "ExpressionAttributeValues": attributes({":c": scope[0], ":r": scope[1], ":k": scope[2],
                                                         ":v": "authenticated", ":n": now})}})
        try:
            self.db.transact_write_items(TransactItems=writes)
        except ClientError as error:
            if error.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            prior = self.lookup(kind, scope, operation_id)
            if prior["status"] == "unknown":
                raise ValueError("Verification or operation condition not met") from error
            return prior
        return self.lookup(kind, scope, operation_id)

    def status(self, scope, verification_id=None, block_id=None):
        return {"mock": True, "contact_id": scope[0], "rep_id": scope[1], "card_ref": scope[2],
                "verification": self.lookup("verify", scope, verification_id),
                "block": self.lookup("block", scope, block_id)}
