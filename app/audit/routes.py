from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from .models.event import AuditEvent
from .service import AuditService

router = APIRouter(tags=["Audit"])


def get_service(request: Request) -> AuditService:
    return request.app.state.audit_service


Service = Annotated[AuditService, Depends(get_service)]


@router.get("/audit")
def list_events(service: Service, draft_id: str | None = None) -> list[AuditEvent]:
    """List committed workflow events in order, optionally filtered by draft."""
    return service.events(draft_id)


@router.get("/quotes/{draft_id}/audit")
def quote_history(draft_id: str, service: Service) -> list[AuditEvent]:
    """Return the audit history for one draft, oldest event first."""
    events = service.events(draft_id)
    if not events:
        raise HTTPException(404, "No audit history for this draft")
    return events
