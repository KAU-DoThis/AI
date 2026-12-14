"""Control Worker replies to place chat input on exact planning/step boundaries."""
import json

import pytest

from tests.fakes import chat_result, direct_result, finished, plan_result, plan_step


CHAT = "/internal/ai/coach/chat"
OWNER = {"userId": 11, "sessionId": "replanning"}
BLOCK = {"blockId": 1, "name": "생활비", "balance": 20000}


def post(client, text, **data):
    receipt = client.post(CHAT, json={**OWNER, "text": text, **data})
    assert receipt.status_code == 202, receipt.text
    return receipt


def users(request):
    return [m["content"] for m in request["payload"]["messages"] if m["role"] == "user"]


def planner_state(request):
    return json.loads(next(m["content"] for m in request["payload"]["messages"] if m["role"] == "assistant"))


def call(name):
    return {"name": name, "id": name, "arguments": {}}


def test_planner_retries_with_ordered_user_roles_and_checks_followup_source(queue_api):
    client, sqs = queue_api
    original, info, term = "적금을 찾아줘", "나는 대학생이야.", "가입 기간은 1년 이하로."
    receipt = post(client, original)
    stale = sqs.next_llm()
    assert users(stale) == [original]
    assert post(client, info).json()["jobId"] == post(client, term).json()["jobId"] == receipt.json()["jobId"]
    sqs.reply(stale, result=direct_result("오래된 답변"))
    latest = sqs.next_llm()
    assert users(latest) == [original, info, term]
    sqs.reply(latest, result=plan_result([{**plan_step("가입 조건 검토"), "inputExcerpt": term}]))
    step = sqs.next_llm()
    assert users(step)[1:] == [info, term]
    assert json.loads(users(step)[0])["plan"]["steps"][0]["inputExcerpt"] == term
    assert "instruction" not in json.loads(users(step)[0])
    sqs.reply(step, result=chat_result("대학생과 1년 이하 조건을 확인했어요."))
    done = finished(client, receipt)
    assert done["status"] == "completed" and "1년 이하" in done["result"]["text"]
    assert [s["title"] for s in done["plan"]["steps"]] == ["알려주신 내용 살펴보기"]


def test_step_change_revises_actual_tool_scope_and_preserves_completed_step(queue_api):
    client, sqs = queue_api
    receipt = post(client, "잔액을 읽고 이동을 검토해줘.", blocks=[BLOCK])
    url = receipt.json()["statusUrl"]
    old_steps = [plan_step("블록 확인", "get_blocks"), plan_step("이동 검토", "propose_block_transfer"),
                 plan_step("이동 안내")]
    sqs.reply(sqs.next_llm(), result=plan_result(old_steps))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call("get_blocks")]))
    sqs.reply(sqs.next_llm(), result=chat_result("생활비 잔액을 확인했어요."))
    stale_step = sqs.next_llm()
    before = client.get(url).json()["plan"]
    done_step = before["steps"][0]
    assert done_step["status"] == "completed" and before["steps"][1]["status"] == "running"
    change = "이동 말고 미배분 자금도 확인해서 잔액을 알려줘."
    post(client, change)
    # The old step did not execute its required proposal. Its stale answer cannot fail it.
    sqs.reply(stale_step, result=chat_result("이동을 완료했어요."))
    planner = sqs.next_llm()
    assert client.get(url).json()["message"] == "추가 요청을 반영하고 있어요."
    state = planner_state(planner)
    assert state["completedSteps"]["1"]["summary"] == "생활비 잔액을 확인했어요."
    assert state["availableEvidence"]["1"]["output"]["data"]["blocks"] == [BLOCK]
    assert users(planner)[-1] == change
    assert [m["role"] for m in planner["payload"]["messages"]] == ["system", "user", "assistant", "user"]
    sqs.reply(planner, result=plan_result([{"completedStep": 1}, plan_step("추가 조회", "get_waiting_funds")],
                                         title="잔액 점검", text="두 잔액을 함께 확인할게요."))
    revised_step = sqs.next_llm()
    assert [t["name"] for t in revised_step["payload"]["tools"]] == ["get_waiting_funds"]
    assert "get_waiting_funds" in json.loads(users(revised_step)[0])["instruction"]
    assert json.loads(users(revised_step)[0])["toolEvidence"]["get_blocks"]["data"]["blocks"] == [BLOCK]
    revised = client.get(url).json()
    assert revised["message"] == "나눌 돈을 확인하고 있어요."
    assert [s["title"] for s in revised["plan"]["steps"]] == ["블록 상태 살펴보기", "나눌 돈 확인하기"]
    assert revised["plan"]["planRevision"] == 2 and revised["plan"]["steps"][0] == done_step
    assert revised["plan"]["currentStepId"] == revised["plan"]["steps"][1]["stepId"]
    details = client.get("/internal/ai/plans/" + before["planId"], params=OWNER).json()
    assert details["goal"] == "요청 내용 확인하기"
    assert [s["status"] for s in details["revisions"][0]["steps"]] == ["completed", "interrupted", "interrupted"]
    sqs.reply(revised_step, result=chat_result(None, [call("get_waiting_funds")]))
    sqs.reply(sqs.next_llm(), result=chat_result("생활비에 2만 원이 있어요."))
    final = finished(client, receipt)
    assert final["result"] == {"text": "생활비에 2만 원이 있어요.", "transfer": None}
    assert final["plan"]["planId"] == before["planId"] and final["plan"]["status"] == "completed"


