import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DemoContact:
    transcript: str
    resolution: str | None
    guidance: dict | None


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
            db.execute("""CREATE TABLE IF NOT EXISTS demo_next_steps (
                       contact TEXT, rep TEXT, card TEXT, verification TEXT, action TEXT, guidance TEXT,
                       PRIMARY KEY(contact,rep,card,verification,action))""")
            if "action_kind" not in {row[1] for row in db.execute("PRAGMA table_info(requests)")}:
                db.execute("ALTER TABLE requests ADD COLUMN action_kind TEXT")
            if "summary" not in {row[1] for row in db.execute("PRAGMA table_info(block_results)")}:
                db.execute("ALTER TABLE block_results ADD COLUMN summary TEXT")
            demo_columns = {row[1] for row in db.execute("PRAGMA table_info(demo_contacts)")}
            if "resolution" not in demo_columns:
                db.execute("ALTER TABLE demo_contacts ADD COLUMN resolution TEXT")
            if "guidance" not in demo_columns:
                db.execute("ALTER TABLE demo_contacts ADD COLUMN guidance TEXT")

    def start_demo_contact(self, contact_id, transcript):
        with self.transaction() as db:
            return db.execute("INSERT OR IGNORE INTO demo_contacts (contact,transcript,resolution) VALUES (?,?,'resolving')",
                              (contact_id, transcript)).rowcount == 1

    def demo_contact(self, contact_id):
        with self.transaction() as db:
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

    def claim_demo_next_step(self, scope, verification_id, action):
        """Reserve the advisory request once. Empty guidance covers pending and unavailable results."""
        key = (*scope, verification_id, action)
        with self.transaction() as db:
            claimed = db.execute("""INSERT OR IGNORE INTO demo_next_steps
                                  (contact,rep,card,verification,action) VALUES (?,?,?,?,?)""", key).rowcount == 1
            if claimed:
                return True, None
            row = db.execute("""SELECT guidance FROM demo_next_steps WHERE contact=? AND rep=? AND card=?
                                AND verification=? AND action=?""", key).fetchone()
            return False, json.loads(row[0]) if row[0] is not None else None

    def save_demo_next_step(self, scope, verification_id, action, guidance):
        with self.transaction() as db:
            db.execute("""UPDATE demo_next_steps SET guidance=? WHERE contact=? AND rep=? AND card=?
                          AND verification=? AND action=?""", (json.dumps(guidance), *scope, verification_id, action))

    def block_result(self, operation_id):
        with self.transaction() as db:
            row = db.execute("SELECT status, summary FROM block_results WHERE operation_id=?", (operation_id,)).fetchone()
            return row or (None, None)

    def remember_block(self, operation_id, status, summary):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO block_results (operation_id,status,summary) VALUES (?,?,?)",
                       (operation_id, status, summary))

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def read(self, scope):
        with self.transaction() as db:
            return self._read(db, scope)

    @staticmethod
    def _read(db, scope):
        row = db.execute("""SELECT verification, block,
                            CASE WHEN block IS NOT NULL THEN COALESCE(action_kind, 'BLOCK_CARD') END
                            FROM requests WHERE contact=? AND rep=? AND card=?""", scope).fetchone()
        return row or (None, None, None)

    def reserve(self, scope, previous, kind, retry=False):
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
                    return verification
                new_id = str(uuid.uuid4())
                db.execute("UPDATE requests SET verification=? WHERE contact=? AND rep=? AND card=?", (new_id, *scope))
                return new_id
            if operation:
                return operation if retry and action == kind else None
            if retry:
                return None
            new_id = str(uuid.uuid4())
            db.execute("UPDATE requests SET block=?, action_kind=? WHERE contact=? AND rep=? AND card=?",
                       (new_id, kind, *scope))
            return new_id
