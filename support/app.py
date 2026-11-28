import logging
import os
import secrets
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import UUID4, BaseModel, ConfigDict, StrictBool, StringConstraints

from workflows.demo_actions import RecordedDemoAction

from .connect import Connect, s3_source
from .gateway import WorkflowTools
from .knowledge import DEFAULT_TRANSCRIPT, demo_recommender, local_guidance, mock_next_step
from .procedures import PROCEDURES, Procedure, demo_scenarios
from .state import DemoContact, Ledger

LOG = logging.getLogger(__name__)
ISSUER, AUDIENCE = "banking-support-host", "banking-contact-panel"
LEGACY_PERMISSIONS = {"START_IVR", "BLOCK_CARD"}
PERMISSIONS = LEGACY_PERMISSIONS | {action for action, procedure in PROCEDURES.items() if procedure.selectable}
VERIFICATION_STATUSES = {"pending", "authenticated", "failed", "expired"}
MUTATION_STATUSES = {"pending", "confirmed", "failed"}
PUBLIC_GUIDANCE_FIELDS = {"procedure_action", "text", "sources", "source", "suggested_actions"}


@dataclass(frozen=True)
class Contact:
    scope: tuple[str, str, str]
    permissions: set
    session: str | None
    demo_contact: DemoContact | None
    procedure: Procedure | None


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["START_IVR", "BLOCK_CARD"] | RecordedDemoAction
    contact_id: str
    card_ref: str
    verification_id: str | None = None
    confirmed: StrictBool = False


class DemoContactInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_id: UUID4
    transcript: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


def workflow_status(job, operation_id, allowed):
    if job["id"] != operation_id:
        raise ValueError("Unexpected operation ID")
    status = job["status"]
    if status != "unknown" and status not in allowed:
        raise ValueError("Unexpected workflow status")
    return status


def cites_policy(uri, filename, *, live):
    if not isinstance(uri, str):
        return False
    if not live:
        return uri == f"policies/{filename}"
    return (uri.startswith("s3://") and s3_source(uri) == uri and
            urlsplit(uri).path.rsplit("/", 1)[-1] == filename)


def approved_guidance(guidance, *, live):
    if guidance is None:
        return None
    if not isinstance(guidance, dict):
        raise ValueError("Invalid recommendation")
    action = guidance.get("procedure_action")
    procedure = PROCEDURES.get(action) if isinstance(action, str) else None
    if procedure is None or not procedure.selectable:
        raise ValueError("Unsupported recommendation procedure")
    text, source, citations = (guidance.get(key) for key in ("text", "source", "sources"))
    if (not isinstance(text, str) or not text.strip() or not isinstance(source, str) or
            not source.strip() or not isinstance(citations, list) or not all(isinstance(uri, str) for uri in citations)):
        raise ValueError("Incomplete recommendation")
    if not any(cites_policy(uri, procedure.policy_filename, live=live) for uri in citations):
        raise ValueError("Recommendation does not cite its approved procedure")
    result = {"procedure_action": action, "text": text, "sources": citations, "source": source}
    if guidance.get("suggested_actions") == ["START_IVR"]:
        result["suggested_actions"] = ["START_IVR"]
    if live:
        result["live_policy"] = True
        policy_next_step = guidance.get("policy_next_step")
        if isinstance(policy_next_step, str) and policy_next_step.strip():
            result["policy_next_step"] = policy_next_step.strip()
    return result


