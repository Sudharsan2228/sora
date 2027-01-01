from __future__ import annotations

import json

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from sora.config import Settings
from sora.conversation.editor import EditorError, EditorService, editor_intent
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
from sora.engines.planning.planner import (
    DESKTOP_APPS, PlanProposal, desktop_app_id, explicit_app_launch, explicit_window_action,
    validate_plan_draft,
)
from sora.inference.base import ModelProvider
from sora.engines.memory import REMEMBER_REQUEST, MemoryStore, draft_memory
from sora.persistence.conversations import ConversationRepository
from sora.presence.service import PresenceService
from sora.schemas import ApprovalOut, ConversationSummary, MessageOut, Mode, TaskOut

if TYPE_CHECKING:
    from sora.voice.service import VoiceService, VoiceTurn

logger = logging.getLogger(__name__)

_AFFIRM = {"yes", "yeah", "go ahead", "proceed", "do it", "approve it", "confirm"}
_REJECT = {"no", "cancel", "stop", "don't do it", "reject", "never mind"}


def approval_prompt(approval: ApprovalOut) -> str:
    request = approval.request
    title = " ".join(str(request.get("title") or approval.capability).split()).rstrip(".?!")
    arguments = request.get("arguments") or {}
    target = next(
        (arguments[key] for key in ("path", "workspace_path", "app_id", "process_name", "probe")
         if isinstance(arguments.get(key), str)),
        "",
    )
    if target and target.casefold() not in title.casefold():
        title = f"{title} ({target})"
    if approval.risk != "R2":
        return f"Review this action in SORA: {title}."
    return f"Approve this action: {title}?"


