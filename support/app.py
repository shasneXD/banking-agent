import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import UUID4, BaseModel, ConfigDict, StrictBool, StringConstraints

from workflows.demo_actions import RecordedDemoAction

from .connect import Connect, s3_source
from .diagnostics import TRACE_ROUTES, request_trace, trace_contact, trace_event, trace_stage
from .gateway import WorkflowTools
from .knowledge import DEFAULT_TRANSCRIPT, demo_recommender, local_guidance, mock_next_step
from .outbox import MUTATION_TOOLS, OutboxWorker, workflow_snapshot
from .privacy import MAX_TRANSCRIPT_CHARS, REDACTED, sanitize_transcript
from .procedures import (
    PROCEDURES, Procedure, ProcedureMetadata, demo_scenarios, eligible_procedure,
    load_policy_metadata, validate_policy_metadata,
)
from .state import DemoContact, Ledger

LOG = logging.getLogger(__name__)
ISSUER, AUDIENCE = "banking-support-host", "banking-contact-panel"
LEGACY_PERMISSIONS = {"START_IVR", "BLOCK_CARD"}
PERMISSIONS = {"START_IVR", *MUTATION_TOOLS}
SERVER_DECISION_VERSION = 1


@dataclass(frozen=True)
class Contact:
    scope: tuple[str, str, str]
    permissions: set
    demo_contact: DemoContact | None
    procedure: Procedure | None
    metadata: ProcedureMetadata | None
    policy_uri: str | None


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["START_IVR", "BLOCK_CARD"] | RecordedDemoAction
    contact_id: str
    card_ref: str
    verification_id: str | None = None
    confirmed: StrictBool = False
    confirmation_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None


class DemoContactInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_id: UUID4
    transcript: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TRANSCRIPT_CHARS)]


def cites_policy(uri, filename, *, live):
    if not isinstance(uri, str):
        return False
    if not live:
        return uri == f"policies/{filename}"
    return (uri.startswith("s3://") and s3_source(uri) == uri and
            urlsplit(uri).path.rsplit("/", 1)[-1] == filename)


def policy_is_approved(uri, procedure, *, live, approved_sources):
    if not cites_policy(uri, procedure.policy_filename, live=live):
        return False
    return not live or (approved_sources is not None and approved_sources.get(uri) == procedure.action)


def _policy_evidence(evaluation, procedure, approved_sources):
    evidence = evaluation.get("evidence")
    entry = evidence.get(procedure.action) if isinstance(evidence, dict) else None
    if isinstance(entry, dict) and policy_is_approved(
        entry.get("uri"), procedure, live=True, approved_sources=approved_sources,
    ):
        return entry
    return {}


def _server_decision(transcript, *, evaluation, approved_sources):
    decision = {"server_decision_version": SERVER_DECISION_VERSION, "live_policy": evaluation is not None}
    if evaluation is not None:
        suggested = evaluation.get("suggested_action")
        procedure = PROCEDURES.get(suggested) if isinstance(suggested, str) else None
        if procedure and procedure.selectable and _policy_evidence(evaluation, procedure, approved_sources):
            decision["suggested_action"] = suggested

    procedure = eligible_procedure(transcript)
    approved = load_policy_metadata(procedure) if procedure else None
    if approved is None:
        return decision
    uri = f"policies/{procedure.policy_filename}"
    if evaluation is not None:
        entry = _policy_evidence(evaluation, procedure, approved_sources)
        if validate_policy_metadata(entry.get("procedure_metadata"), procedure.action) != approved:
            return decision
        uri = entry["uri"]
    return {**decision, "procedure_action": procedure.action, "policy_uri": uri,
            "procedure_metadata": approved.model_dump()}


