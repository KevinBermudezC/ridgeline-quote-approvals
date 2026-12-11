# Ridgeline Quote Approvals

Ridgeline prices draft quotes, checks stock, and routes each unique quote for human approval. A specialist reviews every quote first and gives final sign-off. The service never sends a quote or writes to SAP, the reporting database, or inventory.

The supplied data is fictional. With the default policy and stock fixture, the ten drafts produce **nine unique quotes and one duplicate**. Three need only a specialist, four need a regional manager or backup, and two need the VP. Six have review flags.

## Repository

| Path | Purpose |
|---|---|
| [data/](data/) | Ten [drafts](data/draft_quotes.json), [approval rules](data/approval_rules.md), a [nightly reporting export](data/reporting_db/), the [stock API contract](data/stock_api.md), fixture and mock server |
| [app/main.py](app/main.py) and [app/database.py](app/database.py) | FastAPI startup, service wiring and transactional CSV import into local SQLite |
| [app/pricing/](app/pricing/), [app/inventory/](app/inventory/) and [app/duplicates/](app/duplicates/) | Contract pricing, HTTPX stock lookup and duplicate detection |
| [app/approvals/](app/approvals/) | Approval tiers, review flags, regional assignments, backups and [configurable policy](app/approvals/policy.json) |
| [app/process/](app/process/) and [outputs/routing_results.json](outputs/routing_results.json) | Shared draft evaluation, command-line export and sample results |
| [app/quotes/](app/quotes/) and [app/audit/](app/audit/) | Saved evaluations, approval and rejection rules, decision history and audit endpoints |
| [tests/](tests/) and `app/<feature>/tests/` | Shared database tests and feature tests |

HTTP routes call services. Services coordinate business rules and storage. Each feature keeps its models and tests together. The CLI and API share [evaluate_drafts](app/process/service.py) so they price and route the same inputs consistently.

## How to Run

From the repository root, use Python 3.14 and a Bash or Zsh shell. The default run uses local data and needs no credentials.

```sh
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pytest -q
python -m app.process
```

The CLI uses temporary SQLite storage and atomically replaces [the JSON export](outputs/routing_results.json) after success. It preserves input order and leaves the API database untouched. Each row contains `draft_id`, `status`, `net_total`, `effective_discount_pct`, `approver_id`, `specialist_review_flags` and `duplicate_of`. Amounts and percentages are two-decimal strings. Flags contain `line` and `reason`. Inapplicable values are `null`.

Start the development API in the same shell. If the project is already running on port 8000, reuse that instance.

```sh
python -m uvicorn app.main:app --reload --reload-dir app --reload-include '*.json'
```

