import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from fastapi import Request, Response, Depends

from app.api.v1.jobs import submit
from app.core.internal_auth import require_internal_token
from app.core.jobs import AdmissionError, JobManager
from app.core.settings import Settings
from tests.fakes import chat_result, direct_result, finished, plan_result, plan_step

CHAT = "/internal/ai/coach/chat"
BODY = {"userId": 1, "sessionId": "room", "text": "hello"}
BLOCKS = [{"blockId": 1, "balance": 20, "name": "생활비"}, {"blockId": 2, "balance": 10, "name": "여행"}]


def action(response, suffix):
    url = urlsplit(response.headers["Location"])
    return url.path + "/" + suffix + ("?" + url.query if url.query else "")


def test_concurrent_idempotency_scope_and_polling(queue_api):
    client, sqs = queue_api
    body = dict(BODY, requestId="repeat")
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: client.post(CHAT, json=body), range(4)))
    assert {r.status_code for r in responses} == {202}
    assert len({r.json()["jobId"] for r in responses}) == 1
    accepted = responses[0]
    assert accepted.headers["Retry-After"] == "1"
    url = accepted.headers["Location"]
    _, envelope = sqs.sent.get(timeout=1)
    waiting = client.get(url).json()
    assert waiting["activity"]["code"] == "waiting_for_model"
    assert waiting["plan"] is waiting["message"] is None
    assert envelope["payload"]["response_format"]["type"] == "json_schema"
    assert not envelope["payload"]["tools"]
    assert client.post(CHAT, json=dict(body, text="different")).status_code == 409
    for wrong in [url.split("?")[0], url.replace("userId=1", "userId=2"), url.replace("room", "other")]:
        assert client.get(wrong).status_code == 404
    for path in [url, action(accepted, "events")]:
        assert client.get(path, headers={"X-Internal-Token": "bad"}).status_code == 401
    assert client.post(action(accepted, "cancel"), headers={"X-Internal-Token": "bad"}).status_code == 401
    assert sqs.sent.empty()
    sqs.reply(envelope, result=direct_result("안녕"))
    result = finished(client, accepted)
    assert result["result"] == {"text": "안녕", "transfer": None} and result["details"] is None
    assert result["plan"] is None and sqs.sent.empty()
    user = client.portal.call(client.app.state.runtime.agents.get_agent, 1)
    assert user.rooms["room"] == [[{"role": "user", "content": "hello"}, {"role": "assistant", "content": "안녕"}]]
    assert result["createdAt"] <= result["startedAt"] <= result["endedAt"]
    assert client.post(CHAT, json=body).json()["status"] == "completed"


def test_cancel_releases_user_lane_and_discards_late_turn(queue_api):
    client, sqs = queue_api
    cancelled = client.post(CHAT, json=dict(BODY, text="private cancelled text"))
    _, first = sqs.sent.get(timeout=1)
    second = client.post(CHAT, json=dict(BODY, sessionId="next-room", text="next"))
    assert client.get(second.headers["Location"]).json()["status"] == "queued"
    other = client.post(CHAT, json=dict(BODY, userId=2, text="other user"))
    _, parallel = sqs.sent.get(timeout=1)
    assert parallel["payload"]["messages"][-1]["content"] == "other user"
    assert client.post(action(cancelled, "cancel")).json()["status"] == "cancelled"
    _, following = sqs.sent.get(timeout=1)
    assert [m["content"] for m in following["payload"]["messages"][1:]] == ["next"]
    sqs.reply(first, result=direct_result("stale"))
    sqs.reply(following, result=direct_result("next reply"))
    sqs.reply(parallel, result=direct_result("other reply"))
    assert finished(client, second)["result"]["text"] == "next reply"
    assert finished(client, other)["result"]["text"] == "other reply"
    assert finished(client, cancelled)["result"] is None
    runtime = client.app.state.runtime
    assert not runtime.models.pending.items
    user = client.portal.call(runtime.agents.get_agent, 1)
    assert not user.rooms["room"] and len(user.rooms["next-room"]) == 1
    user.last_activity -= 3600
    retiring = client.portal.start_task_soon(runtime.agents.cleanup_idle)
    summary = sqs.next_llm()
    assert "private cancelled text" not in str(summary["payload"]["messages"])
    sqs.reply(summary, result=chat_result(None, structured={"events": []}))
    assert retiring.result(timeout=3) == 1
    assert not sqs.closed and not runtime.models._consumer_task.done()


