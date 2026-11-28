import concurrent.futures
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import jwt
from fastapi.testclient import TestClient

from support.app import create_app, ISSUER, AUDIENCE
from support.connect import Connect
from workflows.mock_salesforce import MockSalesforce


class LocalTools:
    def __init__(self, bank):
        self.bank = bank
        self.drop = None
        self.scope_override = False

    async def call(self, tool, arguments):
        args = arguments.copy()
        scope = tuple(args.pop(k) for k in ("contact_id", "rep_id", "card_ref"))
        if tool == "workflow_status":
            result = self.bank.status(scope, **args)
            if self.scope_override:
                result["contact_id"] = "other"
            return result
        if self.drop == "before":
            raise TimeoutError()
        result = self.bank.submit("verify" if tool == "start_verification" else "block", scope, **args)
        if self.drop == "after":
            raise TimeoutError()
        return result


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        self.now = 1_000
        self.bank = MockSalesforce(path/"bank.db", delay=1, clock=lambda: self.now)
        self.tools = LocalTools(self.bank)
        self.key = "synthetic-integration-test-secret-00000"
        self.client = TestClient(create_app(mode="demo", db=path/"support.db", key=self.key, tools=self.tools))
        self.credentials = self.client.post("/api/demo/contact").json()
        self.client.headers["Authorization"] = "Bearer " + self.credentials["token"]

    def state(self):
        return self.client.get("/api/contact").json()

    def act(self, name, confirm=False, state=None, **changes):
        state = state or self.state()
        payload = {"action": name, "confirmed": confirm,
                   **{key: state[key] for key in ("contact_id", "card_ref", "verification_id")}, **changes}
        return self.client.post("/api/contact/actions", json=payload)

    def verify(self):
        self.assertEqual(self.act("START_IVR").status_code, 202)
        self.now += 2
        self.assertEqual(self.state()["verification"], "authenticated")

    def test_happy_path_and_confirmation(self):
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
        self.verify()
        self.assertEqual(self.act("BLOCK_CARD").status_code, 422)
        self.assertEqual(self.act("BLOCK_CARD", True).json()["block"], "pending")
        self.now += 2
        self.assertEqual(self.state()["block"], "confirmed")
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)

    def test_scope_and_input(self):
        self.assertEqual(self.act("START_IVR", card_ref="other").status_code, 403)
        self.assertEqual(self.act("START_IVR", contact_id="other").status_code, 403)
        self.assertEqual(self.act("START_IVR", authenticated=True).status_code, 422)
        self.assertEqual(self.act("START_IVR", verification_id="foreign-proof").status_code, 409)
        self.assertEqual(self.client.get("/api/contact", headers={"Authorization": "Bearer invalid"}).status_code, 401)

    def test_expiry(self):
        self.verify()
        old = self.state()
        self.now += 301
        self.assertEqual(self.state()["verification"], "expired")
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 409)
        self.act("START_IVR")
        self.assertNotEqual(self.state()["verification_id"], old["verification_id"])

    def test_failed_verification_and_block(self):
        self.bank.outcomes["verify"] = "failed"
        self.act("START_IVR")
        self.now += 2
        self.assertEqual(self.state()["verification"], "failed")
        self.assertNotIn("BLOCK_CARD", self.state()["allowed_actions"])
        self.bank.outcomes.update(verify="authenticated", block="failed")
        self.verify()
        self.act("BLOCK_CARD", True)
        self.now += 2
        self.assertEqual(self.state()["block"], "failed")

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
        self.assertFalse(self.state()["workflow_reachable"])
        self.assertEqual(self.state()["allowed_actions"], [])

    def test_isolate_calls(self):
        self.verify()
        token = self.client.post("/api/demo/contact").json()["token"]
        self.client.headers["Authorization"] = "Bearer " + token
        self.assertEqual(self.state()["verification"], "not_started")

    def test_recheck_permissions(self):
        self.verify()
        claims = jwt.decode(self.credentials["token"], self.key, algorithms=["HS256"], audience=AUDIENCE)
        claims["permissions"] = ["START_IVR"]
        self.client.headers["Authorization"] = "Bearer " + jwt.encode(claims, self.key, algorithm="HS256")
        self.assertEqual(self.act("BLOCK_CARD", True).status_code, 403)

    def test_live_mode_checks_connect_assignment_even_on_click(self):
        class Assignment:
            active = True
            def assignment(self, contact, rep):
                if not self.active:
                    raise PermissionError()
                return "session"
        server = Assignment()
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", {"POLICY_S3_PREFIX":"s3://fictional/policy/"}):
            api = TestClient(create_app(mode="connect", db=d+"/ledger", key=self.key, tools=self.tools, connect=server))
            self.assertIn(api.post("/api/demo/contact").status_code, (404, 405))
            now = int(time.time())
            claims = dict(iss=ISSUER,aud=AUDIENCE,sub="rep",contact_id="id",card_ref="card",permissions=["START_IVR"],iat=now,exp=now+60)
            api.headers["Authorization"] = "Bearer " + jwt.encode(claims,self.key,algorithm="HS256")
            self.assertEqual(api.get("/api/contact").status_code, 200)
            server.active = False
            self.assertEqual(api.post("/api/contact/actions",json={"action":"START_IVR","contact_id":"id","card_ref":"card"}).status_code,403)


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
