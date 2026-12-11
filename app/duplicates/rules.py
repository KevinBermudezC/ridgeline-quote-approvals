"""Policy rule 11. Compare RFQ IDs and the multiset of requested items."""

import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, timedelta

from app.approvals.models.approval_draft import ApprovalDraft
from app.approvals.models.policy import ApprovalPolicy


def line_signature(draft: ApprovalDraft) -> str:
    # Sort a list, not a set: two identical lines must still count twice.
    items = sorted((line.part_number, line.unit, line.quantity) for line in draft.lines)
    return hashlib.sha256(json.dumps(items, separators=(",", ":")).encode()).hexdigest()


def duplicate_of(
    draft: ApprovalDraft, history: Iterable[ApprovalDraft], policy: ApprovalPolicy
) -> str | None:
    """Find a prior draft in the supplied history, breaking timestamp ties by input order."""
    signature = line_signature(draft)
    received = draft.created_at.astimezone(UTC)
    window = timedelta(hours=policy.duplicate_window_hours)
    matches = []
    seen_self = False
    for other in history:
        if other.draft_id == draft.draft_id:
            seen_self = True
            continue
        if other.rfq_id != draft.rfq_id:
            continue
        timestamp = other.created_at.astimezone(UTC)
        if timestamp == received and seen_self:
            continue
        if (
            timedelta(0) <= received - timestamp <= window
            and line_signature(other) == signature
        ):
            matches.append((timestamp, other.draft_id))
    return min(matches, key=lambda match: match[0])[1] if matches else None
