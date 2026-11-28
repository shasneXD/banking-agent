"""Fictional Salesforce/IVR and card workflows. No external calls or customer data."""
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


class MockSalesforce:
    def __init__(self, path, *, delay=2, verify="authenticated", block="confirmed", clock=time.time):
        if verify not in {"authenticated", "failed", "pending"} or block not in {"confirmed", "failed", "pending"}:
            raise ValueError("Invalid fictional workflow outcome")
        if delay < 0:
            raise ValueError("Mock delay must be nonnegative")
        self.path, self.delay, self.clock = path, delay, clock
        self.outcomes = {"verify": verify, "block": block}
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, kind TEXT, contact TEXT, rep TEXT, card TEXT,
                created REAL, outcome TEXT, ready REAL, proof TEXT)""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_block ON jobs(contact, card)
                          WHERE kind = 'block'""")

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

    def lookup(self, db, kind, scope, operation_id):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (operation_id,)).fetchone()
        if not row:
            return {"id": operation_id, "status": "unknown"}
        if (row["kind"], row["contact"], row["rep"], row["card"]) != (kind, *scope):
            raise ValueError("Workflow scope mismatch")
        status = "pending" if self.clock() < row["ready"] else row["outcome"]
        if status == "authenticated" and self.clock() >= row["ready"] + 300:
            status = "expired"
        return {"id": operation_id, "status": status}

    def submit(self, kind, scope, operation_id, verification_id=None):
        with self.transaction() as db:
            prior = self.lookup(db, kind, scope, operation_id)
            if prior["status"] != "unknown":
                return prior
            if kind == "block":
                proof = self.lookup(db, "verify", scope, verification_id)
                if proof["status"] != "authenticated":
                    raise ValueError("A current verification for this contact and card is required")
            now = self.clock()
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)",
                       (operation_id, kind, *scope, now, self.outcomes[kind], now + self.delay, verification_id))
            return self.lookup(db, kind, scope, operation_id)

    def status(self, scope, verification_id=None, block_id=None):
        with self.transaction() as db:
            return {"mock": True, "contact_id": scope[0], "rep_id": scope[1], "card_ref": scope[2],
                    "verification": self.lookup(db, "verify", scope, verification_id),
                    "block": self.lookup(db, "block", scope, block_id)}


def from_environment():
    delay = float(os.getenv("MOCK_DELAY_SECONDS", "2"))
    verify = os.getenv("MOCK_VERIFICATION_RESULT", "authenticated")
    block = os.getenv("MOCK_BLOCK_RESULT", "confirmed")
    if os.getenv("MOCK_JOBS_TABLE"):
        from .dynamo import DynamoMock
        if delay < 0 or verify not in {"authenticated", "failed", "pending"} or block not in {"confirmed", "failed", "pending"}:
            raise ValueError("Invalid mock settings")
        return DynamoMock(os.environ["MOCK_JOBS_TABLE"], delay, verify, block)
    return MockSalesforce(os.getenv("MOCK_BANK_DB", ".state/mock-bank.sqlite3"), delay=delay, verify=verify, block=block)
