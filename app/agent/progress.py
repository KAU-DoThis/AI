from copy import deepcopy
from time import monotonic

from app.agent.plans import public_steps, steps_for_revision
from app.core.jobs.store import now

_ACTIVITIES = {"working": "요청을 처리하고 있어요.", "waiting_for_model": "모델 응답을 기다리고 있어요."}
_STEPS = {
    "get_blocks": ("블록 상태 살펴보기", "블록 상태를 살펴보고 있어요."),
    "get_waiting_funds": ("나눌 돈 확인하기", "나눌 돈을 확인하고 있어요."),
    "get_transactions": ("거래 내역 확인하기", "거래 내역을 확인하고 있어요."),
    "analyze_spending": ("소비 내역 살펴보기", "어디에 얼마나 썼는지 살펴보고 있어요."),
    "get_categories": ("카테고리 확인하기", "카테고리를 확인하고 있어요."),
    "get_saving_goals": ("현재 절약 목표 확인하기", "현재 절약 목표를 확인하고 있어요."),
    "get_saving_suggestions": ("절약할 곳 찾아보기", "어디서 지출을 줄일 수 있을지 살펴보고 있어요."),
    "propose_saving_goal": ("절약 목표 제안하기", "절약 목표를 제안할 수 있는지 확인하고 있어요."),
    "propose_block_transfer": ("블록 이동 제안하기", "블록 이동 조건을 확인하고 있어요."),
    "ask_user": ("필요한 내용 물어보기", "답변에 필요한 내용을 여쭤볼게요."),
    "web_search": ("공개 자료 찾아보기", "관련 자료를 찾고 있어요."),
    "web_fetch": ("자료 내용 살펴보기", "찾은 자료를 읽고 있어요."),
}
_CHECK = ("요청 내용 확인하기", "요청 내용을 확인하고 있어요.")
_ANSWER = ("답변 정리하기", "답변을 정리하고 있어요.")
_REPLAN = "추가 요청을 반영하고 있어요."


def _step_label(step, last):
    tools = step.get("tools", [])
    if len(tools) == 1:
        return _STEPS.get(tools[0], _CHECK)
    if set(tools) == {"get_blocks", "get_waiting_funds"}:
        return "블록과 나눌 돈 확인하기", "블록과 나눌 돈을 함께 확인하고 있어요."
    if tools:
        return "필요한 정보 살펴보기", "요청에 필요한 정보를 살펴보고 있어요."
    if step.get("optionalTools"):
        return "추가로 필요한 일 확인하기", "추가로 필요한 일이 있는지 살펴보고 있어요."
    if step.get("hasExcerpt"):
        return "알려주신 내용 살펴보기", "알려주신 내용을 살펴보고 있어요."
    return _ANSWER if last else ("확인한 내용 살펴보기", "앞서 확인한 내용을 살펴보고 있어요.")


class Progress:
    """One reporter per service invocation. Store only whitelisted execution metadata."""
    def __init__(self, ctx, plans):
        self.ctx, self.plans = ctx, plans
        self.plan = None
        self._chat = ctx.job.type == "coach.chat"
        self._messages = {}
        self._answered_partially = False

    def _public_plan(self, title, goal, steps, message):
        if not self._chat:
            return title, goal, steps, message
        # Even a chat without a ledger can contain private data. Keep model text
        # and tool metadata out of both current and historical plan projections.
        public = []
        for index, step in enumerate(steps):
            label, detail = _step_label(step, index == len(steps) - 1)
            self._messages[label] = detail
            item = {"title": label}
            if "stepId" in step:
                item["stepId"] = step["stepId"]
            public.append(item)
        heading = public[0]["title"] if len(public) == 1 else "요청 내용 확인하기"
        return heading, heading, public, _REPLAN if self.plan else "요청을 확인하고 있어요."

    def activity(self, code):
        message = _ACTIVITIES[code]
        if self._chat:
            message = self.ctx.job.message or ("답변을 준비하고 있어요." if code == "waiting_for_model" else _CHECK[1])
        self.ctx.activity(code, message)

    def model(self, state):
        if state not in {"request", "response", "failed"}:
            raise ValueError("Invalid model event")
        if self._chat and not self.plan and self.ctx.job.inbox.applied > 1:
            self.ctx.job.message = _REPLAN
        self.activity("waiting_for_model" if state == "request" else "working")
        self.ctx.event("model." + state)

    def tool(self, name, state):
        if self._chat and self.ctx.active:
            if state == "running":
                self.ctx.job.message = _STEPS.get(name, _CHECK)[1]
            elif state == "failed":
                self.ctx.job.message = "요청을 진행할 수 있는지 다시 살펴보고 있어요."
            elif self.plan and self.plan.current_step == self.plan.steps[-1]["stepId"]:
                self.ctx.job.message = _ANSWER[1]
            else:
                self.ctx.job.message = "확인한 내용을 정리하고 있어요."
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
        if self._chat:
            self.ctx.job.message = _REPLAN
        summary = "추가 요청을 반영하려고 이 단계를 멈췄어요."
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
            if self._chat:
                self.ctx.job.message = self._messages[step["title"]]
            step.update(status="running", summary=None, startedAt=now(), endedAt=None)
            self._record("step.running", step_id)
        elif plan.current_step is None or plan.current_step != step_id:
            raise ValueError("Step has not started")
        else:
            self._end_current(state, summary)

    def finish_partial(self):
        """Close unstarted steps without claiming that their tools ran."""
        for step in self.plan.steps:
            if step["status"] == "pending":
                step.update(status="interrupted", summary="확인된 자료로 답변을 마쳤어요.", endedAt=now())
                self._record("step.interrupted", step["stepId"])
        self._answered_partially = True

    def discard_plan(self):
        if not self.ctx.active:
            raise ValueError("Cannot discard an inactive job's plan")
        self.release(discard=True)

    def release(self, *, discard=False, outcome=None):
        if self._chat:
            self.ctx.job.message = None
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
                done = self._answered_partially or all(s["status"] == "completed" for s in plan.steps)
                plan.status = "completed" if done else "paused"
            self._record("plan.released")
            self.plan = None
