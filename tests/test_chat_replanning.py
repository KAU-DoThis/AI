"""Control Worker replies to place chat input on exact planning/step boundaries."""
import json

import pytest

from tests.fakes import assert_execution_tools, assert_goal_schema, chat_result, direct_result, finished, plan_result, plan_step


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


def test_planner_balance_example_survives_replanning_and_runs_a_lookup(queue_api):
    client, sqs = queue_api
    travel = {"blockId": 2, "name": "여행", "balance": 350000}
    receipt = post(client, "노트북 구매 목표액이 얼마였지?", blocks=[BLOCK, travel])
    first = sqs.next_llm()
    sqs.reply(first, result=plan_result([plan_step("노트북 목표 확인")]))
    pending = sqs.next_llm()
    assert post(client, "그건 취소하고 여행 블록에 지금 얼마 있어?").json()["appended"]
    sqs.reply(pending, result=chat_result("이전 요청의 답변"))
    revised = sqs.next_llm()

    assert_goal_schema(first["payload"])
    assert first["payload"]["response_format"] == revised["payload"]["response_format"]
    initial = first["payload"]["messages"][0]["content"]
    followup = revised["payload"]["messages"][0]["content"]
    for system in (initial, followup):
        assert "아무런 추가 작업 없이 요청을 종료해도 되는가?" in system
        assert "과거 대화나 장기 기억만으로 최신 상태를 단정하지 마" in system
        assert "노트북 구매 목표액" in system and "카페 절약 목표가 이미 있는지만" in system
    assert "남은 작업이나 질문이 있으면 PLAN" in followup

    # Replay the prompt's example through the Worker schema and the actual tool loop.
    wrong, correct = followup.split("잘못된 판단\n", 1)[1].split("올바른 판단\n", 1)
    assert json.loads(wrong)["type"] == "DIRECT"
    example, _ = json.JSONDecoder().raw_decode(correct)
    assert example["type"] == "PLAN" and len(example["plan"]["steps"]) == 1
    sqs.reply(revised, result=chat_result(None, structured=example))
    step = sqs.next_llm()
    assert "잘못된 판단" not in step["payload"]["messages"][0]["content"]
    sqs.reply(step, result=chat_result(None, [call("get_blocks")]))
    after = sqs.next_llm()
    assert travel in json.loads(after["payload"]["messages"][-1]["content"])["data"]["blocks"]
    answer = "여행 블록에 35만 원 있어."
    sqs.reply(after, result=chat_result(answer))
    done = finished(client, receipt)
    assert done["result"] == {"text": answer, "transfer": None}
    assert done["appliedInputSeq"] == 2 and sqs.sent.empty()


@pytest.mark.parametrize("text,answer", [
    ("안녕!", "안녕! 반가워."),
    ("오늘 너무 힘들어.", "오늘 많이 힘들었구나."),
    ("블록 간 이동이 뭐야?", "한 예산 블록의 돈을 다른 블록으로 옮기는 기능이야."),
])
def test_direct_is_the_final_answer_without_an_execution_call(queue_api, text, answer):
    client, sqs = queue_api
    receipt = post(client, text)
    decision = sqs.next_llm()
    system = decision["payload"]["messages"][0]["content"]
    assert "text가 최종 답변" in system and "실행 Agent도 도구도 호출되지 않아" in system
    assert "인사와 일상 대화, 공감" in system and "기능 설명" in system
    sqs.reply(decision, result=direct_result(answer))
    done = finished(client, receipt)
    assert done["plan"] is None and done["result"] == {"text": answer, "transfer": None}
    assert sqs.sent.empty()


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
    sqs.reply(latest, result=plan_result([plan_step("가입 조건 검토")]))
    step = sqs.next_llm()
    assert users(step)[1:] == [info, term]
    assert json.loads(users(step)[0])["plan"]["steps"] == [plan_step("가입 조건 검토")]
    assert "instruction" not in json.loads(users(step)[0])
    sqs.reply(step, result=chat_result("대학생과 1년 이하 조건을 확인했어요."))
    done = finished(client, receipt)
    assert done["status"] == "completed" and "1년 이하" in done["result"]["text"]
    assert [s["title"] for s in done["plan"]["steps"]] == ["가입 조건 검토"]


