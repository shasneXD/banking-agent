import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path


class Ledger:
    """Record human-approved requests before dispatch. A retry keeps its operation ID."""
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                       contact TEXT, rep TEXT, card TEXT, verification TEXT, block TEXT,
                       PRIMARY KEY(contact,rep,card))""")

            db.execute("""CREATE TABLE IF NOT EXISTS block_results (
                       operation_id TEXT PRIMARY KEY, status TEXT NOT NULL)""")

    def block_result(self, operation_id):
        with self.transaction() as db:
            row = db.execute("SELECT status FROM block_results WHERE operation_id=?", (operation_id,)).fetchone()
            return row[0] if row else None

    def remember_block(self, operation_id, status):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO block_results VALUES (?,?)", (operation_id, status))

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
            row = db.execute("SELECT verification, block FROM requests WHERE contact=? AND rep=? AND card=?", scope).fetchone()
            return tuple(row or (None, None))

    def reserve(self, scope, previous, kind, retry=False):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO requests(contact,rep,card) VALUES (?,?,?)", scope)
            row = db.execute("SELECT verification, block FROM requests WHERE contact=? AND rep=? AND card=?", scope).fetchone()
            if row != previous:
                return None
            index = 0 if kind == "START_IVR" else 1
            if retry:
                return row[index]
            new_id = str(uuid.uuid4())
            sql = ("UPDATE requests SET verification=? WHERE contact=? AND rep=? AND card=?" if index == 0 else
                   "UPDATE requests SET block=? WHERE contact=? AND rep=? AND card=?")
            db.execute(sql, (new_id, *scope))
            return new_id
