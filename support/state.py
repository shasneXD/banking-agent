import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .privacy import sanitize_transcript


@dataclass(frozen=True)
class DemoContact:
    transcript: str
    resolution: str | None
    guidance: dict | None


@dataclass(frozen=True)
class OutboxJob:
    operation_id: str
    scope: tuple[str, str, str]
    kind: str
    verification_id: str | None
    created_at: float
    available_at: float | None
    attempts: int
    status: str
    lease_token: str | None
    lease_until: float | None
    summary: str | None
    approval_fingerprint: str | None = None


_OUTBOX_TRANSITIONS = {
    "queued": {"queued", "pending", "review_required"},
    "checking": {"checking", "pending", "unknown", "review_required"},
    "unknown": {"checking", "pending", "unknown", "review_required"},
    "pending": {"pending", "review_required"},
    "review_required": {"review_required"},
}
_VERIFICATION_RESULTS = {"authenticated", "failed", "expired"}
_MUTATION_RESULTS = {"confirmed", "failed"}


class Ledger:
    """Record human-approved requests before dispatch. A retry keeps its operation ID."""
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                       contact TEXT, rep TEXT, card TEXT, verification TEXT, block TEXT,
                       action_kind TEXT,
                       PRIMARY KEY(contact,rep,card))""")

            db.execute("""CREATE TABLE IF NOT EXISTS block_results (
                       operation_id TEXT PRIMARY KEY, status TEXT NOT NULL, summary TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS demo_contacts (
                       contact TEXT PRIMARY KEY, transcript TEXT NOT NULL, resolution TEXT, guidance TEXT)""")
            if "action_kind" not in {row[1] for row in db.execute("PRAGMA table_info(requests)")}:
                db.execute("ALTER TABLE requests ADD COLUMN action_kind TEXT")
            if "summary" not in {row[1] for row in db.execute("PRAGMA table_info(block_results)")}:
                db.execute("ALTER TABLE block_results ADD COLUMN summary TEXT")
            demo_columns = {row[1] for row in db.execute("PRAGMA table_info(demo_contacts)")}
            if "resolution" not in demo_columns:
                db.execute("ALTER TABLE demo_contacts ADD COLUMN resolution TEXT")
            if "guidance" not in demo_columns:
                db.execute("ALTER TABLE demo_contacts ADD COLUMN guidance TEXT")

            existing_outbox = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_outbox'").fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS workflow_outbox (
                       operation_id TEXT PRIMARY KEY NOT NULL,
                       contact TEXT NOT NULL, rep TEXT NOT NULL, card TEXT NOT NULL, kind TEXT NOT NULL,
                       verification_id TEXT,
                       created_at REAL NOT NULL, available_at REAL,
                       attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                       status TEXT NOT NULL CHECK (status IN ('queued','checking','pending','unknown','review_required',
                                                              'authenticated','confirmed','failed','expired')),
                       lease_token TEXT, lease_until REAL, summary TEXT, approval_fingerprint TEXT,
                       CHECK ((lease_token IS NULL) = (lease_until IS NULL)),
                       CHECK ((kind = 'START_IVR' AND verification_id IS NULL AND status <> 'confirmed') OR
                              (kind <> 'START_IVR' AND status NOT IN ('authenticated','expired'))))""")
            db.execute("""CREATE INDEX IF NOT EXISTS workflow_outbox_due
                       ON workflow_outbox (available_at, created_at, operation_id)
                       WHERE status IN ('queued','checking','pending','unknown','review_required')""")
            if existing_outbox is None:
                self._migrate_outbox(db, time.time())
            elif "approval_fingerprint" not in {row[1] for row in db.execute("PRAGMA table_info(workflow_outbox)")}:
                db.execute("ALTER TABLE workflow_outbox ADD COLUMN approval_fingerprint TEXT")

    def bind_authority(self, authority):
        """A durable operation may only be delivered to its configured workflow authority."""
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS workflow_authority (id INTEGER PRIMARY KEY CHECK (id=1), value TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO workflow_authority (id,value) VALUES (1,?)", (authority,))
            if db.execute("SELECT value FROM workflow_authority WHERE id=1").fetchone()[0] != authority:
                raise ValueError("This ledger belongs to a different workflow authority. Configure a separate SUPPORT_DB.")

    @staticmethod
    def _migrate_outbox(db, now):
        # Older reservations may already have reached the workflow. Only check status during recovery.
        db.execute("""INSERT OR IGNORE INTO workflow_outbox
                   (operation_id,contact,rep,card,kind,created_at,available_at,status)
                   SELECT verification,contact,rep,card,'START_IVR',?,?,'checking'
                   FROM requests WHERE verification IS NOT NULL""", (now, now))
        db.execute("""INSERT OR IGNORE INTO workflow_outbox
                   (operation_id,contact,rep,card,kind,verification_id,created_at,available_at,status,summary)
                   SELECT requests.block,contact,rep,card,COALESCE(action_kind,'BLOCK_CARD'),verification,?, ?,
                          CASE WHEN result.status IN ('confirmed','failed') THEN result.status ELSE 'checking' END,
                          CASE WHEN result.status = 'confirmed' THEN result.summary END
                   FROM requests LEFT JOIN block_results AS result ON requests.block = result.operation_id
                   WHERE requests.block IS NOT NULL""", (now, now))

    def start_demo_contact(self, contact_id, transcript):
        transcript = sanitize_transcript(transcript)
        with self.transaction() as db:
            return db.execute("INSERT OR IGNORE INTO demo_contacts (contact,transcript,resolution) VALUES (?,?,'resolving')",
                              (contact_id, transcript)).rowcount == 1

    def demo_contact(self, contact_id):
        with self.transaction(write=False) as db:
            return self._demo_contact(db, contact_id)

    @staticmethod
    def _demo_contact(db, contact_id):
        row = db.execute("SELECT transcript,resolution,guidance FROM demo_contacts WHERE contact=?", (contact_id,)).fetchone()
        if row is None:
            return None
        transcript, resolution, guidance = row
        return DemoContact(transcript, resolution, json.loads(guidance) if guidance is not None else None)

    def save_demo_guidance(self, contact_id, *, previous, resolution, guidance):
        with self.transaction() as db:
            db.execute("UPDATE demo_contacts SET resolution=?, guidance=? WHERE contact=? AND resolution IS ?",
                       (resolution, json.dumps(guidance) if guidance is not None else None, contact_id, previous))
            return self._demo_contact(db, contact_id)

    def block_result(self, operation_id):
        with self.transaction(write=False) as db:
            row = db.execute("SELECT status, summary FROM block_results WHERE operation_id=?", (operation_id,)).fetchone()
            return row or (None, None)

    def remember_block(self, operation_id, status, summary):
        with self.transaction() as db:
            recorded = db.execute("INSERT OR IGNORE INTO block_results (operation_id,status,summary) VALUES (?,?,?)",
                                  (operation_id, status, summary))
            if recorded.rowcount and status in _MUTATION_RESULTS:
                self._settle_observed_outbox(db, operation_id, status, summary, verification=False)

    def remember_verification(self, operation_id, status):
        if status not in _VERIFICATION_RESULTS:
            raise ValueError("Expected an authoritative verification result")
        with self.transaction() as db:
            self._settle_observed_outbox(db, operation_id, status, None, verification=True)

    @staticmethod
    def _settle_observed_outbox(db, operation_id, status, summary, *, verification):
        # A correlated terminal receipt may arrive after the worker's automatic check window.
        db.execute("""UPDATE workflow_outbox SET status=?, available_at=NULL, summary=?, lease_token=NULL, lease_until=NULL
                      WHERE operation_id=? AND (kind = 'START_IVR') = ?
                            AND status IN ('queued','checking','pending','unknown','review_required')""",
                   (status, summary, operation_id, verification))

    @contextmanager
    def transaction(self, *, write=True):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def read(self, scope):
        with self.transaction(write=False) as db:
            return self._read(db, scope)

    @staticmethod
    def _read(db, scope):
        row = db.execute("""SELECT verification, block,
                            CASE WHEN block IS NOT NULL THEN COALESCE(action_kind, 'BLOCK_CARD') END
                            FROM requests WHERE contact=? AND rep=? AND card=?""", scope).fetchone()
        return row or (None, None, None)

    def reserve(self, scope, previous, kind, retry=False, *, now=None, approval_fingerprint=None):
        now = time.time() if now is None else now
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO requests(contact,rep,card) VALUES (?,?,?)", scope)
            row = self._read(db, scope)
            if row != previous:
                return None
            verification, operation, action = row
            if kind == "START_IVR":
                if operation:
                    return None
                if retry:
                    return self._requeue_outbox(db, verification, scope, kind, None, now, approval_fingerprint)
                new_id = str(uuid.uuid4())
                db.execute("UPDATE requests SET verification=? WHERE contact=? AND rep=? AND card=?", (new_id, *scope))
                proof = None
            else:
                if retry:
                    return self._requeue_outbox(db, operation, scope, kind, verification, now,
                                                approval_fingerprint) if action == kind else None
                if operation or verification is None:
                    return None
                new_id = str(uuid.uuid4())
                db.execute("UPDATE requests SET block=?, action_kind=? WHERE contact=? AND rep=? AND card=?",
                           (new_id, kind, *scope))
                proof = verification
            db.execute("""INSERT INTO workflow_outbox
                       (operation_id,contact,rep,card,kind,verification_id,created_at,available_at,status,approval_fingerprint)
                       VALUES (?,?,?,?,?,?,?,?,'queued',?)""", (new_id, *scope, kind, proof, now, now, approval_fingerprint))
            return new_id

    @staticmethod
    def _requeue_outbox(db, operation_id, scope, kind, verification_id, now, approval_fingerprint):
        result = db.execute("""UPDATE workflow_outbox
                            SET status='queued', available_at=?, lease_token=NULL, lease_until=NULL
                            WHERE operation_id=? AND contact=? AND rep=? AND card=? AND kind=?
                                  AND verification_id IS ? AND approval_fingerprint IS ? AND status='unknown'
                                  AND (lease_until IS NULL OR lease_until <= ?)""",
                            (now, operation_id, *scope, kind, verification_id, approval_fingerprint, now))
        return operation_id if result.rowcount else None

    @staticmethod
    def _outbox(db, operation_id):
        row = db.execute("""SELECT operation_id,contact,rep,card,kind,verification_id,created_at,available_at,
                            attempts,status,lease_token,lease_until,summary,approval_fingerprint
                            FROM workflow_outbox WHERE operation_id=?""", (operation_id,)).fetchone()
        if not row:
            return None
        return OutboxJob(row[0], tuple(row[1:4]), *row[4:])

    def outbox(self, operation_id):
        with self.transaction(write=False) as db:
            return self._outbox(db, operation_id)

    def claim_outbox(self, now, lease_seconds, operation_id=None):
        """Claim one due operation or status check. Sending requires a separate dispatch marker."""
        if lease_seconds <= 0:
            raise ValueError("An outbox lease must have a positive duration")
        with self.transaction() as db:
            now = time.time() if now is None else now
            due = """SELECT operation_id FROM workflow_outbox
                     WHERE status IN ('queued','checking','pending','unknown','review_required')
                           AND available_at <= ? AND (lease_until IS NULL OR lease_until <= ?)"""
            params = (now, now)
            if operation_id is not None:
                due += " AND operation_id=?"
                params += (operation_id,)
            row = db.execute(due + " ORDER BY available_at, created_at, operation_id LIMIT 1", params).fetchone()
            if not row:
                return None
            claimed_id = row[0]
            db.execute("""UPDATE workflow_outbox SET lease_token=?, lease_until=?, attempts=attempts+1
                          WHERE operation_id=?""", (str(uuid.uuid4()), now + lease_seconds, claimed_id))
            return self._outbox(db, claimed_id)

    def begin_outbox_dispatch(self, job, *, now=None):
        """Fence the one authorized delivery attempt before sending it to the workflow."""
        with self.transaction() as db:
            now = time.time() if now is None else now
            result = db.execute("""UPDATE workflow_outbox SET status='checking'
                                WHERE operation_id=? AND status='queued' AND lease_token=? AND lease_until > ?""",
                                (job.operation_id, job.lease_token, now))
            return result.rowcount == 1

    def finish_outbox(self, job, *, status, available_at, summary=None, now=None):
        """Save a disposition and release the current lease. Stale workers cannot overwrite it."""
        with self.transaction() as db:
            now = time.time() if now is None else now
            current = self._outbox(db, job.operation_id)
            if (current is None or current.lease_token is None or current.lease_token != job.lease_token
                    or current.lease_until <= now or current.status not in _OUTBOX_TRANSITIONS):
                return False
            terminal = _VERIFICATION_RESULTS if current.kind == "START_IVR" else _MUTATION_RESULTS
            if status not in terminal and status not in _OUTBOX_TRANSITIONS[current.status]:
                raise ValueError(f"Invalid outbox transition {current.status} to {status}")
            db.execute("""UPDATE workflow_outbox SET status=?, available_at=?, summary=?, lease_token=NULL, lease_until=NULL
                       WHERE operation_id=?""", (status, available_at, summary, job.operation_id))
            if status in terminal and current.kind != "START_IVR":
                db.execute("INSERT OR IGNORE INTO block_results (operation_id,status,summary) VALUES (?,?,?)",
                           (job.operation_id, status, summary))
            return True