def concise_spoken_text(display_text: str, *, max_words: int = 15) -> str:
    """Create a short, natural voice summary without exposing technical output."""
    text = " ".join(str(display_text or "").split())
    if not text:
        return ""

    forbidden_fragments = (
        "approval id", "permission id", "expires at", "task id", "turn id",
        "step id", "http://", "https://", "traceback", "process id",
    )
    lowered = text.lower()
    if any(fragment in lowered for fragment in forbidden_fragments):
        return "Approval needed." if "approval" in lowered or "permission" in lowered else "Action unavailable."

    sentence_end = text.find(".")
    first_sentence = text[:sentence_end + 1] if sentence_end >= 0 else text
    words = first_sentence.split()
    if len(words) > max_words:
        words = words[:max_words]
        while words and words[-1][-1:] in (",", ";", ":"):
            words[-1] = words[-1].rstrip(",;:")
        first_sentence = " ".join(words).rstrip(".,;:!?") + "."
    return first_sentence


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
        memory: MemoryStore | None = None,
        editor: EditorService | None = None,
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
        self.memory = memory
        self.editor = editor
        self._tasks: set[asyncio.Task[None]] = set()
        self._turn_slots = asyncio.Semaphore(2)
        self._cancellation_requested: dict[str, str | None] = {}

    @property
    def active(self) -> bool:
        return any(not task.done() for task in self._tasks)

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
        self._cancellation_requested[user_message.turn_id] = None
        task = asyncio.create_task(
            self._run_queued_turn(conversation, user_message),
            name=f"sora-turn-{user_message.turn_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._on_task_done)

    async def _run_queued_turn(self, conversation: ConversationSummary, user_message: MessageOut) -> None:
        try:
            async with self._turn_slots:
                await self._run_turn(conversation, user_message)
        finally:
            self._cancellation_requested.pop(user_message.turn_id, None)

    async def request_cancel(self, turn_id: str) -> bool:
        if turn_id not in self._cancellation_requested:
            return False
        task_id = self._cancellation_requested[turn_id]
        if task_id and task_id != "requested":
            task = await self.orchestrator.cancel_task(task_id)
            return task.status not in ("completed", "failed", "blocked")
        self._cancellation_requested[turn_id] = "requested"
        return True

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

    async def _memory_reply(
        self, statement: str, conversation_id: str, source_id: str,
    ) -> AsyncIterator[str]:
        assert self.memory is not None
        if len(statement) > 600 or not self.memory.safe_text(statement):
            yield "I couldn't create a memory draft. Keep it short and leave out credentials or secrets."
            return
        draft = await draft_memory(self.structured, statement)
        if await self.memory.propose(draft, statement=statement, conversation_id=conversation_id, source_id=source_id):
            yield "I drafted a memory for this chat. Open Manage memory from the SORA tray to review and save it."
        else:
            yield "I couldn't create a memory draft from that wording. You can add it in Manage memory."

    async def _approval_response(
        self, conversation_id: str, history: list[MessageOut], *, spoken: bool,
    ) -> tuple[str | None, TaskOut | None]:
        text = history[-1].content.casefold().replace("’", "'")
        phrase = " ".join(text.strip(" .!?").split())
        exact = phrase in _AFFIRM or phrase in _REJECT
        if not exact and not re.match(r"^(?:yes|yeah|no|confirm|proceed|go ahead)\b", phrase):
            return None, None
        pending = await self.orchestrator.tasks.list_approvals(
            conversation_id=conversation_id, status="pending", limit=2,
        )
        if not exact:
            return ("Please say yes or no, or use the approval controls.", None) if pending else (None, None)
        if not pending:
            return "There is no pending action to approve or reject.", None
        # Use the actual prompt delivered before this message, not whichever
        # approval happens to be newest when the turn reaches the queue.
        previous = history[-2] if len(history) > 1 else None
        offered_id = (previous.delivery or {}).get("approval_id") if previous and previous.role == "assistant" else None
        if len(pending) != 1 or pending[0].id != offered_id:
            return "Choose the action in SORA’s approval controls.", None
        approval = pending[0]
        try:
            result = await self.orchestrator.decide_approval(
                approval.id, decision="approved" if phrase in _AFFIRM else "rejected",
                channel="voice" if spoken else "text", resume_in_turn=True,
            )
        except SoraError as error:
            return error.message, None
        if result.approval.status == "rejected":
            return "Cancelled that action.", None
        return None, await self._run_action(history[-1].turn_id, result.task.id)

    async def _run_action(self, turn_id: str, task_id: str) -> TaskOut:
        if self._cancellation_requested.get(turn_id) == "requested":
            return await self.orchestrator.cancel_task(task_id)
        if turn_id in self._cancellation_requested:
            self._cancellation_requested[turn_id] = task_id
        return await self.orchestrator.run_task(task_id, drive_presence=True)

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
            # A newer message may have arrived while this turn waited for a slot.
            # Never let that message become the objective of the older turn.
            current = next((index for index, item in enumerate(history) if item.id == user_message.id), None)
            history = history[:current + 1] if current is not None else [user_message]

            if self._cancellation_requested.get(turn_id) == "requested":
                local_reply, resumed = "Cancelled.", None
            else:
                local_reply, resumed = await self._approval_response(
                    conversation_id, history, spoken=voice_turn is not None,
                )
            decision_messages = build_decision_messages(
                history,
                personality=self.personality,
                max_messages=self.settings.decision_context_messages,
                max_chars=min(self.settings.context_max_chars, 12_000),
            )
            remember = REMEMBER_REQUEST.fullmatch(user_message.content) if self.memory is not None else None
            local_speech: str | None = None
            proposal: PlanProposal | None = None
            budgets = self.settings.task_budgets()
            editor_action = editor_intent(user_message.content) if self.editor else None
            if self.editor and editor_action and local_reply is None and resumed is None and remember is None:
                editor_context = await self.editor.context(conversation_id)
                if (
                    editor_action.operation == "write"
                    or editor_context.get("document")
                    or editor_context.get("app") == "vscode"
                ):
                    try:
                        if editor_action.operation == "run":
                            draft = await self.editor.prepare_run(conversation_id, editor_action.value)
                            budgets = budgets.model_copy(update={"max_replans": 0, "max_attempts_per_step": 1})
                            proposal = validate_plan_draft(draft, registry=self.orchestrator.skills, budgets=budgets)
                        else:
                            local_reply, local_speech = await self.editor.handle(
                                conversation_id, editor_action,
                                lambda: self._cancellation_requested.get(turn_id) == "requested",
                            )
                    except EditorError as error:
                        local_reply = error.message
            app_id = explicit_app_launch(user_message.content)
            launch_requested = app_id is not None
            window = explicit_window_action(user_message.content)
            desktop_objective = f"Open {DESKTOP_APPS[app_id][0]}" if app_id else None
            if window and local_reply is None and resumed is None:
                operation, target = window
                if target in ("it", "that app", "that window"):
                    last_answer = history[-2] if len(history) > 1 and history[-2].role == "assistant" else None
                    app_id = (last_answer.delivery or {}).get("desktop_app_id") if last_answer else None
                else:
                    app_id = desktop_app_id(target.removesuffix(" window"))
                if app_id in DESKTOP_APPS and DESKTOP_APPS[app_id][1]:
                    desktop_objective = f"{operation.capitalize()} {DESKTOP_APPS[app_id][0]}"
                else:
                    local_reply = "Which application window do you mean?"
            if resumed is not None:
                decision = TurnDecision(route="task", mode=resumed.mode, objective=resumed.objective, confidence=1)
            elif local_reply is not None or remember is not None:
                decision = TurnDecision(route="converse", mode="casual", confidence=1)
            elif proposal is not None:
                decision = TurnDecision(route="task", mode="casual", objective=proposal.steps[0].title, confidence=1)
            elif desktop_objective is not None:
                decision = TurnDecision(
                    route="task", mode="casual", objective=desktop_objective, confidence=1,
                )
            else:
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
                if resumed is None:
                    task = await self.orchestrator.create_task(
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        objective=objective,
                        mode=effective_mode,
                        budgets=budgets,
                        proposal=proposal,
                    )
                    if proposal is not None and self.editor is not None:
                        await self.editor.context_update(conversation_id, last_run_task=task.id)
                    final = await self._run_action(turn_id, task.id)
                else:
                    task = final = resumed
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
                approval = await self.orchestrator.pending_step_approval(final) if awaiting_approval else None
                if voice_turn is not None:
                    if awaiting_approval:
                        await voice_turn.feed(approval_prompt(approval) if approval else "Check SORA’s approval controls.")
                    elif final.status == "completed" and launch_requested:
                        await voice_turn.feed(f"{DESKTOP_APPS[app_id][0]} is open.")
                    elif launch_requested and final.status in ("failed", "blocked"):
                        await voice_turn.feed(f"I couldn’t open {DESKTOP_APPS[app_id][0]}.")
                    elif final.status == "completed":
                        await voice_turn.feed("Done.")
                    elif final.status == "failed":
                        await voice_turn.feed("That failed.")
                    elif final.status == "blocked":
                        await voice_turn.feed("That is blocked.")
                    else:
                        await voice_turn.feed("Cancelled." if final.status == "cancelled" else "The action is still pending.")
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
                if approval is not None:
                    delivery["approval_id"] = approval.id
                if app_id is not None and desktop_objective is not None and final.status == "completed":
                    delivery["desktop_app_id"] = app_id
                    if self.editor is not None and launch_requested:
                        await self.editor.context_update(conversation_id, app=app_id)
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
            memories = []
            if self.memory is not None and remember is None and local_reply is None:
                try:
                    memories = await self.memory.retrieve(user_message.content, conversation_id)
                except Exception:
                    logger.exception("Memory retrieval was unavailable")
            memory_text = json.dumps(
                [{"label": item.label, "value": item.value} for item in memories], ensure_ascii=False
            ) if memories else None
            messages = build_converse_messages(
                history,
                mode=effective_mode,
                personality=self.personality,
                max_messages=self.settings.context_max_messages,
                max_chars=self.settings.context_max_chars - len(memory_text or ""),
                repetition=self.personality.repetition_directives(conversation_id),
                memory_text=memory_text,
            )
            async def fixed_reply() -> AsyncIterator[str]:
                assert local_reply is not None
                yield local_reply

            stream = fixed_reply() if local_reply is not None else (
                self._memory_reply(remember[1].strip(), conversation_id, user_message.id)
                if remember is not None
                else self.provider.stream_text(messages, temperature=self.settings.converse_temperature)
            )
            async for delta in stream:
                if self._cancellation_requested.get(turn_id) == "requested":
                    parts = ["Cancelled."]
                    break
                if not delta:
                    continue
                parts.append(delta)
                await self.events.publish(
                    "assistant.delta",
                    {"delta": delta},
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                )

            content = "".join(parts).strip()
            if not content:
                raise ModelError(
                    "MODEL_EMPTY_RESPONSE",
                    "The local model returned an empty reply.",
                    retryable=True,
                )

            self.personality.note_reply(conversation_id, content)
            if voice_turn is not None:
                # Keep detailed language-model text in the interface, but send only
                # a concise, natural voice summary to Kokoro. This prevents long
                # explanations and technical output from becoming spoken monologues.
                spoken = concise_spoken_text(local_speech or content)
                if spoken:
                    await voice_turn.feed(spoken)
                await voice_turn.finish()
            delivery = {
                "mode": effective_mode,
                "route": "converse",
                "voice_profile_id": None,
                "spoken": False,
            }
            if memories:
                delivery["memory_sources"] = [item.reference() for item in memories]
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
