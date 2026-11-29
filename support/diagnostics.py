"""Opt-in demo request traces with an allowlist of diagnostic fields."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import logging
import re
from time import perf_counter
from uuid import UUID, uuid4


TRACE_ROUTES = {"/api/demo/contact", "/api/contact", "/api/contact/guidance", "/api/contact/actions"}
TRACE_LOG = logging.getLogger("uvicorn.error.request_trace")
MAX_EVENTS = 24
MAX_HEADER_BYTES = 4096
_CURRENT = ContextVar("demo_request_trace", default=None)
_LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")
_REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_TEXT_FIELDS = {"tool", "target", "action", "policy", "reranking", "error", "verification", "workflow_status"}
_NUMBER_FIELDS = {"elapsed_ms", "http_status", "count"}


def _event(stage, status, fields):
    event = {"stage": stage if isinstance(stage, str) and _LABEL.fullmatch(stage) else "unknown"}
    event["status"] = status if isinstance(status, str) and _LABEL.fullmatch(status) else "unknown"
    for key, value in fields.items():
        if key in _NUMBER_FIELDS and type(value) is int and 0 <= value <= 10**9:
            event[key] = value
        elif key in _TEXT_FIELDS and isinstance(value, str) and _LABEL.fullmatch(value):
            event[key] = value
        elif key == "aws_request_id" and isinstance(value, str) and _REQUEST_ID.fullmatch(value):
            event[key] = value
    return event


@dataclass
class RequestTrace:
    request_id: str = field(default_factory=lambda: str(uuid4()))
    contact_id: str | None = None
    events: list[dict] = field(default_factory=list)

    def append(self, stage, status, **fields):
        event = _event(stage, status, fields)
        if len(self.events) < MAX_EVENTS:
            self.events.append(event)
        return event

    def header(self):
        events = self.events
        encoded = json.dumps(events, separators=(",", ":"))
        while len(encoded) > MAX_HEADER_BYTES:
            events = [events[0], {"stage": "trace_limit", "status": "truncated"}, *events[3:]]
            encoded = json.dumps(events, separators=(",", ":"))
        return encoded

    def log(self, method, route, http_status):
        TRACE_LOG.info("request_trace %s", json.dumps({
            "request_id": self.request_id, "contact_id": self.contact_id,
            "method": method if method in {"GET", "POST"} else "OTHER",
            "route": route, "http_status": http_status, "stages": self.events,
        }, separators=(",", ":")))


@contextmanager
def request_trace():
    trace = RequestTrace()
    token = _CURRENT.set(trace)
    try:
        yield trace
    finally:
        _CURRENT.reset(token)


def trace_contact(contact_id):
    trace = _CURRENT.get()
    if trace is not None:
        try:
            trace.contact_id = str(UUID(contact_id))
        except ValueError:
            pass


def trace_enabled():
    return _CURRENT.get() is not None


def trace_event(stage, status, **fields):
    trace = _CURRENT.get()
    if trace is not None:
        trace.append(stage, status, **fields)


@contextmanager
def trace_stage(stage, **fields):
    trace = _CURRENT.get()
    if trace is None:
        yield {}
        return
    event = trace.append(stage, "started", **fields)
    started = perf_counter()
    try:
        yield fields
    except BaseException as error:
        fields.update(status="error", error=type(error).__name__)
        raise
    finally:
        status = fields.pop("status", "ok")
        fields["elapsed_ms"] = round((perf_counter() - started) * 1000)
        event.clear()
        event.update(_event(stage, status, fields))
