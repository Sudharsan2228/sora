from __future__ import annotations

from fastapi import APIRouter, Depends, Request

import aiosqlite

from sora.api.deps import get_services, require_auth
from sora.api.schemas import (
    ConversationCreateRequest,
    ConversationUpdateRequest,
    MessageAccepted,
    MessageCreateRequest,
)
from sora.core.errors import NotFoundError, SoraError
from sora.core.ids import new_id
from sora.schemas import ConversationDetail, ConversationSummary, Mode

router = APIRouter(prefix="/conversations", tags=["conversations"], dependencies=[Depends(require_auth)])


@router.get("", response_model=list[ConversationSummary])
async def list_conversations(request: Request) -> list[ConversationSummary]:
    services = get_services(request)
    return await services.repository.list()


@router.post("", response_model=ConversationSummary, status_code=201)
async def create_conversation(
    request: Request, body: ConversationCreateRequest | None = None
) -> ConversationSummary:
    services = get_services(request)
    return await services.repository.create(title=body.title if body else None)


@router.get("/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(request: Request, conversation_id: str) -> ConversationDetail:
    services = get_services(request)
    detail = await services.repository.get_detail(conversation_id)
    if detail is None:
        raise NotFoundError("Conversation not found.")
    return detail


@router.patch("/{conversation_id}", response_model=ConversationSummary)
async def update_conversation(
    request: Request, conversation_id: str, body: ConversationUpdateRequest
) -> ConversationSummary:
    services = get_services(request)
    mode_override: Mode | None = None if body.mode_override == "auto" else body.mode_override
    updated = await services.repository.update_mode_override(conversation_id, mode_override)
    if updated is None:
        raise NotFoundError("Conversation not found.")
    if mode_override is None:
        services.personality.clear_override(conversation_id)
    await services.events.publish(
        "conversation.updated",
        {"conversation": updated.model_dump(mode="json")},
        conversation_id=updated.id,
    )
    return updated


@router.post("/{conversation_id}/messages", response_model=MessageAccepted, status_code=202)
async def create_message(
    request: Request, conversation_id: str, body: MessageCreateRequest
) -> MessageAccepted:
    services = get_services(request)
    conversation = await services.repository.get_summary(conversation_id)
    if conversation is None:
        raise NotFoundError("Conversation not found.")

    existing = await services.repository.get_user_message_by_client_id(
        conversation_id, body.client_message_id
    )
    if existing is not None:
        return MessageAccepted(
            conversation_id=conversation_id,
            turn_id=existing.turn_id,
            user_message=existing,
            duplicate=True,
        )

    content = body.content.strip()
    if not content:
        raise SoraError("INVALID_MESSAGE", "Message content cannot be empty.", status_code=422)
    limit = services.settings.max_user_message_chars
    if len(content) > limit:
        raise SoraError(
            "MESSAGE_TOO_LONG",
            f"Messages are limited to {limit} characters.",
            status_code=422,
            details={"limit": limit, "length": len(content)},
        )

    services.power.require_interaction_allowed()
    turn_id = new_id("trn")
    try:
        user_message = await services.repository.add_user_message(
            conversation_id, turn_id, content, body.client_message_id
        )
    except aiosqlite.IntegrityError:
        existing = await services.repository.get_user_message_by_client_id(
            conversation_id, body.client_message_id
        )
        if existing is None:
            raise
        return MessageAccepted(
            conversation_id=conversation_id,
            turn_id=existing.turn_id,
            user_message=existing,
            duplicate=True,
        )

    await services.events.publish(
        "message.created",
        {"message": user_message.model_dump(mode="json")},
        conversation_id=conversation_id,
        turn_id=turn_id,
    )
    services.turns.submit(conversation, user_message)
    return MessageAccepted(
        conversation_id=conversation_id,
        turn_id=turn_id,
        user_message=user_message,
        duplicate=False,
    )
