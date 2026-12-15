"""Exercise a suspended chat through the same job, planner, tool loop and HTTP API."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from app.core.jobs import AdmissionError, JobManager
from app.core.settings import Settings
from app.schemas.coach_chat import CoachChatRequest
from tests.fakes import assert_execution_tools, chat_result, direct_result, finished, plan_result, plan_step, until
from tests.test_coach_room_api import ROOM_PATH, ROOM_RESULT


CHAT = "/internal/ai/coach/chat"
BODY = {"userId": 17, "sessionId": "trip", "text": "여행 예산을 계획해 줘."}
OTHER_CHAT = {**BODY, "sessionId": "other-room", "text": "안녕"}
QUESTION = {"question": "여행 목표 금액은 얼마인가요?"}


def action(receipt, name):
    location = urlsplit(receipt.headers["Location"])
    return f"{location.path}/{name}?{location.query}"


def tool_call(call_id, name, arguments):
    return {"id": call_id, "name": name, "arguments": arguments}


def start_question(client, sqs, *, args=None, steps=None, body=BODY):
    receipt = client.post(CHAT, json=body)
    assert receipt.status_code == 202
    steps = steps or [plan_step("여행 예산 확인")]
    sqs.reply(sqs.next_llm(), result=plan_result(steps))
    first = sqs.next_llm()
    assert_execution_tools(first["payload"])
    sqs.reply(first, result=chat_result(None, [tool_call("first", "ask_user", args or QUESTION)]))
    return receipt, waiting(client, receipt)


def waiting(client, receipt):
    url = receipt.headers["Location"]
    until(lambda: client.get(url).json()["status"] == "waiting_for_user", timeout=2)
    return client.get(url).json()


def answer(client, receipt, question_id, text):
    return client.post(action(receipt, "answer"), json={"questionId": question_id, "answer": text})


def test_registered_question_input(queue_api):
    client, _ = queue_api
    tool = client.app.state.runtime.agents._tools.get("ask_user")
    assert tool.parameters["required"] == ["question"]
    assert tool.validate(QUESTION) == {**QUESTION, "options": [], "allowFreeText": True}
    for invalid in ({}, {"question": "   "}, {"question": "x" * 513}, {**QUESTION, "allowFreeText": False},
                    {**QUESTION, "options": ["a", "a"]}, {**QUESTION, "options": [" "]},
                    {**QUESTION, "options": ["x" * 257]}, {**QUESTION, "options": [str(i) for i in range(11)]},
                    {**QUESTION, "allowFreeText": "false"}, {**QUESTION, "userId": 42}):
        with pytest.raises(ValueError):
            tool.validate(invalid)


def test_question_after_history_finishes_before_next_step(queue_api):
    client, sqs = queue_api
    earlier = client.post(CHAT, json={**BODY, "text": "안녕"})
    sqs.reply(sqs.next_llm(), result=direct_result("반가워요!"))
    assert finished(client, earlier)["status"] == "completed"
    steps = [plan_step("예산 확인"), plan_step("조회")]
    receipt, first = start_question(client, sqs, steps=steps)
    assert answer(client, receipt, first["interaction"]["questionId"], "150만원").status_code == 200
    resumed = sqs.next_llm()
    users = [m["content"] for m in resumed["payload"]["messages"] if m["role"] == "user"]
    assert users[0] == "안녕"
    assert json.loads(users[1])["plan"]["steps"] == steps
    sqs.reply(resumed, result=chat_result(None, [tool_call("funds", "get_waiting_funds", {})]))
    sqs.reply(sqs.next_llm(), result=chat_result("조건을 확인했어요."))
    lookup = sqs.next_llm()
    assert_execution_tools(lookup["payload"])
    sqs.reply(lookup, result=chat_result(None, [tool_call("balance", "get_blocks", {})]))
    sqs.reply(sqs.next_llm(), result=chat_result("잔액을 확인할 수 없어요."))
    assert finished(client, receipt)["status"] == "completed"


def test_repeated_questions_resume_original_plan_and_preserve_evidence(queue_api):
    client, sqs = queue_api
    blocks = [{"blockId": 1, "name": "여행", "balance": 500}]
    body = {**BODY, "blocks": blocks, "requestId": "same-job"}
    steps = [plan_step("예산 확인"), plan_step("기간과 잔액 확인")]
    receipt, first = start_question(client, sqs, steps=steps, body=body)
    assert not client.app.state.runtime.models.pending.items
    first_id = first["interaction"]["questionId"]
    assert first["interaction"] == {**QUESTION, "type": "question", "questionId": first_id,
                                    "options": [], "allowFreeText": True}
    duplicate_submit = client.post(CHAT, json=body).json()
    assert duplicate_submit["jobId"] == first["jobId"] and duplicate_submit["status"] == "waiting_for_user"
    assert answer(client, receipt, str(uuid4()), "다른 질문").status_code == 409

    submitted = answer(client, receipt, first_id, "150만원")
    assert submitted.status_code == 200
    assert submitted.json()["jobId"] == first["jobId"] and submitted.json()["interaction"] is None
    expected = {"ok": True, "data": {"questionId": first_id, **QUESTION, "answer": "150만원"}}
    after = sqs.next_llm()
    tool_message = after["payload"]["messages"][-1]
    assert (tool_message["role"], tool_message["tool_call_id"]) == ("tool", "first")
    assert json.loads(tool_message["content"]) == expected
    sqs.reply(after, result=chat_result(None, [tool_call("funds", "get_waiting_funds", {})]))
    sqs.reply(sqs.next_llm(), result=chat_result("목표를 확인했어요."))
    second_step = sqs.next_llm()
    context = json.loads(second_step["payload"]["messages"][-1]["content"])
    assert context["currentStep"] == 2 and context["toolEvidence"]["ask_user"] == expected

    choice = {"question": "얼마 동안 준비할까요?", "options": ["6개월", "12개월"], "allowFreeText": False}
    sqs.reply(second_step, result=chat_result(None, [tool_call("again", "ask_user", choice),
                                                     tool_call("balance", "get_blocks", {})]))
    second = waiting(client, receipt)
    second_id = second["interaction"]["questionId"]
    assert second_id != first_id and second["plan"]["planId"] == first["plan"]["planId"]
    assert second["interaction"] == {"type": "question", "questionId": second_id, **choice}
    assert [s["status"] for s in second["plan"]["steps"]] == ["completed", "running"]
    stale = answer(client, receipt, first_id, "재전송")
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "QUESTION_NOT_PENDING"
    invalid = answer(client, receipt, second_id, "3개월")
    assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "ANSWER_NOT_ALLOWED"
    payload = {"questionId": second_id, "answer": "12개월"}
    endpoint = action(receipt, "answer")
    assert client.post(endpoint, headers={"X-Internal-Token": "wrong"}, json=payload).status_code == 401
    assert client.post(endpoint.replace("userId=17", "userId=18"), json=payload).status_code == 404
    assert client.post(endpoint.replace("sessionId=trip", "sessionId=other"), json=payload).status_code == 404
    assert client.post(endpoint, json={**payload, "answer": " "}).status_code == 422
    assert client.get(receipt.headers["Location"]).json()["interaction"] == second["interaction"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: client.post(endpoint, json=payload).status_code, range(2)))
    assert sorted(statuses) == [200, 409]
    resumed = sqs.next_llm()
    outputs = {m["tool_call_id"]: json.loads(m["content"])["data"]
               for m in resumed["payload"]["messages"] if m["role"] == "tool"}
    assert outputs["again"] == {"questionId": second_id, "question": choice["question"], "answer": "12개월"}
    assert outputs["balance"]["blocks"] == blocks
    sqs.reply(resumed, result=chat_result("계획을 정리했어요."))
    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "completed" and done["jobId"] == first["jobId"]
    assert done["startedAt"] == first["startedAt"] and done["interaction"] is None and sqs.sent.empty()
    assert client.post(endpoint, json=payload).status_code == 409
    events = client.get(action(receipt, "events")).json()["events"]
    statuses = [e["data"]["status"] for e in events if e["type"] == "status"]
    assert statuses.count("waiting_for_user") == 2 and statuses[-1] == "completed"
    trace = json.dumps(events, ensure_ascii=False)
    assert all(value not in trace for value in [QUESTION["question"], choice["question"], "150만원", "12개월"])


def test_new_session_cancels_question_and_releases_user_before_next_chat(queue_api):
    client, sqs = queue_api
    runtime = client.app.state.runtime
    jobs = runtime.jobs
    earlier = client.post(CHAT, json={**BODY, "text": "이전 대화"})
    sqs.reply(sqs.next_llm(), result=direct_result("이전 답변"))
    assert finished(client, earlier)["status"] == "completed"
    user = client.portal.call(runtime.agents.get_agent, BODY["userId"])
    engine = user.engine
    receipt, snap = start_question(client, sqs)
    jid = snap["jobId"]
    task, pending, timer = jobs.running[jid], jobs._suspended[jid], jobs.deadlines[jid]

    new = client.post(CHAT, json=OTHER_CHAT)
    assert new.status_code == 202 and new.json()["jobId"] != jid
    assert new.json()["messageSeq"] == 1 and new.json()["appended"] is False
    model = sqs.next_llm()
    assert [m["content"] for m in model["payload"]["messages"] if m["role"] == "user"] == ["안녕"]
    stopped = finished(client, receipt)
    assert stopped["status"] == stopped["plan"]["status"] == "cancelled"
    assert stopped["interaction"] is stopped["result"] is stopped["error"] is None
    assert stopped["plan"]["steps"][0]["status"] == "interrupted"
    assert task.cancelled() and pending.future.cancelled() and timer.cancelled()
    assert all(jid not in state for state in (jobs.running, jobs.queue, jobs._suspended, jobs.deadlines))
    late = answer(client, receipt, snap["interaction"]["questionId"], "50만원")
    assert late.status_code == 409 and late.json()["detail"]["code"] == "QUESTION_NOT_PENDING"

    sqs.reply(model, result=direct_result("반가워!"))
    done = finished(client, new)
    assert done["status"] == "completed" and done["result"]["text"] == "반가워!"
    assert client.portal.call(runtime.agents.get_agent, user.user_id) is user and user.engine is engine
    history = [[{"role": "user", "content": "이전 대화"}, {"role": "assistant", "content": "이전 답변"}]]
    assert user.rooms[BODY["sessionId"]] == history
    assert user.unarchived[BODY["sessionId"]] == [(earlier.json()["jobId"], history[0])]
    assert not user.running and not jobs.serial and not jobs.running and not jobs._suspended
    assert not jobs.deadlines and not jobs.queue and not runtime.models.pending.items and sqs.sent.empty()


def test_room_in_another_session_does_not_close_question(queue_api):
    client, sqs = queue_api
    receipt, snap = start_question(client, sqs)
    room = client.post(ROOM_PATH, json={"userId": BODY["userId"], "sessionId": OTHER_CHAT["sessionId"],
                                      "blocks": [], "waitingFunds": []})
    sqs.reply(sqs.next_llm(), result=chat_result(None, structured=ROOM_RESULT))
    assert finished(client, room)["result"] == ROOM_RESULT
    assert client.get(receipt.headers["Location"]).json() == snap


@pytest.mark.parametrize("outcome", ["complete", "ask", "queued_cancelled"])
def test_other_session_queued_before_question(queue_api, outcome):
    client, sqs = queue_api
    first = client.post(CHAT, json=BODY)
    planner = sqs.next_llm()
    second = client.post(CHAT, json=OTHER_CHAT)
    assert client.get(first.headers["Location"]).json()["status"] == "running"
    assert client.get(second.headers["Location"]).json()["status"] == "queued"
    assert sqs.sent.empty()
    if outcome == "complete":
        sqs.reply(planner, result=direct_result("첫 답변"))
        assert finished(client, first)["status"] == "completed"
    else:
        if outcome == "queued_cancelled":
            assert client.post(action(second, "cancel")).json()["status"] == "cancelled"
        sqs.reply(planner, result=plan_result([plan_step("예산 확인")]))
        sqs.reply(sqs.next_llm(), result=chat_result(None, [tool_call("first", "ask_user", QUESTION)]))
        if outcome == "queued_cancelled":
            assert waiting(client, first)["interaction"]["question"] == QUESTION["question"]
            return
        assert finished(client, first)["status"] == "cancelled"
        events = client.get(action(first, "events")).json()["events"]
        assert [e["data"]["status"] for e in events if e["type"] == "status"] == [
            "queued", "running", "waiting_for_user", "cancelled"]
    next_model = sqs.next_llm()
    assert next_model["payload"]["messages"][-1]["content"] == OTHER_CHAT["text"]
    sqs.reply(next_model, result=direct_result("반가워!"))
    assert finished(client, second)["status"] == "completed"


@pytest.mark.parametrize("queue_api", [{"job_user_limit": 1}], indirect=True)
def test_rejected_or_replayed_other_session_chat_preserves_question(queue_api):
    client, sqs = queue_api
    body = {**OTHER_CHAT, "requestId": "old-request"}
    previous = client.post(CHAT, json=body)
    sqs.reply(sqs.next_llm(), result=direct_result("이전 답변"))
    assert finished(client, previous)["status"] == "completed"
    receipt, snap = start_question(client, sqs)
    jobs = client.app.state.runtime.jobs
    timer = jobs.deadlines[snap["jobId"]]

    assert client.post(CHAT, json={**OTHER_CHAT, "text": "  "}).status_code == 422
    assert client.post(CHAT, json={**body, "text": "충돌"}).status_code == 409
    replay = client.post(CHAT, json=body)
    assert replay.status_code == 202 and replay.json() == {**previous.json(), "status": "completed"}
    refused = client.post(CHAT, json=OTHER_CHAT)
    assert refused.status_code == 429 and refused.json()["detail"]["code"] == "USER_JOB_LIMIT"
    assert client.get(receipt.headers["Location"]).json() == snap
    assert jobs.deadlines[snap["jobId"]] is timer and not timer.cancelled() and sqs.sent.empty()


@pytest.mark.parametrize("first", ["answer", "chat", "timeout"])
async def test_other_session_admission_races_with_question_end(monkeypatch, first):
    jobs = JobManager(Settings())
    waiting, started = asyncio.Event(), asyncio.Event()

    async def chat(ctx, body):
        if body.session_id == BODY["sessionId"]:
            waiting.set()
            return await jobs.ask_user(ctx.job.job_id, body.user_id, body.session_id,
                                       {**QUESTION, "options": [], "allowFreeText": True})
        started.set()
        return {}

    def submit(data):
        body = CoachChatRequest.model_validate(data)
        return jobs.submit("coach.chat", body, user=body.user_id, session=body.session_id)

    jobs.register("coach.chat", chat, serialize_user=True)
    try:
        old = submit(BODY)
        await asyncio.wait_for(waiting.wait(), 1)
        question_id = old.interaction["questionId"]
        # Both operations run before the task or its timeout callback can run again.
        if first == "answer":
            jobs.answer(old, question_id, "50만원")
        elif first == "timeout":
            loop = asyncio.get_running_loop()
            clock = loop.time
            monkeypatch.setattr(loop, "time", lambda: clock() + jobs.settings.user_answer_timeout + 1)
        new = submit(OTHER_CHAT)
        assert new.status == "queued" and old.user in jobs.serial
        with pytest.raises(AdmissionError, match="QUESTION_NOT_PENDING"):
            jobs.answer(old, question_id, "뒤늦은 답변")

        await asyncio.wait_for(started.wait(), 1)
        assert new.status == "completed"
        if first == "answer":
            assert old.status == "completed" and old.result["answer"] == "50만원"
        elif first == "timeout":
            assert old.status == "failed" and old.error["code"] == "USER_ANSWER_TIMEOUT"
        else:
            assert old.status == "cancelled"
    finally:
        await jobs.close()


@pytest.mark.parametrize("queue_api", [{"job_concurrency": 1, "job_queue_size": 1}], indirect=True)
def test_wait_releases_slot_and_resume_preserves_user_order(queue_api):
    client, sqs = queue_api
    receipt, snap = start_question(client, sqs)
    other = client.post(CHAT, json={**BODY, "userId": 18, "text": "다른 사용자"})
    active = sqs.next_llm()
    assert active["payload"]["messages"][-1]["content"] == "다른 사용자"
    assert client.get(receipt.headers["Location"]).json() == snap

    submitted = answer(client, receipt, snap["interaction"]["questionId"], "50만원")
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "queued" and submitted.json()["interaction"] is None
    assert sqs.sent.empty()
    sqs.reply(active, result=direct_result("네."))
    resumed = sqs.next_llm()
    assert json.loads(resumed["payload"]["messages"][-1]["content"])["data"]["answer"] == "50만원"
    same = client.post(CHAT, json={**BODY, "sessionId": "other-room", "text": "내 다음 요청"})
    assert client.get(same.headers["Location"]).json()["status"] == "queued"
    sqs.reply(resumed, result=chat_result(None, [tool_call("blocks", "get_blocks", {})]))
    sqs.reply(sqs.next_llm(), result=chat_result("목표 확인 완료"))
    follow = sqs.next_llm()
    assert [m["content"] for m in follow["payload"]["messages"][1:]] == ["내 다음 요청"]
    sqs.reply(follow, result=direct_result("무엇을 도와드릴까요?"))
    assert all(finished(client, r)["status"] == "completed" for r in (receipt, same, other))


@pytest.mark.parametrize("queue_api", [{"job_concurrency": 1}], indirect=True)
def test_cancel_after_answer_while_waiting_for_slot(queue_api):
    client, sqs = queue_api
    receipt, snap = start_question(client, sqs)
    other = client.post(CHAT, json={**BODY, "userId": 18})
    active = sqs.next_llm()
    submitted = answer(client, receipt, snap["interaction"]["questionId"], "50만원")
    assert submitted.json()["status"] == "queued"
    next_turn = client.post(CHAT, json={**BODY, "sessionId": "other-room", "text": "다시 시작"})
    assert client.get(receipt.headers["Location"]).json() == submitted.json()
    cancelled = client.post(action(receipt, "cancel")).json()
    assert cancelled["status"] == cancelled["plan"]["status"] == "cancelled"
    assert cancelled["plan"]["steps"][0]["status"] == "interrupted" and cancelled["interaction"] is None
    sqs.reply(active, result=direct_result("완료"))
    follow = sqs.next_llm()
    assert [m["content"] for m in follow["payload"]["messages"][1:]] == ["다시 시작"]
    sqs.reply(follow, result=direct_result("확인"))
    assert finished(client, next_turn)["status"] == "completed"
    assert finished(client, other)["status"] == "completed"
    assert finished(client, receipt) == cancelled and sqs.sent.empty()


@pytest.mark.parametrize("queue_api,stop", [({}, "cancel"), ({"user_answer_timeout": .5}, "expire"),
                                           ({}, "shutdown")], indirect=["queue_api"])
def test_stop_while_waiting_closes_plan_and_rejects_late_answers(queue_api, stop):
    client, sqs = queue_api
    receipt, snap = start_question(client, sqs)
    if stop == "cancel":
        assert client.post(action(receipt, "cancel")).status_code == 200
    elif stop == "shutdown":
        client.portal.call(client.app.state.runtime.jobs.close)
    done = finished(client, receipt)
    expected = "failed" if stop == "expire" else "cancelled"
    assert done["status"] == done["plan"]["status"] == expected
    assert done["plan"]["steps"][0]["status"] == ("failed" if stop == "expire" else "interrupted")
    assert done["interaction"] is done["result"] is done["plan"]["currentStepId"] is None
    if stop == "expire":
        assert done["error"]["code"] == "USER_ANSWER_TIMEOUT"
    assert answer(client, receipt, snap["interaction"]["questionId"], "late").status_code == 409
    assert client.get(receipt.headers["Location"]).json() == done and sqs.sent.empty()
    jobs = client.app.state.runtime.jobs
    assert not jobs.deadlines and not jobs.serial


@pytest.mark.parametrize("queue_api", [{"chat_max_model_calls": 2}, {"chat_max_tool_calls": 1}], indirect=True)
def test_question_does_not_reset_model_or_tool_allowance(queue_api):
    client, sqs = queue_api
    receipt, snap = start_question(client, sqs)
    response = answer(client, receipt, snap["interaction"]["questionId"], "50만원")
    assert response.status_code == 200
    if client.app.state.runtime.settings.chat_max_tool_calls == 1:
        follow = sqs.next_llm()
        sqs.reply(follow, result=chat_result(None, [tool_call("again", "ask_user", QUESTION)]))
    done = finished(client, receipt)
    assert done["status"] == "failed" and done["error"]["code"] == "STEP_LIMIT"
    assert sqs.sent.empty() and done["interaction"] is None


@pytest.mark.parametrize("slot_busy", [False, True])
@pytest.mark.parametrize("resume_via", ["answer", "chat"])
async def test_only_user_wait_is_excluded_from_the_existing_deadline(monkeypatch, slot_busy, resume_via):
    loop = asyncio.get_running_loop()
    real_time = loop.time
    offset = 0
    monkeypatch.setattr(loop, "time", lambda: real_time() + offset)
    jobs = JobManager(Settings(job_concurrency=1, job_timeout=60, user_answer_timeout=300))
    ready, ask, resumed, stopped = (asyncio.Event() for _ in range(4))

    async def chat(ctx, _):
        ready.set()
        try:
            await ask.wait()
            await jobs.ask_user(ctx.job.job_id, ctx.job.user, ctx.job.session,
                                {**QUESTION, "options": [], "allowFreeText": True})
            resumed.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    jobs.register("coach.chat", chat, serialize_user=True)
    try:
        job = jobs.submit("coach.chat", CoachChatRequest.model_validate(BODY), user=17, session="trip")
        await asyncio.wait_for(ready.wait(), 1)
        offset += 40
        ask.set()
        await asyncio.sleep(0)
        assert job.status == "waiting_for_user"
        offset += 120
        await asyncio.sleep(0)
        assert job.status == "waiting_for_user"
        if slot_busy:
            occupied = asyncio.Event()

            async def other_job(ctx, body):
                occupied.set()
                await asyncio.Event().wait()

            jobs.register("other", other_job)
            jobs.submit("other", {}, user=18)
            await asyncio.wait_for(occupied.wait(), 1)
        question_id = job.snapshot()["interaction"]["questionId"]
        if resume_via == "answer":
            jobs.answer(job, question_id, "예")
        else:
            body = CoachChatRequest.model_validate({**BODY, "text": "다른 목표로 변경"})
            assert jobs.submit("coach.chat", body, user=17, session="trip") is job
            deadline = jobs.deadlines[job.job_id]
            assert jobs.submit("coach.chat", body, user=17, session="trip") is job
            assert jobs.deadlines[job.job_id] is deadline and job.inbox.version == 3
        if slot_busy:
            assert job.status == "queued"
        else:
            await asyncio.wait_for(resumed.wait(), 1)
        offset += 21
        await asyncio.wait_for(stopped.wait(), 1)
        assert job.status == "failed" and job.error["code"] == "JOB_TIMEOUT"
        assert resumed.is_set() != slot_busy
        with pytest.raises(AdmissionError):
            jobs.answer(job, question_id, "늦은 답")
    finally:
        await jobs.close()
