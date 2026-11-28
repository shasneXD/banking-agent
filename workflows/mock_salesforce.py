"""Fictional Salesforce/IVR and banking workflows. No external calls or customer data."""
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .demo_actions import DEMO_ACTION_SUMMARIES, UNSPECIFIED_PROOF, demo_action_receipt, workflow_outcomes


class MockSalesforce:
    def __init__(self, path, *, delay=2, verify="authenticated", block="confirmed", action="confirmed", clock=time.time):
        self.outcomes = workflow_outcomes(delay, verify, block, action)
        self.path, self.delay, self.clock = path, delay, clock
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT, contact TEXT, rep TEXT, card TEXT,
                created REAL, outcome TEXT, ready REAL, proof TEXT)""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_mutation ON jobs(contact, card)
                          WHERE kind <> 'verify'""")

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def lookup(self, db, kind, scope, operation_id, *, expected_proof=UNSPECIFIED_PROOF):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (operation_id,)).fetchone()
        if not row:
            return {"id": operation_id, "status": "unknown"}
        if (row["kind"], row["contact"], row["rep"], row["card"]) != (kind, *scope):
            raise ValueError("Workflow scope mismatch")
        if expected_proof is not UNSPECIFIED_PROOF and row["proof"] != expected_proof:
            raise ValueError("Verification receipt mismatch")
        status = "pending" if self.clock() < row["ready"] else row["outcome"]
        if status == "authenticated" and self.clock() >= row["ready"] + 300:
            status = "expired"
        return {"id": operation_id, "status": status}

    def submit(self, kind, scope, operation_id, verification_id=None):
        with self.transaction() as db:
            is_demo_action = kind in DEMO_ACTION_SUMMARIES
            expected_proof = verification_id if is_demo_action else UNSPECIFIED_PROOF
            prior = self.lookup(db, kind, scope, operation_id, expected_proof=expected_proof)
            if prior["status"] != "unknown":
                return demo_action_receipt(kind, prior) if is_demo_action else prior
            if kind != "verify":
                proof = self.lookup(db, "verify", scope, verification_id)
                if proof["status"] != "authenticated":
                    raise ValueError("A current verification for this contact and card is required")
            now = self.clock()
            try:
                db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
                           (operation_id, kind, *scope, now, self.outcomes[kind], now + self.delay, verification_id))
            except sqlite3.IntegrityError as error:
                if not is_demo_action:
                    raise
                raise ValueError("A workflow was already submitted for this contact and card") from error
            result = self.lookup(db, kind, scope, operation_id)
            return demo_action_receipt(kind, result) if is_demo_action else result

    def status(self, scope, verification_id=None, block_id=None):
        with self.transaction() as db:
            return {"mock": True, "contact_id": scope[0], "rep_id": scope[1], "card_ref": scope[2],
                    "verification": self.lookup(db, "verify", scope, verification_id),
                    "block": self.lookup(db, "block", scope, block_id)}

    def action_status(self, action, scope, verification_id=None, operation_id=None):
        expected_proof = verification_id if verification_id is not None else UNSPECIFIED_PROOF
        with self.transaction() as db:
            result = self.lookup(db, action, scope, operation_id, expected_proof=expected_proof)
            return {"mock": True, "contact_id": scope[0], "rep_id": scope[1], "card_ref": scope[2],
                    "verification": self.lookup(db, "verify", scope, verification_id),
                    "action": demo_action_receipt(action, result)}


def from_environment():
    delay = float(os.getenv("MOCK_DELAY_SECONDS", "2"))
    verify = os.getenv("MOCK_VERIFICATION_RESULT", "authenticated")
    block = os.getenv("MOCK_BLOCK_RESULT", "confirmed")
    action = os.getenv("MOCK_ACTION_RESULT", "confirmed")
    if os.getenv("MOCK_JOBS_TABLE"):
        from .dynamo import DynamoMock
        return DynamoMock(os.environ["MOCK_JOBS_TABLE"], delay, verify, block, action=action)
    return MockSalesforce(os.getenv("MOCK_BANK_DB", ".state/mock-bank.sqlite3"),
                          delay=delay, verify=verify, block=block, action=action)
