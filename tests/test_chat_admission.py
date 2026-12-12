import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core.jobs import AdmissionError, JobManager
from app.core.settings import Settings
from app.schemas.coach_chat import CoachChatRequest
from tests.fakes import direct_result, finished
from tests.test_ask_user import BODY, CHAT, QUESTION, action, answer, start_question


@pytest.mark.parametrize("queue_api", [{"job_concurrency": 1, "job_queue_size": 1, "job_user_limit": 2}],
                         indirect=True)
def test_concurrent_queued_inputs_keep_order_and_replay_original_receipts(queue_api):
    client, sqs = queue_api
    blocker = client.post(CHAT, json={**BODY, "sessionId": "another"})
    active = sqs.next_llm()
    first = client.post(CHAT, json={**BODY, "requestId": "first"})
    assert first.json()["status"] == "queued"
    assert first.json()["messageSeq"] == 1 and first.json()["appended"] is False

    # The queue and per-user limit are full. All these requests target the queued Job.
    inputs = [dict(BODY, requestId=str(i), text=f"조건 {i}") for i in range(5)]
    with ThreadPoolExecutor(max_workers=len(inputs)) as pool:
        receipts = list(pool.map(lambda body: client.post(CHAT, json=body), inputs))
    ordered = sorted(zip(receipts, inputs), key=lambda entry: entry[0].json()["messageSeq"])
    expected = [BODY["text"], *(body["text"] for _, body in ordered)]
    assert len({r.json()["messageId"] for r in [first, *receipts]}) == len(expected)
    for seq, (receipt, _) in enumerate(ordered, 2):
        assert receipt.status_code == 202
        assert receipt.json()["messageSeq"] == seq and receipt.json()["appended"] is True
        assert receipt.headers["Location"] == first.headers["Location"]
    before = client.get(first.headers["Location"]).json()
    assert (before["status"], before["acceptedInputSeq"], before["appliedInputSeq"]) == ("queued", len(expected), 0)

    sqs.reply(active, result=direct_result("완료"))
    assert finished(client, blocker)["status"] == "completed"
    model = sqs.next_llm()
    assert [m["content"] for m in model["payload"]["messages"] if m["role"] == "user"] == expected
    sqs.reply(model, result=direct_result("모두 확인했어요."))
    done = finished(client, first)
    assert done["status"] == "completed" and done["appliedInputSeq"] == len(expected)
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BODY["userId"])
    assert user.rooms[BODY["sessionId"]] == [[
        *({"role": "user", "content": text} for text in expected),
        {"role": "assistant", "content": "모두 확인했어요."}]]

    fresh = client.post(CHAT, json=BODY)
    assert fresh.json()["jobId"] != first.json()["jobId"]
    fresh_model = sqs.next_llm()
    for original, body in [(first, dict(BODY, requestId="first")), *ordered]:
        replay = client.post(CHAT, json=body)
        assert replay.json() == {**original.json(), "status": "completed"}
        # Even fields ignored by a follow-up keep their original fingerprint.
        conflict = client.post(CHAT, json={**body, "blocks": []})
        assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert client.get(fresh.headers["Location"]).json()["acceptedInputSeq"] == 1
    sqs.reply(fresh_model, result=direct_result("다음 답변"))
    assert finished(client, fresh)["status"] == "completed" and sqs.sent.empty()


def test_waiting_chat_interrupts_question_and_replans_in_same_job(queue_api):
    client, sqs = queue_api
    receipt, waiting = start_question(client, sqs)
    question_id = waiting["interaction"]["questionId"]
    change = dict(BODY, text="여행 말고 노트북으로 바꿔줘.", requestId="change")
    update = client.post(CHAT, json=change)
    assert update.status_code == 202 and update.json()["jobId"] == receipt.json()["jobId"]
    assert answer(client, receipt, question_id, "500").status_code == 409
    replanner = sqs.next_llm()
    messages = replanner["payload"]["messages"]
    assert [(m["role"], m["content"]) for m in messages if m["role"] == "user"][-1] == ("user", change["text"])
    review = next(json.loads(m["content"]) for m in messages if '"interruptedCalls"' in m["content"])
    calls = review["interruptedCalls"]
    tool = next(record for record in calls if record.get("role") == "tool")
    assert tool["tool_call_id"] == "first"
    assert json.loads(tool["content"]) == {"ok": True, "data": {
        "questionId": question_id, "question": QUESTION["question"], "interruptedBy": "user_message"}}
    sqs.reply(replanner, result=direct_result("노트북 계획으로 변경했어요."))
    done = finished(client, update)
    assert done["result"] == {"text": "노트북 계획으로 변경했어요.", "transfer": None}
    assert done["appliedInputSeq"] == done["acceptedInputSeq"] == 2
    assert done["interaction"] is None and sqs.sent.empty()


