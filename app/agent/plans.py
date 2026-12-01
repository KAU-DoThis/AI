from copy import deepcopy
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from app.core.jobs.store import now


def public_steps(steps):
    return [{key: step[key] for key in ("stepId", "title", "status", "summary", "startedAt", "endedAt")}
            for step in steps]


@dataclass
class Plan:
    user: int
    session: str
    title: str
    goal: str
    steps: list[dict]
    created_job: str
    plan_id: str = field(default_factory=lambda: str(uuid4()))
    revision: int = 1
    current_job: str | None = None
    current_step: str | None = None
    status: str = "ready"
    created: str = field(default_factory=now)
    updated: str = field(default_factory=now)
    touched: float = field(default_factory=monotonic)
    revisions: list = field(default_factory=list)

    def public_view(self, *, include_steps=True):
        data = dict(planId=self.plan_id, title=self.title, status=self.status, currentStepId=self.current_step,
                    planRevision=self.revision, createdAt=self.created, updatedAt=self.updated)
        if include_steps:
            data["steps"] = public_steps(self.steps)
        return data

    def view(self, history=True):
        data = self.public_view(include_steps=history)
        data.update(userId=self.user, sessionId=self.session, goal=self.goal,
                    createdJobId=self.created_job, currentJobId=self.current_job)
        if history:
            data["revisions"] = deepcopy(self.revisions)
        return data


def steps_for_revision(steps, previous=()):
    if not 1 <= len(steps) <= 128:
        raise ValueError("Expected 1..128 steps")
    old = {s["stepId"]: s for s in previous}
    seen = set()
    result = []
    for definition in steps:
        if not isinstance(definition, dict) or set(definition) - {"stepId", "title", "description"}:
            raise ValueError("Steps contain a title, optional description and optional existing stepId")
        title = definition.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 256:
            raise ValueError("Invalid step title")
        description = definition.get("description")
        if "description" in definition and (not isinstance(description, str) or not description.strip()):
            raise ValueError("Invalid step description")
        sid = definition.get("stepId")
        if "stepId" in definition and (sid not in old or sid in seen):
            raise ValueError("Invalid existing stepId")
        sid = sid or str(uuid4())
        seen.add(sid)
        if sid in old and old[sid]["title"] == title and old[sid]["description"] == description:
            result.append(deepcopy(old[sid]))
        else:
            result.append(dict(stepId=sid, title=title, description=description, status="pending",
                               startedAt=None, endedAt=None, summary=None))
    return result


class PlanStore:
    def __init__(self, settings):
        self.settings = settings
        self.plans: dict[str, Plan] = {}

    def prune(self):
        cutoff = monotonic() - self.settings.plan_ttl
        for pid, plan in list(self.plans.items()):
            if plan.current_job is None and plan.touched <= cutoff:
                del self.plans[pid]

    def create(self, user, session, job_id, title, goal, steps):
        self.prune()
        if len(self.plans) >= self.settings.plan_limit:
            raise ValueError("Plan capacity reached")
        if not user or not session or not title.strip() or not goal.strip():
            raise ValueError("Plan owner, title and goal required")
        plan = Plan(user, session, title, goal, steps_for_revision(steps), job_id)
        self.plans[plan.plan_id] = plan
        return plan

    def owned(self, pid, user, session):
        self.prune()
        plan = self.plans.get(pid)
        if not plan or (plan.user, plan.session) != (user, session):
            raise KeyError(pid)
        return plan

    def page(self, user, session, status, offset, limit):
        self.prune()
        items = [p for p in self.plans.values() if (p.user, p.session) == (user, session)
                 and (status is None or p.status == status)]
        return dict(plans=[p.view(False) for p in items[offset:offset + limit]],
                    hasMore=offset + limit < len(items))