@pytest.mark.parametrize("queue_api", [{}, {"chat_plan_use_model_titles": False}], indirect=True)
def test_step_change_preserves_registry_and_preserves_completed_step(queue_api):
    client, sqs = queue_api
    model_titles = client.app.state.runtime.settings.chat_plan_use_model_titles
    receipt = post(client, "잔액을 읽고 이동을 검토해줘.", blocks=[BLOCK])
    url = receipt.json()["statusUrl"]
    old_steps = [plan_step("블록 확인"), plan_step("이동 검토"),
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
    # The old step did not execute a proposal. Its stale answer cannot fail it.
    sqs.reply(stale_step, result=chat_result("이동을 완료했어요."))
    planner = sqs.next_llm()
    assert client.get(url).json()["message"] == "추가 요청을 반영하고 있어요."
    state = planner_state(planner)
    assert state["completedSteps"]["1"]["summary"] == "생활비 잔액을 확인했어요."
    assert "availableEvidence" not in state and "get_blocks" not in str(planner)
    assert users(planner)[-1] == change
    assert [m["role"] for m in planner["payload"]["messages"]] == ["system", "user", "assistant", "user"]
    sqs.reply(planner, result=plan_result([old_steps[0], plan_step("추가 조회")],
                                         title="잔액 점검", text="두 잔액을 함께 확인할게요."))
    revised_step = sqs.next_llm()
    assert_execution_tools(revised_step["payload"])
    assert json.loads(users(revised_step)[0])["currentStep"] == 2
    assert json.loads(users(revised_step)[0])["toolEvidence"]["get_blocks"]["data"]["blocks"] == [BLOCK]
    revised = client.get(url).json()
    assert revised["message"] == "요청 내용을 확인하고 있어요."
    expected = ["블록 확인", "추가 조회"] if model_titles else ["블록 상태 살펴보기", "요청 내용 확인하기 (2/2)"]
    assert [s["title"] for s in revised["plan"]["steps"]] == expected
    assert revised["plan"]["planRevision"] == 2 and revised["plan"]["steps"][0] == done_step
    assert revised["plan"]["currentStepId"] == revised["plan"]["steps"][1]["stepId"]
    details = client.get("/internal/ai/plans/" + before["planId"], params=OWNER).json()
    assert details["goal"] == ("잔액 점검" if model_titles else "요청 내용 확인하기")
    assert "두 잔액을 함께 확인할게요." not in str(details)
    assert [s["status"] for s in details["revisions"][0]["steps"]] == ["completed", "interrupted", "interrupted"]
    sqs.reply(revised_step, result=chat_result(None, [call("get_waiting_funds")]))
    sqs.reply(sqs.next_llm(), result=chat_result("생활비에 2만 원이 있어요."))
    final = finished(client, receipt)
    assert final["result"] == {"text": "생활비에 2만 원이 있어요.", "transfer": None}
    assert final["plan"]["planId"] == before["planId"] and final["plan"]["status"] == "completed"


def test_partial_step_receipt_satisfies_revised_step_without_repeat_execution(queue_api):
    client, sqs = queue_api
    receipt = post(client, "생활비와 미배분 자금을 조회해줘.", blocks=[BLOCK])
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("두 항목 조회")]))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call("get_blocks")]))
    stale = sqs.next_llm()
    post(client, "미배분 자금은 빼고 생활비만.")
    sqs.reply(stale, result=chat_result(None, [call("get_waiting_funds")]))
    replanner = sqs.next_llm()
    state = planner_state(replanner)
    assert "availableEvidence" not in state and "interruptedCalls" not in state
    assert_goal_schema(replanner["payload"])
    assert "get_blocks" not in str(replanner)
    selection = plan_step("생활비만 안내")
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
