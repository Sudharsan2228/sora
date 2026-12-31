from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from sora.api.deps import get_services, require_auth
from sora.api.schemas import PresenceOut

router = APIRouter(prefix="/presence", tags=["presence"], dependencies=[Depends(require_auth)])


@router.get("", response_model=PresenceOut)
async def get_presence(request: Request) -> PresenceOut:
    """Current public activity state of SORA (the island's source of truth)."""
    return PresenceOut(**get_services(request).presence.snapshot())


@router.post("/activate", response_model=PresenceOut)
async def activate_presence(request: Request) -> PresenceOut:
    """Wake the island from dormant (or reopen it from completed/error)."""
    return PresenceOut(**await get_services(request).presence.activate())


@router.post("/dismiss", response_model=PresenceOut)
async def dismiss_presence(request: Request) -> PresenceOut:
    """Hide the island. Busy states (thinking, speaking, ...) keep running."""
    return PresenceOut(**await get_services(request).presence.dismiss())