def create_app(*, mode=None, db=None, key=None, tools=None, connect=None, recommend=None):
    mode = mode or os.getenv("SUPPORT_MODE", "demo")
    if mode not in {"demo", "connect"}:
        raise ValueError("SUPPORT_MODE must be demo or connect")
    demo = mode == "demo"
    debug_tracing = demo and os.getenv("SUPPORT_DEBUG_TRACE") == "1"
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
    authority = [mode]
    if use_gateway:
        authority.extend(("gateway", os.getenv("AWS_REGION"), os.getenv("GATEWAY_URL"), os.getenv("WORKFLOW_TARGET"),
                          os.getenv("CONNECT_INSTANCE_ID") if not demo else None))
    else:
        authority.extend(("loopback", os.getenv("LOCAL_MCP_URL", "http://127.0.0.1:8100/mcp"),
                          str(Path(os.getenv("MOCK_BANK_DB", ".state/mock-bank.sqlite3")).resolve()),
                          os.getenv("MOCK_JOBS_TABLE")))
    ledger.bind_authority(hashlib.sha256(json.dumps(authority).encode()).hexdigest())
    connect = connect or Connect()
    if live_knowledge and recommend is None:
        recommend = demo_recommender()
    provider_sources = getattr(recommend, "policy_sources", None) if live_knowledge else None
    approved_sources = provider_sources if isinstance(provider_sources, dict) else None

    def policy_for(saved):
        if not demo:
            procedure = PROCEDURES["BLOCK_CARD"]
            metadata = load_policy_metadata(procedure)
            return (procedure, metadata, f"policies/{procedure.policy_filename}") if metadata else (None, None, None)
        decision = saved.guidance if saved and saved.resolution == "ready" else None
        if (not isinstance(decision, dict) or decision.get("server_decision_version") != SERVER_DECISION_VERSION
                or decision.get("live_policy") is not live_knowledge):
            return None, None, None
        procedure = eligible_procedure(sanitize_transcript(saved.transcript))
        if not procedure or decision.get("procedure_action") != procedure.action or procedure.action not in supported_permissions:
            return None, None, None
        metadata = load_policy_metadata(procedure)
        uri = decision.get("policy_uri")
        if (metadata is None or validate_policy_metadata(decision.get("procedure_metadata"), procedure.action) != metadata
                or not policy_is_approved(uri, procedure, live=live_knowledge, approved_sources=approved_sources)):
            return None, None, None
        return procedure, metadata, uri

    def approved_step(procedure, uri):
        step = mock_next_step(procedure)
        return {**step, "source": "Approved policy", "policy_uri": uri}

    def approval_fingerprint(scope, proof, procedure, metadata, step):
        material = ["banking-confirmation-v1", scope, proof, procedure.public(metadata), step]
        return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()

    def dispatch_is_approved(job):
        if job.kind not in supported_permissions:
            return False
        saved = ledger.demo_contact(job.scope[0]) if demo else None
        procedure, metadata, uri = policy_for(saved)
        if not procedure:
            return False
        if job.kind == "START_IVR":
            return demo or job.approval_fingerprint == approval_fingerprint(job.scope, None, procedure, metadata, None)
        if job.kind != procedure.action or not job.approval_fingerprint:
            return False
        step = approved_step(procedure, uri)
        return job.approval_fingerprint == approval_fingerprint(job.scope, job.verification_id, procedure, metadata, step)

    outbox_worker = OutboxWorker(ledger, tools, assignment=None if demo else connect.assignment,
                                 authorize_dispatch=dispatch_is_approved)

    @asynccontextmanager
    async def lifespan(_):
        task = asyncio.create_task(outbox_worker.run())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    api = FastAPI(title="Banking contact assistant", lifespan=lifespan)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        if request.url.path == "/api/demo/contact":
            return JSONResponse({"detail": "Invalid simulated contact or transcript"}, status_code=422)
        return await request_validation_exception_handler(request, error)

    def resolve_demo_contact(contact_id, transcript, *, previous):
        resolution = "ready"
        try:
            with trace_stage("policy_recommendation" if live_knowledge else "local_policy") as details:
                safe_transcript = sanitize_transcript(transcript)
                evaluation = recommend.evaluate(safe_transcript) if live_knowledge else None
                if live_knowledge and not isinstance(evaluation, dict):
                    raise ValueError("Invalid policy evidence")
                guidance = _server_decision(safe_transcript, evaluation=evaluation, approved_sources=approved_sources)
                action = guidance.get("procedure_action")
                details.update(status="selected" if action else "no_match", action=action,
                               policy=PROCEDURES[action].policy_filename if action else None)
        except Exception as exc:
            LOG.warning("Recommendation service unavailable (%s)", type(exc).__name__)
            resolution, guidance = "error", None
        return ledger.save_demo_guidance(contact_id, previous=previous, resolution=resolution, guidance=guidance)

    @api.middleware("http")
    async def private_state(request, call_next):
        route = request.url.path
        if debug_tracing and route in TRACE_ROUTES:
            with request_trace() as trace:
                http_status = 500
                try:
                    with trace_stage("fastapi_request") as details:
                        response = await call_next(request)
                        http_status = response.status_code
                        details.update(http_status=http_status, status="ok" if http_status < 400 else "error")
                    response.headers["X-Request-ID"] = trace.request_id
                    response.headers["X-Demo-Trace"] = trace.header()
                finally:
                    trace.log(request.method, route, http_status)
        else:
            response = await call_next(request)
        if route.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "frame-ancestors " + (host_origin or "'self'")
        return response

    @api.get("/api/config")
    def config():
        return {"mode": mode, "mock_salesforce": True, "host_origin": host_origin,
                "knowledge_mode": knowledge_mode, "debug_tracing": debug_tracing,
                "workflow_transport": "gateway" if use_gateway else "loopback",
                "demo_scenarios": [scenario for scenario in demo_scenarios(include_labels=not live_knowledge)
                                   if scenario["action"] in supported_permissions] if demo else []}

    if demo:
        @api.post("/api/demo/contact")
        def demo_contact(body: DemoContactInput | None = None):
            contact_id = str(body.contact_id) if body else str(uuid.uuid4())
            transcript = sanitize_transcript(body.transcript if body else DEFAULT_TRANSCRIPT)
            if not transcript or transcript == REDACTED:
                raise HTTPException(422, "Provide a fictional caller request with no sensitive values")
            trace_contact(contact_id)
            with trace_stage("contact_ledger") as details:
                created = ledger.start_demo_contact(contact_id, transcript)
                details["status"] = "created" if created else "duplicate"
            if not created:
                raise HTTPException(409, "This simulated contact already exists")
            resolve_demo_contact(contact_id, transcript, previous="resolving")
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 3600,
                      "sub": "training-rep", "contact_id": contact_id, "card_ref": "training-card-0142",
                      "permissions": sorted(supported_permissions)}
            return {"contact_id": contact_id, "transcript": transcript,
                    "token": jwt.encode(claims, key, algorithm="HS256")}

    def active(authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer":
            trace_event("rep_session", "denied", error="MissingSession")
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
            trace_event("rep_session", "denied", error="InvalidSession")
            raise HTTPException(401, "Invalid or expired representative session")
        try:
            if not demo:
                connect.assignment(scope[0], scope[1])
        except PermissionError:
            raise HTTPException(403, "This contact is no longer assigned to you")
        except Exception:
            raise HTTPException(503, "Cannot check the active contact")
        trace_contact(scope[0])
        trace_event("rep_session", "authorized")
        saved = ledger.demo_contact(scope[0]) if demo else None
        if saved is not None and saved.resolution is None and not live_knowledge:
            saved = resolve_demo_contact(scope[0], saved.transcript, previous=None)
        procedure = metadata = uri = None
        if demo or claims.get("policy_action") == "BLOCK_CARD":
            procedure, metadata, uri = policy_for(saved)
        return Contact(scope, set(claims["permissions"]) & supported_permissions, saved, procedure, metadata, uri)

    @api.get("/api/contact/guidance")
    def guidance(ctx: Contact = Depends(active)):
        decision = {}
        if demo:
            saved = ctx.demo_contact
            if saved is None:
                trace_event("stored_policy_guidance", "missing")
                raise HTTPException(404, "The simulated contact is unavailable")
            decision = saved.guidance
            if (saved.resolution != "ready" or not isinstance(decision, dict)
                    or decision.get("server_decision_version") != SERVER_DECISION_VERSION
                    or decision.get("live_policy") is not live_knowledge):
                trace_event("stored_policy_guidance", "unavailable")
                raise HTTPException(503, "Policy recommendation is temporarily unavailable")
        public = None
        if ctx.procedure:
            try:
                approved = local_guidance(ctx.procedure.transcript)
                public = {"procedure_action": ctx.procedure.action, "text": approved["text"],
                          "sources": [ctx.policy_uri] if live_knowledge else approved["sources"],
                          "source": "Approved policy"}
            except (OSError, ValueError, TypeError):
                raise HTTPException(503, "Approved policy guidance is temporarily unavailable")
        suggested = decision.get("suggested_action")
        suggestion = PROCEDURES.get(suggested) if live_knowledge and isinstance(suggested, str) else None
        metadata = load_policy_metadata(suggestion) if suggestion and suggestion.selectable else None
        if metadata:
            if public is None:
                public = {"text": "Manual review is required to establish an eligible procedure.", "sources": []}
            public["model_suggestion"] = {"action": suggestion.action, "label": metadata.button_label, "source": "Bedrock"}
        trace_event("stored_policy_guidance", "returned" if public else "no_match",
                    action=ctx.procedure.action if ctx.procedure else None)
        return {"contact_id": ctx.scope[0], "guidance": public}

    async def current(ctx, *, include_next_step=True, observed=None):
        reservation = await run_in_threadpool(ledger.read, ctx.scope)
        verification_id, operation_id, recorded_action = reservation
        selected_action = ctx.procedure.action if ctx.procedure and ctx.metadata else None
        mutation = recorded_action or selected_action
        is_card = mutation == "BLOCK_CARD"
        verification = action_status = "not_started"
        summary = None
        retryable = set()
        reachable = True
        verify_job = await run_in_threadpool(ledger.outbox, verification_id) if verification_id else None
        action_job = await run_in_threadpool(ledger.outbox, operation_id) if operation_id else None
        if verification_id or operation_id:
            try:
                if mutation and not is_card and not supports_demo_actions:
                    raise ValueError("This workflow is unavailable for the configured transport")
                snapshot = observed[1] if observed and observed[0] == (operation_id or verification_id) else None
                if snapshot is None:
                    snapshot = await workflow_snapshot(tools, ctx.scope, mutation, verification_id, operation_id)
                verification, action_status, summary = snapshot.verification, snapshot.action_status, snapshot.summary
                if verification == "unknown" and verify_job and verify_job.status == "unknown":
                    retryable.add("START_IVR")
                if action_status == "unknown" and action_job and action_job.status == "unknown":
                    retryable.add(mutation)
            except Exception as exc:
                trace_event("workflow_status_check", "error", error=type(exc).__name__)
                reachable = False
                verification = "pending" if verification_id else "not_started"
                action_status = "pending" if operation_id else "not_started"
                summary = None
                retryable.clear()
        if verification in {"unknown", "pending"}:
            verification = "review_required" if verify_job and verify_job.status == "review_required" else "pending"
        elif reachable and verify_job and verification in {"authenticated", "failed", "expired"} and verify_job.status in {
                "queued", "checking", "pending", "unknown", "review_required"}:
            await run_in_threadpool(ledger.remember_verification, verification_id, verification)
        if action_status in {"unknown", "pending"}:
            expired_without_receipt = action_status == "unknown" and verification in {"failed", "expired"}
            under_review = expired_without_receipt or (action_job and action_job.status == "review_required")
            action_status = "review_required" if under_review else "pending"
            if under_review:
                retryable.discard(mutation)
        if operation_id:
            terminal, terminal_summary = await run_in_threadpool(ledger.block_result, operation_id)
            if terminal:
                action_status, summary = terminal, terminal_summary
                retryable.discard(mutation)
            elif reachable and action_status in {"confirmed", "failed"}:
                await run_in_threadpool(ledger.remember_block, operation_id, action_status, summary)
        allowed = set()
        if reachable and selected_action == mutation and selected_action in supported_permissions:
            if action_status == "not_started" and (verification in {"not_started", "failed", "expired"} or
                                                   "START_IVR" in retryable):
                allowed.add("START_IVR")
            if verification == "authenticated" and (action_status == "not_started" or mutation in retryable):
                allowed.add(mutation)
        authorized = allowed & ctx.permissions
        if verification_id or operation_id:
            trace_event("workflow_result", "checked" if reachable else "unavailable", action=mutation,
                        verification=verification, workflow_status=action_status)
        next_step = None
        fingerprint = None
        if selected_action in authorized:
            try:
                with trace_stage("verified_policy_step", action=selected_action, policy=ctx.procedure.policy_filename) as details:
                    step = approved_step(ctx.procedure, ctx.policy_uri)
                    fingerprint = approval_fingerprint(ctx.scope, verification_id, ctx.procedure, ctx.metadata, step)
                    details["status"] = "returned"
                    if include_next_step and demo and action_status == "not_started":
                        next_step = step
            except Exception as exc:
                authorized.discard(selected_action)
                LOG.warning("Approved confirmation unavailable (%s)", type(exc).__name__)
        public_procedure = None
        if selected_action == mutation and ctx.procedure and ctx.metadata:
            public_procedure = ctx.procedure.public(ctx.metadata)
            if fingerprint:
                public_procedure["confirmation_id"] = hmac.new(key.encode(), fingerprint.encode(), hashlib.sha256).hexdigest()
        elif operation_id and mutation in PROCEDURES:
            public_procedure = {"action": mutation, "read_only": True}
        receipt_id = operation_id if action_status == "confirmed" else None
        result = {"status": action_status, "receipt_id": receipt_id, "summary": summary} if public_procedure else None
        if result and operation_id and action_status == "review_required":
            result["operation_id"] = operation_id
        return reservation, retryable, {
            "contact_id": ctx.scope[0], "card_ref": ctx.scope[2],
            "verification_id": verification_id, "verification": verification,
            **({"transcript": sanitize_transcript(ctx.demo_contact.transcript)} if ctx.demo_contact else {}),
            "procedure": public_procedure,
            "next_step": next_step,
            "action_status": result,
            "block": action_status if is_card else "not_started", "block_id": receipt_id if is_card else None,
            "allowed_actions": sorted(authorized), "workflow_reachable": reachable,
            "retry_delivery": sorted(retryable & authorized),
        }, fingerprint

    @api.get("/api/contact")
    async def state(ctx: Contact = Depends(active)):
        return (await current(ctx))[2]

    @api.post("/api/contact/actions")
    async def act(body: Action, response: Response, ctx: Contact = Depends(active)):
        if (body.contact_id, body.card_ref) != (ctx.scope[0], ctx.scope[2]) or body.action not in ctx.permissions:
            trace_event("action_gate", "denied", action=body.action, error="ScopeOrPermissionMismatch")
            raise HTTPException(403, "Action outside authorized contact or card scope")
        reservation, retryable, view, fingerprint = await current(ctx, include_next_step=False)
        if body.verification_id != reservation[0] or body.action not in view["allowed_actions"]:
            trace_event("action_gate", "denied", action=body.action, error="ActionUnavailable")
            raise HTTPException(409, "Action is no longer available. Refresh the contact.")
        is_verification = body.action == "START_IVR"
        if not is_verification:
            if not body.confirmed:
                trace_event("action_gate", "denied", action=body.action, error="ConfirmationRequired")
                raise HTTPException(422, "Confirm the customer's request before submitting")
            expected = view["procedure"]["confirmation_id"]
            if not hmac.compare_digest(body.confirmation_id or "", expected):
                trace_event("action_gate", "denied", action=body.action, error="ConfirmationChanged")
                raise HTTPException(409, "The approved confirmation changed. Refresh the contact and confirm again.")
        elif not demo:
            # Preserve the trusted host's explicit policy scope for asynchronous verification delivery.
            fingerprint = approval_fingerprint(ctx.scope, None, ctx.procedure, ctx.metadata, None)
        trace_event("action_gate", "authorized", action=body.action)
        with trace_stage("operation_ledger", action=body.action) as details:
            op_id = await run_in_threadpool(ledger.reserve, ctx.scope, reservation, body.action, body.action in retryable,
                                          approval_fingerprint=fingerprint)
            details["status"] = "reserved" if op_id else "conflict"
        if not op_id:
            raise HTTPException(409, "A request for this contact has already changed")
        # The request can kick delivery immediately. The lifespan worker also picks up committed work.
        try:
            _, snapshot = await outbox_worker.process(op_id)
        except Exception as error:
            LOG.warning("Authorized workflow is queued for reconciliation (%s). Operation %s",
                        type(error).__name__, op_id)
            snapshot = None
        response.status_code = 202
        return (await current(ctx, observed=(op_id, snapshot)))[2]

    dist = Path(__file__).resolve().parents[1] / "web/dist"
    if dist.is_dir():
        api.mount("/", StaticFiles(directory=dist, html=True), name="panel")
    return api
