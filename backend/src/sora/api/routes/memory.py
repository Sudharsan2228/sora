from fastapi import APIRouter, Depends, Query, Request, Response

from sora.api.deps import get_services, require_auth
from sora.engines.memory import ConversationEpisode, MemoryDocument, MemoryInput, MemoryItem

router = APIRouter(prefix="/memory", tags=["memory"], dependencies=[Depends(require_auth)])


@router.get("", response_model=list[MemoryItem])
async def list_memory(request: Request, conversation_id: str | None = None,
                      limit: int = Query(default=100, ge=1, le=200)) -> list[MemoryItem]:
    return await get_services(request).memory.list(conversation_id, limit=limit)


@router.post("", response_model=MemoryItem)
async def save_memory(request: Request, body: MemoryInput) -> MemoryItem:
    return await get_services(request).memory.save(body)


@router.post("/document-drafts", response_model=MemoryItem, status_code=201)
async def propose_document(request: Request, body: MemoryDocument) -> MemoryItem:
    services = get_services(request)
    return await services.memory.propose_document(body, services.settings.workspace_path, services.structured)


@router.get("/search", response_model=list[MemoryItem])
async def search_memory(
    request: Request, q: str = Query(min_length=1, max_length=600), conversation_id: str = "",
    limit: int = Query(default=10, ge=1, le=40),
) -> list[MemoryItem]:
    return await get_services(request).memory.retrieve(q, conversation_id, limit=limit)


@router.post("/conversation-episodes", response_model=MemoryItem, status_code=201)
async def save_conversation_episode(request: Request, body: ConversationEpisode) -> MemoryItem:
    return await get_services(request).memory.save_conversation_episode(body)


@router.put("/{memory_id}", response_model=MemoryItem)
async def edit_memory(request: Request, memory_id: str, body: MemoryInput) -> MemoryItem:
    return await get_services(request).memory.save(body, memory_id=memory_id)


@router.delete("/{memory_id}", status_code=204)
async def forget_memory(request: Request, memory_id: str) -> Response:
    await get_services(request).memory.forget(memory_id)
    return Response(status_code=204)
