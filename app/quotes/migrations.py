"""Preserve workflow history for databases created before the audit log."""

import sqlite3

from app.audit import service as audit


def backfill_history(db: sqlite3.Connection) -> None:
    # The import and the first live inserts each commit atomically. A processing
    # event means this database already has a complete history.
    if db.execute(
        "SELECT 1 FROM audit_events WHERE action='process' LIMIT 1"
    ).fetchone():
        return
    db.execute("""
        INSERT INTO audit_events
            (timestamp, draft_id, action, actor_id, previous_status, new_status,
             previous_approver_id, new_approver_id, reason)
        SELECT timestamp, draft_id, action, actor_id, previous_status, new_status,
               previous_approver_id, new_approver_id, reason
          FROM (
              SELECT processed_at AS timestamp, draft_id, 'process' AS action,
                     'system' AS actor_id, NULL AS previous_status,
                     json_extract(evaluation, '$.initial_routing.status') AS new_status,
                     NULL AS previous_approver_id,
                     json_extract(evaluation, '$.initial_routing.next_approver_id') AS new_approver_id,
                     NULL AS reason, position AS sequence
                FROM quotes
              UNION ALL
              SELECT decided_at, draft_id, action, actor_id, from_status, to_status,
                     actor_id, next_approver_id, reason, id
                FROM quote_decisions
          )
         ORDER BY julianday(timestamp), action != 'process', sequence
    """)
    # Older deployments changed two unreviewed assignments without storing the
    # change time. Record when we observed the difference, preserving both states.
    for row in db.execute("""
        SELECT q.draft_id, q.status, q.next_approver_id, e.new_status, e.new_approver_id
          FROM quotes q JOIN audit_events e ON q.draft_id = e.draft_id
         WHERE e.action = 'process' AND q.status != e.new_status
           AND NOT EXISTS (SELECT 1 FROM quote_decisions d WHERE d.draft_id = q.draft_id)
         ORDER BY q.position
    """):
        audit.record(
            db,
            draft_id=row["draft_id"],
            actor_id="system",
            action="reconcile",
            previous_status=row["new_status"],
            new_status=row["status"],
            previous_approver_id=row["new_approver_id"],
            new_approver_id=row["next_approver_id"],
            reason="Detected a prior reassignment during audit import. Original change time unknown.",
        )


def require_specialist_first(db: sqlite3.Connection) -> None:
    # Older unflagged drafts went straight to escalation.
    rows = db.execute("""
        SELECT draft_id, next_approver_id,
               json_extract(evaluation, '$.initial_routing.specialist.approver_id') AS specialist
          FROM quotes
         WHERE status = 'pending_approval'
           AND NOT EXISTS (SELECT 1 FROM quote_decisions WHERE draft_id = quotes.draft_id)
         ORDER BY position
    """).fetchall()
    for row in rows:
        db.execute(
            """UPDATE quotes SET status='specialist_review_required', next_approver_id=?
               WHERE draft_id=?""",
            (row["specialist"], row["draft_id"]),
        )
        audit.record(
            db,
            draft_id=row["draft_id"],
            actor_id="system",
            action="reassign",
            previous_status="pending_approval",
            new_status="specialist_review_required",
            previous_approver_id=row["next_approver_id"],
            new_approver_id=row["specialist"],
        )
