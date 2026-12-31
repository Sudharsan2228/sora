from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Header, Request

from sora.core.errors import SoraError
from sora.services import Services


def get_services(request: Request) -> Services:
    return request.app.state.services


async def require_auth(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    services = get_services(request)
    if not authorization or not authorization.lower().startswith("bearer "):
        raise SoraError(
            "UNAUTHORIZED",
            "A valid bearer token is required.",
            status_code=401,
        )
    supplied = authorization[7:].strip()
    if not supplied or not hmac.compare_digest(supplied, services.settings.api_token):
        raise SoraError(
            "UNAUTHORIZED",
            "The bearer token is not valid.",
            status_code=401,
        )
