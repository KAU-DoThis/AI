import asyncio
from types import SimpleNamespace

import pytest

from app.agent.progress import Progress
from app.core.jobs import JobManager
from app.agent.plans import PlanStore
from app.core.settings import Settings
from app.core.errors import ServiceError
from app.schemas.coach_chat import CoachChatResponse
from app.services.handlers import Services
from tests.fakes import until


def test_plan_lifetime_history_scope_and_api(queue_api):
    client, _ = queue_api
    runtime = client.app.state.runtime
    scope = {"userId": 7, "sessionId": "one"}
    listing = "/internal/ai/users/7/sessions/one/plans"
    assert client.get(listing).json() == {"plans": [], "hasMore": False}
    started = asyncio.Event()
    resume = asyncio.Event()

    async def service(ctx, data):
        progress = Progress(ctx, runtime.plans)
        try:
            if data:
                progress.attach_plan(data["planId"])
                steps = progress.steps()
                progress.revise_plan("수정", [{"title": "추가"}, {"stepId": steps[0]["stepId"], "title": "검토"}])
                for step in progress.steps():
                    progress.step(step["stepId"], "running")
                    progress.step(step["stepId"], "completed", summary="단계를 확인했어요.")
            else:
                progress.create_plan("검토", "같은 목표", [{"title": "검토", "description": "internal-only"}],
                                     message="확인을 시작할게요.")
                assert progress.steps()[0]["description"] == "internal-only"
                sid = progress.steps()[0]["stepId"]
                progress.step(sid, "running")
                started.set()
                await resume.wait()
                progress.step(sid, "failed")
            return {}
        finally:
            progress.release()

    runtime.jobs.register("test.plan", service)

    async def start(body):
        return runtime.jobs.submit("test.plan", body, user=7, session="one").job_id

    jid = client.portal.call(start, {})
    client.portal.call(started.wait)
    job_url = "/internal/ai/jobs/" + jid
    snapshot = client.get(job_url, params=scope).json()
    details = snapshot["details"]
    pid, sid = details["planId"], details["stepId"]
    assert snapshot["message"] == "확인을 시작할게요."
    assert snapshot["plan"]["currentStepId"] == sid
    assert snapshot["plan"]["steps"][0]["startedAt"] and snapshot["plan"]["steps"][0]["endedAt"] is None
    assert "internal-only" not in str(snapshot)
    plan_url = "/internal/ai/plans/" + pid
    assert client.get(plan_url, params=dict(scope, userId=8)).status_code == 404
    assert client.get(plan_url, params=scope, headers={"X-Internal-Token": "wrong"}).status_code == 401
    plan = client.get(plan_url, params=scope).json()
    assert (plan["currentJobId"], plan["currentStepId"], plan["planRevision"]) == (jid, sid, 1)
    assert "internal-only" not in str(plan)
    assert client.get(listing, params={"status": "running", "limit": 1}).json()["plans"][0]["planId"] == pid
    clash = client.portal.call(start, {"planId": pid})
    until(lambda: client.get("/internal/ai/jobs/" + clash, params=scope).json()["status"] == "failed")
    client.portal.call(resume.set)
    until(lambda: client.get(job_url, params=scope).json()["status"] == "completed")
    plan = client.get(plan_url, params=scope).json()
    assert plan["status"] == "paused" and plan["steps"][0]["status"] == "failed"
    first_job_plan = client.get(job_url, params=scope).json()["plan"]
    next_id = client.portal.call(start, {"planId": pid})
    until(lambda: client.get("/internal/ai/jobs/" + next_id, params=scope).json()["status"] == "completed")
    updated = client.get(plan_url, params=scope).json()
    assert updated["createdJobId"] == jid and updated["currentJobId"] is None
    assert updated["planRevision"] == 2 and updated["steps"][1]["stepId"] == sid
    assert updated["status"] == "completed" and updated["revisions"][0]["steps"] == plan["steps"]
    assert len({s["stepId"] for s in updated["steps"]}) == 2
    assert all(s["startedAt"] <= s["endedAt"] and s["summary"] == "단계를 확인했어요."
               for s in updated["steps"])
    assert "internal-only" not in str(updated)
    assert client.get(job_url, params=scope).json()["plan"] == first_job_plan
    assert client.get(listing, params={"offset": 1}).json()["plans"] == []
    events = []
    cursor = 0
    while True:
        page = client.get(job_url + "/events", params=dict(scope, after=cursor, limit=2)).json()
        assert not page["historyLost"] and all(e["seq"] > cursor for e in page["events"])
        events.extend(page["events"])
        cursor = page["nextCursor"]
        assert cursor == events[-1]["seq"]
        if not page["hasMore"]:
            break
    assert [e["seq"] for e in events] == list(range(1, cursor + 1))
    failed = next(e["data"] for e in events if e["type"] == "step.failed")
    assert failed == dict(planId=pid, planRevision=1, stepId=sid)


