"""Hold actual worker requests at known safe points and drive the public chat API."""
import asyncio
import json
from concurrent.futures import Future

import pytest

from app.agent.mood import MOOD_PROMPTS
from app.schemas.coach_chat import CoachChatRequest
from tests.fakes import chat_result, direct_result, finished, plan_result, plan_step, until


CHAT = "/internal/ai/coach/chat"
OWNER = {"userId": 42, "sessionId": "room"}
TRANSFER = "propose_block_transfer"
BLOCKS = [{"blockId": 1, "name": "생활비", "balance": 100000}, {"blockId": 2, "name": "여행", "balance": 0}]


def send(client, text, key, **context):
    response = client.post(CHAT, json={**OWNER, "text": text, "requestId": key, **context})
    assert response.status_code == 202, response.text
    return response


def users(envelope):
    return [m["content"] for m in envelope["payload"]["messages"] if m["role"] == "user"]


def tool(name, call_id, **arguments):
    return {"name": name, "id": call_id, "arguments": arguments}


def test_inflight_planner_uses_ordered_inputs_and_saves_one_exchange(queue_api):
    client, sqs = queue_api
    first = send(client, "내 상황에 맞는 적금 찾아줘", "initial", mood={"type": "sad"})
    original = sqs.next_llm()
    second = send(client, "나는 대학생이야", "student", mood={"type": "angry"})
    third = send(client, "1년 이하로 해줘", "duration")
    assert [r.json()["messageSeq"] for r in (first, second, third)] == [1, 2, 3]
    assert {r.json()["jobId"] for r in (first, second, third)} == {first.json()["jobId"]}
    snap = client.get(first.headers["Location"]).json()
    assert (snap["acceptedInputSeq"], snap["appliedInputSeq"]) == (3, 1)
    sqs.reply(original, result=direct_result("오래된 응답"))
    fresh = sqs.next_llm()
    assert users(fresh)[-2:] == ["나는 대학생이야", "1년 이하로 해줘"]
    assert json.loads(users(fresh)[0]) == {"request": "내 상황에 맞는 적금 찾아줘", "context": {"mood": {"type": "sad"}}}
    for call in (original, fresh):
        messages = call["payload"]["messages"]
        assert messages[0]["content"].count(MOOD_PROMPTS["sad"]) == 1
        assert MOOD_PROMPTS["angry"] not in str(messages)
        assert "angry" not in str(messages[1:])
    sqs.reply(fresh, result=direct_result("대학생 대상 1년 이하 조건을 확인할게요."))
    done = finished(client, first)
    assert done["acceptedInputSeq"] == done["appliedInputSeq"] == 3
    assert done["result"] == {"text": "대학생 대상 1년 이하 조건을 확인할게요.", "transfer": None}

    # Replays must find the original message, even with a different active Job.
    next_job = send(client, "다음 이야기", "next", mood={"type": "happy"})
    history = sqs.next_llm()
    assert MOOD_PROMPTS["happy"] in history["payload"]["messages"][0]["content"]
    assert MOOD_PROMPTS["sad"] not in str(history)
    assert users(history)[:-1] == ["내 상황에 맞는 적금 찾아줘", "나는 대학생이야", "1년 이하로 해줘"]
    assert json.loads(users(history)[-1]) == {"request": "다음 이야기", "context": {"mood": {"type": "happy"}}}
    assert [m["content"] for m in history["payload"]["messages"] if m["role"] == "assistant"] == [done["result"]["text"]]
    replay = send(client, "1년 이하로 해줘", "duration").json()
    assert replay == {**third.json(), "status": "completed"}
    sqs.reply(history, result=direct_result("좋아요."))
    assert finished(client, next_job)["acceptedInputSeq"] == 1


@pytest.mark.parametrize("queue_api", [{"chat_max_model_calls": 2}], indirect=True)
def test_discarded_inference_charged_without_committing_stale_answer(queue_api):
    client, sqs = queue_api
    first = send(client, "잔액 확인해줘", "one")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("잔액 확인", "get_blocks")]))
    inflight = sqs.next_llm()
    send(client, "조회 그만해", "two")
    sqs.reply(inflight, result=chat_result(None, [tool("get_blocks", "stale")]))
    done = finished(client, first)
    assert done["status"] == "failed" and done["error"]["code"] == "STEP_LIMIT"
    assert done["plan"]["steps"][0]["status"] == "interrupted"
    assert done["acceptedInputSeq"] == 2 and done["result"] is None and sqs.sent.empty()
    user = client.portal.call(client.app.state.runtime.agents.get_agent, OWNER["userId"])
    assert not user.rooms[OWNER["sessionId"]]