@pytest.mark.parametrize("arrival", ["answer_then_chat", "chat_then_answer", "chat_then_cancel",
                                      "cancel_then_chat", "expire_then_chat"])
async def test_question_races_keep_each_accepted_message_and_one_resume(monkeypatch, arrival):
    loop = asyncio.get_running_loop()
    real_time = loop.time
    offset = 0.0
    monkeypatch.setattr(loop, "time", lambda: real_time() + offset)
    jobs = JobManager(Settings(job_concurrency=1, job_user_limit=2, job_timeout=60, user_answer_timeout=300))
    waiting, occupied, release, applied = (asyncio.Event() for _ in range(4))
    resumes = []

    async def handle(ctx, body):
        if body.text == BODY["text"]:
            ctx.job.inbox.mark_applied(1)
            waiting.set()
            result = await jobs.ask_user(ctx.job.job_id, ctx.job.user, ctx.job.session,
                                         {**QUESTION, "options": [], "allowFreeText": True})
            resumes.append(result)
        ctx.job.inbox.mark_applied(ctx.job.inbox.version)
        applied.set()
        return {}

    async def other(ctx, body):
        occupied.set()
        await release.wait()
        return {}

    def submit(text, key):
        body = CoachChatRequest.model_validate(dict(BODY, text=text))
        return jobs.admit("coach.chat", body, user=body.user_id, session=body.session_id, key=key)

    jobs.register("coach.chat", handle, serialize_user=True)
    jobs.register("other", other)
    try:
        job, _ = submit(BODY["text"], "first")
        await asyncio.wait_for(waiting.wait(), 1)
        question_id = job.interaction["questionId"]
        # Same owner and session, different service. This job owns the released slot.
        busy = jobs.submit("other", {}, user=job.user, session=job.session)
        await asyncio.wait_for(occupied.wait(), 1)
        assert busy.job_id != job.job_id and busy.inbox is None
        timer = jobs.deadlines[job.job_id]
        old_task = jobs.running[job.job_id]
        if arrival == "answer_then_chat":
            jobs.answer(job, question_id, "명시적 답변")
        elif arrival == "cancel_then_chat":
            cancel_task = asyncio.create_task(jobs.cancel(job))
            await asyncio.sleep(0)
            assert job.stop_reason
        elif arrival == "expire_then_chat":
            # Admission runs before the timer callback but after the deadline.
            offset += 301
        new, message = submit("새 목표", "change")
        if arrival == "chat_then_cancel":
            await jobs.cancel(job)
        if arrival == "cancel_then_chat":
            await cancel_task
        with pytest.raises(AdmissionError, match="QUESTION_NOT_PENDING"):
            jobs.answer(job, question_id, "늦은 답")
        if arrival in {"cancel_then_chat", "expire_then_chat"}:
            assert new is not job and message.seq == 1
            await asyncio.gather(old_task, return_exceptions=True)
        else:
            assert new is job and message.seq == 2
        assert timer.cancelled()
        assert submit("새 목표", "change") == (new, message)
        assert new.inbox.messages[-1] == message
        release.set()
        if arrival != "chat_then_cancel":
            await asyncio.wait_for(applied.wait(), 1)
        await asyncio.gather(*list(jobs.running.values()), return_exceptions=True)
        if arrival == "chat_then_cancel":
            assert job.status == "cancelled" and job.inbox.applied == 1
        else:
            assert (new.status, new.inbox.applied) == ("completed", message.seq)
        if arrival == "answer_then_chat":
            assert resumes == [{"questionId": question_id, **QUESTION, "answer": "명시적 답변"}]
        elif arrival == "chat_then_answer":
            assert resumes == [{"questionId": question_id, **QUESTION, "interruptedBy": "user_message"}]
        else:
            assert not resumes
        if arrival == "expire_then_chat":
            assert job.error["code"] == "USER_ANSWER_TIMEOUT"
        await asyncio.sleep(0)
        assert not jobs._suspended and not jobs.serial and not jobs.deadlines
    finally:
        await jobs.close()


@pytest.mark.parametrize("queue_api", [{"chat_input_chars": 27}, {"chat_input_limit": 1}], indirect=True)
def test_over_limit_chat_keeps_question_and_its_deadline(queue_api):
    client, sqs = queue_api
    receipt, waiting = start_question(client, sqs)
    manager = client.app.state.runtime.jobs
    initial_timer = manager.deadlines[waiting["jobId"]]
    for _ in range(2):
        rejected = client.post(CHAT, json=dict(BODY, text="x" * 27, requestId="too-large"))
        assert rejected.status_code == 429 and rejected.json()["detail"]["code"] == "CHAT_INPUT_LIMIT"
    assert client.get(receipt.headers["Location"]).json() == waiting
    assert manager.deadlines[waiting["jobId"]] is initial_timer and not initial_timer.cancelled()
    assert client.post(action(receipt, "cancel")).json()["status"] == "cancelled" and sqs.sent.empty()
