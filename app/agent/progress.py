from copy import deepcopy
from time import monotonic

from app.agent.plans import public_steps, steps_for_revision
from app.core.jobs.store import now

_ACTIVITIES = {"working": "요청을 처리하고 있어요.", "waiting_for_model": "모델 응답을 기다리고 있어요."}


class Progress:
    """One reporter per service invocation. Store only whitelisted execution metadata."""
    def __init__(self, ctx, plans):
        self.ctx, self.plans = ctx, plans
        self.plan = None
        self.private_plan = False

    def _public_plan(self, title, goal, steps, message):
        if not self.private_plan:
            return title, goal, steps, message
        # The agent keeps its own instructions. Never persist model-provided
        # titles or descriptions derived from transaction evidence on replan.
        public = [{**({"stepId": s["stepId"]} if "stepId" in s else {}),
                   "title": f"요청 확인 {n}단계"} for n, s in enumerate(steps, 1)]
        return "금융 요청 확인", "금융 요청 확인", public, "요청에 필요한 정보를 확인하고 있어요."

    def activity(self, code):
        self.ctx.activity(code, _ACTIVITIES[code])

    def model(self, state):
        if state not in {"request", "response", "failed"}:
            raise ValueError("Invalid model event")
        self.activity("waiting_for_model" if state == "request" else "working")
        self.ctx.event("model." + state)

    def tool(self, name, state):
        self.ctx.event("tool." + state, name=name)

    def _record(self, kind, step_id=None, *, message=None):
        plan = self.plan
        plan.updated, plan.touched = now(), monotonic()
        self.ctx.plan_changed(kind, plan.public_view(), step_id=step_id, message=message)

    def create_plan(self, title, goal, steps, *, message=None):
        job = self.ctx.job
        if self.plan or not self.ctx.active:
            raise ValueError("Plan creation requires a running job without an attached plan")
        if message is not None and (not isinstance(message, str) or not message.strip()):
            raise ValueError("Invalid plan message")
        title, goal, steps, message = self._public_plan(title, goal, steps, message)
        plan = self.plans.create(job.user, job.session, job.job_id, title, goal, steps)
        self.plan = plan
        plan.current_job = job.job_id
        plan.status = "running"
        self._record("plan.created", message=message)
        return plan.plan_id

    def attach_plan(self, plan_id):
        job = self.ctx.job
        plan = self.plans.owned(plan_id, job.user, job.session)
        if (not self.ctx.active or self.plan or plan.current_job
                or plan.status in {"failed", "cancelled", "discarded"}):
            raise ValueError("Plan unavailable")
        self.plan = plan
        plan.current_job = job.job_id
        plan.status = "running"
        self._record("plan.attached")

    def interrupt_remaining(self):
        """Close unfinished steps before the planner evaluates new user input."""
        plan = self.plan
        if not plan or not self.ctx.active:
            raise ValueError("Cannot interrupt an inactive plan")
        summary = "새 사용자 입력으로 이 단계의 실행을 중단했어요."
        if plan.current_step:
            self._end_current("interrupted", summary)
        for step in plan.steps:
            if step["status"] == "pending":
                step.update(status="interrupted", summary=summary, endedAt=now())
                self._record("step.interrupted", step["stepId"])

    def revise_plan(self, title, steps, *, goal=None, message=None):
        plan = self.plan
        if not plan or not self.ctx.active or plan.current_step or not title.strip() or plan.revision >= 64:
            raise ValueError("Cannot revise plan")
        title, goal, steps, message = self._public_plan(title, goal, steps, message)
        updated = steps_for_revision(steps, plan.steps)
        plan.revisions.append(dict(planRevision=plan.revision, title=plan.title, goal=plan.goal,
                                   steps=public_steps(plan.steps)))
        plan.title, plan.steps = title, updated
        if goal is not None:
            plan.goal = goal
        plan.revision += 1
        self._record("plan.revised", message=message)

    def steps(self):
        if not self.plan:
            raise ValueError("No attached plan")
        return deepcopy(self.plan.steps)

    def _end_current(self, state, summary):
        plan = self.plan
        step = next(s for s in plan.steps if s["stepId"] == plan.current_step)
        step.update(status=state, summary=summary, endedAt=now())
        plan.current_step = None
        self._record("step." + state, step["stepId"])

    def step(self, step_id, state, *, summary=None):
        plan = self.plan
        if not plan or not self.ctx.active or state not in {"running", "completed", "failed"}:
            raise ValueError("Invalid step transition")
        if summary is not None and (not isinstance(summary, str) or not summary.strip() or len(summary) > 256):
            raise ValueError("Invalid public step summary")
        if state == "running":
            step = next((s for s in plan.steps if s["stepId"] == step_id), None)
            if plan.current_step or not step or step["status"] not in {"pending", "failed", "interrupted"}:
                raise ValueError("Step unavailable")
            plan.current_step = step_id
            step.update(status="running", summary=None, startedAt=now(), endedAt=None)
            self._record("step.running", step_id)
        elif plan.current_step is None or plan.current_step != step_id:
            raise ValueError("Step has not started")
        else:
            self._end_current(state, summary)

    def discard_plan(self):
        if not self.ctx.active:
            raise ValueError("Cannot discard an inactive job's plan")
        self.release(discard=True)

    def release(self, *, discard=False, outcome=None):
        if plan := self.plan:
            if plan.current_step:
                if outcome == "failed":
                    self._end_current("failed", "단계를 완료하지 못했어요.")
                else:
                    self._end_current("interrupted", "단계가 중단되었어요.")
            plan.current_job = None
            if discard:
                plan.status = "discarded"
            elif outcome in {"failed", "cancelled"}:
                plan.status = outcome
            else:
                plan.status = "completed" if all(s["status"] == "completed" for s in plan.steps) else "paused"
            self._record("plan.released")
            self.plan = None
