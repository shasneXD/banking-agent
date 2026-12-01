"""Dispatch authorized demo operations and reconcile correlated workflow receipts."""

import asyncio
import logging
import time
from dataclasses import dataclass

from starlette.concurrency import run_in_threadpool

from .diagnostics import trace_stage


LOG = logging.getLogger(__name__)
MUTATION_TOOLS = {
    "BLOCK_CARD": "block_card",
    "BLOCK_ACCOUNT": "apply_demo_action",
    "CHANGE_PHONE": "apply_demo_action",
    "CHANGE_EMAIL": "apply_demo_action",
}
VERIFICATION_STATUSES = {"pending", "authenticated", "failed", "expired"}
MUTATION_STATUSES = {"pending", "confirmed", "failed"}


@dataclass(frozen=True)
class WorkflowSnapshot:
    verification: str = "not_started"
    action_status: str = "not_started"
    summary: str | None = None


def _correlated_status(record, operation_id, valid_statuses):
    if record["id"] != operation_id:
        raise ValueError("Unexpected operation ID")
    status = record["status"]
    if status != "unknown" and status not in valid_statuses:
        raise ValueError("Unexpected workflow status")
    return status


async def workflow_snapshot(tools, scope, action, verification_id, operation_id):
    args = dict(zip(("contact_id", "rep_id", "card_ref"), scope))
    if action and action != "BLOCK_CARD":
        result = await tools.call("demo_workflow_status", {
            **args, "action": action, "verification_id": verification_id, "operation_id": operation_id,
        })
        result_key = "action"
    else:
        result = await tools.call("workflow_status", {
            **args, "verification_id": verification_id, "block_id": operation_id,
        })
        result_key = "block"
    if result.get("mock") is not True or any(result[key] != value for key, value in args.items()):
        raise ValueError("Unexpected workflow identity")
    verification = (_correlated_status(result["verification"], verification_id, VERIFICATION_STATUSES)
                    if verification_id else "not_started")
    if not operation_id:
        return WorkflowSnapshot(verification)
    operation = result[result_key]
    if result_key == "action" and operation["action"] != action:
        raise ValueError("Unexpected workflow action")
    status = _correlated_status(operation, operation_id, MUTATION_STATUSES)
    summary = operation.get("summary") if result_key == "action" and status == "confirmed" else None
    if summary is not None and not isinstance(summary, str):
        raise ValueError("Unexpected workflow summary")
    return WorkflowSnapshot(verification, status, summary)


class OutboxWorker:
    def __init__(self, ledger, tools, *, assignment=None, authorize_dispatch=None,
                 clock=None, escalate_after=60, reconcile_for=600):
        self.ledger = ledger
        self.tools = tools
        self.assignment = assignment
        self.authorize_dispatch = authorize_dispatch
        self.clock = clock or time.time
        self.clock_override = clock
        self.escalate_after = escalate_after
        self.reconcile_for = reconcile_for

    def _lease_time(self):
        return self.clock_override() if self.clock_override else None

    async def _snapshot(self, job):
        if job.kind == "START_IVR":
            return await workflow_snapshot(self.tools, job.scope, None, job.operation_id, None)
        return await workflow_snapshot(self.tools, job.scope, job.kind, job.verification_id, job.operation_id)

    async def _finish(self, job, status, *, summary=None):
        now = self.clock()
        delay = 30 if status == "review_required" else min(15, 2 ** min(job.attempts, 4))
        due = None if status == "review_required" and now - job.created_at >= self.reconcile_for else now + delay
        applied = await run_in_threadpool(self.ledger.finish_outbox, job, status=status,
                                          available_at=due, summary=summary, now=self._lease_time())
        if applied and status == "review_required" and job.status != status:
            LOG.warning("Workflow operation requires review. Operation %s", job.operation_id)

    async def _reconcile(self, job, snapshot):
        verification_job = job.kind == "START_IVR"
        status = snapshot.verification if verification_job else snapshot.action_status
        if status in {"authenticated", "expired", "confirmed", "failed"}:
            await self._finish(job, status, summary=snapshot.summary)
        elif (job.status == "review_required" or self.clock() - job.created_at >= self.escalate_after
              or (status == "unknown" and not verification_job and snapshot.verification in {"expired", "failed"})):
            await self._finish(job, "review_required")
        elif status == "pending" or job.status == "pending":
            # Once the authority has shown a receipt, its subsequent absence cannot permit redelivery.
            await self._finish(job, "pending")
        else:
            await self._finish(job, "unknown")

    async def _deliver(self, job):
        verification_job = job.kind == "START_IVR"
        try:
            before = await self._snapshot(job)
        except Exception as error:
            await self._unavailable(job, error)
            return None
        status = before.verification if verification_job else before.action_status
        if status != "unknown":
            await self._reconcile(job, before)
            return before
        if self.clock() - job.created_at >= self.escalate_after:
            await self._finish(job, "review_required")
            return before
        if not verification_job and before.verification != "authenticated":
            expired = before.verification in {"failed", "expired"}
            await self._finish(job, "review_required" if expired else "queued")
            return before
        try:
            if self.assignment:
                await run_in_threadpool(self.assignment, *job.scope[:2])
            if self.authorize_dispatch and not await run_in_threadpool(self.authorize_dispatch, job):
                await self._finish(job, "review_required")
                return before
        except PermissionError:
            await self._finish(job, "review_required")
            return None
        except Exception as error:
            await self._unavailable(job, error)
            return None
        if not await run_in_threadpool(self.ledger.begin_outbox_dispatch, job, now=self._lease_time()):
            return None
        tool = "start_verification" if verification_job else MUTATION_TOOLS[job.kind]
        args = dict(zip(("contact_id", "rep_id", "card_ref"), job.scope))
        args["operation_id"] = job.operation_id
        if not verification_job:
            args["verification_id"] = job.verification_id
        if tool == "apply_demo_action":
            args["action"] = job.kind
        try:
            with trace_stage("workflow_dispatch", tool=tool, action=job.kind) as details:
                await self.tools.call(tool, args)
                details["status"] = "returned"
        except Exception:
            LOG.warning("Workflow submission outcome unknown. Operation %s", job.operation_id)
        return await self._check(job, dispatched=True)

    async def _check(self, job, *, dispatched=False):
        try:
            snapshot = await self._snapshot(job)
        except Exception as error:
            await self._unavailable(job, error, dispatched=dispatched)
            return None
        await self._reconcile(job, snapshot)
        return snapshot

    async def _unavailable(self, job, error, *, dispatched=False):
        LOG.warning("Workflow reconciliation unavailable (%s). Operation %s", type(error).__name__, job.operation_id)
        status = "checking" if dispatched or job.status == "unknown" else job.status
        if self.clock() - job.created_at >= self.escalate_after:
            status = "review_required"
        await self._finish(job, status)

    async def process(self, operation_id=None):
        job = await run_in_threadpool(self.ledger.claim_outbox, self._lease_time(), 60, operation_id=operation_id)
        if job is None:
            return False, None
        snapshot = await self._deliver(job) if job.status == "queued" else await self._check(job)
        return True, snapshot

    async def run(self):
        while True:
            try:
                worked, _ = await self.process()
            except Exception as error:
                LOG.warning("Outbox worker unavailable (%s)", type(error).__name__)
                worked = False
            if not worked:
                await asyncio.sleep(0.5)