async def test_cancel_interrupts_step_and_bounds_retention():
    settings = Settings(event_limit=2, event_ttl=.04, plan_limit=1, plan_ttl=.04)
    jobs, plans = JobManager(settings), PlanStore(settings)
    ready = asyncio.Event()

    async def service(ctx, body):
        progress = Progress(ctx, plans)
        try:
            progress.create_plan("plan", "goal", [{"title": "first"}])
            sid = progress.steps()[0]["stepId"]
            with pytest.raises(ValueError):
                progress.revise_plan("bad", [{"title": "t", "status": "completed"}])
            progress.step(sid, "running")
            ready.set()
            await asyncio.Future()
        finally:
            progress.release()

    jobs.register("plan", service)
    job = jobs.submit("plan", {}, user=1, session="s")
    await ready.wait()
    pid = job.details["planId"]
    await asyncio.sleep(.06)
    plans.prune()
    assert pid in plans.plans
    with pytest.raises(ValueError, match="capacity"):
        plans.create(1, "s", "other", "new", "goal", [{"title": "test"}])
    await jobs.cancel(job)
    plan = plans.owned(pid, 1, "s")
    assert plan.steps[0]["status"] == "interrupted" and plan.status == "paused"
    page = jobs.store.page(job, 0, 1)
    assert page["historyLost"] and page["hasMore"] and page["nextCursor"] == page["events"][0]["seq"]
    await asyncio.sleep(.06)
    assert jobs.store.page(job, 0, 10) == dict(events=[], nextCursor=0, hasMore=False, historyLost=True)
    plans.prune()
    assert pid not in plans.plans
    snapshot = job.snapshot()
    assert snapshot["plan"]["status"] == "paused" and snapshot["plan"]["steps"][0]["endedAt"]
    snapshot["plan"]["steps"].clear()
    assert len(job.snapshot()["plan"]["steps"]) == 1
    await jobs.close()


@pytest.mark.parametrize("cancel", [False, True], ids=["finalization-error", "late-result-after-cancel"])
async def test_plan_follows_job_outcome_even_during_finalization(cancel):
    settings = Settings()
    jobs, plans = JobManager(settings), PlanStore(settings)
    services = Services(SimpleNamespace(settings=settings, plans=plans))
    ready = asyncio.Event()

    async def service(body, progress):
        progress.create_plan("공개 제목", "공개 목표", [{"title": "확인", "description": "internal"}])
        step_id = progress.steps()[0]["stepId"]
        progress.step(step_id, "running")
        if cancel:
            ready.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                with pytest.raises(ValueError):
                    progress.step(step_id, "completed")
                return CoachChatResponse(text="late", transfer=None)
        progress.step(step_id, "completed", summary="확인했어요.")
        raise ServiceError("INVALID_RESPONSE")

    jobs.register("test.plan", services.bind(service))
    job = jobs.submit("test.plan", {}, user=1, session="s")
    if cancel:
        await ready.wait()
        await jobs.cancel(job)
    else:
        await jobs.running[job.job_id]

    snapshot = job.snapshot()
    expected = "cancelled" if cancel else "failed"
    assert snapshot["status"] == snapshot["plan"]["status"] == expected
    assert snapshot["result"] is None and snapshot["plan"]["currentStepId"] is None
    step = snapshot["plan"]["steps"][0]
    assert step["status"] == ("interrupted" if cancel else "completed")
    assert step["startedAt"] <= step["endedAt"]
    assert plans.owned(snapshot["plan"]["planId"], 1, "s").current_job is None
    await jobs.close()
