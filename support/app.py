import logging
import os
import secrets
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, StrictBool

from .connect import Connect, demo_guidance
from .gateway import WorkflowTools
from .state import Ledger

LOG = logging.getLogger(__name__)
ISSUER, AUDIENCE = "banking-support-host", "banking-contact-panel"
PERMISSIONS = {"START_IVR", "BLOCK_CARD"}


@dataclass(frozen=True)
class Contact:
    scope: tuple[str, str, str]
    permissions: set
    session: str | None


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["START_IVR", "BLOCK_CARD"]
    contact_id: str
    card_ref: str
    verification_id: str | None = None
    confirmed: StrictBool = False


def create_app(*, mode=None, db=None, key=None, tools=None, connect=None):
    mode = mode or os.getenv("SUPPORT_MODE", "demo")
    if mode not in {"demo", "connect"}:
        raise ValueError("SUPPORT_MODE must be demo or connect")
    demo = mode == "demo"
    key = key or (secrets.token_urlsafe(48) if demo else os.environ["HOST_SIGNING_SECRET"])
    if len(key) < 32:
        raise ValueError("Host signing key must be at least 32 characters")
    if not demo and not os.environ["POLICY_S3_PREFIX"].startswith("s3://"):
        raise ValueError("Configure the approved S3 policy prefix including its trailing slash")
    if not demo and not os.environ["POLICY_S3_PREFIX"].endswith("/"):
        raise ValueError("Use an S3 directory prefix ending in /")
    host_origin = os.getenv("SALESFORCE_HOST_ORIGIN") if not demo else None
    if host_origin:
        from urllib.parse import urlsplit
        parsed = urlsplit(host_origin)
        if parsed.scheme != "https" or not parsed.hostname or host_origin != "https://" + parsed.netloc or parsed.username:
            raise ValueError("SALESFORCE_HOST_ORIGIN must be an exact HTTPS origin")
    ledger = Ledger(db or os.getenv("SUPPORT_DB", ".state/support.sqlite3"))
    tools = tools or WorkflowTools(use_gateway=not demo or bool(os.getenv("GATEWAY_URL")))
    connect = connect or Connect()
    api = FastAPI(title="Banking contact assistant")

    @api.middleware("http")
    async def private_state(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "frame-ancestors " + (host_origin or "'self'")
        return response

    @api.get("/api/config")
    def config():
        return {"mode": mode, "mock_salesforce": True, "host_origin": host_origin}

    if demo:
        @api.post("/api/demo/contact")
        def demo_contact():
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 3600,
                      "sub": "training-rep", "contact_id": str(uuid.uuid4()), "card_ref": "training-card-0142",
                      "permissions": sorted(PERMISSIONS)}
            return {"contact_id": claims["contact_id"], "token": jwt.encode(claims, key, algorithm="HS256")}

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
        return Contact(scope, set(claims["permissions"]) & PERMISSIONS, session)

    @api.get("/api/contact/guidance")
    def guidance(ctx: Contact = Depends(active)):
        try:
            data = demo_guidance() if demo else connect.guidance(ctx.session)
        except Exception:
            raise HTTPException(503, "Connect guidance is temporarily unavailable")
        return {"contact_id": ctx.scope[0], "guidance": data}

    async def current(ctx):
        ids = ledger.read(ctx.scope)
        args = dict(zip(("contact_id", "rep_id", "card_ref"), ctx.scope))
        statuses = ["not_started", "not_started"]
        retryable = set()
        reachable = True
        if any(ids):
            try:
                result = await tools.call("workflow_status", {**args, "verification_id": ids[0], "block_id": ids[1]})
                if result.get("mock") is not True or any(result[k] != v for k, v in args.items()):
                    raise ValueError("Unexpected workflow identity")
                for i, (name, action, permitted) in enumerate([
                    ("verification", "START_IVR", {"pending", "authenticated", "failed", "expired"}),
                    ("block", "BLOCK_CARD", {"pending", "confirmed", "failed"})]):
                    if not ids[i]:
                        continue
                    job = result[name]
                    if job["id"] != ids[i]:
                        raise ValueError("Unexpected operation ID")
                    if job["status"] == "unknown":
                        statuses[i] = "pending"
                        retryable.add(action)
                    elif job["status"] in permitted:
                        statuses[i] = job["status"]
                    else:
                        raise ValueError("Unexpected workflow status")
            except Exception:
                reachable = False
                statuses = ["pending" if val else "not_started" for val in ids]
                retryable.clear()
        if ids[1]:
            if reachable and statuses[1] in {"confirmed", "failed"}:
                ledger.remember_block(ids[1], statuses[1])
            terminal = ledger.block_result(ids[1])
            if terminal:
                statuses[1] = terminal
                retryable.discard("BLOCK_CARD")
        allowed = set()
        verify, block = statuses
        if reachable and block == "not_started" and (verify in {"not_started", "failed", "expired"} or "START_IVR" in retryable):
            allowed.add("START_IVR")
        if reachable and verify == "authenticated" and (block == "not_started" or "BLOCK_CARD" in retryable):
            allowed.add("BLOCK_CARD")
        return ids, args, retryable, {
            "contact_id": ctx.scope[0], "card_ref": ctx.scope[2],
            "verification_id": ids[0], "verification": verify, "block": block,
            "allowed_actions": sorted(allowed & ctx.permissions), "workflow_reachable": reachable,
            "retry_delivery": sorted(retryable & allowed & ctx.permissions),
        }

    @api.get("/api/contact")
    async def state(ctx: Contact = Depends(active)):
        return (await current(ctx))[3]

    @api.post("/api/contact/actions")
    async def act(body: Action, response: Response, ctx: Contact = Depends(active)):
        if (body.contact_id, body.card_ref) != (ctx.scope[0], ctx.scope[2]) or body.action not in ctx.permissions:
            raise HTTPException(403, "Action outside authorized contact or card scope")
        ids, args, retryable, view = await current(ctx)
        if body.verification_id != ids[0] or body.action not in view["allowed_actions"]:
            raise HTTPException(409, "Action is no longer available. Refresh the contact.")
        is_block = body.action == "BLOCK_CARD"
        if not is_block and not demo:
            try:
                recommendation = await run_in_threadpool(connect.guidance, ctx.session)
            except Exception:
                raise HTTPException(503, "Cannot check the recommended procedure")
            if not recommendation or "START_IVR" not in recommendation["suggested_actions"]:
                raise HTTPException(409, "No current lost-card procedure for this contact")
        if is_block and not body.confirmed:
            raise HTTPException(422, "Confirm the customer's request before submitting")
        op_id = ledger.reserve(ctx.scope, ids, body.action, body.action in retryable)
        if not op_id:
            raise HTTPException(409, "A request for this contact has already changed")
        try:
            if is_block:
                await tools.call("block_card", {**args, "operation_id": op_id, "verification_id": ids[0]})
            else:
                await tools.call("start_verification", {**args, "operation_id": op_id})
        except Exception:
            LOG.warning("Workflow submission outcome unknown. Operation %s", op_id)
        response.status_code = 202
        return (await current(ctx))[3]

    dist = Path(__file__).resolve().parents[1] / "web/dist"
    if dist.is_dir():
        api.mount("/", StaticFiles(directory=dist, html=True), name="panel")
    return api
