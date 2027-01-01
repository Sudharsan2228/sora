from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from sora.api.deps import get_services, require_auth
from sora.api.schemas import ApprovalDecisionRequest, AuditVerifyOut
from sora.core.errors import NotFoundError
from sora.schemas import (
    ApprovalDecisionOut,
    ApprovalOut,
    ApprovalStatus,
    AuditRecordOut,
    SkillOut,
    TaskDetail,
    TaskOut,
    TimelineOut,
)

router = APIRouter(tags=["agent"], dependencies=[Depends(require_auth)])


# --------------------------------------------------------------------------- #
# Tasks
# --------------------------------------------------------------------------- #


@router.get("/tasks", response_model=list[TaskOut])
async def list_tasks(
    request: Request,
    conversation_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> list[TaskOut]:
    services = get_services(request)
    return await services.tasks.list_tasks(conversation_id=conversation_id, limit=limit)


@router.get("/tasks/{task_id}", response_model=TaskDetail)
async def get_task(request: Request, task_id: str) -> TaskDetail:
    services = get_services(request)
    detail = await services.orchestrator.get_task_detail(task_id)
    if detail is None:
        raise NotFoundError("Task not found.")
    return detail


@router.get("/tasks/{task_id}/timeline", response_model=TimelineOut)
async def get_task_timeline(request: Request, task_id: str) -> TimelineOut:
    services = get_services(request)
    task = await services.tasks.get_task(task_id)
    if task is None:
        raise NotFoundError("Task not found.")
    return await services.orchestrator.timeline(task_id)


@router.post("/tasks/{task_id}/pause", response_model=TaskOut)
async def pause_task(request: Request, task_id: str) -> TaskOut:
    return await get_services(request).orchestrator.pause_task(task_id)


@router.post("/tasks/{task_id}/resume", response_model=TaskOut)
async def resume_task(request: Request, task_id: str) -> TaskOut:
    return await get_services(request).orchestrator.resume_task(task_id)


@router.post("/tasks/{task_id}/cancel", response_model=TaskOut)
async def cancel_task(request: Request, task_id: str) -> TaskOut:
    return await get_services(request).orchestrator.cancel_task(task_id)


@router.post("/tasks/{task_id}/retry", response_model=TaskOut)
async def retry_task(request: Request, task_id: str) -> TaskOut:
    return await get_services(request).orchestrator.retry_task(task_id)


# --------------------------------------------------------------------------- #
# Approvals
# --------------------------------------------------------------------------- #


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(
    request: Request,
    task_id: str | None = None,
    conversation_id: str | None = None,
    status: ApprovalStatus | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[ApprovalOut]:
    services = get_services(request)
    return await services.tasks.list_approvals(
        task_id=task_id, conversation_id=conversation_id, status=status, limit=limit,
    )


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
async def get_approval(request: Request, approval_id: str) -> ApprovalOut:
    services = get_services(request)
    approval = await services.tasks.get_approval(approval_id)
    if approval is None:
        raise NotFoundError("Approval not found.")
    return approval


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalDecisionOut)
async def decide_approval(
    request: Request, approval_id: str, body: ApprovalDecisionRequest
) -> ApprovalDecisionOut:
    services = get_services(request)
    return await services.orchestrator.decide_approval(
        approval_id,
        decision=body.decision,
        decided_by="local-user",
        channel="ui",
    )


# --------------------------------------------------------------------------- #
# Skills
# --------------------------------------------------------------------------- #


@router.get("/skills", response_model=list[SkillOut])
async def list_skills(request: Request) -> list[SkillOut]:
    services = get_services(request)
    items = [services.skills.get_for_api(skill.manifest.slug) for skill in services.skills.list_registered()]
    return [SkillOut.model_validate(item) for item in items if item is not None]


@router.get("/skills/{slug}", response_model=SkillOut)
async def get_skill(request: Request, slug: str) -> SkillOut:
    services = get_services(request)
    item = services.skills.get_for_api(slug)
    if item is None:
        raise NotFoundError("Skill not found.")
    return SkillOut.model_validate(item)


# --------------------------------------------------------------------------- #
# Audit
# --------------------------------------------------------------------------- #


@router.get("/audit", response_model=list[AuditRecordOut])
async def list_audit(
    request: Request, limit: int = Query(default=100, ge=1, le=500)
) -> list[AuditRecordOut]:
    services = get_services(request)
    return await services.audit.list_recent(limit=limit)


@router.get("/audit/verify", response_model=AuditVerifyOut)
async def verify_audit(request: Request) -> AuditVerifyOut:
    services = get_services(request)
    result = await services.audit.verify_chain()
    return AuditVerifyOut(
        ok=bool(result.get("ok")),
        records=int(result.get("records", 0)),
        broken_at=result.get("broken_at"),
        reason=result.get("reason"),
        head=result.get("head"),
    )
