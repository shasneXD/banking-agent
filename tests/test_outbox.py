import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from support.outbox import OutboxWorker
from support.state import Ledger


class OutboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.db"
        self.ledger = Ledger(self.path)
        self.scope = ("contact", "representative", "card")
        self.now = 1000
        self.verification = "unknown"
        self.receipts = {}
        self.drop_before_receipt = False
        self.drop_after_receipt = False
        self.tools = AsyncMock()
        self.tools.call.side_effect = self.workflow

    async def workflow(self, tool, args):
        if tool == "workflow_status":
            proof = args["verification_id"]
            operation = args["block_id"]
            return {"mock": True, **{field: args[field] for field in ("contact_id", "rep_id", "card_ref")},
                    "verification": {"id": proof, "status": self.verification},
                    "block": {"id": operation, "status": self.receipts.get(operation, "unknown")}}
        if tool == "start_verification":
            self.verification = "authenticated"
            return {"id": args["operation_id"], "status": self.verification}
        if tool != "block_card":
            self.fail(f"Unexpected tool: {tool}")
        if self.drop_before_receipt:
            raise TimeoutError("Mock delivery failed before acceptance")
        operation = args["operation_id"]
        self.receipts[operation] = "confirmed"
        if self.drop_after_receipt:
            raise TimeoutError("Mock response lost after acceptance")
        return {"id": operation, "status": "confirmed"}

    def worker(self, *, restart=False):
        ledger = Ledger(self.path) if restart else self.ledger
        return OutboxWorker(ledger, self.tools, clock=lambda: self.now)

    def reserve(self, kind, *, retry=False):
        return self.ledger.reserve(self.scope, self.ledger.read(self.scope), kind, retry, now=self.now)

    def mutation_ids(self):
        return [call.args[1]["operation_id"] for call in self.tools.call.await_args_list if call.args[0] == "block_card"]

    async def verify_contact(self):
        operation = self.reserve("START_IVR")
        await self.worker().process(operation)
        self.assertEqual(self.ledger.outbox(operation).status, "authenticated")
        return operation

    def test_outbox_failure_rolls_back_the_reservation(self):
        with self.ledger.transaction() as db:
            db.execute("""CREATE TRIGGER stop_outbox BEFORE INSERT ON workflow_outbox
                          BEGIN SELECT RAISE(ABORT, 'test write failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.reserve("START_IVR")
        self.assertEqual(self.ledger.read(self.scope), (None, None, None))
        self.assertIsNone(self.ledger.claim_outbox(self.now, 60))

    def test_reopened_ledger_rejects_a_different_workflow_authority(self):
        self.ledger.bind_authority("original-gateway")
        Ledger(self.path).bind_authority("original-gateway")
        with self.assertRaisesRegex(ValueError, "different workflow authority"):
            Ledger(self.path).bind_authority("loopback")

    async def test_worker_recovers_committed_job_with_no_original_request(self):
        proof = await self.verify_contact()
        operation = self.reserve("BLOCK_CARD")
        self.assertEqual(self.ledger.outbox(operation).verification_id, proof)
        self.drop_after_receipt = True
        worked, _ = await self.worker(restart=True).process()
        self.assertTrue(worked)
        self.assertEqual(self.ledger.block_result(operation), ("confirmed", None))
        self.assertEqual(self.mutation_ids(), [operation])
        self.assertFalse((await self.worker(restart=True).process())[0])

    async def test_unknown_expired_proof_escalates_and_late_receipt_resolves(self):
        await self.verify_contact()
        operation = self.reserve("BLOCK_CARD")
        self.drop_before_receipt = True
        await self.worker().process(operation)
        self.assertEqual(self.ledger.outbox(operation).status, "unknown")

        self.now += 5
        self.verification = "expired"
        await self.worker(restart=True).process()
        self.assertEqual(self.ledger.outbox(operation).status, "review_required")
        self.assertIsNone(self.reserve("BLOCK_CARD", retry=True))
        self.assertIsNone(self.reserve("BLOCK_CARD"))
        self.assertIsNone(self.reserve("START_IVR"))
        self.assertEqual(self.mutation_ids(), [operation])

        self.receipts[operation] = "confirmed"
        self.now += 31
        await self.worker(restart=True).process()
        self.assertEqual(self.ledger.block_result(operation), ("confirmed", None))
        self.assertEqual(self.mutation_ids(), [operation])

    async def test_redelivery_checks_authority_and_never_allocates_a_new_id(self):
        await self.verify_contact()
        operation = self.reserve("BLOCK_CARD")
        self.drop_before_receipt = True
        await self.worker().process(operation)
        self.assertEqual(self.reserve("BLOCK_CARD", retry=True), operation)
        self.assertIsNone(self.reserve("BLOCK_CARD", retry=True))
        self.drop_before_receipt = False
        await self.worker().process(operation)
        self.assertEqual(self.mutation_ids(), [operation, operation])
        self.assertEqual(self.ledger.outbox(operation).status, "confirmed")

    async def test_expired_lease_cannot_send_after_dispatch_started(self):
        await self.verify_contact()
        operation = self.reserve("BLOCK_CARD")
        claim = self.ledger.claim_outbox(self.now, 10, operation)
        self.assertTrue(self.ledger.begin_outbox_dispatch(claim, now=self.now))
        self.assertFalse((await self.worker().process(operation))[0])
        self.now += 11
        await self.worker(restart=True).process(operation)
        self.assertEqual(self.ledger.outbox(operation).status, "unknown")
        self.assertFalse(self.ledger.finish_outbox(claim, status="confirmed", available_at=self.now, now=self.now))
        self.assertEqual(self.mutation_ids(), [])

    async def test_stale_queue_escalates_without_delivery_or_permanent_cloud_polling(self):
        await self.verify_contact()
        operation = self.reserve("BLOCK_CARD")
        self.now += 601
        await self.worker(restart=True).process(operation)
        held = self.ledger.outbox(operation)
        self.assertEqual(held.status, "review_required")
        self.assertIsNone(held.available_at)
        self.assertFalse((await self.worker().process())[0])
        self.assertEqual(self.mutation_ids(), [])


if __name__ == "__main__":
    unittest.main()
