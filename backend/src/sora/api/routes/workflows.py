from fastapi import APIRouter, Depends, Request

from sora.api.deps import get_services, require_auth
from sora.core.errors import NotFoundError, SoraError
from sora.core.ids import new_id
from sora.engines.skills.workflows import WorkflowOut, WorkflowReview, WorkflowRun, WorkflowSource
from sora.schemas import TaskOut

router = APIRouter(prefix="/workflows", tags=["workflows"], dependencies=[Depends(require_auth)])


@router.get("", response_model=list[WorkflowOut])
async def list_workflows(request: Request) -> list[WorkflowOut]:
    return await get_services(request).workflows.list()


@router.post("/candidates", response_model=WorkflowOut, status_code=201)
async def propose_workflow(request: Request, body: WorkflowSource) -> WorkflowOut:
    services = get_services(request)
    services.power.require_interaction_allowed()
    return await services.workflows.propose(body, budgets=services.settings.task_budgets())


@router.put("/{slug}/{version}/review", response_model=WorkflowOut)
async def review_workflow(request: Request, slug: str, version: int, body: WorkflowReview) -> WorkflowOut:
    services = get_services(request)
    async with services.workflows.version_lock(slug):
        item = await services.workflows.review(slug, version, body, services.settings.task_budgets())
        await services.audit.append(actor="user", action=f"workflow.{body.decision}", result=item.status,
                                    details={"slug": slug, "version": version, "review_hash": item.review_hash})
        return item


@router.post("/{slug}/{version}/runs", response_model=TaskOut, status_code=202)
async def run_workflow(request: Request, slug: str, version: int, body: WorkflowRun) -> TaskOut:
    services = get_services(request)
    services.power.require_interaction_allowed()
    if await services.repository.get_summary(body.conversation_id) is None:
        raise NotFoundError("Conversation not found.")
    async with services.workflows.version_lock(slug):
        workflow = await services.workflows.get(slug, version)
        if workflow.status != "enabled":
            raise SoraError("WORKFLOW_DISABLED", "Enable the reviewed workflow before running it.", status_code=409)
        budgets = services.settings.task_budgets().model_copy(update={"max_replans": 0})
        proposal = services.workflows.prepare(workflow, body.review_hash, budgets)
        if workflow.sandbox_steps is None:
            await services.workflows.test_isolated(proposal)
        return await services.orchestrator.queue_workflow(
            conversation_id=body.conversation_id, turn_id=new_id("trn"),
            objective=workflow.draft.name, workflow_ref=f"{slug}@{version}:{workflow.review_hash}",
            budgets=budgets, proposal=proposal,
        )
