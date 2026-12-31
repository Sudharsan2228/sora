from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from sora.config import Settings
from sora.core.errors import ModelError, SoraError, StructuredOutputError
from sora.core.events import EventBus
from sora.engines.cognitive.personality import (
    OVERRIDE_CLEAR,
    PersonalityController,
    detect_explicit_override,
)
from sora.engines.cognitive.prompts import (
    build_converse_messages,
    build_decision_messages,
)
from sora.engines.cognitive.schemas import TurnDecision
from sora.engines.cognitive.structured import StructuredGenerator
from sora.engines.orchestration.orchestrator import Orchestrator
from sora.inference.base import ModelProvider
from sora.persistence.conversations import ConversationRepository
from sora.presence.service import PresenceService
from sora.schemas import ConversationSummary, MessageOut, Mode

if TYPE_CHECKING:
    from sora.voice.service import VoiceService, VoiceTurn

logger = logging.getLogger(__name__)


class TurnService:
    """Runs one background task per user turn and publishes lifecycle events."""

    def __init__(
        self,
        *,
        settings: Settings,
        repository: ConversationRepository,
        events: EventBus,
        provider: ModelProvider,
        structured: StructuredGenerator,
        personality: PersonalityController,
        presence: PresenceService,
        orchestrator: Orchestrator,
        voice: "VoiceService | None" = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.events = events
        self.provider = provider
        self.structured = structured
        self.personality = personality
        self.presence = presence
        self.orchestrator = orchestrator
        self.voice = voice
        self._tasks: set[asyncio.Task[None]] = set()

    def attach_voice(self, voice: "VoiceService | None") -> None:
        self.voice = voice

    async def _apply_explicit_override(
        self, conversation: ConversationSummary, content: str
    ) -> Mode | None:
        """Persist an explicit spoken/text mode instruction before routing.

        "Focus mode" or "explain in detail" changes the conversation override
        immediately; "auto mode" clears it. Ordinary phrases like "focus on
        the second point" do not match.
        """

        override = conversation.mode_override
        explicit = detect_explicit_override(content)
        if explicit is None:
            return override
        if explicit == OVERRIDE_CLEAR:
            if override is not None:
                updated = await self.repository.update_mode_override(conversation.id, None)
                if updated is not None:
                    await self.events.publish(
                        "conversation.updated",
                        {"conversation": updated.model_dump(mode="json"), "reason": "explicit_mode_auto"},
                        conversation_id=conversation.id,
                    )
            self.personality.clear_override(conversation.id)
            return None
        if explicit != override:
            updated = await self.repository.update_mode_override(conversation.id, explicit)
            if updated is not None:
                await self.events.publish(
                    "conversation.updated",
                    {"conversation": updated.model_dump(mode="json"), "reason": "explicit_mode"},
                    conversation_id=conversation.id,
                )
        return explicit

    def submit(self, conversation: ConversationSummary, user_message: MessageOut) -> None:
        task = asyncio.create_task(
            self._run_turn(conversation, user_message),
            name=f"sora-turn-{user_message.turn_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Turn task crashed unexpectedly", exc_info=exc)

    async def shutdown(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _public_error(self, exc: Exception) -> dict[str, Any]:
        if isinstance(exc, SoraError):
            return {
                "code": exc.code,
                "message": exc.message,
                "retryable": exc.retryable,
            }
        logger.exception("Unexpected error while handling a turn", exc_info=exc)
        return {
            "code": "INTERNAL_ERROR",
            "message": "SORA hit an internal error while handling this turn.",
            "retryable": True,
        }

    async def _run_turn(self, conversation: ConversationSummary, user_message: MessageOut) -> None:
        conversation_id = conversation.id
        turn_id = user_message.turn_id
        effective_mode: Mode | None = conversation.mode_override
        parts: list[str] = []
        voice_turn: "VoiceTurn | None" = (
            self.voice.turn_for(turn_id) if self.voice is not None else None
        )

        try:
            await self.presence.turn_begin(conversation_id=conversation_id, turn_id=turn_id)
            mode_override = await self._apply_explicit_override(conversation, user_message.content)
            await self.events.publish(
                "turn.started",
                {"message_id": user_message.id},
                conversation_id=conversation_id,
                turn_id=turn_id,
            )

            history = await self.repository.list_context_messages(
                conversation_id, self.settings.context_max_messages
            )

            decision_messages = build_decision_messages(
                history,
                personality=self.personality,
                max_messages=self.settings.decision_context_messages,
                max_chars=min(self.settings.context_max_chars, 12_000),
            )
            decision = await self.structured.generate(
                decision_messages,
                TurnDecision,
                schema_name="turn_decision",
                temperature=self.settings.decision_temperature,
            )
            effective_mode = self.personality.resolve_for_conversation(
                conversation_id, decision.mode, mode_override
            )
            if voice_turn is not None:
                voice_turn.mode = effective_mode

            await self.events.publish(
                "assistant.started",
                {"mode": effective_mode, "route": decision.route},
                conversation_id=conversation_id,
                turn_id=turn_id,
            )

            if decision.route == "task":
                objective = decision.objective or ""
                task = await self.orchestrator.create_task(
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    objective=objective,
                    mode=effective_mode,
                    budgets=self.settings.task_budgets(),
                )
                final = await self.orchestrator.run_task(task.id, drive_presence=True)
                content = await self.orchestrator.build_summary(final)
                parts.append(content)
                await self.events.publish(
                    "assistant.delta",
                    {"delta": content},
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    task_id=task.id,
                )
                terminal = final.status in ("completed", "failed", "blocked", "cancelled")
                awaiting_approval = final.status == "awaiting_approval"
                if voice_turn is not None:
                    await voice_turn.feed(content)
                    await voice_turn.finish()
                delivery = {
                    "mode": effective_mode,
                    "route": "task",
                    "objective": objective,
                    "task_id": task.id,
                    "task_status": final.status,
                    "task_execution_enabled": True,
                    "task_final": terminal,
                    "voice_profile_id": None,
                    "spoken": False,
                }
                if voice_turn is not None:
                    delivery.update(voice_turn.delivery())
                if awaiting_approval:
                    # The turn is over, but the task is still active and needs
                    # the user. Publish the approval state before the transcript
                    # message so clients that react to the message already see
                    # the correct presence state.
                    await self.presence.release_turn(turn_id=turn_id)
                    await self.orchestrator.show_approval_presence(task.id)
                message = await self.repository.add_assistant_message(
                    conversation_id,
                    turn_id,
                    content,
                    route="task",
                    mode=effective_mode,
                    delivery=delivery,
                )
                await self.events.publish(
                    "assistant.completed",
                    {"message": message.model_dump(mode="json")},
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    task_id=task.id,
                )
                if not awaiting_approval and voice_turn is None:
                    await self.presence.turn_completed(
                        conversation_id=conversation_id, turn_id=turn_id
                    )
                return

            if voice_turn is None:
                await self.presence.turn_streaming(conversation_id=conversation_id, turn_id=turn_id)
            messages = build_converse_messages(
                history,
                mode=effective_mode,
                personality=self.personality,
                max_messages=self.settings.context_max_messages,
                max_chars=self.settings.context_max_chars,
                repetition=self.personality.repetition_directives(conversation_id),
            )
            async for delta in self.provider.stream_text(
                messages, temperature=self.settings.converse_temperature
            ):
                if not delta:
                    continue
                parts.append(delta)
                await self.events.publish(
                    "assistant.delta",
                    {"delta": delta},
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                )
                if voice_turn is not None:
                    # Text streaming never blocks on synthesis: the chunker only
                    # enqueues complete phrases, and the worker hand-off is quick.
                    await voice_turn.feed(delta)

            content = "".join(parts).strip()
            if not content:
                raise ModelError(
                    "MODEL_EMPTY_RESPONSE",
                    "The local model returned an empty reply.",
                    retryable=True,
                )

            self.personality.note_reply(conversation_id, content)
            if voice_turn is not None:
                await voice_turn.finish()
            delivery = {
                "mode": effective_mode,
                "route": "converse",
                "voice_profile_id": None,
                "spoken": False,
            }
            if voice_turn is not None:
                delivery.update(voice_turn.delivery())
            message = await self.repository.add_assistant_message(
                conversation_id,
                turn_id,
                content,
                route="converse",
                mode=effective_mode,
                delivery=delivery,
            )
            await self.events.publish(
                "assistant.completed",
                {"message": message.model_dump(mode="json")},
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
            if voice_turn is None:
                await self.presence.turn_completed(conversation_id=conversation_id, turn_id=turn_id)
        except asyncio.CancelledError:
            if voice_turn is not None and not voice_turn.finished:
                await voice_turn.abort("cancelled")
            raise
        except Exception as exc:
            await self._fail_turn(
                conversation_id=conversation_id,
                turn_id=turn_id,
                mode=effective_mode,
                partial_content="".join(parts),
                exc=exc,
                voice_turn=voice_turn,
            )

    async def _fail_turn(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        mode: Mode | None,
        partial_content: str,
        exc: Exception,
        voice_turn: "VoiceTurn | None" = None,
    ) -> None:
        public_error = self._public_error(exc)
        message: MessageOut | None = None
        delivery: dict[str, Any] | None = None
        if voice_turn is not None and not voice_turn.finished:
            try:
                await voice_turn.abort("turn_failed")
            except Exception:
                logger.debug("could not abort voice speech after turn failure", exc_info=True)
        if mode is not None:
            delivery = {
                "mode": mode,
                "route": None,
                "voice_profile_id": None,
                "spoken": False,
            }
            if voice_turn is not None:
                delivery.update(voice_turn.delivery())
        try:
            message = await self.repository.add_assistant_message(
                conversation_id,
                turn_id,
                partial_content,
                status="error",
                route=None,
                mode=mode,
                delivery=delivery,
                error=public_error,
            )
        except Exception:
            logger.exception("Could not persist failed assistant message")

        try:
            await self.events.publish(
                "turn.failed",
                {
                    "error": public_error,
                    "message": message.model_dump(mode="json") if message else None,
                },
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
        except Exception:
            logger.exception("Could not publish turn.failed event")

        try:
            await self.presence.turn_failed(
                conversation_id=conversation_id, turn_id=turn_id, error=public_error
            )
        except Exception:
            logger.exception("Could not update presence after a failed turn")