def test_partial_step_receipt_satisfies_revised_step_without_repeat_execution(queue_api):
    client, sqs = queue_api
    receipt = post(client, "생활비와 미배분 자금을 조회해줘.", blocks=[BLOCK])
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("두 항목 조회", "get_blocks", "get_waiting_funds")]))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call("get_blocks")]))
    stale = sqs.next_llm()
    post(client, "미배분 자금은 빼고 생활비만.")
    sqs.reply(stale, result=chat_result(None, [call("get_waiting_funds")]))
    replanner = sqs.next_llm()
    state = planner_state(replanner)
    assert set(state["availableEvidence"]) == {"1"}
    assert [m["role"] for m in state["interruptedCalls"]] == ["assistant", "tool"]
    assert state["interruptedCalls"][1]["tool_call_id"] == "get_blocks"
    assert "get_waiting_funds" not in str(state["interruptedCalls"])
    selection = {**plan_step("생활비만 안내", "get_blocks"), "reuseEvidence": [1]}
    sqs.reply(replanner, result=plan_result([selection]))
    revised_step = sqs.next_llm()
    assert json.loads(users(revised_step)[0])["toolEvidence"]["get_blocks"]["data"]["blocks"] == [BLOCK]
    assert "instruction" not in json.loads(users(revised_step)[0])
    sqs.reply(revised_step, result=chat_result("생활비는 2만 원이에요."))
    done = finished(client, receipt)
    assert done["status"] == "completed" and done["plan"]["planRevision"] == 2 and sqs.sent.empty()
    events = client.get("/internal/ai/jobs/" + done["jobId"] + "/events", params=OWNER).json()["events"]
    assert [e["data"]["name"] for e in events if e["type"] == "tool.running"] == ["get_blocks"]


@pytest.mark.parametrize("queue_api", [{"chat_max_model_calls": 1}], indirect=True)
def test_discarded_planner_reply_uses_the_existing_call_budget(queue_api):
    client, sqs = queue_api
    receipt = post(client, "처음")
    stale = sqs.next_llm()
    post(client, "수정")
    sqs.reply(stale, result=direct_result("폐기"))
    done = finished(client, receipt)
    assert done["status"] == "failed" and done["error"]["code"] == "STEP_LIMIT"
    assert done["result"] is None and sqs.sent.empty()
