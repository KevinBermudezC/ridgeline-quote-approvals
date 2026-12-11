"""Evaluate the supplied drafts in file order using one inventory snapshot."""

import json
from collections.abc import Collection
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.approvals.models.duplicate import Duplicate
from app.approvals.models.policy import POLICY_FILE, ApprovalPolicy
from app.approvals.service import ApprovalService, Decision, load_drafts
from app.approvals.stock import lookup_for_review, stock_source
from app.database import DATA, ROOT, load_export

from .models.evaluation import Evaluation

OUTPUT = ROOT / "outputs" / "routing_results.json"


def _two_decimals(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def export_row(decision: Decision) -> dict:
    if isinstance(decision, Duplicate):
        return {
            "draft_id": decision.draft_id,
            "status": "duplicate",
            "net_total": None,
            "effective_discount_pct": None,
            "approver_id": None,
            "specialist_review_flags": None,
            "duplicate_of": decision.duplicate_of,
        }

    # Review flags are independent of the eventual approval tier.
    escalation = decision.escalation
    return {
        "draft_id": decision.draft_id,
        "status": "approver_required" if escalation else "specialits_only",
        "net_total": _two_decimals(decision.net_total),
        "effective_discount_pct": _two_decimals(decision.effective_discount_pct),
        "approver_id": escalation.approver_id if escalation else None,
        "specialist_review_flags": [
            {"line": flag.line, "reason": flag.code} for flag in decision.review_flags
        ],
        "duplicate_of": None,
    }


def evaluate_drafts(
    service: ApprovalService, *, skip: Collection[str] = ()
) -> list[Evaluation]:
    """Share one inventory snapshot between all new drafts in input order."""
    drafts = [d for d in service.drafts.values() if d.draft_id not in skip]
    if not drafts:
        return []
    parts = dict.fromkeys(line.part_number for draft in drafts for line in draft.lines)
    stock = lookup_for_review(service.lookup, list(parts))
    results = []
    for draft in drafts:
        decision, pricing = service.evaluate_sample(draft, stock=stock)
        inventory = {
            line.part_number: stock[line.part_number]
            for line in draft.lines
            if pricing is not None and line.part_number in stock
        }
        results.append(
            Evaluation(
                draft=draft,
                pricing=pricing,
                inventory=inventory,
                initial_routing=decision,
            )
        )
    return results


def process_drafts(service: ApprovalService) -> list[dict]:
    return [export_row(item.initial_routing) for item in evaluate_drafts(service)]


def run_batch(
    *,
    data_dir: Path = DATA,
    output: Path = OUTPUT,
    policy_path: Path = POLICY_FILE,
    stock_api_url: str | None = None,
) -> list[dict]:
    policy = ApprovalPolicy.load(policy_path)
    drafts = load_drafts(data_dir / "draft_quotes.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Stage the export on the same filesystem for an atomic replacement.
    with TemporaryDirectory(dir=output.parent) as temp:
        database = Path(temp) / "batch.sqlite3"
        load_export(database, data_dir / "reporting_db")
        with stock_source(data_dir, stock_api_url) as lookup:
            results = process_drafts(ApprovalService(database, drafts, policy, lookup))
        staged = Path(temp) / output.name
        staged.write_text(
            json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        staged.replace(output)
    return results