Open [Swagger UI](http://127.0.0.1:8000/docs), or use another terminal to process the samples and inspect a quote.

```sh
base=http://127.0.0.1:8000
curl -fsS -X POST "$base/quotes/process-samples"
curl -fsS "$base/quotes"
curl -fsS "$base/quotes/DQ-24102"
curl -fsS "$base/quotes/DQ-24102/audit"
```

To **record a decision** on a fresh DQ-24102, run the following command. It approves S02's review and assigns the quote to U01. After U01 approves, S02 must sign off. Check `next_approver_id` before acting on a saved quote.

```sh
curl -fsS -X POST "$base/quotes/DQ-24102/approve" \
  -H 'X-User-Id: S02' -H 'Content-Type: application/json' \
  -d '{"reason":"Reviewed the quote"}'
```

| Endpoint | Behavior |
|---|---|
| `GET /drafts/{draft_id}/pricing`, `POST /pricing` | Preview pricing for a sample or supplied draft. |
| `GET /drafts/{draft_id}/approval-routing` | Preview the planned escalation, current reviewer and flags. |
| `POST /approval-routing` | Evaluate a supplied draft and save its duplicate-detection receipt. This endpoint does not create a decision workflow. |
| `POST /quotes/process-samples` | Save unseen samples and return all saved quotes in sample order. Repeating preserves earlier evaluations and decisions. |
| `GET /quotes`, `GET /quotes/{draft_id}` | List saved quotes or inspect the draft, pricing, inventory, initial routing and decisions. |
| `POST /quotes/{draft_id}/approve`, `POST /quotes/{draft_id}/reject` | Decide the current step using one `X-User-Id` header and an optional JSON body containing `reason`. |
| `GET /audit`, `GET /audit?draft_id=DQ-24102`, `GET /quotes/{draft_id}/audit` | Read committed events in order, globally or for one draft. |

To exercise HTTPX locally, start the [mock stock server](data/mock_stock_api.py) in a separate terminal from the repository root. Set `MOCK_FAILURE_RATE` to `0.1` to simulate intermittent 503 responses.

```sh
MOCK_FAILURE_RATE=0 .venv/bin/python data/mock_stock_api.py
```

Then run the batch with the mock. The same `STOCK_API_URL` setting works when starting Uvicorn.

```sh
STOCK_API_URL=http://127.0.0.1:8080 .venv/bin/python -m app.process
```

## Approach

**Pricing uses the official sample time** of October 12, 2026 at 09:30 Central (`America/Chicago`). Contract dates include both endpoints. A valid contract price takes precedence over list price. An expired contract without a current replacement triggers a flag and list pricing. Overlapping active contracts return HTTP 422.

The service applies the proposed discount to the selected prices. It uses `Decimal` and calculates effective discount as `(1 − unrounded net total / list total) × 100`. Approval comparisons use unrounded values. The displayed net total rounds half up to cents. For example, DQ-24107's proposed 12% discount becomes 15.38% against list after contract pricing, so it needs regional approval.

| Rule, evaluated in order | Required escalation |
|---|---|
| Effective discount above 25% | VP of Sales |
| Otherwise, effective discount above 15% or net total at least $25,000 | Customer's regional manager |
| Otherwise | Specialist only |

**The export describes the approval tier.** Its status values are `specialits_only` (the required spelling), `approver_required` and `duplicate`. The API tracks the live step separately. `approver_id` identifies the planned escalation, while `next_approver_id` identifies who can act now.

1. The assigned specialist confirms any flags. Specialist-only quotes can finish in one approval.
2. Escalated quotes move from `specialist_review_required` to `pending_approval`, then to `pending_specialist_signoff` after manager or VP approval.
3. Final sign-off sets `approved`. Rejection at any active step sets `rejected`. Duplicates never enter approval.

The preparer is the default specialist. Assignment follows `backup_approver_id` during inclusive absence dates. For DQ-24109, S03 reviews low confidence on line 3 and stale inventory on line 6 before U04 covers for the absent Central manager U02.

**Policy changes** start in [policy.json](app/approvals/policy.json). Change the discount and net thresholds, extraction confidence, export age, stock age or duplicate window there. For example, changing `manager_net_at_least` to `"30000.00"` moves the inclusive net threshold to $30,000. The VP discount threshold must exceed the manager threshold.

Run the suite and compare a fresh batch export with the baseline before deploying a rule change. Startup validates the file. Development reloads JSON automatically. Restart other instances to apply changes. Saved evaluations retain their original plan. In production, record the policy version with each evaluation and retain the prior version for rollback.

**Stubs** make local runs reproducible. CSVs stand in for reporting and the approver directory. The stock fixture is the default, with an optional HTTP mock. The local API trusts the caller's `X-User-Id`. Corporate authentication, live SAP access, notifications and production monitoring are outside this implementation.

## Reliability

- **Duplicate detection** compares the same `rfq_id` and matching part numbers, units and quantities within an inclusive 24-hour UTC window. Line order and numbering are irrelevant. Repeated lines count separately. DQ-24110 points to DQ-24102. SQLite serializes the receipt check and insert to prevent concurrent double routing.
- **Inventory calls** share a snapshot across the batch and request up to 50 distinct parts per call. HTTPX uses a 2-second connect timeout and 5-second read, write and pool timeouts. Transport failures and HTTP 408, 429, 500, 502, 503 and 504 get up to three attempts. Waits start at one second and double. A larger `retry_after_seconds` raises the delay, capped at 30 seconds.
- **Review flags** distinguish confirmed missing parts (`stock_not_found`), zero stock (`out_of_stock`), readings older than 24 hours (`stale_stock`) and unavailable or unverified results (`stock_unavailable`). Exhausted retries preserve pricing and escalation and flag affected lines. Confidence below 0.85 and reporting exports older than 36 hours also require review.
- **Decisions** recheck the saved assignment, role, region and backup eligibility against the imported directory. Missing identity returns 401, ineligible actors 403 and decisions on completed or duplicate quotes 409. A write transaction and unique constraint allow one decision per quote and step.
- **Persistence and audit** use `ridgeline.sqlite3`. Startup refreshes reference data while retaining receipts, quotes, decisions and history. Each committed action records its actor, UTC timestamp, draft ID, previous and new statuses, assignments and optional reason in the same transaction. An audit failure rolls back the action. Automated processing defaults to `system`. Reads, denied attempts and unchanged retries add no workflow events.

Tests use isolated SQLite databases, mocked HTTPX responses and simulated retry waits. They cover threshold boundaries, stock failures, backup permissions, concurrent decisions, restart recovery and rollback.

## Production

The diagram shows a proposed deployment. The local application currently runs as a single FastAPI service with SQLite.

```mermaid
flowchart TB
    Staff["Specialists and approvers"] --> Gateway["Internal gateway"]
    Gateway <-->|Corporate authentication via OIDC| IdP["Corporate identity provider"]
    subgraph Private["Private application network"]
        API["FastAPI replicas"]
        DB[("PostgreSQL")]
        Worker["Notification worker"]
        Monitor["Monitoring and alerts"]
        API -->|Quotes, decisions, audit and outbox| DB
        Worker -->|Claim committed outbox events| DB
        API -.->|Metrics, logs and traces| Monitor
        Worker -.->|Delivery metrics| Monitor
    end
    Gateway -->|Verified identity over private TLS| API
    API --> Link["Private connectivity via VPN or private endpoint"]
    Link -->|Read only| Reporting["SAP reporting export and approver directory"]
    Link -->|Read only| Stock["Stock API"]
    Worker -->|Assignment notifications| Channel["Corporate email or chat"]
```

**Deployment plan.** Build a versioned container in CI after tests and policy validation. Provision private networking, a secret store and managed PostgreSQL with backups. Port the SQLite repository and migrations, using row locks and unique constraints for competing decisions. Keep the quote, decision, audit event and notification outbox write in one transaction.

Have the gateway authenticate staff, discard supplied identity headers and map verified identities to approver IDs. Restrict quote and audit reads by role. Give integrations read-only credentials. Deploy to staging, replay the ten samples and simulate an inventory outage. Roll out gradually, watch error rates and keep the previous image and policy available for rollback. Use backward-compatible migrations and test database restores.

**Approval-time metrics** can be derived from UTC audit events grouped by draft and ordered by event ID. Use the actual processing timestamp as the start. The fixed sample clock is for policy evaluation.

| Metric | Calculation |
|---|---|
| Time to first review | First specialist decision time minus the initial `process` time |
| Approval time | Time of the first transition to `approved` minus `process` time. Track rejections separately. |
| Time per step | Decision time minus the timestamp that assigned the step. Separate initial review, escalation and final sign-off. |
| Open queue age | Current time minus the latest assignment time for each pending quote |

Exclude duplicates and preview receipts. Report median and 95th percentile by region and tier alongside volume and overdue counts. Compare with a pre-rollout baseline. Alert on aging queues, stale exports, exhausted inventory retries, audit write failures and undelivered notifications.

**Limitations and next two weeks.** The current workflow saves only sample drafts. It uses a fixed clock and synchronous inventory calls. Specialists can confirm or reject flagged lines, but cannot edit, substitute or remove them. A directory change can leave a saved assignment ineligible until it is reassigned.

| Time | Proposed improvements |
|---|---|
| Week 1 | Integrate corporate sign-in and role-based reads, add a production clock, port storage to PostgreSQL and test concurrent decisions and restore procedures in staging. |
| Week 2 | Pilot live draft intake, audited line edits with repricing and rerouting, and reassignment for changed availability. Add retryable notifications and an approval-time dashboard. Validate the pilot with specialists before widening access. |

GitHub Link: https://github.com/KevinBermudezC/ridgeline-quote-approvals