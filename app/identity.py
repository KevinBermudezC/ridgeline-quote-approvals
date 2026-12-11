"""Identity supplied by the upstream caller for workflow actions."""

from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request


def optional_actor(
    request: Request,
    user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
) -> str | None:
    if user_id is None:
        return None
    if not user_id.strip():
        raise HTTPException(401, "X-User-Id is required")
    if len(request.headers.getlist("X-User-Id")) != 1 or "," in user_id:
        raise HTTPException(400, "Supply exactly one X-User-Id")
    return user_id.strip()


OptionalActor = Annotated[str | None, Depends(optional_actor)]


def require_actor(actor: OptionalActor) -> str:
    if actor is None:
        raise HTTPException(401, "X-User-Id is required")
    return actor


Actor = Annotated[str, Depends(require_actor)]
