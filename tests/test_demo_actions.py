import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from workflows.demo_actions import DEMO_ACCOUNT_REF, DEMO_CREDIT_CARD_REF, DEMO_EMAIL, DEMO_PHONE
from workflows.mock_salesforce import MockSalesforce


class DemoActionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "mock-bank.db"
        self.scope = ("contact-a", "rep-a", "mock-card-a")
        self.now = 1000

    def bank(self, **kwargs):
        return MockSalesforce(self.path, clock=lambda: self.now, **kwargs)

    def test_scope_and_idempotency_for_each_action(self):
        bank = self.bank(delay=0)
        for action, expected in {
            "BLOCK_ACCOUNT": DEMO_ACCOUNT_REF,
            "CHANGE_PHONE": DEMO_PHONE,
            "CHANGE_EMAIL": DEMO_EMAIL,
            "CANCEL_CREDIT_CARD": f"{DEMO_CREDIT_CARD_REF} was permanently cancelled",
        }.items():
            operation = f"operation-{action}"
            scope = (f"contact-{action}", *self.scope[1:])
            proof = f"proof-{action}"
            other_proof = f"other-{proof}"
            bank.submit("verify", scope, proof)
            bank.submit("verify", scope, other_proof)
            with self.subTest(action=action):
                for wrong_scope in (
                    ("other-contact", *scope[1:]),
                    (scope[0], "other-rep", scope[2]),
                    (*scope[:2], "other-card"),
                ):
                    with self.assertRaises(ValueError):
                        bank.submit(action, wrong_scope, operation, proof)
                receipt = bank.submit(action, scope, operation, proof)
                self.assertEqual(receipt["status"], "confirmed")
                self.assertEqual(receipt["action"], action)
                self.assertIn(expected, receipt["summary"])
                self.assertEqual(bank.submit(action, scope, operation, proof), receipt)
                with self.assertRaisesRegex(ValueError, "Verification receipt mismatch"):
                    bank.submit(action, scope, operation, other_proof)
                with self.assertRaisesRegex(ValueError, "Verification receipt mismatch"):
                    bank.action_status(action, scope, other_proof, operation)
                with self.assertRaisesRegex(ValueError, "already submitted"):
                    bank.submit(action, scope, f"another-{operation}", proof)
                another_action = "CHANGE_EMAIL" if action != "CHANGE_EMAIL" else "BLOCK_ACCOUNT"
                with self.assertRaisesRegex(ValueError, "already submitted"):
                    bank.submit(another_action, scope, f"different-{operation}", proof)
                with self.assertRaises(sqlite3.IntegrityError):
                    bank.submit("block", scope, f"block-{operation}", proof)
                status = bank.action_status(action, scope, proof, operation)
                self.assertEqual(status, {
                    "mock": True,
                    "contact_id": scope[0],
                    "rep_id": scope[1],
                    "card_ref": scope[2],
                    "verification": {"id": proof, "status": "authenticated"},
                    "action": receipt,
                })
                reopened_bank = self.bank(delay=0, action="failed")
                self.assertEqual(reopened_bank.action_status(action, scope, proof, operation)["action"], receipt)

    def test_failed_and_expired_verification_cannot_start_an_action(self):
        bank = self.bank(delay=0, verify="failed")
        bank.submit("verify", self.scope, "failed-proof")
        with self.assertRaisesRegex(ValueError, "current verification"):
            bank.submit("BLOCK_ACCOUNT", self.scope, "op-1", "failed-proof")

        bank = self.bank(delay=0)
        bank.submit("verify", self.scope, "expired-proof")
        self.now += 301
        with self.assertRaisesRegex(ValueError, "current verification"):
            bank.submit("CHANGE_EMAIL", self.scope, "op-2", "expired-proof")
        self.assertEqual(bank.action_status("CHANGE_EMAIL", self.scope)["action"], {
            "id": None, "status": "unknown", "action": "CHANGE_EMAIL",
        })

    def test_unconfirmed_result_does_not_expose_summary(self):
        bank = self.bank(delay=1, action="failed")
        bank.submit("verify", self.scope, "proof-a")
        self.now += 1
        receipt = bank.submit("CANCEL_CREDIT_CARD", self.scope, "op-1", "proof-a")
        self.assertEqual(receipt, {"id": "op-1", "status": "pending", "action": "CANCEL_CREDIT_CARD"})
        self.now += 1
        receipt = bank.action_status("CANCEL_CREDIT_CARD", self.scope, "proof-a", "op-1")["action"]
        self.assertEqual(receipt, {"id": "op-1", "status": "failed", "action": "CANCEL_CREDIT_CARD"})
        another_scope = ("another-contact", *self.scope[1:])
        bank.submit("verify", another_scope, "proof-b")
        self.now += 1
        self.assertEqual(bank.submit("block", another_scope, "legacy-block", "proof-b")["status"], "pending")
        self.now += 1
        self.assertEqual(bank.status(another_scope, "proof-b", "legacy-block")["block"], {
            "id": "legacy-block", "status": "confirmed",
        })

    def test_old_receipts_survive_existing_database_upgrade(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE jobs (
                id TEXT PRIMARY KEY, kind TEXT, contact TEXT, rep TEXT, card TEXT,
                created REAL, outcome TEXT, ready REAL, proof TEXT)""")
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)", (
                "proof-old", "verify", *self.scope, 999, "authenticated", 999, None,
            ))
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)", (
                "block-old", "block", *self.scope, 999, "confirmed", 999, "proof-old",
            ))

        bank = self.bank(delay=0)
        status = bank.status(self.scope, "proof-old", "block-old")
        self.assertEqual(status["verification"], {"id": "proof-old", "status": "authenticated"})
        self.assertEqual(status["block"], {"id": "block-old", "status": "confirmed"})
        with self.assertRaisesRegex(ValueError, "already submitted"):
            bank.submit("BLOCK_ACCOUNT", self.scope, "action-new", "proof-old")
