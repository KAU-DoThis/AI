"""Exercise GeneralMemory through the live scheduler, agent and SQLite transaction boundary."""
import asyncio
import json
import threading
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import event

from app.core.jobs.store import TERMINAL
from app.core.runtime import Runtime
from app.core.settings import Settings
from app.schemas.coach_chat import CoachChatRequest
from tests.fakes import FakeSQS, chat_result, direct_result, plan_result, plan_step, until

OWNER = 2**74 + 7
STATEMENT = "내 이름은 소라야. 기억해 줘."


@asynccontextmanager
async def running(path, *, legacy=False):
    settings = Settings(llm_requests_url="llm", model_replies_url="agent-replies",
                        general_memory_enabled=True, memory_db_path=str(path),
                        memory_enabled=legacy, chat_memory_path=str(path.with_name("legacy.db")))
    sqs = FakeSQS()
    runtime = Runtime(settings, lambda _: sqs)
    await runtime.start()
    try:
        yield runtime, sqs
    finally:
        await runtime.close()
    assert sqs.closed


def submit(runtime, text=STATEMENT, room="A", *, user=OWNER, key=None):
    body = CoachChatRequest(userId=user, sessionId=room, text=text, requestId=key or uuid4().hex)
    return runtime.jobs.submit("coach.chat", body, user=user, session=room, key=body.request_id)


def name_action(name):
    return {"kind": "profile", "key": "profile.name", "value": name, "sourceMessageSeq": 1}


def remember(name="소라"):
    return chat_result(None, structured={"type": "DIRECT", "text": "기억했어!",
                                         "memoryActions": [name_action(name)]})


async def wait_for(job, status="completed"):
    async with asyncio.timeout(5):
        while job.status not in TERMINAL:
            await asyncio.sleep(.005)
    assert job.status == status, job.error


def recalled_name(planner):
    last = json.loads(planner["payload"]["messages"][-1]["content"])
    return last.get("context", {}).get("memory", {}).get("userProfile", {}).get("name")


@pytest.mark.parametrize("stop", ["cancel", "timeout"])
async def test_stop_before_finalization_discards_tool_and_late_worker_response(tmp_path, stop):
    async with running(tmp_path / "memory.db") as (runtime, sqs):
        job = submit(runtime)
        sqs.reply(await asyncio.to_thread(sqs.next_llm), result=plan_result([plan_step("이름 확인")]))
        call = dict(id="save", name="save_memory", arguments=name_action("소라"))
        sqs.reply(await asyncio.to_thread(sqs.next_llm), result=chat_result(None, [call]))
        outstanding = await asyncio.to_thread(sqs.next_llm)
        receipt = json.loads(outstanding["payload"]["messages"][-1]["content"])
        assert receipt == {"ok": True, "data": {"status": "pending"}}
        assert not job.finalizing
        if stop == "cancel":
            await runtime.jobs.cancel(job)
            await wait_for(job, "cancelled")
        else:
            # Expire the real scheduler timer after the tool, independent of CPU speed.
            runtime.jobs._set_deadline(job, 0, "JOB_TIMEOUT")
            await wait_for(job, "failed")
            assert job.error["code"] == "JOB_TIMEOUT"
        assert job.result is None
        fresh = submit(runtime, "내 이름이 뭐야?", "B")
        request = await asyncio.to_thread(sqs.next_llm)
        assert request["payload"]["messages"][-1]["content"] == "내 이름이 뭐야?"
        assert "소라" not in str(request)
        sqs.reply(outstanding, result=chat_result("기억했어!"), receipt="late")
        sqs.reply(request, result=direct_result("아직 이름은 몰라."))
        await wait_for(fresh)
        await asyncio.to_thread(until, lambda: "late" in sqs.deleted, 2)
        assert await runtime.general_memory.profile(OWNER) == {}
        assert fresh.result["text"] == "아직 이름은 몰라."


