from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from app.identity import Actor, OptionalActor

from .errors import QuoteError
from .models.decision_request import DecisionRequest
from .models.detail import QuoteDetail
from .models.summary import QuoteSummary
from .service import QuoteService

router = APIRouter(prefix="/quotes", tags=["Quotes"])


def register_quotes(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(QuoteError)
    async def quote_error(request: Request, exc: QuoteError) -> JSONResponse:
        codes = {"missing": 404, "forbidden": 403, "conflict": 409}
        return JSONResponse(status_code=codes[exc.kind], content={"detail": str(exc)})


def get_service(request: Request) -> QuoteService:
    return request.app.state.quote_service


Service = Annotated[QuoteService, Depends(get_service)]


@router.post("/process-samples")
def process_samples(service: Service, actor: OptionalActor) -> list[QuoteSummary]:
    """Process unsaved drafts and return all quotes in sample order."""
    return service.process_samples(actor or "system")


@router.get("")
def list_quotes(service: Service) -> list[QuoteSummary]:
    """List persisted quotes and their current assignments."""
    return service.list_quotes()


@router.get("/{draft_id}")
def get_quote(draft_id: str, service: Service) -> QuoteDetail:
    """Return the original evaluation, current state, and decision history."""
    return service.get_quote(draft_id)


@router.post("/{draft_id}/approve")
def approve(
    draft_id: str,
    service: Service,
    actor: Actor,
    decision: DecisionRequest | None = None,
) -> QuoteDetail:
    """Approve the current step, confirming any flagged lines as submitted."""
    return service.decide(draft_id, "approve", actor, decision)


@router.post("/{draft_id}/reject")
def reject(
    draft_id: str,
    service: Service,
    actor: Actor,
    decision: DecisionRequest | None = None,
) -> QuoteDetail:
    """Reject the quote at its current step."""
    return service.decide(draft_id, "reject", actor, decision)