def test_transfer_tool_round_trip_and_turn_local_snapshot(queue_api):
    client, sqs = queue_api
    first = client.post(CHAT, json=dict(BODY, text="생활비에서 여행으로 5원을 옮겨줘", blocks=BLOCKS))
    planner = sqs.next_llm()
    sqs.reply(planner, result=plan_result([plan_step("블록 확인 및 이동 제안", "get_blocks", "propose_block_transfer")]))
    model = sqs.next_llm()
    for name, args in [("get_blocks", {}), ("propose_block_transfer", {"from_block_id": 1,
                                                                       "to_block_id": 2, "amount": 5})]:
        call = {"id": "call_" + name, "name": name, "arguments": args}
        sqs.reply(model, result=chat_result(None, [call]))
        _, model = sqs.sent.get(timeout=1)
        messages = model["payload"]["messages"]
        assert messages[-2]["tool_calls"] == [call] and messages[-1]["tool_call_id"] == call["id"]
        assert json.loads(messages[-1]["content"])["ok"]
    sqs.reply(model, result=chat_result("이동했어요"))
    result = finished(client, first)["result"]
    assert result["transfer"] == {"fromBlockId": 1, "toBlockId": 2, "amount": 5}
    assert "아직 잔액은 변경되지 않았어요" in result["text"]
    events = client.get(action(first, "events")).json()["events"]
    assert len([e for e in events if e["type"] == "tool.completed"]) == 2
    assert "balance" not in json.dumps(events)
    next_turn = client.post(CHAT, json=dict(BODY, text="지금 블록 확인해줘"))
    _, model = sqs.sent.get(timeout=1)
    history = model["payload"]["messages"]
    assert not any(m["role"] == "tool" for m in history)
    assert result["text"] in [m["content"] for m in history if m["role"] == "assistant"]
    sqs.reply(model, result=plan_result([plan_step("블록 조회", "get_blocks")]))
    model = sqs.next_llm()
    sqs.reply(model, result=chat_result(None, [{"name": "get_blocks", "id": "new_call", "arguments": {}}]))
    _, model = sqs.sent.get(timeout=1)
    assert json.loads(model["payload"]["messages"][-1]["content"])["data"]["blocks"] is None
    sqs.reply(model, result=chat_result("ok"))
    assert finished(client, next_turn)["result"]["transfer"] is None


def test_classifier_jeff_then_structured_category_and_cache(queue_api):
    client, sqs = queue_api
    row = {"transactionId": 1, "occurredAt": "2026-10-10T12:05", "amount": 9000, "direction": "OUT",
           "accountType": "CARD", "merchantOrPayee": "명동연가"}
    accepted = client.post("/internal/v1/classify", json={"transactions": [row, dict(row, transactionId=2)]})
    for index in range(2):
        queue, jeff = sqs.sent.get(timeout=1)
        assert queue == "jeff" and jeff["task"] == "jeff.decide"
        assert jeff["payload"]["state"]["amount"] == 9000
        sqs.reply(jeff, result={"choice": "slm", "probabilities": {"ask": .1, "slm": .9}})
        if index == 0:
            queue, llm = sqs.sent.get(timeout=1)
            assert queue == "llm" and llm["task"] == "llm.chat"
            assert "9000" not in llm["payload"]["messages"][1]["content"]
            sqs.reply(llm, result=chat_result(None, structured={"category_code": "CAFE"}))
    assert [r["categoryCode"] for r in finished(client, accepted)["result"]["results"]] == ["CAFE", "CAFE"]
    assert sqs.sent.empty()


