from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response

from app.core.internal_auth import require_internal_token
from app.core.jobs import AdmissionError
from app.modules.classifier.categories import CATEGORIES
from app.schemas.allocation import AllocationProposalRequest
from app.schemas.classify import CategoryOut, ClassifyRequest, InitialClassifyRequest
from app.schemas.coach_chat import CoachChatRequest
from app.schemas.coach_room import CoachRoomRequest
from app.schemas.messages import MessageGenerationRequest
from app.schemas.jobs import Accepted, ChatAccepted, EventPage, JobSnapshot, PlanStatus, UserAnswer

router = APIRouter(dependencies=[Depends(require_internal_token)])
Idempotency = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def submit(request, response, kind, body, key):
    body_key = getattr(body, "request_id", None)
    if key is not None and (not key.strip() or (body_key is not None and body_key != key)):
        raise HTTPException(422, detail="Invalid or inconsistent idempotency key")
    user, session = getattr(body, "user_id", None), getattr(body, "session_id", None)
    try:
        job, message = request.app.state.runtime.jobs.admit(kind, body, user=user, session=session, key=key or body_key)
    except AdmissionError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None
    url = f"/internal/ai/jobs/{job.job_id}"
    scope = {k: v for k, v in {"userId": user, "sessionId": session}.items() if v is not None}
    if scope:
        url += "?" + urlencode(scope)
    response.headers.update({"Location": url, "Retry-After": "1"})
    fields = dict(jobId=job.job_id, status=job.status, statusUrl=url, pollAfterSeconds=1)
    if message is not None:
        return ChatAccepted(**fields, messageId=message.message_id, messageSeq=message.seq, appended=message.seq > 1)
    return Accepted(**fields)


@router.post("/internal/ai/coach/room", status_code=202)
async def room(body: CoachRoomRequest, request: Request, response: Response, key: Idempotency = None) -> Accepted:
    return submit(request, response, "coach.room", body, key)


@router.post("/internal/ai/coach/chat", status_code=202)
async def chat(body: CoachChatRequest, request: Request, response: Response, key: Idempotency = None) -> ChatAccepted:
    return submit(request, response, "coach.chat", body, key)


@router.post("/internal/ai/messages/generate", status_code=202)
async def generate(body: MessageGenerationRequest, request: Request, response: Response,
                   key: Idempotency = None) -> Accepted:
    return submit(request, response, "messages.generate", body, key)


@router.post("/internal/ai/waiting-funds/allocation/propose", status_code=202)
async def propose_allocation(body: AllocationProposalRequest, request: Request, response: Response,
                             key: Idempotency = None) -> Accepted:
    return submit(request, response, "waiting_fund.allocation", body, key)


@router.post("/internal/v1/classify", status_code=202)
async def classify(body: ClassifyRequest, request: Request, response: Response, key: Idempotency = None) -> Accepted:
    return submit(request, response, "classify", body, key)


@router.post("/internal/v1/classify/initial", status_code=202)
async def initial(body: InitialClassifyRequest, request: Request, response: Response, key: Idempotency = None) -> Accepted:
    return submit(request, response, "classify.initial", body, key)


@router.get("/internal/v1/categories")
async def categories() -> list[CategoryOut]:
    return [CategoryOut(**c.__dict__) for c in CATEGORIES]


def lookup(request, jid, user, session):
    store = request.app.state.runtime.jobs.store
    store.prune()
    job = store.jobs.get(jid)
    if job is None or (job.user, job.session) != (user, session):
        raise HTTPException(404, detail="Job not found")
    return job


@router.get("/internal/ai/jobs/{jobId}", response_model=JobSnapshot, response_model_exclude_unset=True)
async def job(jobId: str, request: Request, userId: int | None = None, sessionId: str | None = None):
    return lookup(request, jobId, userId, sessionId).snapshot()


@router.get("/internal/ai/jobs/{jobId}/events", response_model=EventPage)
async def events(jobId: str, request: Request, userId: int | None = None, sessionId: str | None = None,
                 after: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    job = lookup(request, jobId, userId, sessionId)
    return request.app.state.runtime.jobs.store.page(job, after, limit)


@router.post("/internal/ai/jobs/{jobId}/cancel", response_model=JobSnapshot, response_model_exclude_unset=True)
async def cancel(jobId: str, request: Request, userId: int | None = None, sessionId: str | None = None):
    job = lookup(request, jobId, userId, sessionId)
    await request.app.state.runtime.jobs.cancel(job)
    return job.snapshot()


@router.post("/internal/ai/jobs/{jobId}/answer", response_model=JobSnapshot, response_model_exclude_unset=True)
async def answer(jobId: str, body: UserAnswer, request: Request, userId: int | None = None,
                 sessionId: str | None = None):
    job = lookup(request, jobId, userId, sessionId)
    try:
        request.app.state.runtime.jobs.answer(job, body.questionId, body.answer)
    except AdmissionError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code}) from None
    return job.snapshot()


@router.get("/internal/ai/users/{userId}/sessions/{sessionId:path}/plans")
async def plans(userId: int, sessionId: str, request: Request, offset: int = Query(0, ge=0),
                limit: int = Query(50, ge=1, le=100),
                status: PlanStatus | None = None):
    return request.app.state.runtime.plans.page(userId, sessionId, status, offset, limit)


@router.get("/internal/ai/plans/{planId}")
async def plan(planId: str, request: Request, userId: int, sessionId: str):
    try:
        return request.app.state.runtime.plans.owned(planId, userId, sessionId).view()
    except KeyError:
        raise HTTPException(404, detail="Plan not found") from None
