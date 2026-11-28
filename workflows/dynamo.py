"""Shared receipts for the fictional MCP target when Runtime scales to multiple instances."""
import hashlib
import json
import time

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from .demo_actions import DEMO_ACTION_SUMMARIES, UNSPECIFIED_PROOF, demo_action_receipt, workflow_outcomes


def attributes(values):
    return {k: TypeSerializer().serialize(v) for k, v in values.items()}


def receipt_key(parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


class DynamoMock:
    def __init__(self, table, delay, verify, block, *, action="confirmed"):
        self.outcomes = workflow_outcomes(delay, verify, block, action)
        self.table = table
        self.db = boto3.client("dynamodb")
        self.delay = int(delay * 1000)

    def key(self, kind, scope, operation_id):
        # Mutations share the existing card-block key so old receipts keep the contact locked.
        parts = ["verify", operation_id] if kind == "verify" else ["block", scope[0], scope[2]]
        return receipt_key(parts)

    def lookup(self, kind, scope, operation_id, *, expected_proof=UNSPECIFIED_PROOF):
        if operation_id is None:
            return {"id": None, "status": "unknown"}
        key = self.key(kind, scope, operation_id)
        item = self.db.get_item(TableName=self.table, Key=attributes({"pk": key}), ConsistentRead=True).get("Item")
        if not item:
            return {"id": operation_id, "status": "unknown"}
        row = {k: TypeDeserializer().deserialize(v) for k, v in item.items()}
        if (row["contact"], row["rep"], row["card"], row["id"]) != (*scope, operation_id):
            raise ValueError("Workflow scope mismatch")
        if kind != "verify" and row.get("action", "block") != kind:
            raise ValueError("Workflow action mismatch")
        if expected_proof is not UNSPECIFIED_PROOF and row.get("proof") != expected_proof:
            raise ValueError("Verification receipt mismatch")
        now = int(time.time() * 1000)
        status = "pending" if now < row["ready"] else row["outcome"]
        if status == "authenticated" and now >= row["expires"]:
            status = "expired"
        return {"id": operation_id, "status": status}

    def submit(self, kind, scope, operation_id, verification_id=None):
        is_demo_action = kind in DEMO_ACTION_SUMMARIES
        expected_proof = verification_id if is_demo_action else UNSPECIFIED_PROOF
        prior = self.lookup(kind, scope, operation_id, expected_proof=expected_proof)
        if prior["status"] != "unknown":
            return demo_action_receipt(kind, prior) if is_demo_action else prior
        now = int(time.time() * 1000)
        ready = now + self.delay
        item = {"pk": self.key(kind, scope, operation_id), "id": operation_id, "contact": scope[0],
                "rep": scope[1], "card": scope[2], "outcome": self.outcomes[kind], "ready": ready,
                "expires": ready + 300_000}
        if is_demo_action:
            item["proof"] = verification_id
            item["action"] = kind
        writes = [{"Put": {"TableName": self.table, "Item": attributes(item), "ConditionExpression": "attribute_not_exists(pk)"}}]
        if is_demo_action:
            writes.append({"Put": {
                "TableName": self.table,
                "Item": attributes({"pk": receipt_key(["demo-action-operation", operation_id])}),
                "ConditionExpression": "attribute_not_exists(pk)",
            }})
        if kind != "verify":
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
            prior = self.lookup(kind, scope, operation_id, expected_proof=expected_proof)
            if prior["status"] == "unknown":
                raise ValueError("Verification or operation condition not met") from error
        else:
            prior = self.lookup(kind, scope, operation_id)
        return demo_action_receipt(kind, prior) if is_demo_action else prior

    def status(self, scope, verification_id=None, block_id=None):
        return {"mock": True, "contact_id": scope[0], "rep_id": scope[1], "card_ref": scope[2],
                "verification": self.lookup("verify", scope, verification_id),
                "block": self.lookup("block", scope, block_id)}

    def action_status(self, action, scope, verification_id=None, operation_id=None):
        expected_proof = verification_id if verification_id is not None else UNSPECIFIED_PROOF
        result = self.lookup(action, scope, operation_id, expected_proof=expected_proof)
        return {"mock": True, "contact_id": scope[0], "rep_id": scope[1], "card_ref": scope[2],
                "verification": self.lookup("verify", scope, verification_id),
                "action": demo_action_receipt(action, result)}
