"""Publish investment snapshots atomically in the local SQLite database."""

import json
import sqlite3
from contextlib import closing


class InvestStore:
    def __init__(self, database):
        self.database = database
        with closing(sqlite3.connect(database, timeout=10)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS invest_snapshot (
                    slot TEXT PRIMARY KEY CHECK (slot IN ('latest', 'complete')),
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL
                )
            """)

    def read(self):
        with closing(sqlite3.connect(self.database, timeout=10)) as db:
            return {slot: json.loads(payload) | {"version": version} for slot, version, payload in
                    db.execute("SELECT slot, version, payload FROM invest_snapshot")}

    def publish(self, result, *, complete=False):
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("SELECT coalesce(max(version), 0) + 1 FROM invest_snapshot").fetchone()[0]
            payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            statement = """INSERT INTO invest_snapshot VALUES (?, ?, ?)
                ON CONFLICT(slot) DO UPDATE SET version=excluded.version, payload=excluded.payload"""
            db.execute(statement, ("latest", version, payload))
            if complete:
                db.execute(statement, ("complete", version, payload))
            return version
