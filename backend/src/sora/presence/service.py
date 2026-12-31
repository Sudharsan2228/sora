from __future__ import annotations

import asyncio
import logging
from typing import Any

from sora.core.events import EventBus
from sora.core.ids import utc_now
from sora.schemas import AgentState

logger = logging.getLogger(__name__)

AGENT_STATE_EVENT = "agent.state"

# States the user may wake from with keyboard or tray activation.
ACTIVATABLE_STATES: frozenset[AgentState] = frozenset({"dormant", "completed", "error"})
# States the user may send back to dormant. Busy states keep running.
DISMISSABLE_STATES: frozenset[AgentState] = frozenset({"activated", "completed", "error"})
BUSY_STATES: frozenset[AgentState] = frozenset(
    {"listening", "thinking", "speaking", "executing", "approval_required"}
)


class PresenceService:
    """Owns SORA's public activity state and publishes every transition.

    The island UI never guesses what SORA is doing: it subscribes to the
    ``agent.state`` events published here. All transitions are decided in
    this deterministic service, never by a language model. When a turn ends
    the service settles ``completed`` or ``error`` back to ``dormant`` after
    a dwell so the island can show the outcome before disappearing.
    """

    def __init__(
        self,
        events: EventBus,
        *,
        completed_dwell_seconds: float = 5.0,
        error_dwell_seconds: float = 12.0,
    ) -> None:
        self.events = events
        self._completed_dwell = completed_dwell_seconds
        self._error_dwell = error_dwell_seconds
        self._state: AgentState = "dormant"
        self._since = utc_now()
        self._detail: dict[str, Any] = {}
        self._conversation_id: str | None = None
        self._turn_id: str | None = None
        self._active_turn_id: str | None = None
        self._settle_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    def state(self) -> AgentState:
        return self._state

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self._state,
            "since": self._since,
            "detail": dict(self._detail),
            "conversation_id": self._conversation_id,
            "turn_id": self._turn_id,
        }

    # -- turn lifecycle (driven by TurnService) --------------------------------

    async def turn_begin(self, *, conversation_id: str, turn_id: str) -> None:
        async with self._lock:
            self._active_turn_id = turn_id
            await self._apply_locked(
                "thinking",
                detail={},
                conversation_id=conversation_id,
                turn_id=turn_id,
            )

    async def turn_streaming(self, *, conversation_id: str, turn_id: str) -> None:
        async with self._lock:
            if self._active_turn_id != turn_id:
                return
            await self._apply_locked(
                "speaking",
                detail={},
                conversation_id=conversation_id,
                turn_id=turn_id,
            )

    async def turn_completed(self, *, conversation_id: str, turn_id: str) -> None:
        async with self._lock:
            if self._active_turn_id != turn_id:
                return
            self._active_turn_id = None
            await self._apply_locked(
                "completed",
                detail={},
                conversation_id=conversation_id,
                turn_id=turn_id,
                settle_after=self._completed_dwell,
            )

    async def release_turn(self, *, turn_id: str) -> None:
        """Detach a finished turn without changing the public state.

        Used when a task turn hands control to a longer-lived busy state such
        as an approval request, so the island never flashes ``completed``
        before asking for approval.
        """
        async with self._lock:
            if self._active_turn_id == turn_id:
                self._active_turn_id = None

    async def turn_failed(
        self, *, conversation_id: str, turn_id: str, error: dict[str, Any]
    ) -> None:
        async with self._lock:
            if self._active_turn_id != turn_id:
                return
            self._active_turn_id = None
            await self._apply_locked(
                "error",
                detail={"error": dict(error)},
                conversation_id=conversation_id,
                turn_id=turn_id,
                settle_after=self._error_dwell,
            )

    # -- user intents (keyboard, clicks, tray, future wake word) ---------------

    async def activate(self) -> dict[str, Any]:
        """Wake the island. No-op while a turn is busy or already activated."""
        async with self._lock:
            if self._state in ACTIVATABLE_STATES:
                await self._apply_locked("activated", detail={})
            return self.snapshot()

    async def dismiss(self) -> dict[str, Any]:
        """Hide the island. Busy states keep running and are not dismissed."""
        async with self._lock:
            if self._state in DISMISSABLE_STATES:
                await self._apply_locked("dormant")
            return self.snapshot()

    # -- reserved transitions for later phases --------------------------------
    # The voice worker (listening) and the task engine (executing,
    # approval_required) will call these through explicit, deterministic
    # entry points. They are intentionally not reachable from Phase 1 code.

    async def set_busy_state(
        self,
        state: AgentState,
        *,
        detail: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        if state not in BUSY_STATES:
            raise ValueError(f"{state!r} is not a busy presence state")
        async with self._lock:
            await self._apply_locked(
                state,
                detail=detail or {},
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
            return self.snapshot()

    async def show_result(
        self,
        state: str,
        *,
        detail: dict[str, Any] | None = None,
        settle_after: float | None = None,
    ) -> None:
        """Show a terminal outcome produced outside a conversation turn.

        Used by background task runs (for example after an approval decision).
        Only ``completed`` and ``error`` are valid result states; the state
        settles back to dormant after the configured dwell.
        """
        if state not in ("completed", "error"):
            raise ValueError(f"{state!r} is not a result presence state")
        async with self._lock:
            if self._closed:
                return
            delay = (
                settle_after
                if settle_after is not None
                else (self._completed_dwell if state == "completed" else self._error_dwell)
            )
            await self._apply_locked(
                state,  # type: ignore[arg-type]
                detail=detail or {},
                settle_after=delay,
            )

    async def shutdown(self) -> None:
        async with self._lock:
            self._closed = True
            self._cancel_settle_locked()

    # -- internals -------------------------------------------------------------

    def _cancel_settle_locked(self) -> None:
        task = self._settle_task
        self._settle_task = None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    async def _apply_locked(
        self,
        state: AgentState,
        *,
        detail: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        turn_id: str | None = None,
        settle_after: float | None = None,
        only_from: AgentState | None = None,
    ) -> bool:
        if self._closed:
            return False
        if only_from is not None and self._state != only_from:
            return False
        next_detail = dict(detail or {})
        if (
            state == self._state
            and next_detail == self._detail
            and conversation_id == self._conversation_id
            and turn_id == self._turn_id
        ):
            return False

        previous = self._state
        self._cancel_settle_locked()
        now = utc_now()
        self._state = state
        self._since = now
        self._detail = next_detail
        self._conversation_id = conversation_id
        self._turn_id = turn_id
        if settle_after is not None and settle_after > 0:
            self._settle_task = asyncio.create_task(
                self._settle_after(settle_after, state),
                name=f"sora-presence-settle-{state}",
            )

        payload = {
            "state": state,
            "previous": previous,
            "since": now,
            "detail": next_detail,
            "conversation_id": conversation_id,
            "turn_id": turn_id,
        }
        try:
            await self.events.publish(
                AGENT_STATE_EVENT,
                payload,
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
        except Exception:
            logger.exception("Could not publish agent.state event")
        return True

    async def _settle_after(self, delay: float, expected: AgentState) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        try:
            async with self._lock:
                if self._closed:
                    return
                self._settle_task = None
                await self._apply_locked("dormant", only_from=expected)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("Presence settle task failed")
