from typing import Annotated, Literal

from pydantic import BaseModel, Field

RequestKey = Annotated[str, Field(strict=True, min_length=1, max_length=128, pattern=r"\S")]
JobStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
PlanStatus = Literal["ready", "running", "paused", "completed", "failed", "cancelled", "discarded"]


class Accepted(BaseModel):
    jobId: str
    status: JobStatus
    statusUrl: str
    pollAfterSeconds: int


class Activity(BaseModel):
    code: str
    message: str


class PlanStepSnapshot(BaseModel):
    stepId: str
    title: str
    status: Literal["pending", "running", "completed", "failed", "interrupted"]
    summary: str | None
    startedAt: str | None
    endedAt: str | None


class PlanSnapshot(BaseModel):
    planId: str
    title: str
    status: PlanStatus
    currentStepId: str | None
    planRevision: int
    createdAt: str
    updatedAt: str
    steps: list[PlanStepSnapshot]


class JobSnapshot(BaseModel):
    jobId: str
    type: str
    status: JobStatus
    activity: Activity | None
    progress: dict | None
    details: dict | None
    message: str | None = None
    plan: PlanSnapshot | None = None
    result: dict | None
    error: dict | None
    createdAt: str
    startedAt: str | None
    updatedAt: str
    endedAt: str | None
    lastEventSeq: int


class Event(BaseModel):
    seq: int
    at: str
    type: str
    data: dict


class EventPage(BaseModel):
    events: list[Event]
    nextCursor: int
    hasMore: bool
    historyLost: bool
