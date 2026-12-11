"""All audit writes use the connection that owns the business transaction."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from app.database import read_snapshot

from .models.event import AuditEvent


def initialize(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY,
            timestamp TEXT NOT NULL,
            draft_id TEXT NOT NULL,
            action TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            previous_approver_id TEXT,
            new_approver_id TEXT,
            reason TEXT
        )
    """)
    db.execute("""CREATE INDEX IF NOT EXISTS audit_by_draft
                  ON audit_events(draft_id, id)""")


def record(
    db: sqlite3.Connection,
    *,
    draft_id: str,
    action: str,
    actor_id: str,
    new_status: str,
    new_approver_id: str | None,
    previous_status: str | None = None,
    previous_approver_id: str | None = None,
    reason: str | None = None,
    timestamp: str | None = None,
) -> None:
    db.execute(
        """INSERT INTO audit_events
           (timestamp, draft_id, action, actor_id, previous_status, new_status,
            previous_approver_id, new_approver_id, reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            timestamp or datetime.now(UTC).isoformat(),
            draft_id,
            action,
            actor_id,
            previous_status,
            new_status,
            previous_approver_id,
            new_approver_id,
            reason,
        ),
    )


class AuditService:
    def __init__(self, database: Path):
        self.database = database

    def events(self, draft_id: str | None = None) -> list[AuditEvent]:
        query = "SELECT * FROM audit_events"
        params = ()
        if draft_id is not None:
            query += " WHERE draft_id = ?"
            params = (draft_id,)
        with read_snapshot(self.database) as db:
            db.row_factory = sqlite3.Row
            return [
                AuditEvent.model_validate(dict(row))
                for row in db.execute(query + " ORDER BY id", params)
            ]