@pytest.mark.parametrize("new_amount", [None, 20000])
def test_new_input_supersedes_prepared_transfer_at_final_inference(queue_api, new_amount):
    client, sqs = queue_api
    first = send(client, "생활비에서 여행으로 5만원 옮겨줘", "initial", blocks=BLOCKS)
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("이동 준비", "get_blocks", TRANSFER)]))
    args = {"from_block_id": 1, "to_block_id": 2, "amount": 50000}
    sqs.reply(sqs.next_llm(), result=chat_result(None, [tool("get_blocks", "b"), tool(TRANSFER, "old", **args)]))
    old_final = sqs.next_llm()
    assert json.loads(old_final["payload"]["messages"][-1]["content"])["data"]["transfer"]["amount"] == 50000
    change = "옮기지 마" if new_amount is None else "5만원 말고 2만원으로 해줘"
    follow = send(client, change, "change", blocks=[])
    assert follow.json()["appended"] and follow.json()["jobId"] == first.json()["jobId"]
    sqs.reply(old_final, result=chat_result("이전 제안을 확인해 주세요."))
    revised = sqs.next_llm()
    assert users(revised)[-1] == change
    if new_amount is None:
        sqs.reply(revised, result=direct_result("이동 제안을 중단했어요."))
        done = finished(client, first)
        assert done["result"] == {"text": "이동 제안을 중단했어요.", "transfer": None}
        assert done["plan"]["status"] == "discarded"
    else:
        sqs.reply(revised, result=plan_result([plan_step("수정한 금액으로 제안", TRANSFER)]))
        fresh = sqs.next_llm()
        assert [t["name"] for t in fresh["payload"]["tools"]] == [TRANSFER]
        assert change in users(fresh)
        sqs.reply(fresh, result=chat_result(None, [tool(TRANSFER, "updated", **{**args, "amount": new_amount})]))
        sqs.reply(sqs.next_llm(), result=chat_result("수정한 제안이에요."))
        done = finished(client, first)
        assert done["plan"]["planRevision"] == 2
        assert done["result"]["transfer"] == {"fromBlockId": 1, "toBlockId": 2, "amount": new_amount}
        assert "20,000" in done["result"]["text"] and "50,000" not in done["result"]["text"]
    assert done["status"] == "completed" and done["appliedInputSeq"] == 2 and sqs.sent.empty()


def test_admission_scheduled_from_final_response_starts_next_job(queue_api, monkeypatch):
    client, sqs = queue_api
    runtime = client.app.state.runtime
    second = Future()
    process = runtime.agents._result_processor
    next_request = CoachChatRequest(**OWNER, text="다음 요청")

    def admit():
        job, message = runtime.jobs.admit("coach.chat", next_request, user=next_request.user_id,
                                          session=next_request.session_id, key="second")
        second.set_result((job.job_id, message.seq))

    def finalize(execution):
        if not second.done():
            # Earliest event-loop callback after the final response is constructed.
            asyncio.get_running_loop().call_soon(admit)
        return process(execution)

    monkeypatch.setattr(runtime.agents, "_result_processor", finalize)
    first = send(client, "첫 요청", "first")
    sqs.reply(sqs.next_llm(), result=direct_result("첫 답변"))
    second_id, seq = second.result(timeout=2)
    assert second_id != first.json()["jobId"] and seq == 1
    assert finished(client, first)["result"]["text"] == "첫 답변"
    next_model = sqs.next_llm()
    assert users(next_model) == ["첫 요청", "다음 요청"]
    sqs.reply(next_model, result=direct_result("다음 답변"))
    replay = send(client, "다음 요청", "second")
    assert replay.json()["jobId"] == second_id
    assert finished(client, replay)["result"]["text"] == "다음 답변"


@pytest.mark.parametrize("queue_api", [{"search_requests_url": "web", "chat_max_tool_calls": 2}], indirect=True)
def test_input_while_web_worker_runs_reuses_result_and_skips_rest_of_batch(queue_api):
    client, sqs = queue_api
    first = send(client, "적금 상품을 찾아서 본문까지 읽어줘", "one")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("상품 검색과 본문 확인", "web_search", "web_fetch")]))
    page = "https://example.org/savings"
    batch = [tool("web_search", "search", query="학생 적금"), tool("web_fetch", "angry", url=page)]
    sqs.reply(sqs.next_llm(), result=chat_result(None, batch))
    queue, search = sqs.sent.get(timeout=2)
    assert (queue, search["task"]) == ("web", "web.search")
    change = "본문은 그만 읽고 찾은 링크만 알려줘"
    send(client, change, "two")
    sqs.reply(search, result={"results": [{"url": page, "title": "학생 적금"}]})
    revised = sqs.next_llm()
    assert users(revised)[-1] == change
    state = next(json.loads(m["content"]) for m in revised["payload"]["messages"]
                 if m["role"] == "assistant" and '"interruptedCalls"' in m["content"])
    call, output = state["interruptedCalls"]
    assert [c["id"] for c in call["tool_calls"]] == [output["tool_call_id"]] == ["search"]
    saved = json.loads(output["content"])
    assert saved["data"]["results"][0]["url"] == page
    step = {**plan_step("찾은 링크 안내"), "reuseEvidence": [1]}
    sqs.reply(revised, result=plan_result([step]))
    final = sqs.next_llm()
    assert final["payload"]["tools"] == []
    assert json.loads(users(final)[0])["toolEvidence"]["web_search"] == saved
    sqs.reply(final, result=chat_result(page))
    done = finished(client, first)
    assert done["result"] == {"text": page, "transfer": None} and done["plan"]["planRevision"] == 2
    until(lambda: search["request_id"] in sqs.deleted)
    assert sqs.sent.empty() and not client.app.state.runtime.models.pending.items