def test_plain_llm_handler_uses_same_poll_api(queue_api):
    client, sqs = queue_api
    runtime = client.app.state.runtime

    async def generate(ctx, body):
        ctx.activity("waiting_for_model", "보고서 생성 결과를 기다리고 있어요.")
        result = await runtime.models.request("llm.chat", {
            "model": "default", "messages": [{"role": "user", "content": body["topic"]}]})
        return {"report": result["content"]}

    runtime.jobs.register("report.generate", generate)

    @client.app.post("/test/report", status_code=202, dependencies=[Depends(require_internal_token)])
    async def report(request: Request, response: Response, body: dict):
        return submit(request, response, "report.generate", body, None)

    accepted = client.post("/test/report", json={"topic": "example"})
    _, model = sqs.sent.get(timeout=1)
    status = client.get(accepted.headers["Location"]).json()
    assert status["progress"] is status["details"] is status["plan"] is status["message"] is None
    sqs.reply(model, result=chat_result("summary"))
    assert finished(client, accepted)["result"] == {"report": "summary"}
    assert not runtime.agents._agents and not runtime.plans.plans


async def test_admission_queue_cancel_deadline_and_retention():
    import pytest
    jobs = JobManager(Settings(job_concurrency=1, job_queue_size=1, job_user_limit=1, job_ttl=.05,
                               job_timeout=.15, job_capacity=2))
    gate = asyncio.Event()

    async def waiting(ctx, data):
        await gate.wait()
        return {}

    jobs.register("wait", waiting)
    first = jobs.submit("wait", {}, user=1, key="key")
    with pytest.raises(AdmissionError, match="USER_JOB_LIMIT"):
        jobs.submit("wait", {}, user=1)
    second = jobs.submit("wait", {}, user=2)
    with pytest.raises(AdmissionError, match="JOB_CAPACITY"):
        jobs.submit("wait", {}, user=3)
    await jobs.cancel(second)
    await asyncio.sleep(.075)
    jobs.store.prune()
    assert first.job_id in jobs.store.jobs and second.job_id not in jobs.store.jobs
    await asyncio.sleep(.11)
    assert first.status == "failed" and first.error["code"] == "JOB_TIMEOUT"
    await asyncio.sleep(.06)
    reused = jobs.submit("wait", {}, user=1, key="key")
    assert reused.job_id != first.job_id
    await jobs.close()
    assert reused.status == "cancelled" and not jobs.running

def test_lost_http_receipt_can_recover_accepted_job(queue_api):
    import pytest

    client, sqs = queue_api
    body = dict(BODY, requestId="recover")
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "path": CHAT, "raw_path": CHAT.encode(), "query_string": b"", "scheme": "http",
             "headers": [(b"content-type", b"application/json"),
                         (b"x-internal-token", client.headers["X-Internal-Token"].encode())]}

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

    async def disconnected(message):
        raise OSError("client disconnected before reading response")

    with pytest.raises(OSError):
        client.portal.call(client.app, scope, receive, disconnected)
    _, model = sqs.sent.get(timeout=1)
    recovered = client.post(CHAT, json=body)
    sqs.reply(model, result=direct_result("recovered"))
    assert finished(client, recovered)["result"]["text"] == "recovered"
    assert sqs.sent.empty()

def test_same_key_in_other_session_is_independent(queue_api):
    client, sqs = queue_api
    headers = {"Idempotency-Key": "same-key"}
    a = client.post(CHAT, json=BODY, headers=headers)
    b = client.post(CHAT, json=dict(BODY, sessionId="different"), headers=headers)
    assert a.json()["jobId"] != b.json()["jobId"]
    _, first = sqs.sent.get(timeout=1)
    sqs.reply(first, result=direct_result("first session"))
    assert finished(client, a)["status"] == "completed"
    _, second = sqs.sent.get(timeout=1)
    assert [m["role"] for m in second["payload"]["messages"]] == ["system", "user"]
    sqs.reply(second, result=direct_result("second session"))
    assert finished(client, b)["status"] == "completed"


async def test_completed_record_holds_its_key_at_store_capacity():
    import pytest
    jobs = JobManager(Settings(job_capacity=1))

    async def instant(ctx, data):
        return {"value": data["value"]}

    jobs.register("echo", instant)
    job = jobs.submit("echo", {"value": "a"}, key="once")
    await jobs.running[job.job_id]
    assert job.status == "completed" and not jobs.queue
    assert jobs.submit("echo", {"value": "a"}, key="once") is job
    with pytest.raises(AdmissionError, match="JOB_CAPACITY"):
        jobs.submit("echo", {"value": "b"}, key="new")
    await jobs.close()
