import concurrent.futures
from contextlib import closing
from importlib import import_module
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import jwt
from botocore.credentials import Credentials
from fastapi.testclient import TestClient

from support.app import create_app, ISSUER, AUDIENCE
from support.connect import Connect
from support.knowledge import BedrockGuidance, local_guidance
from support.procedures import PROCEDURES, load_policy_metadata
from support.state import Ledger
from workflows.mock_salesforce import MockSalesforce


class LocalTools:
    def __init__(self, bank):
        self.bank = bank
        self.drop = None
        self.scope_override = False
        self.action_override = None

    async def call(self, tool, arguments):
        args = arguments.copy()
        scope = tuple(args.pop(k) for k in ("contact_id", "rep_id", "card_ref"))
        if tool in {"workflow_status", "demo_workflow_status"}:
            if tool == "demo_workflow_status":
                result = self.bank.action_status(args.pop("action"), scope, **args)
                if self.action_override:
                    result["action"]["action"] = self.action_override
            else:
                result = self.bank.status(scope, **args)
            if self.scope_override:
                result["contact_id"] = "other"
            return result
        if self.drop == "before":
            raise TimeoutError()
        if tool == "apply_demo_action":
            kind = args.pop("action")
        else:
            kind = {"start_verification": "verify", "block_card": "block"}[tool]
        result = self.bank.submit(kind, scope, **args)
        if self.drop == "after":
            raise TimeoutError()
        return result


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        environment = patch.dict("os.environ", {"GATEWAY_URL": "", "SUPPORT_KNOWLEDGE_MODE": "local",
                                                "WORKFLOW_GATEWAY_MODE": "legacy"})
        environment.start()
        self.addCleanup(environment.stop)
        self.now = 1_000
        self.bank = MockSalesforce(self.path/"bank.db", delay=1, clock=lambda: self.now)
        self.tools = LocalTools(self.bank)
        self.key = "synthetic-integration-test-secret-00000"
        self.client = TestClient(create_app(mode="demo", db=self.path/"support.db", key=self.key, tools=self.tools,
                                            recommend=local_guidance))
        self.credentials = self.client.post("/api/demo/contact").json()
        self.client.headers["Authorization"] = "Bearer " + self.credentials["token"]

    def state(self):
        return self.client.get("/api/contact").json()

    def start_simulated(self, transcript):
        response = self.client.post("/api/demo/contact", json={"contact_id": str(uuid4()), "transcript": transcript})
        self.assertEqual(response.status_code, 200)
        self.client.headers["Authorization"] = "Bearer " + response.json()["token"]
        return response.json()

    def act(self, name, confirm=False, state=None, **changes):
        state = state or self.state()
        payload = {"action": name, "confirmed": confirm,
                   **{key: state[key] for key in ("contact_id", "card_ref", "verification_id")}}
        confirmation_id = (state.get("procedure") or {}).get("confirmation_id")
        if confirm and name != "START_IVR" and confirmation_id:
            payload["confirmation_id"] = confirmation_id
        payload.update(changes)
        return self.client.post("/api/contact/actions", json=payload)

    def verify(self):
        pending = self.act("START_IVR")
        self.assertEqual(pending.status_code, 202)
        self.assertIsNone(pending.json()["next_step"])
        self.now += 2
        self.assertEqual(self.state()["verification"], "authenticated")

    def assert_next_step(self, state, action):
        step = state["next_step"]
        self.assertIsNotNone(step)
        self.assertEqual(step["action"], action)
        self.assertEqual(step["source"], "Approved policy")
        self.assertEqual(step["policy_uri"], f"policies/{PROCEDURES[action].policy_filename}")

    def test_demo_trace_correlates_requests_without_including_payloads(self):
        with patch.dict("os.environ", {"SUPPORT_DEBUG_TRACE": "0"}):
            disabled = TestClient(create_app(mode="demo", db=self.path / "quiet.db", tools=self.tools))
            self.assertFalse(disabled.get("/api/config").json()["debug_tracing"])
            self.assertNotIn("x-demo-trace", disabled.post("/api/demo/contact").headers)

        with patch.dict("os.environ", {"SUPPORT_DEBUG_TRACE": "1"}):
            self.client = TestClient(create_app(mode="demo", db=self.path / "debug.db", tools=self.tools))
        self.assertTrue(self.client.get("/api/config").json()["debug_tracing"])
        transcript = "My debit card was stolen during the confidential sample trip."
        contact_id = str(uuid4())
        logged_ids = set()

        def read_trace(response, expected_status):
            self.assertEqual(response.status_code, expected_status)
            request_id = response.headers["x-request-id"]
            self.assertNotIn(request_id, logged_ids)
            logged_ids.add(request_id)
            trace = response.headers["x-demo-trace"]
            self.assertNotIn("confidential sample trip", trace)
            self.assertNotIn("training-card-0142", trace)
            return {step["stage"]: step for step in json.loads(trace)}

        with self.assertLogs("uvicorn.error.request_trace", level="INFO") as capture:
            started = self.client.post("/api/demo/contact", json={"contact_id": contact_id, "transcript": transcript})
            start_trace = read_trace(started, 200)
            self.assertEqual(start_trace["contact_ledger"]["status"], "created")
            self.assertEqual(start_trace["local_policy"]["policy"], "lost-debit-card.md")
            token = started.json()["token"]
            self.client.headers["Authorization"] = f"Bearer {token}"

            early = read_trace(self.act("BLOCK_CARD", True), 409)
            self.assertEqual(early["action_gate"]["error"], "ActionUnavailable")
            self.assertNotIn("workflow_dispatch", early)
            verifying = read_trace(self.act("START_IVR"), 202)
            self.assertEqual(verifying["workflow_dispatch"]["tool"], "start_verification")
            self.now += 2
            verified = read_trace(self.client.get("/api/contact"), 200)
            self.assertEqual(verified["workflow_result"]["verification"], "authenticated")
            self.assertEqual(verified["verified_policy_step"]["status"], "returned")

            self.assertEqual(read_trace(self.act("BLOCK_CARD"), 422)["action_gate"]["error"], "ConfirmationRequired")
            submitted = read_trace(self.act("BLOCK_CARD", True), 202)
            self.assertEqual(submitted["workflow_dispatch"]["tool"], "block_card")
            self.now += 2
            settled = read_trace(self.client.get("/api/contact"), 200)
            self.assertEqual(settled["workflow_result"]["workflow_status"], "confirmed")

        log_text = "\n".join(capture.output)
        for request_id in logged_ids:
            self.assertIn(request_id, log_text)
        self.assertIn(contact_id, log_text)
        for secret in (token, transcript, "training-card-0142"):
            self.assertNotIn(secret, log_text)

    def make_live_app(self, advisor, *, path=None):
        with patch.dict("os.environ", {"SUPPORT_KNOWLEDGE_MODE": "bedrock"}):
            self.client = TestClient(create_app(
                mode="demo", db=path or self.path/f"{uuid4()}.db", key=self.key, tools=self.tools, recommend=advisor,
            ))

    def stub_live_evaluation(self, *procedures, suggestion=None):
        evidence = {
            procedure.action: {
                "uri": f"s3://fictional-approved/training/{procedure.policy_filename}",
                "procedure_metadata": load_policy_metadata(procedure).model_dump(),
                "policy_next_step": None,
            }
            for procedure in procedures
        }
        advisor = Mock()
        advisor.policy_sources = {entry["uri"]: action for action, entry in evidence.items()}
        advisor.evaluate.return_value = {"source": "Bedrock KB · openai.gpt-oss-20b", "suggested_action": suggestion,
                                         "advice_available": True, "evidence": evidence}
        return advisor, evidence

    def test_freeform_contact_uses_one_stored_advisory_decision(self):
        from threading import Event

        procedure = PROCEDURES["CHANGE_EMAIL"]
        transcript = procedure.transcript + " I got a new inbox yesterday."
        advisor, evidence = self.stub_live_evaluation(procedure, suggestion=procedure.action)
        advisory_started, retry_complete = Event(), Event()

        def paused_evaluation(_):
            advisory_started.set()
            if not retry_complete.wait(timeout=5):
                raise AssertionError("Duplicate requests did not finish during inference")
            return advisor.evaluate.return_value

        advisor.evaluate.side_effect = paused_evaluation
        path = self.path/"resolved.db"
        self.make_live_app(advisor, path=path)
        payload = {"contact_id": str(uuid4()), "transcript": transcript}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            first = executor.submit(self.client.post, "/api/demo/contact", json=payload)
            try:
                self.assertTrue(advisory_started.wait(timeout=5))
                duplicates = list(executor.map(lambda _: self.client.post("/api/demo/contact", json=payload), range(2)))
            finally:
                retry_complete.set()
            responses = [first.result(), *duplicates]
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409, 409])
        contact = next(response.json() for response in responses if response.status_code == 200)
        self.client.headers["Authorization"] = "Bearer " + contact["token"]
        guidance = self.client.get("/api/contact/guidance").json()["guidance"]
        self.assertEqual(guidance["sources"], [evidence[procedure.action]["uri"]])
        self.assertEqual(guidance["model_suggestion"]["action"], procedure.action)
        self.assertEqual(self.state()["procedure"]["action"], procedure.action)
        self.assertEqual(self.act(procedure.action, True).status_code, 409)
        self.verify()
        self.assertEqual(self.state()["allowed_actions"], [procedure.action])
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
        advisor.evaluate.assert_called_once_with(transcript)
        advisor.assert_not_called()

        another_advisor, _ = self.stub_live_evaluation(procedure)
        another_advisor.evaluate.side_effect = AssertionError("Inference should not rerun")
        self.make_live_app(another_advisor, path=path)
        self.client.headers["Authorization"] = "Bearer " + contact["token"]
        self.assertEqual(self.client.get("/api/contact/guidance").json()["guidance"], guidance)
        self.assertEqual(self.state()["allowed_actions"], [procedure.action])
        another_advisor.evaluate.assert_not_called()

    def test_local_workflow_uses_canonical_policy_without_an_advisory_call(self):
        advisor = Mock(side_effect=AssertionError("The local workflow should not call an advisor"))
        with patch.dict("os.environ", {"SUPPORT_KNOWLEDGE_MODE": "local"}):
            self.client = TestClient(create_app(mode="demo", db=self.path/"local-policy.db", key=self.key,
                                                tools=self.tools, recommend=advisor))
        procedure = PROCEDURES["BLOCK_CARD"]
        self.start_simulated(procedure.transcript)
        guidance = self.client.get("/api/contact/guidance").json()["guidance"]
        self.assertEqual(guidance["text"], local_guidance(procedure.transcript)["text"])
        self.assertNotIn("model_suggestion", guidance)
        self.assertEqual(self.state()["allowed_actions"], ["START_IVR"])
        advisor.assert_not_called()
        advisor.evaluate.assert_not_called()

    def test_live_missing_evidence_wrong_citation_and_retrieval_errors_fail_closed(self):
        procedure = PROCEDURES["BLOCK_CARD"]
        advisor, evidence = self.stub_live_evaluation(procedure, suggestion=procedure.action)
        self.make_live_app(advisor)
        entry = evidence[procedure.action]
        for invalid in (
            {},
            {"CHANGE_EMAIL": entry},
            {procedure.action: {**entry, "uri": "s3://unapproved/training/lost-debit-card.md"}},
            {procedure.action: {**entry, "uri": "s3://fictional-approved/other/lost-debit-card.md"}},
        ):
            with self.subTest(evidence=invalid):
                advisor.evaluate.return_value = {**advisor.evaluate.return_value, "evidence": invalid}
                self.start_simulated(procedure.transcript)
                self.assertIsNone(self.client.get("/api/contact/guidance").json()["guidance"])
                state = self.state()
                self.assertIsNone(state["procedure"])
                self.assertEqual(state["allowed_actions"], [])
                self.assertEqual(self.act("START_IVR", state=state).status_code, 409)
        advisor.evaluate.side_effect = TimeoutError()
        self.start_simulated(procedure.transcript)
        self.assertEqual(self.client.get("/api/contact/guidance").status_code, 503)
        self.assertEqual(self.state()["allowed_actions"], [])

    def test_live_policy_text_and_next_step_come_from_the_canonical_copy(self):
        from support.knowledge import mock_next_step

        procedure = PROCEDURES["BLOCK_CARD"]
        advisor, evidence = self.stub_live_evaluation(procedure, suggestion=procedure.action)
        evidence[procedure.action]["policy_next_step"] = "Unapproved text from the retrieved step."
        advisor.evaluate.return_value["text"] = "Unapproved model advice."
        uri = evidence[procedure.action]["uri"]
        path = self.path/"live-guidance.db"
        self.make_live_app(advisor, path=path)
        contact = self.start_simulated(procedure.transcript)
        guidance = self.client.get("/api/contact/guidance").json()["guidance"]
        self.assertEqual(guidance, {
            "procedure_action": procedure.action, "source": "Approved policy", "sources": [uri],
            "text": local_guidance(procedure.transcript)["text"],
            "model_suggestion": {"action": procedure.action,
                                 "label": load_policy_metadata(procedure).button_label, "source": "Bedrock"},
        })
        self.assertTrue(Ledger(path).demo_contact(contact["contact_id"]).guidance["live_policy"])
        self.assertIsNone(self.state()["next_step"])
        self.verify()
        step = {**mock_next_step(procedure), "source": "Approved policy", "policy_uri": uri}
        self.assertEqual(self.state()["next_step"], step)
        self.assertEqual(self.state()["next_step"], step)
        self.assertIsNone(self.act(procedure.action, True).json()["next_step"])
        advisor.evaluate.assert_called_once_with(procedure.transcript)
        advisor.next_step.assert_not_called()

    def test_valid_bedrock_suggestion_cannot_choose_or_unlock_the_workflow(self):
        card, email = (PROCEDURES[action] for action in ("BLOCK_CARD", "CHANGE_EMAIL"))
        advisor, evidence = self.stub_live_evaluation(card, email, suggestion=email.action)
        self.make_live_app(advisor)
        self.start_simulated(card.transcript)
        guidance = self.client.get("/api/contact/guidance").json()["guidance"]
        self.assertEqual(guidance["procedure_action"], card.action)
        self.assertEqual(guidance["sources"], [evidence[card.action]["uri"]])
        self.assertEqual(guidance["model_suggestion"],
                         {"action": email.action, "label": load_policy_metadata(email).button_label, "source": "Bedrock"})
        self.assertEqual(self.state()["procedure"]["action"], card.action)
        self.verify()
        self.assertEqual(self.state()["allowed_actions"], [card.action])
        self.assertEqual(self.act(email.action, True).status_code, 409)

        for transcript in ("Please block my debit card and change my email address.",
                           "Please don't block my debit card."):
            with self.subTest(transcript=transcript), patch.object(self.tools, "call", wraps=self.tools.call) as calls:
                self.start_simulated(transcript)
                guidance = self.client.get("/api/contact/guidance").json()["guidance"]
                self.assertIn("Manual review", guidance["text"])
                self.assertNotIn("procedure_action", guidance)
                self.assertEqual(guidance["model_suggestion"]["action"], email.action)
                state = self.state()
                self.assertIsNone(state["procedure"])
                self.assertEqual(state["allowed_actions"], [])
                self.assertEqual(self.act("START_IVR", state=state).status_code, 409)
                self.assertEqual(self.act(email.action, True, state=state).status_code, 409)
                calls.assert_not_awaited()

    def make_live_metadata_app(self, procedure, metadata, *, extra_hits=(), model_error=None):
        kb, model = Mock(), Mock()
        prefix = "s3://fictional-approved/training/"
        uri = prefix + procedure.policy_filename
        hit = {
            "location": {"type": "S3", "s3Location": {"uri": uri}},
            "content": {"type": "TEXT", "text": (
                "Verify the caller first.\n\n## After verification\n\nUnapproved retrieved step."
            )},
        }
        if metadata is not None:
            hit["metadata"] = metadata
        kb.retrieve.return_value = {
            "retrievalResults": [hit, *(dict(hit, metadata=attributes) for attributes in extra_hits)],
        }
        card = procedure.action == "BLOCK_CARD"
        tool = {"name": "block_card" if card else "apply_demo_action", "toolUseId": "proposal",
                "input": {} if card else {"action": procedure.action}}
        model.converse.return_value = {
            "stopReason": "tool_use",
            "output": {"message": {"content": [{"text": "Unapproved model wording."}, {"toolUse": tool}]}},
        }
        model.converse.side_effect = model_error
        guide = BedrockGuidance(kb, model, "ABCDE01234", policy_prefix=prefix)
        self.make_live_app(guide)
        self.start_simulated(procedure.transcript)
        kb.retrieve.assert_called_once()
        model.converse.assert_called_once()
        return uri

    def test_live_model_failure_keeps_controls_when_policy_evidence_is_approved(self):
        procedure = PROCEDURES["BLOCK_CARD"]
        uri = self.make_live_metadata_app(procedure, load_policy_metadata(procedure).model_dump(),
                                          model_error=TimeoutError("Advisory inference is unavailable"))
        guidance = self.client.get("/api/contact/guidance").json()["guidance"]
        self.assertEqual(guidance["sources"], [uri])
        self.assertEqual(guidance["source"], "Approved policy")
        self.assertNotIn("model_suggestion", guidance)
        self.assertEqual(self.state()["allowed_actions"], ["START_IVR"])
        self.verify()
        self.assertEqual(self.state()["allowed_actions"], [procedure.action])
        self.assertEqual(self.act(procedure.action, True).status_code, 202)

    def test_live_metadata_matches_canonical_approval_for_all_four_workflows(self):
        for action in ("BLOCK_CARD", "BLOCK_ACCOUNT", "CHANGE_PHONE", "CHANGE_EMAIL"):
            procedure = PROCEDURES[action]
            metadata = load_policy_metadata(procedure)
            with self.subTest(action=action), patch.object(self.tools, "call", wraps=self.tools.call) as calls:
                uri = self.make_live_metadata_app(procedure, metadata.model_dump())
                state = self.state()
                self.assertEqual(state["procedure"], procedure.public(metadata))
                guidance = self.client.get("/api/contact/guidance").json()["guidance"]
                self.assertEqual(guidance["sources"], [uri])
                self.assertEqual(guidance["source"], "Approved policy")
                self.assertEqual(guidance["model_suggestion"]["action"], action)
                self.assertNotIn("Unapproved model wording.", guidance["text"])
                self.assertEqual(self.act(action, True, state=state).status_code, 409)
                self.verify()
                state = self.state()
                self.assertEqual(state["next_step"]["policy_uri"], uri)
                self.assertNotIn("Unapproved retrieved step.", state["next_step"]["text"])
                wrong_action = "BLOCK_ACCOUNT" if action == "BLOCK_CARD" else "BLOCK_CARD"
                self.assertEqual(self.act(wrong_action, True, state=state).status_code, 409)
                self.assertEqual(self.act(action, True, state=state, verification_id="another-proof").status_code, 409)
                self.assertEqual(self.act(action, True, state=state, contact_id="another-contact").status_code, 403)
                self.assertEqual(self.act(action, state=state).status_code, 422)
                self.assertFalse(any(call.args[0] in {"block_card", "apply_demo_action"} for call in calls.await_args_list))
                self.assertEqual(self.act(action, True, state=state).status_code, 202)
                self.now += 2
                self.assertEqual(self.state()["action_status"]["status"], "confirmed")
                mutations = [call.args for call in calls.await_args_list
                             if call.args[0] in {"block_card", "apply_demo_action"}]
                self.assertEqual(len(mutations), 1)
                tool, payload = mutations[0]
                self.assertEqual(tool, "block_card" if action == "BLOCK_CARD" else "apply_demo_action")
                self.assertEqual(payload.get("action", "BLOCK_CARD"), action)
                self.assertEqual(payload["verification_id"], state["verification_id"])

    def test_live_missing_invalid_and_changed_metadata_disable_workflow_controls(self):
        procedure = PROCEDURES["BLOCK_CARD"]
        valid = load_policy_metadata(procedure).model_dump()
        for invalid, extras in (
            (None, ()), ({**valid, "button_label": 123}, ()),
            ({**valid, "action_id": "TRANSFER_FUNDS"}, ()),
            ({**valid, "action_id": "CHANGE_EMAIL"}, ()),
            ({**valid, "confirmation_text": "Unapproved consent copy"}, ()),
            (valid, ({**valid, "confirmation_text": "Conflicting copy"},)),
        ):
            with self.subTest(invalid=invalid, extras=extras), patch.object(self.tools, "call", wraps=self.tools.call) as calls:
                self.make_live_metadata_app(procedure, invalid, extra_hits=extras)
                guidance = self.client.get("/api/contact/guidance").json()["guidance"]
                self.assertIn("Manual review", guidance["text"])
                self.assertEqual(guidance["sources"], [])
                self.assertEqual(guidance["model_suggestion"]["label"], valid["button_label"])
                state = self.state()
                self.assertIsNone(state["procedure"])
                self.assertEqual(state["allowed_actions"], [])
                self.assertEqual(self.act("START_IVR", state=state).status_code, 409)
                self.assertEqual(self.act("BLOCK_CARD", True, state=state).status_code, 409)
                calls.assert_not_awaited()

    def test_live_mode_does_not_reuse_old_recommendations_with_unproven_origin(self):
        procedure = PROCEDURES["BLOCK_CARD"]
        advisor, evidence = self.stub_live_evaluation(procedure)
        current_uri = evidence[procedure.action]["uri"]
        for source, uri, labelled_live in (
            ("Approved policy", "policies/lost-debit-card.md", False),
            ("Bedrock KB · Nova Lite", "s3://fixture/old/lost-debit-card.md", True),
            ("Bedrock KB · openai.gpt-oss-20b", current_uri, True),
        ):
            with self.subTest(source=source):
                contact_id = str(uuid4())
                path = self.path/f"{contact_id}.db"
                ledger = Ledger(path)
                self.assertTrue(ledger.start_demo_contact(contact_id, procedure.transcript))
                ledger.save_demo_guidance(contact_id, previous="resolving", resolution="ready", guidance={
                    "procedure_action": procedure.action, "text": "Verify the caller.", "source": source, "sources": [uri],
                    "live_policy": labelled_live, "procedure_metadata": load_policy_metadata(procedure).model_dump(),
                })
                self.make_live_app(advisor, path=path)
                claims = jwt.decode(self.credentials["token"], self.key, algorithms=["HS256"], audience=AUDIENCE)
                claims["contact_id"] = contact_id
                self.client.headers["Authorization"] = "Bearer " + jwt.encode(claims, self.key, algorithm="HS256")
                self.assertEqual(self.client.get("/api/contact/guidance").status_code, 503)
                state = self.state()
                self.assertEqual(state["allowed_actions"], [])
                self.assertIsNone(state["procedure"])
                self.assertIsNone(state["next_step"])
        advisor.evaluate.assert_not_called()
        advisor.assert_not_called()

    def test_happy_path_and_confirmation(self):
        self.assertIsNone(self.state()["next_step"])
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
        self.verify()
        self.assert_next_step(self.state(), "BLOCK_CARD")
        self.assertEqual(self.act("BLOCK_CARD").status_code, 422)
        pending = self.act("BLOCK_CARD", True).json()
        self.assertEqual(pending["block"], "pending")
        self.assertIsNone(pending["next_step"])
        self.now += 2
        state = self.state()
        self.assertEqual(state["block"], "confirmed")
        self.assertEqual(state["action_status"]["receipt_id"], state["block_id"])
        self.assertIsNone(state["next_step"])
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)

    def test_cancel_and_block_requests_use_the_same_card_workflow(self):
        for transcript in ("I want to cancel my credit card", "Please block my credit card."):
            with self.subTest(transcript=transcript):
                self.start_simulated(transcript)
                guidance = self.client.get("/api/contact/guidance").json()["guidance"]
                self.assertEqual(guidance["procedure_action"], "BLOCK_CARD")
                self.assertIn(f"policies/{PROCEDURES['BLOCK_CARD'].policy_filename}", guidance["sources"])
                self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
                self.verify()
                verified = self.state()
                self.assertEqual(verified["allowed_actions"], ["BLOCK_CARD"])
                self.assert_next_step(verified, "BLOCK_CARD")
                self.assertEqual(self.act("CANCEL_CREDIT_CARD", True, state=verified).status_code, 403)
                self.assertEqual(self.act("BLOCK_CARD", state=verified).status_code, 422)
                self.assertEqual(self.act("BLOCK_CARD", True, state=verified).json()["block"], "pending")
                self.now += 2
                state = self.state()
                self.assertEqual(state["block"], "confirmed")
                with self.bank.transaction() as db:
                    job = db.execute("SELECT kind, contact, proof FROM jobs WHERE id=?", (state["block_id"],)).fetchone()
                self.assertIsNotNone(job)
                self.assertEqual(tuple(job), ("block", state["contact_id"], verified["verification_id"]))

    def test_historical_cancellation_contact_and_receipt_are_read_only(self):
        self.verify()
        verified = self.state()
        contact_id = verified["contact_id"]
        retired = PROCEDURES["CANCEL_CREDIT_CARD"]
        old_guidance = {"procedure_action": retired.action, "sources": [f"policies/{retired.policy_filename}"],
                        "source": "Mocked policy", "text": "Verify the caller before permanent credit card cancellation."}
        path = self.path/"support.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE demo_contacts SET guidance=? WHERE contact=?", (json.dumps(old_guidance), contact_id))
            db.commit()
        claims = jwt.decode(self.credentials["token"], self.key, algorithms=["HS256"], audience=AUDIENCE)
        claims["permissions"].append(retired.action)
        self.client.headers["Authorization"] = "Bearer " + jwt.encode(claims, self.key, algorithm="HS256")
        response = self.client.get("/api/contact/guidance")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(old_guidance["text"], response.text)
        state = self.state()
        self.assertIsNone(state["procedure"])
        self.assertEqual(state["allowed_actions"], [])
        self.assertEqual(self.act(retired.action, True, state=state).status_code, 403)
        self.assertEqual(self.act("BLOCK_CARD", True, state=state).status_code, 409)

        ledger = Ledger(path)
        scope = (contact_id, claims["sub"], verified["card_ref"])
        operation_id = ledger.reserve(scope, ledger.read(scope), retired.action)
        self.bank.submit(retired.action, scope, operation_id, verified["verification_id"])
        self.assertEqual(self.state()["action_status"]["status"], "pending")
        self.now += 2
        terminal = self.state()
        self.assertEqual(terminal["procedure"]["action"], retired.action)
        self.assertEqual(terminal["action_status"]["receipt_id"], operation_id)
        self.assertEqual(terminal["action_status"]["status"], "confirmed")
        self.assertEqual(terminal["allowed_actions"], [])
        self.assertIsNone(terminal["block_id"])

    def test_new_actions_follow_transcript_scope_and_return_correlated_receipts(self):
        scenarios = self.client.get("/api/config").json()["demo_scenarios"]
        selectable = {action: procedure for action, procedure in PROCEDURES.items() if procedure.selectable}
        self.assertEqual({scenario["action"] for scenario in scenarios}, set(selectable))
        for procedure in (procedure for action, procedure in selectable.items() if action != "BLOCK_CARD"):
            action = procedure.action
            with self.subTest(action=action):
                self.start_simulated(procedure.transcript)
                initial = self.state()
                self.assertEqual(initial["procedure"], procedure.public(load_policy_metadata(procedure)))
                self.assertIsNone(initial["next_step"])
                self.assertEqual(self.act(action, True).status_code, 409)
                self.verify()
                verified = self.state()
                self.assertEqual(verified["allowed_actions"], [action])
                self.assert_next_step(verified, action)
                self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
                self.assertEqual(self.act(action, True, verification_id="other-proof").status_code, 409)
                self.assertEqual(self.act(action).status_code, 422)
                pending = self.act(action, True).json()
                self.assertEqual(pending["action_status"], {
                    "status": "pending", "receipt_id": None, "summary": None,
                })
                self.assertIsNone(pending["next_step"])
                self.now += 2
                state = self.state()
                self.assertIsNone(state["next_step"])
                result = state["action_status"]
                self.assertEqual(result["status"], "confirmed")
                self.assertTrue(result["receipt_id"])
                self.assertTrue(result["summary"])
                if procedure.preview:
                    self.assertIn(procedure.preview, result["summary"])
                with self.bank.transaction() as db:
                    job = db.execute("SELECT kind, contact, card, proof FROM jobs WHERE id=?",
                                     (result["receipt_id"],)).fetchone()
                self.assertIsNotNone(job)
                self.assertEqual(tuple(job), (action, state["contact_id"], state["card_ref"], verified["verification_id"]))
                self.assertEqual(state["block"], "not_started")
                self.assertIsNone(state["block_id"])
                self.assertEqual(self.act(action, True).status_code, 409)

    def test_unmatched_and_ambiguous_contacts_do_not_authorize_actions(self):
        ambiguous = "Please block my debit card and update the email address on my account."
        for transcript in ("Please tell me last month's balance.", ambiguous):
            with self.subTest(transcript=transcript):
                self.start_simulated(transcript)
                state = self.state()
                self.assertIsNone(state["procedure"])
                self.assertIsNone(state["action_status"])
                self.assertIsNone(state["next_step"])
                self.assertEqual(state["allowed_actions"], [])
                self.assertEqual(self.act("START_IVR").status_code, 409)
                self.assertEqual(self.act("CHANGE_EMAIL", True).status_code, 409)

    def test_mismatched_action_receipt_is_never_confirmed(self):
        self.start_simulated(PROCEDURES["CHANGE_PHONE"].transcript)
        self.verify()
        self.assertEqual(self.act("CHANGE_PHONE", True).status_code, 202)
        self.now += 2
        self.tools.action_override = "CHANGE_EMAIL"
        view = self.state()
        self.assertFalse(view["workflow_reachable"])
        self.assertEqual(view["action_status"], {"status": "pending", "receipt_id": None, "summary": None})
        self.assertEqual(view["allowed_actions"], [])
        self.tools.action_override = None
        confirmed = self.state()["action_status"]
        self.assertEqual(confirmed["status"], "confirmed")
        self.tools.scope_override = True
        self.assertEqual(self.state()["action_status"], confirmed)

    def test_new_action_delivery_retry_keeps_the_operation_id(self):
        self.start_simulated(PROCEDURES["CHANGE_EMAIL"].transcript)
        self.verify()
        self.tools.drop = "before"
        state = self.act("CHANGE_EMAIL", True).json()
        self.assertEqual(state["retry_delivery"], ["CHANGE_EMAIL"])
        self.assertEqual(state["action_status"]["status"], "pending")
        self.assertIsNone(state["next_step"])
        with closing(sqlite3.connect(self.path/"support.db")) as db:
            operation_id, action = db.execute("SELECT block, action_kind FROM requests").fetchone()
        self.assertEqual(action, "CHANGE_EMAIL")
        self.tools.drop = None
        self.assertEqual(self.act("CHANGE_EMAIL", True, state=state).status_code, 202)
        self.now += 2
        self.assertEqual(self.state()["action_status"]["receipt_id"], operation_id)

    def test_gateway_preserves_card_only_dispatch(self):
        with patch.dict("os.environ", {"GATEWAY_URL": "https://gateway.example.invalid/mcp"}):
            api = TestClient(create_app(mode="demo", db=self.path/"gateway.db", key=self.key,
                                        tools=self.tools, recommend=local_guidance))
            config = api.get("/api/config").json()
            self.assertEqual(config["workflow_transport"], "gateway")
            self.assertEqual([scenario["action"] for scenario in config["demo_scenarios"]], ["BLOCK_CARD"])
            contact = api.post("/api/demo/contact", json={"contact_id": str(uuid4()),
                               "transcript": PROCEDURES["CHANGE_PHONE"].transcript}).json()
            api.headers["Authorization"] = "Bearer " + contact["token"]
            state = api.get("/api/contact").json()
            self.assertIsNone(state["procedure"])
            self.assertEqual(state["allowed_actions"], [])

    def test_banking_gateway_sends_all_workflows_to_native_lambda_through_signed_mcp(self):
        lambda_target = import_module("lambda.banking_workflows.lambda_function")
        target = lambda_target.TARGET_NAME
        tool_names = {"start_verification", "block_card", "workflow_status", "apply_demo_action",
                      "demo_workflow_status"}
        called = set()
        sessions = {}

        async def gateway(request):
            self.assertEqual(str(request.url), "https://gateway.example.invalid/mcp")
            self.assertIn("/ap-southeast-2/bedrock-agentcore/aws4_request", request.headers["Authorization"])
            self.assertEqual(request.headers["X-Amz-Security-Token"], "synthetic-session-token")
            if request.method == "GET":
                return httpx.Response(405)
            if request.method == "DELETE":
                return httpx.Response(204)
            self.assertEqual(request.method, "POST")
            envelope = json.loads(request.content)
            method = envelope["method"]
            headers = {}
            if method == "initialize":
                version = envelope["params"]["protocolVersion"]
                session_id = str(uuid4())
                sessions[session_id] = version
                headers["Mcp-Session-Id"] = session_id
                result = {"protocolVersion": version, "capabilities": {"tools": {}},
                          "serverInfo": {"name": target, "version": "test"}}
            else:
                version = sessions[request.headers["Mcp-Session-Id"]]
                self.assertEqual(request.headers["MCP-Protocol-Version"], version)
                if method == "notifications/initialized":
                    return httpx.Response(202)
                if method == "tools/list":
                    result = {"tools": [{"name": f"{target}___{name}", "inputSchema": {"type": "object"}}
                                        for name in sorted(tool_names)]}
                else:
                    self.assertEqual(method, "tools/call")
                    name = envelope["params"]["name"]
                    prefix, tool = name.split("___", maxsplit=1)
                    self.assertEqual(prefix, target)
                    self.assertIn(tool, tool_names)
                    called.add(name)
                    arguments = envelope["params"]["arguments"]
                    self.assertNotIn(None, arguments.values())
                    invocation = Mock(client_context=Mock(custom={"bedrockAgentCoreToolName": name}))
                    data = lambda_target.lambda_handler(arguments, invocation)
                    result = {"content": [{"type": "text", "text": json.dumps(data)}]}
            return httpx.Response(200, headers=headers, json={"jsonrpc": "2.0", "id": envelope["id"], "result": result})

        transport = httpx.MockTransport(gateway)
        async_client = httpx.AsyncClient
        session = Mock(get_credentials=Mock(return_value=Credentials("synthetic-access", "synthetic-secret",
                                                                    "synthetic-session-token")))
        config = {"GATEWAY_URL": "https://gateway.example.invalid/mcp", "WORKFLOW_TARGET": target,
                  "WORKFLOW_GATEWAY_MODE": "banking", "AWS_REGION": "ap-southeast-2",
                  "AWS_PROFILE": "unrelated-model-profile", "WORKFLOW_GATEWAY_AWS_PROFILE": "banking-profile"}
        with (patch.dict("os.environ", config), patch("boto3.Session", return_value=session) as boto_session,
              patch.object(lambda_target, "_bank", return_value=self.bank),
              patch("support.gateway.httpx.AsyncClient",
                    side_effect=lambda **kwargs: async_client(transport=transport, **kwargs))):
            self.client = TestClient(create_app(mode="demo", db=self.path/"hosted.db", key=self.key,
                                                recommend=local_guidance))
            boto_session.assert_called_once_with(region_name="ap-southeast-2", profile_name="banking-profile")
            api_config = self.client.get("/api/config").json()
            self.assertEqual(api_config["workflow_transport"], "gateway")
            procedures = {action: procedure for action, procedure in PROCEDURES.items() if procedure.selectable}
            self.assertEqual({item["action"] for item in api_config["demo_scenarios"]}, set(procedures))
            for action, procedure in procedures.items():
                with self.subTest(action=action):
                    self.start_simulated(procedure.transcript)
                    self.assertEqual(self.act(action, True).status_code, 409)
                    self.verify()
                    self.assertEqual(self.state()["allowed_actions"], [action])
                    self.assertEqual(self.act(action).status_code, 422)
                    pending = self.act(action, True)
                    self.assertEqual(pending.status_code, 202)
                    self.assertEqual(pending.json()["action_status"]["status"], "pending")
                    self.now += 2
                    result = self.state()["action_status"]
                    self.assertEqual(result["status"], "confirmed")
                    self.assertTrue(result["receipt_id"])
                    self.assertEqual(self.act(action, True).status_code, 409)
            self.bank.outcomes["verify"] = "failed"
            self.start_simulated(procedures["BLOCK_CARD"].transcript)
            self.assertEqual(self.act("START_IVR").status_code, 202)
            self.now += 2
            failed = self.state()
            self.assertEqual(failed["verification"], "failed")
            self.assertEqual(failed["allowed_actions"], ["START_IVR"])
            self.assertEqual(self.act("BLOCK_CARD", True, state=failed).status_code, 409)
            self.assertEqual(called, {f"{target}___{tool}" for tool in tool_names})

    def test_legacy_receipt_keeps_its_card_action_after_migration(self):
        path = self.path/"legacy.db"
        contact_id = str(uuid4())
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""CREATE TABLE requests (contact TEXT, rep TEXT, card TEXT, verification TEXT, block TEXT,
                                PRIMARY KEY(contact,rep,card));
                                CREATE TABLE block_results (operation_id TEXT PRIMARY KEY, status TEXT NOT NULL);
                                CREATE TABLE demo_contacts (contact TEXT PRIMARY KEY, transcript TEXT NOT NULL);""")
            db.execute("INSERT INTO requests VALUES (?,?,?,?,?)",
                       (contact_id, "training-rep", "training-card-0142", "old-proof", "old-block"))
            db.execute("INSERT INTO block_results VALUES (?,?)", ("old-block", "confirmed"))
            db.execute("INSERT INTO demo_contacts VALUES (?,?)", (contact_id, PROCEDURES["BLOCK_ACCOUNT"].transcript))
            db.commit()
        advisor = Mock(side_effect=RuntimeError("a legacy contact should not call Bedrock"))
        with patch.dict("os.environ", {"SUPPORT_KNOWLEDGE_MODE": "bedrock"}):
            self.client = TestClient(create_app(mode="demo", db=path, key=self.key, tools=self.tools, recommend=advisor))
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 3600, "sub": "training-rep",
                  "contact_id": contact_id, "card_ref": "training-card-0142",
                  "permissions": ["START_IVR", "BLOCK_CARD", "BLOCK_ACCOUNT"]}
        self.client.headers["Authorization"] = "Bearer " + jwt.encode(claims, self.key, algorithm="HS256")
        state = self.state()
        self.assertEqual(state["procedure"]["action"], "BLOCK_CARD")
        self.assertEqual(state["action_status"], {"status": "confirmed", "receipt_id": "old-block", "summary": None})
        self.assertEqual(state["block_id"], "old-block")
        self.assertEqual(state["allowed_actions"], [])
        self.assertEqual(self.act("BLOCK_ACCOUNT", True, state=state).status_code, 409)
        with patch("support.app.local_guidance") as local_policy:
            self.assertEqual(self.client.get("/api/contact/guidance").status_code, 503)
            local_policy.assert_not_called()
        advisor.assert_not_called()
        advisor.next_step.assert_not_called()
        local = TestClient(create_app(mode="demo", db=path, key=self.key, tools=self.tools, recommend=local_guidance))
        local.headers.update({"Authorization": self.client.headers["Authorization"]})
        self.assertEqual(local.get("/api/contact/guidance").json()["guidance"]["source"], "Approved policy")

    def test_scope_and_input(self):
        self.assertEqual(self.act("START_IVR", card_ref="other").status_code, 403)
        self.assertEqual(self.act("START_IVR", contact_id="other").status_code, 403)
        self.assertEqual(self.act("START_IVR", authenticated=True).status_code, 422)
        self.assertEqual(self.act("START_IVR", verification_id="foreign-proof").status_code, 409)
        self.assertEqual(self.client.get("/api/contact", headers={"Authorization": "Bearer invalid"}).status_code, 401)

    def test_expiry(self):
        self.verify()
        old = self.state()
        self.assert_next_step(old, "BLOCK_CARD")
        self.now += 301
        expired = self.state()
        self.assertEqual(expired["verification"], "expired")
        self.assertIsNone(expired["next_step"])
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
        self.act("START_IVR")
        self.assertNotEqual(self.state()["verification_id"], old["verification_id"])

    def test_failed_verification_and_block(self):
        self.bank.outcomes["verify"] = "failed"
        self.act("START_IVR")
        self.now += 2
        failed = self.state()
        self.assertEqual(failed["verification"], "failed")
        self.assertIsNone(failed["next_step"])
        self.assertNotIn("BLOCK_CARD", failed["allowed_actions"])
        self.bank.outcomes.update(verify="authenticated", block="failed")
        self.verify()
        self.act("BLOCK_CARD", True)
        self.now += 2
        failed_block = self.state()
        self.assertEqual(failed_block["block"], "failed")
        self.assertIsNone(failed_block["next_step"])

    def test_unknown_delivery_keeps_id_on_retry(self):
        self.tools.drop = "before"
        first = self.act("START_IVR").json()
        self.assertEqual(first["verification"], "pending")
        self.assertEqual(first["retry_delivery"], ["START_IVR"])
        self.tools.drop = None
        self.assertEqual(self.act("START_IVR").json()["verification_id"], first["verification_id"])

    def test_timeout_after_commit_reconciles(self):
        self.verify()
        self.tools.drop = "after"
        self.assertEqual(self.act("BLOCK_CARD", True).json()["block"], "pending")
        self.now += 2
        self.assertEqual(self.state()["block"], "confirmed")

    def test_unknown_delivery_with_expired_verification_requires_review(self):
        self.verify()
        self.tools.drop = "before"
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 202)
        self.now += 301
        review = self.state()
        self.assertEqual(review["verification"], "expired")
        self.assertEqual(review["action_status"]["status"], "review_required")
        self.assertIsNotNone(review["action_status"]["operation_id"])
        self.assertIsNone(review["action_status"]["receipt_id"])
        self.assertEqual(review["retry_delivery"], [])
        self.assertEqual(review["allowed_actions"], [])
        self.assertEqual(self.act("BLOCK_CARD", True, state=review).status_code, 409)
        self.assertEqual(self.act("START_IVR", state=review).status_code, 409)

    def test_transcript_is_redacted_before_storage_and_live_adapter_requests(self):
        policy = "s3://fictional/policy/lost-debit-card.md"
        kb, runtime = Mock(), Mock()
        kb.retrieve.return_value = {"retrievalResults": [{
            "location": {"type": "S3", "s3Location": {"uri": policy}},
            "content": {"text": "Verify the caller before blocking the card."},
        }]}
        runtime.converse.return_value = {"stopReason": "tool_use", "output": {"message": {"content": [
            {"text": "Verify the caller first."},
            {"toolUse": {"name": "block_card", "toolUseId": "advice", "input": {}}},
        ]}}}
        recommender = BedrockGuidance(kb, runtime, "ABCDE01234", policy_prefix="s3://fictional/policy/")
        db = self.path / "privacy.db"
        with patch.dict("os.environ", {"SUPPORT_KNOWLEDGE_MODE": "bedrock"}):
            self.client = TestClient(create_app(mode="demo", db=db, key=self.key, tools=self.tools,
                                                recommend=recommender))
        secrets = ("4111 1111 1111 1111", "903", "123456", "a fictional secret phrase", "person@example.com")
        transcript = ("My debit card was stolen. Please block it.\n"
                      f"Card number: {secrets[0]}; CVV: {secrets[1]}; OTP: {secrets[2]}; "
                      f"Password: {secrets[3]}; Email: {secrets[4]}")
        contact = self.start_simulated(transcript)
        saved = Ledger(db).demo_contact(contact["contact_id"]).transcript
        query = kb.retrieve.call_args.kwargs["retrievalQuery"]["text"]
        prompt = json.loads(runtime.converse.call_args.kwargs["messages"][0]["content"][0]["text"])
        self.assertEqual(contact["transcript"], saved)
        self.assertEqual(self.state()["transcript"], saved)
        self.assertEqual(query, saved)
        self.assertEqual(prompt["transcript"], saved)
        self.assertIn("My debit card was stolen. Please block it.", saved)
        self.assertIn("[redacted]", saved)
        for secret in secrets:
            self.assertNotIn(secret, saved)

        invalid = self.client.post("/api/demo/contact", json={"contact_id": str(uuid4()),
                                   "transcript": f"Password: {secrets[3]} " + "x" * 4000})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn(secrets[3], invalid.text)
        kb.retrieve.assert_called_once()
        runtime.converse.assert_called_once()

    def test_concurrent_confirmations_create_one_block(self):
        self.verify()
        state = self.state()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            codes = list(executor.map(lambda _: self.act("BLOCK_CARD", True, state).status_code, range(4)))
        self.assertIn(202, codes)
        self.assertTrue(set(codes) <= {202, 409})
        with self.bank.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs WHERE kind='block'").fetchone()[0], 1)

    def test_final_block_survives_an_outage(self):
        self.verify()
        self.act("BLOCK_CARD", True)
        self.now += 2
        self.assertEqual(self.state()["block"], "confirmed")
        self.tools.scope_override = True
        self.assertEqual(self.state()["block"], "confirmed")
        self.assertEqual(self.state()["allowed_actions"], [])

    def test_reject_mismatched_mock_receipt(self):
        self.verify()
        self.tools.scope_override = True
        state = self.state()
        self.assertFalse(state["workflow_reachable"])
        self.assertEqual(state["allowed_actions"], [])
        self.assertIsNone(state["next_step"])

    def test_isolate_calls(self):
        self.verify()
        first = self.state()
        self.assert_next_step(first, "BLOCK_CARD")
        token = self.client.post("/api/demo/contact").json()["token"]
        self.client.headers["Authorization"] = "Bearer " + token
        second = self.state()
        self.assertEqual(second["verification"], "not_started")
        self.assertIsNone(second["next_step"])
        self.assertEqual(self.act("BLOCK_CARD", True, state=second, verification_id=first["verification_id"]).status_code, 409)

    def test_simulated_contact_binds_browser_id_and_transcript(self):
        contact_id = str(uuid4())
        transcript = "I misplaced my card on the bus."
        payload = {"contact_id": contact_id, "transcript": f" {transcript} "}
        invalid_id = "79cc1ac0-8de3-11ef-8a4a-325096b39f47"
        for invalid in ({"contact_id": invalid_id}, {"transcript": " "}, {"transcript": "x" * 4001}):
            with self.subTest(invalid=list(invalid)):
                response = self.client.post("/api/demo/contact", json={**payload, **invalid})
                self.assertEqual(response.status_code, 422)

        response = self.client.post("/api/demo/contact", json=payload)
        self.assertEqual(response.status_code, 200)
        contact = response.json()
        self.assertEqual(contact["contact_id"], contact_id)
        self.assertEqual(contact["transcript"], transcript)
        claims = jwt.decode(contact["token"], self.key, algorithms=["HS256"], issuer=ISSUER, audience=AUDIENCE)
        self.assertEqual(claims["contact_id"], contact_id)
        guidance = self.client.get("/api/contact/guidance", headers={"Authorization": "Bearer " + contact["token"]})
        self.assertEqual(guidance.json()["contact_id"], contact_id)
        self.assertEqual(guidance.json()["guidance"]["source"], "Approved policy")

    def test_duplicate_simulated_id_cannot_replace_another_contacts_transcript(self):
        first_id, second_id = str(uuid4()), str(uuid4())
        lost = "My debit card is missing."
        unrelated = "How do I update my mailing address?"
        first = self.client.post("/api/demo/contact", json={"contact_id": first_id, "transcript": lost}).json()
        second = self.client.post("/api/demo/contact", json={"contact_id": second_id, "transcript": unrelated}).json()
        second_headers = {"Authorization": "Bearer " + second["token"]}
        duplicate = self.client.post("/api/demo/contact", headers=second_headers,
                                     json={"contact_id": first_id, "transcript": unrelated})
        self.assertEqual(duplicate.status_code, 409)
        self.assertNotIn("token", duplicate.json())

        first_guidance = self.client.get("/api/contact/guidance", headers={"Authorization": "Bearer " + first["token"]})
        self.assertEqual(first_guidance.json()["guidance"]["source"], "Approved policy")
        second_guidance = self.client.get(f"/api/contact/guidance?contact_id={first_id}", headers=second_headers)
        self.assertEqual(second_guidance.json(), {"contact_id": second_id, "guidance": None})

    def test_recheck_permissions(self):
        self.verify()
        claims = jwt.decode(self.credentials["token"], self.key, algorithms=["HS256"], audience=AUDIENCE)
        claims["permissions"] = ["START_IVR"]
        self.client.headers["Authorization"] = "Bearer " + jwt.encode(claims, self.key, algorithm="HS256")
        state = self.state()
        self.assertEqual(state["verification"], "authenticated")
        self.assertIsNone(state["next_step"])
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 403)

    def test_missing_approved_step_keeps_mutation_ineligible(self):
        self.verify()
        verified = self.state()
        with patch("support.app.mock_next_step", side_effect=FileNotFoundError()):
            state = self.state()
            self.assertIsNone(state["next_step"])
            self.assertEqual(state["allowed_actions"], [])
            self.assertNotIn("confirmation_id", state["procedure"])
            self.assertEqual(self.act("BLOCK_CARD", True, state=verified).status_code, 409)

    def test_confirmation_must_match_contact_proof_and_current_policy_copy(self):
        self.assertNotIn("confirmation_id", self.state()["procedure"])
        self.verify()
        state = self.state()
        self.assertEqual(self.act("BLOCK_CARD", True, state=state, confirmation_id=None).status_code, 409)
        self.assertEqual(self.act("BLOCK_CARD", True, state=state, confirmation_id="0" * 64).status_code, 409)
        changed_step = {**state["next_step"], "text": "Confirm the fictional card and the scope of the block."}
        with patch("support.app.mock_next_step", return_value=changed_step):
            self.assertNotEqual(state["procedure"]["confirmation_id"], self.state()["procedure"]["confirmation_id"])
            self.assertEqual(self.act("BLOCK_CARD", True, state=state).status_code, 409)

        self.start_simulated("Please block my debit card.")
        self.verify()
        self.assertEqual(self.act("BLOCK_CARD", True,
                                  confirmation_id=state["procedure"]["confirmation_id"]).status_code, 409)
        with self.bank.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs WHERE kind='block'").fetchone()[0], 0)

    def test_worker_does_not_send_if_approved_copy_changes_after_reservation(self):
        self.verify()
        state = self.state()
        changed_step = {**state["next_step"], "text": "Changed instruction after the rep confirmed."}
        with patch("support.app.mock_next_step", side_effect=[state["next_step"], changed_step]):
            accepted = self.act("BLOCK_CARD", True, state=state)
        self.assertEqual(accepted.status_code, 202)
        result = accepted.json()["action_status"]
        self.assertEqual(result["status"], "review_required")
        queued = Ledger(self.path / "support.db").outbox(result["operation_id"])
        self.assertIsNotNone(queued.approval_fingerprint)
        self.assertEqual(queued.status, "review_required")
        with self.bank.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs WHERE kind='block'").fetchone()[0], 0)

    def test_live_mode_checks_connect_assignment_even_on_click(self):
        class Assignment:
            active = True
            def assignment(self, contact, rep):
                if not self.active:
                    raise PermissionError()
                return "session"
            def guidance(self, session):
                raise AssertionError("The contact screen must not depend on assistant prose")
        server = Assignment()
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", {"POLICY_S3_PREFIX": "s3://fictional/policy/",
                                                                          "WORKFLOW_GATEWAY_MODE": "banking"}):
            api = TestClient(create_app(mode="connect", db=d+"/ledger", key=self.key, tools=self.tools, connect=server))
            self.assertIn(api.post("/api/demo/contact").status_code, (404, 405))
            now = int(time.time())
            claims = dict(iss=ISSUER,aud=AUDIENCE,sub="rep",contact_id="id",card_ref="card",
                          permissions=["START_IVR", "BLOCK_CARD", "CHANGE_EMAIL"],iat=now,exp=now+60)
            api.headers["Authorization"] = "Bearer " + jwt.encode(claims,self.key,algorithm="HS256")
            start = {"action": "START_IVR", "contact_id": "id", "card_ref": "card"}
            self.assertIsNone(api.get("/api/contact/guidance").json()["guidance"])
            self.assertEqual(api.get("/api/contact").json()["allowed_actions"], [])
            self.assertEqual(api.post("/api/contact/actions", json=start).status_code, 409)
            claims["policy_action"] = "BLOCK_CARD"
            api.headers["Authorization"] = "Bearer " + jwt.encode(claims,self.key,algorithm="HS256")
            self.assertEqual(api.get("/api/contact/guidance").json()["guidance"]["source"], "Approved policy")
            self.assertEqual(api.post("/api/contact/actions", json=start).status_code, 202)
            self.now += 2
            state = api.get("/api/contact").json()
            self.assertEqual(state["verification"], "authenticated")
            self.assertEqual(state["allowed_actions"], ["BLOCK_CARD"])
            self.assertIsNone(state["next_step"])
            email = {**start, "action": "CHANGE_EMAIL", "verification_id": state["verification_id"], "confirmed": True}
            self.assertEqual(api.post("/api/contact/actions", json=email).status_code, 403)
            server.active = False
            self.assertEqual(api.post("/api/contact/actions", json=start).status_code, 403)


class GuidanceTests(unittest.TestCase):
    def test_signed_contact_session_and_citations(self):
        from unittest.mock import Mock
        service = Connect()
        service.connect = Mock()
        service.connect.describe_contact.return_value = {"Contact":{"Id":"call","AgentInfo":{"Id":"rep","ConnectedToAgentTimestamp":1},
                                                                   "WisdomInfo":{"SessionArn":"arn:aws:wisdom:region:account:session/assistant/session"}}}
        service.assistant = Mock()
        source = "s3://fictional/policy/card.md"
        def message(role, t, text, source):
            return {"participant":role,"timestamp":t,"value":{"text":{"value":text,"citations":[{"referenceType":"BEDROCK_KB_S3","sourceURL":source}]}}}
        messages = [[message("BOT",1,"Earlier",source)], [message("BOT",2,"Verify",source),message("CUSTOMER",3,"I'm verified",source)]]
        with patch.dict("os.environ",dict(CONNECT_INSTANCE_ID="instance",CONNECT_ASSISTANT_ID="assistant",
                                          POLICY_S3_PREFIX="s3://fictional/policy/",LOST_CARD_POLICY_URI=source)):
            pages = service.assistant.get_paginator.return_value.paginate
            pages.return_value = [{"messages":page} for page in messages]
            session=service.assignment("call","rep")
            self.assertEqual(service.guidance(session)["suggested_actions"],["START_IVR"])
            self.assertEqual(service.guidance(session)["text"],"Verify")
            with self.assertRaises(PermissionError): service.assignment("call","other")
            messages[-1][0]["value"]["text"]["aiGuardrailAssessment"]={"blocked":True}
            self.assertIsNone(service.guidance(session))
