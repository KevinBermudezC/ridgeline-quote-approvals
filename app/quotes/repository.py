"""Quote snapshots and append-only decisions live outside the refreshed CSV tables."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.audit import service as audit
from app.database import read_snapshot
from app.process.models.evaluation import Evaluation
from app.process.service import export_row

from .errors import QuoteError
from .migrations import backfill_history, require_specialist_first
from .models.decision_record import DecisionRecord
from .models.detail import QuoteDetail
from .models.summary import QuoteSummary


@contextmanager
def write_transaction(database: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(database)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        yield db


def initialize(database: Path) -> None:
    with write_transaction(database) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS quotes (
                draft_id TEXT PRIMARY KEY NOT NULL,
                position INTEGER NOT NULL,
                processed_at TEXT NOT NULL,
                evaluation TEXT NOT NULL,
                status TEXT NOT NULL,
                next_approver_id TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS quote_decisions (
                id INTEGER PRIMARY KEY,
                draft_id TEXT NOT NULL REFERENCES quotes(draft_id),
                action TEXT NOT NULL CHECK(action IN ('approve', 'reject')),
                actor_id TEXT NOT NULL,
                reason TEXT,
                decided_at TEXT NOT NULL,
                from_status TEXT NOT NULL,
                to_status TEXT NOT NULL,
                next_approver_id TEXT
            )
        """)
        db.execute("""CREATE INDEX IF NOT EXISTS decisions_by_quote
                      ON quote_decisions(draft_id, id)""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_decision_per_step
                      ON quote_decisions(draft_id, from_status)""")
        backfill_history(db)
        require_specialist_first(db)


def existing_ids(database: Path) -> set[str]:
    with read_snapshot(database) as db:
        return {row[0] for row in db.execute("SELECT draft_id FROM quotes")}


def insert_samples(
    database: Path,
    evaluations: list[Evaluation],
    positions: dict[str, int],
    actor_id: str,
) -> None:
    processed_at = datetime.now(UTC).isoformat()
    with write_transaction(database) as db:
        for item in evaluations:
            draft_id = item.draft.draft_id
            inserted = db.execute(
                """INSERT INTO quotes
                   (draft_id, position, processed_at, evaluation, status, next_approver_id)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(draft_id) DO NOTHING""",
                (
                    draft_id,
                    positions[draft_id],
                    processed_at,
                    item.model_dump_json(),
                    item.initial_routing.status,
                    item.initial_routing.next_approver_id,
                ),
            )

            if inserted.rowcount:
                audit.record(
                    db,
                    draft_id=draft_id,
                    actor_id=actor_id,
                    action="process",
                    timestamp=processed_at,
                    new_status=item.initial_routing.status,
                    new_approver_id=item.initial_routing.next_approver_id,
                )


def _summary(row: sqlite3.Row, item: Evaluation) -> QuoteSummary:
    fields = export_row(item.initial_routing)
    fields.update(
        rfq_id=item.draft.rfq_id,
        customer_id=item.draft.customer_id,
        processed_at=row["processed_at"],
        status=row["status"],
        next_approver_id=row["next_approver_id"],
    )
    return QuoteSummary.model_validate(fields)


def list_quotes(database: Path) -> list[QuoteSummary]:
    with read_snapshot(database) as db:
        db.row_factory = sqlite3.Row
        return [
            _summary(row, Evaluation.model_validate_json(row["evaluation"]))
            for row in db.execute("SELECT * FROM quotes ORDER BY position, draft_id")
        ]


def detail(db: sqlite3.Connection, draft_id: str) -> QuoteDetail:
    db.row_factory = sqlite3.Row
    row = db.execute("SELECT * FROM quotes WHERE draft_id = ?", (draft_id,)).fetchone()
    if row is None:
        raise QuoteError("missing", f"Quote {draft_id} not found")
    item = Evaluation.model_validate_json(row["evaluation"])
    decisions = [
        DecisionRecord.model_validate(dict(record))
        for record in db.execute(
            "SELECT * FROM quote_decisions WHERE draft_id = ? ORDER BY id", (draft_id,)
        )
    ]
    return QuoteDetail(
        **_summary(row, item).model_dump(), **item.model_dump(), decisions=decisions
    )


def save_decision(
    db: sqlite3.Connection, draft_id: str, record: DecisionRecord
) -> None:
    db.execute(
        """INSERT INTO quote_decisions
           (draft_id, action, actor_id, reason, decided_at, from_status, to_status, next_approver_id)
           VALUES (:draft_id, :action, :actor_id, :reason, :decided_at, :from_status, :to_status, :next_approver_id)""",
        {"draft_id": draft_id, **record.model_dump(mode="json")},
    )
    db.execute(
        "UPDATE quotes SET status = ?, next_approver_id = ? WHERE draft_id = ?",
        (record.to_status, record.next_approver_id, draft_id),
    )
    audit.record(
        db,
        draft_id=draft_id,
        action=record.action,
        actor_id=record.actor_id,
        timestamp=record.decided_at.isoformat(),
        previous_status=record.from_status,
        new_status=record.to_status,
        previous_approver_id=record.actor_id,
        new_approver_id=record.next_approver_id,
        reason=record.reason,
    )