def create_app(*, mode=None, db=None, key=None, tools=None, connect=None, recommend=None):
    mode = mode or os.getenv("SUPPORT_MODE", "demo")
    if mode not in {"demo", "connect"}:
        raise ValueError("SUPPORT_MODE must be demo or connect")
    demo = mode == "demo"
    knowledge_mode = os.getenv("SUPPORT_KNOWLEDGE_MODE", "local") if demo else "connect"
    live_knowledge = knowledge_mode == "bedrock"
    key = key or (secrets.token_urlsafe(48) if demo else os.environ["HOST_SIGNING_SECRET"])
    if len(key) < 32:
        raise ValueError("Host signing key must be at least 32 characters")
    if not demo and not os.environ["POLICY_S3_PREFIX"].startswith("s3://"):
        raise ValueError("Configure the approved S3 policy prefix including its trailing slash")
    if not demo and not os.environ["POLICY_S3_PREFIX"].endswith("/"):
        raise ValueError("Use an S3 directory prefix ending in /")
    host_origin = os.getenv("SALESFORCE_HOST_ORIGIN") if not demo else None
    if host_origin:
        parsed = urlsplit(host_origin)
        if parsed.scheme != "https" or not parsed.hostname or host_origin != "https://" + parsed.netloc or parsed.username:
            raise ValueError("SALESFORCE_HOST_ORIGIN must be an exact HTTPS origin")
    ledger = Ledger(db or os.getenv("SUPPORT_DB", ".state/support.sqlite3"))
    use_gateway = not demo or bool(os.getenv("GATEWAY_URL"))
    gateway_mode = os.getenv("WORKFLOW_GATEWAY_MODE", "legacy")
    if demo and use_gateway and gateway_mode not in {"legacy", "banking"}:
        raise ValueError("WORKFLOW_GATEWAY_MODE must be legacy or banking")
    supports_demo_actions = demo and (not use_gateway or gateway_mode == "banking")
    supported_permissions = PERMISSIONS if supports_demo_actions else LEGACY_PERMISSIONS
    tools = tools or WorkflowTools(use_gateway=use_gateway)
    connect = connect or Connect()
    if demo and recommend is None:
        recommend = demo_recommender()
    api = FastAPI(title="Banking contact assistant")

    def resolve_demo_contact(contact_id, transcript, provider, *, previous):
        resolution = "ready"
        try:
            guidance = approved_guidance(provider(transcript), live=live_knowledge)
        except Exception as exc:
            LOG.warning("Recommendation service unavailable (%s)", type(exc).__name__)
            resolution, guidance = "error", None
        return ledger.save_demo_guidance(contact_id, previous=previous, resolution=resolution, guidance=guidance)

    async def verified_demo_guidance(ctx, verification_id):
        if not live_knowledge:
            return mock_next_step(ctx.procedure)
        saved = ctx.demo_contact.guidance
        filename = ctx.procedure.policy_filename
        policy_next_step = saved.get("policy_next_step")
        if (not isinstance(policy_next_step, str) or not policy_next_step.strip() or
                not any(cites_policy(uri, filename, live=True) for uri in saved["sources"])):
            return None
        provider = getattr(recommend, "next_step", None)
        if not callable(provider):
            return None
        action = ctx.procedure.action
        claimed, cached = ledger.claim_demo_next_step(ctx.scope, verification_id, action)
        if not claimed:
            return cached
        step = await run_in_threadpool(provider, ctx.procedure, policy_next_step=policy_next_step)
        if step is not None:
            text, source, uri = (step.get(key) for key in ("text", "source", "policy_uri"))
            if (step.get("action") != action or not isinstance(text, str) or not text.strip() or
                    not isinstance(source, str) or not source.strip() or uri not in saved["sources"] or
                    not cites_policy(uri, filename, live=True)):
                raise ValueError("Next step does not match the approved procedure")
            step = {"action": action, "text": text, "source": source, "policy_uri": uri}
        ledger.save_demo_next_step(ctx.scope, verification_id, action, step)
        return step

    @api.middleware("http")
    async def private_state(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "frame-ancestors " + (host_origin or "'self'")
        return response

    @api.get("/api/config")
    def config():
        return {"mode": mode, "mock_salesforce": True, "host_origin": host_origin,
                "knowledge_mode": knowledge_mode,
                "workflow_transport": "gateway" if use_gateway else "loopback",
                "demo_scenarios": [scenario for scenario in demo_scenarios()
                                   if scenario["action"] in supported_permissions] if demo else []}

    if demo:
        @api.post("/api/demo/contact")
        def demo_contact(body: DemoContactInput | None = None):
            contact_id = str(body.contact_id) if body else str(uuid.uuid4())
            transcript = body.transcript if body else DEFAULT_TRANSCRIPT
            if not ledger.start_demo_contact(contact_id, transcript):
                raise HTTPException(409, "This simulated contact already exists")
            resolve_demo_contact(contact_id, transcript, recommend, previous="resolving")
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 3600,
                      "sub": "training-rep", "contact_id": contact_id, "card_ref": "training-card-0142",
                      "permissions": sorted(supported_permissions)}
            return {"contact_id": contact_id, "transcript": transcript,
                    "token": jwt.encode(claims, key, algorithm="HS256")}

    def active(authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer":
            raise HTTPException(401, "A representative session is required")
        try:
            claims = jwt.decode(token, key, algorithms=["HS256"], issuer=ISSUER, audience=AUDIENCE,
                                options={"require": ["sub", "exp", "iat", "contact_id", "card_ref", "permissions"]})
            scope = (claims["contact_id"], claims["sub"], claims["card_ref"])
            if not all(isinstance(v, str) and 0 < len(v) <= 150 for v in scope):
                raise ValueError()
            if not isinstance(claims["permissions"], list) or not all(isinstance(x, str) for x in claims["permissions"]):
                raise ValueError()
            if claims["exp"] - claims["iat"] > (3600 if demo else 300):
                raise ValueError()
        except (jwt.PyJWTError, TypeError, ValueError):
            raise HTTPException(401, "Invalid or expired representative session")
        try:
            session = None if demo else connect.assignment(scope[0], scope[1])
        except PermissionError:
            raise HTTPException(403, "This contact is no longer assigned to you")
        except Exception:
            raise HTTPException(503, "Cannot check the active contact")
        saved = ledger.demo_contact(scope[0]) if demo else None
        if saved is not None and saved.resolution is None and not live_knowledge:
            saved = resolve_demo_contact(scope[0], saved.transcript, local_guidance, previous=None)
        procedure = PROCEDURES["BLOCK_CARD"] if not demo else None
        if saved is not None and saved.guidance is not None and saved.resolution == "ready":
            if live_knowledge and saved.guidance.get("live_policy") is not True:
                # Earlier decisions could use repository text even when they carried an S3 citation.
                saved = replace(saved, resolution="error", guidance=None)
            else:
                procedure = PROCEDURES[saved.guidance["procedure_action"]]
        return Contact(scope, set(claims["permissions"]) & supported_permissions, session, saved, procedure)

    @api.get("/api/contact/guidance")
    def guidance(ctx: Contact = Depends(active)):
        if demo:
            saved = ctx.demo_contact
            if saved is None:
                raise HTTPException(404, "The simulated contact is unavailable")
            if saved.resolution != "ready":
                raise HTTPException(503, "Policy recommendation is temporarily unavailable")
            public = ({key: value for key, value in saved.guidance.items() if key in PUBLIC_GUIDANCE_FIELDS}
                      if saved.guidance is not None else None)
            return {"contact_id": ctx.scope[0], "guidance": public}
        try:
            data = connect.guidance(ctx.session)
        except Exception:
            raise HTTPException(503, "Connect guidance is temporarily unavailable")
        return {"contact_id": ctx.scope[0], "guidance": data}

    async def current(ctx, *, include_next_step=True):
        reservation = ledger.read(ctx.scope)
        verification_id, operation_id, recorded_action = reservation
        args = dict(zip(("contact_id", "rep_id", "card_ref"), ctx.scope))
        selected_action = ctx.procedure.action if ctx.procedure else None
        mutation = recorded_action or selected_action
        is_card = mutation == "BLOCK_CARD"
        verification = action_status = "not_started"
        summary = None
        retryable = set()
        reachable = True
        if verification_id or operation_id:
            try:
                if mutation and not is_card:
                    if not supports_demo_actions:
                        raise ValueError("This workflow is unavailable for the configured transport")
                    result = await tools.call("demo_workflow_status", {
                        **args, "action": mutation, "verification_id": verification_id, "operation_id": operation_id,
                    })
                    action_result_key = "action"
                else:
                    result = await tools.call("workflow_status", {
                        **args, "verification_id": verification_id, "block_id": operation_id,
                    })
                    action_result_key = "block"
                if result.get("mock") is not True or any(result[k] != v for k, v in args.items()):
                    raise ValueError("Unexpected workflow identity")
                if verification_id:
                    verification_job = result["verification"]
                    verification = workflow_status(verification_job, verification_id, VERIFICATION_STATUSES)
                    if verification == "unknown":
                        verification = "pending"
                        retryable.add("START_IVR")
                if operation_id:
                    action_job = result[action_result_key]
                    if not is_card and action_job["action"] != mutation:
                        raise ValueError("Unexpected workflow action")
                    action_status = workflow_status(action_job, operation_id, MUTATION_STATUSES)
                    if action_status == "unknown":
                        action_status = "pending"
                        retryable.add(mutation)
                    elif action_status == "confirmed" and not is_card:
                        summary = action_job.get("summary")
                        if summary is not None and not isinstance(summary, str):
                            raise ValueError("Unexpected workflow summary")
            except Exception:
                reachable = False
                verification = "pending" if verification_id else "not_started"
                action_status = "pending" if operation_id else "not_started"
                summary = None
                retryable.clear()
        if operation_id:
            if reachable and action_status in {"confirmed", "failed"}:
                ledger.remember_block(operation_id, action_status, summary)
            terminal, terminal_summary = ledger.block_result(operation_id)
            if terminal:
                action_status, summary = terminal, terminal_summary
                retryable.discard(mutation)
        allowed = set()
        if reachable and selected_action == mutation and selected_action in supported_permissions:
            if action_status == "not_started" and (verification in {"not_started", "failed", "expired"} or
                                                   "START_IVR" in retryable):
                allowed.add("START_IVR")
            if verification == "authenticated" and (action_status == "not_started" or mutation in retryable):
                allowed.add(mutation)
        authorized = allowed & ctx.permissions
        next_step = None
        if include_next_step and demo and ctx.procedure and action_status == "not_started" and selected_action in authorized:
            try:
                next_step = await verified_demo_guidance(ctx, verification_id)
            except Exception as exc:
                LOG.warning("Verified next-step guidance unavailable (%s)", type(exc).__name__)
        procedure = PROCEDURES[mutation] if mutation else None
        public_procedure = procedure.public() if procedure and (procedure.selectable or operation_id) else None
        receipt_id = operation_id if action_status == "confirmed" else None
        return reservation, args, retryable, {
            "contact_id": ctx.scope[0], "card_ref": ctx.scope[2],
            "verification_id": verification_id, "verification": verification,
            "procedure": public_procedure,
            "next_step": next_step,
            "action_status": {"status": action_status, "receipt_id": receipt_id, "summary": summary} if public_procedure else None,
            "block": action_status if is_card else "not_started", "block_id": receipt_id if is_card else None,
            "allowed_actions": sorted(authorized), "workflow_reachable": reachable,
            "retry_delivery": sorted(retryable & authorized),
        }

    @api.get("/api/contact")
    async def state(ctx: Contact = Depends(active)):
        return (await current(ctx))[3]

    @api.post("/api/contact/actions")
    async def act(body: Action, response: Response, ctx: Contact = Depends(active)):
        if (body.contact_id, body.card_ref) != (ctx.scope[0], ctx.scope[2]) or body.action not in ctx.permissions:
            raise HTTPException(403, "Action outside authorized contact or card scope")
        reservation, args, retryable, view = await current(ctx, include_next_step=False)
        if body.verification_id != reservation[0] or body.action not in view["allowed_actions"]:
            raise HTTPException(409, "Action is no longer available. Refresh the contact.")
        is_verification = body.action == "START_IVR"
        if is_verification and not demo:
            try:
                recommendation = await run_in_threadpool(connect.guidance, ctx.session)
            except Exception:
                raise HTTPException(503, "Cannot check the recommended procedure")
            if not recommendation or "START_IVR" not in recommendation["suggested_actions"]:
                raise HTTPException(409, "No current lost-card procedure for this contact")
        if not is_verification and not body.confirmed:
            raise HTTPException(422, "Confirm the customer's request before submitting")
        op_id = ledger.reserve(ctx.scope, reservation, body.action, body.action in retryable)
        if not op_id:
            raise HTTPException(409, "A request for this contact has already changed")
        try:
            if is_verification:
                await tools.call("start_verification", {**args, "operation_id": op_id})
            elif body.action == "BLOCK_CARD":
                await tools.call("block_card", {**args, "operation_id": op_id, "verification_id": reservation[0]})
            else:
                await tools.call("apply_demo_action", {
                    **args, "action": body.action, "operation_id": op_id, "verification_id": reservation[0],
                })
        except Exception:
            LOG.warning("Workflow submission outcome unknown. Operation %s", op_id)
        response.status_code = 202
        return (await current(ctx))[3]

    dist = Path(__file__).resolve().parents[1] / "web/dist"
    if dist.is_dir():
        api.mount("/", StaticFiles(directory=dist, html=True), name="panel")
    return api