async def test_user_lane_waits_through_db_commit_and_late_stop(tmp_path):
    async with running(tmp_path / "memory.db") as (runtime, sqs):
        loop = asyncio.get_running_loop()
        entered, resume = asyncio.Event(), threading.Event()

        @event.listens_for(runtime.general_memory.repository.engine, "after_cursor_execute")
        def block_after_receipt(conn, cursor, statement, parameters, context, many):
            if context.isinsert and context.compiled.statement.table.name == "memory_operations":
                loop.call_soon_threadsafe(entered.set)
                assert resume.wait(8)

        first = submit(runtime, key="name-1")
        sqs.reply(await asyncio.to_thread(sqs.next_llm), result=remember())
        try:
            await asyncio.wait_for(entered.wait(), 4)
            assert first.finalizing and first.snapshot()["status"] == "running"
            assert runtime.jobs.deadlines[first.job_id].cancelled()
            assert "finalizing" not in first.snapshot()
            assert await runtime.general_memory.profile(OWNER) == {}  # Another connection cannot see uncommitted data.
            cancelled = asyncio.create_task(runtime.jobs.cancel(first))
            runtime.jobs._stop(first, "failed", {"code": "JOB_TIMEOUT"})  # A late timer callback.
            assert submit(runtime, key="name-1") is first
            same = submit(runtime, "내 이름 맞혀 봐.")
            other = submit(runtime, "내 이름이 뭐야?", "B")
            assert len({first.job_id, same.job_id, other.job_id}) == 3
            assert first.inbox.version == first.inbox.applied == 1
            independent = submit(runtime, "안녕!", user=OWNER + 1)
            request = await asyncio.to_thread(sqs.next_llm)
            assert "소라" not in str(request)
            sqs.reply(request, result=direct_result("안녕!"))
            await wait_for(independent)
            assert not cancelled.done() and first.stop_reason is None
            assert same.status == other.status == "queued" and sqs.sent.empty()
        finally:
            resume.set()
        await asyncio.wait_for(cancelled, 4)
        await wait_for(first)
        assert first.result["text"] == "기억했어!"
        for job in (same, other):
            request = await asyncio.to_thread(sqs.next_llm)
            assert recalled_name(request) == "소라"
            sqs.reply(request, result=direct_result("소라야!"))
            await wait_for(job)


async def test_replay_after_restart_cannot_overwrite_more_recent_name(tmp_path):
    path = tmp_path / "memory.db"
    async with running(path) as (runtime, sqs):
        original = submit(runtime, key="original")
        sqs.reply(await asyncio.to_thread(sqs.next_llm), result=remember())
        await wait_for(original)
        correction = submit(runtime, "내 이름은 하진이야.", room="B", key="correction")
        sqs.reply(await asyncio.to_thread(sqs.next_llm), result=remember("하진"))
        await wait_for(correction)
        service = runtime.general_memory
        before = await service.run(service.repository.load, OWNER)

    async with running(path) as (runtime, sqs):
        replay = submit(runtime, key="original")
        request = await asyncio.to_thread(sqs.next_llm)
        assert recalled_name(request) == "하진"
        sqs.reply(request, result=remember())
        await wait_for(replay)
        service = runtime.general_memory
        assert await service.run(service.repository.load, OWNER) == before
        assert await service.profile(OWNER) == {"profile.name": "하진"}


@pytest.mark.parametrize("phase", ["read", "before_commit", "lost_ack"])
async def test_memory_outage_never_claims_unconfirmed_write(tmp_path, monkeypatch, caplog, phase):
    async with running(tmp_path / "memory.db") as (runtime, sqs):
        service = runtime.general_memory
        commit = service.repository.commit

        def disconnect(*args):
            if phase == "lost_ack":
                commit(*args)
            raise ConnectionError("private failure details")

        with monkeypatch.context() as patch:
            patch.setattr(service.repository, "load" if phase == "read" else "commit", disconnect)
            job = submit(runtime)
            sqs.reply(await asyncio.to_thread(sqs.next_llm), result=remember())
            await wait_for(job)
        assert "기억했어" not in job.result["text"] and "확인하지 못했어" in job.result["text"]
        assert "private failure details" not in caplog.text and "소라" not in caplog.text
        expected = {"profile.name": "소라"} if phase == "lost_ack" else {}
        assert await service.profile(OWNER) == expected


@pytest.mark.parametrize("proposed", [True, False])
async def test_erasure_during_planning_prevents_late_recreation(tmp_path, proposed):
    async with running(tmp_path / "memory.db", legacy=True) as (runtime, sqs):
        job = submit(runtime)
        pending = await asyncio.to_thread(sqs.next_llm)
        await runtime.memory_coordinator.delete_user(OWNER)
        sqs.reply(pending, result=remember() if proposed else direct_result("반가워!"))
        await wait_for(job)
        assert "기억했어" not in job.result["text"]
        assert await runtime.general_memory.profile(OWNER) == {}
        session = await runtime.agents.get_agent(OWNER)
        assert not any(session.rooms.values()) and not session.unarchived
