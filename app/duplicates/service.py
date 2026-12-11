"""Durable duplicate checks for submitted drafts, separate from the nightly export."""

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, timedelta
from pathlib import Path

from app.approvals.models.approval_draft import ApprovalDraft
from app.approvals.models.policy import ApprovalPolicy
from app.approvals.models.routing_decision import RoutingDecision
from app.audit import service as audit

from .rules import duplicate_of, line_signature


class DuplicateService:
    def __init__(
        self,
        database: Path,
        drafts: Mapping[str, ApprovalDraft],
        policy: ApprovalPolicy,
    ):
        self.database = database
        self.drafts = drafts
        self.policy = policy
        with closing(sqlite3.connect(database)) as db, db:
            audit.initialize(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS draft_receipts (
                    rfq_id TEXT NOT NULL,
                    line_signature TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    draft_id TEXT NOT NULL,
                    original_id TEXT NOT NULL,
                    PRIMARY KEY (rfq_id, line_signature, received_at, draft_id)
                )
            """)

    def record(
        self, draft: ApprovalDraft, *, actor_id: str, plan: RoutingDecision | None
    ) -> str | None:
        """Record a receipt and return the original ID if this is a duplicate.

        Before validation, only record retries of other drafts. On the final
        check include same-ID replays and register newly validated drafts.
        """
        sample = duplicate_of(draft, self.drafts.values(), self.policy)
        received = draft.created_at.astimezone(UTC)
        start = received - timedelta(hours=self.policy.duplicate_window_hours)
        signature = line_signature(draft)
        timestamp = received.isoformat(timespec="microseconds")
        with closing(sqlite3.connect(self.database)) as db, db:
            # Serialize the check and insert across concurrent workers.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT original_id FROM draft_receipts
                   WHERE rfq_id = ? AND line_signature = ?
                     AND received_at BETWEEN ? AND ?
                     AND (draft_id != ? OR ?)
                   ORDER BY received_at, rowid LIMIT 1""",
                (
                    draft.rfq_id,
                    signature,
                    start.isoformat(timespec="microseconds"),
                    timestamp,
                    draft.draft_id,
                    plan is not None,
                ),
            ).fetchone()
            original = row[0] if row else sample
            if original is not None:
                status, assignee = "duplicate", None
            elif plan is not None:
                status, assignee = plan.status, plan.next_approver_id
            else:
                return None
            inserted = db.execute(
                """INSERT INTO draft_receipts
                   (rfq_id, line_signature, received_at, draft_id, original_id)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
                (
                    draft.rfq_id,
                    signature,
                    timestamp,
                    draft.draft_id,
                    original or draft.draft_id,
                ),
            )
            if inserted.rowcount:
                audit.record(
                    db,
                    draft_id=draft.draft_id,
                    action="route",
                    actor_id=actor_id,
                    new_status=status,
                    new_approver_id=assignee,
                )
            return original
