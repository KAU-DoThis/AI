from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

RequestKey = Annotated[str, Field(strict=True, min_length=1, max_length=128, pattern=r"\S")]
JobStatus = Literal["queued", "running", "waiting_for_user", "completed", "failed", "cancelled"]
PlanStatus = Literal["ready", "running", "paused", "completed", "failed", "cancelled", "discarded"]
QuestionOption = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256, pattern=r"\S")]


class QuestionInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512, pattern=r"\S")]
    options: list[QuestionOption] = Field(
        default_factory=list, max_length=10, json_schema_extra={"uniqueItems": True}
    )
    allowFreeText: bool = Field(default=True, description="false이면 선택지를 하나 이상 제공하고 그중에서만 답을 받는다.")

    @model_validator(mode="after")
    def check_choices(self):
        if not self.allowFreeText and not self.options:
            raise ValueError("At least one option is required when free text is disabled")
        if len(self.options) != len(set(self.options)):
            raise ValueError("Question options must be distinct")
        return self


class QuestionInteraction(QuestionInput):
    type: Literal["question"]
    questionId: RequestKey


class UserAnswer(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    questionId: RequestKey
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"\S")]


class Accepted(BaseModel):
    jobId: str
    status: JobStatus
    statusUrl: str
    pollAfterSeconds: int


class ChatAccepted(Accepted):
    messageId: str
    messageSeq: int
    appended: bool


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
    interaction: QuestionInteraction | None = None
    result: dict | None
    error: dict | None
    createdAt: str
    startedAt: str | None
    updatedAt: str
    endedAt: str | None
    lastEventSeq: int
    acceptedInputSeq: int | None = None
    appliedInputSeq: int | None = None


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
