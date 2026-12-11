from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.identity import OptionalActor

from .errors import RoutingError
from .models.approval_draft import ApprovalDraft
from .service import ApprovalService, Decision

router = APIRouter(tags=["Approvals"])


def register_approvals(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(RoutingError)
    async def routing_error(request: Request, exc: RoutingError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})


def get_service(request: Request) -> ApprovalService:
    return request.app.state.approval_service


Service = Annotated[ApprovalService, Depends(get_service)]


@router.get("/drafts/{draft_id}/approval-routing")
def route_sample(draft_id: str, service: Service) -> Decision:
    """Preview approval routing for one supplied draft."""
    decision = service.route_sample(draft_id)
    if decision is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return decision


@router.post("/approval-routing")
def route_draft(
    draft: ApprovalDraft, service: Service, actor: OptionalActor
) -> Decision:
    """Evaluate a draft and record its duplicate-detection receipt, without dispatching it."""
    return service.route(draft, actor or "system")
