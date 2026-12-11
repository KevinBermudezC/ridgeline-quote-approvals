from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .errors import PricingError
from .models import Draft, QuotePricing
from .service import PricingService

router = APIRouter()


def register_pricing(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(PricingError)
    async def pricing_error(request: Request, exc: PricingError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})


def get_pricing_service(request: Request) -> PricingService:
    return request.app.state.pricing_service


Service = Annotated[PricingService, Depends(get_pricing_service)]


@router.post("/pricing")
def preview(draft: Draft, service: Service) -> QuotePricing:
    """Calculate a preview without changing a draft or approving a price."""
    return service.preview(draft)


@router.get("/drafts/{draft_id}/pricing")
def sample_pricing(draft_id: str, service: Service) -> QuotePricing:
    """Price one of the supplied extraction drafts."""
    result = service.preview_sample(draft_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return result
