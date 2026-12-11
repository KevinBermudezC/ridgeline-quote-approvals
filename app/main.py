import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from .approvals.models.policy import POLICY_FILE, ApprovalPolicy
from .approvals.routes import register_approvals
from .approvals.service import ApprovalService, load_drafts
from .approvals.stock import stock_source
from .audit.routes import router as audit_router
from .audit.service import AuditService
from .database import DATA, DATABASE, load_export
from .pricing.routes import register_pricing
from .pricing.service import PricingService
from .quotes.routes import register_quotes
from .quotes.service import QuoteService


def create_app(
    database: Path = DATABASE,
    data_dir: Path = DATA,
    policy_path: Path = POLICY_FILE,
    stock_api_url: str | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        policy = ApprovalPolicy.load(policy_path)
        drafts = load_drafts(data_dir / "draft_quotes.json")
        load_export(database, data_dir / "reporting_db")
        with stock_source(data_dir, stock_api_url) as lookup:
            app.state.pricing_service = PricingService(
                database, drafts, policy.pricing_review
            )
            app.state.approval_service = ApprovalService(
                database, drafts, policy, lookup
            )
            app.state.quote_service = QuoteService(app.state.approval_service)
            app.state.audit_service = AuditService(database)
            yield

    app = FastAPI(title="Ridgeline Quote Approvals", lifespan=lifespan)
    register_pricing(app)
    register_approvals(app)
    register_quotes(app)
    app.include_router(audit_router)
    return app


app = create_app(stock_api_url=os.getenv("STOCK_API_URL"))
