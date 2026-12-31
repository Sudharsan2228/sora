from __future__ import annotations

import asyncio
import hmac
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

router = APIRouter(tags=["events"])


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except RuntimeError:
        pass


@router.websocket("/events")
async def event_stream(websocket: WebSocket) -> None:
    """Authenticated event stream.

    The first frame must be {"type":"auth","token":"...","since":<optional int>}.
    When ``since`` is present, persisted events with seq > since are replayed
    before live events. The client reconciles state from REST snapshots.

    When the auth frame also carries ``"presence": true`` the server sends a
    non-persisted ``agent.state`` snapshot (payload.snapshot = true) after the
    replay, so a reconnecting island always ends up on the true current state
    even if an older agent.state event is part of the replay. Snapshot frames
    do not advance the sequence number.
    """
    services = websocket.app.state.services
    await websocket.accept()

    try:
        auth: Any = await asyncio.wait_for(websocket.receive_json(), timeout=5.0)
    except (asyncio.TimeoutError, WebSocketDisconnect, ValueError, RuntimeError):
        await _close(websocket, 4408, "Authentication timeout or malformed frame")
        return

    if not isinstance(auth, dict) or auth.get("type") != "auth":
        await _close(websocket, 4401, "Authentication required")
        return

    token = auth.get("token")
    if not isinstance(token, str) or not hmac.compare_digest(token, services.settings.api_token):
        await _close(websocket, 4401, "Invalid token")
        return

    since_raw = auth.get("since")
    since: int | None = None
    if since_raw is not None:
        if isinstance(since_raw, bool) or not isinstance(since_raw, int) or since_raw < 0:
            await _close(websocket, 4400, "since must be a non-negative integer")
            return
        since = since_raw

    subscriber_id, queue = services.events.subscribe()
    last_sent = since
    try:
        if since is not None:
            for event in await services.events.replay(since):
                await websocket.send_json(event.to_dict())
                last_sent = event.seq
        if auth.get("presence") is True:
            snapshot = services.presence.snapshot()
            await websocket.send_json(
                {
                    "v": 1,
                    "seq": last_sent or 0,
                    "ts": snapshot["since"],
                    "type": "agent.state",
                    "conversation_id": snapshot["conversation_id"],
                    "turn_id": snapshot["turn_id"],
                    "payload": {
                        "state": snapshot["state"],
                        "previous": snapshot["state"],
                        "since": snapshot["since"],
                        "detail": snapshot["detail"],
                        "conversation_id": snapshot["conversation_id"],
                        "turn_id": snapshot["turn_id"],
                        "snapshot": True,
                    },
                }
            )
        while True:
            event = await queue.get()
            if last_sent is not None and event.seq <= last_sent:
                continue
            await websocket.send_json(event.to_dict())
            last_sent = event.seq
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        # Socket closed while sending.
        pass
    except Exception:
        logger.debug("Event stream ended with an error", exc_info=True)
    finally:
        services.events.unsubscribe(subscriber_id)
