"""Goal-only planning, dynamic execution and the final chat receipt boundary."""
import json

import pytest

from tests.fakes import assert_execution_tools, assert_goal_schema, chat_result, direct_result, finished, plan_step
from tests.test_ask_user import waiting
from tests.test_finance import CAFE, CHAT_GOAL, PROPOSE, proposal_case
from tests.test_proposal_questions import (
    ARGS, ASK, CLAIM, FALSE_REPLY, GOAL, MOVE, READ, TRANSFER, call, check, invoke, plan, question, reply, submit,
)


TRAVEL = dict(blockId=8, name="여행", type="GOAL", balance=250000, targetAmount=1000000, capacity=2000000)
CAFE_GOAL = dict(CHAT_GOAL, categoryId=33, categoryName="카페", progressRate=50, status="ACTIVE")
SAVINGS = "get_saving_goals"


@pytest.mark.parametrize("prompt,reads,answer", [
    ("여행 목표까지 얼마 남았어?", [READ], "여행 블록 목표까지 750,000원 남았어."),
    ("여행 자금 얼마나 모았어?", [READ], "여행 블록에 250,000원 모았어."),
    ("여행 블록 목표 달성률 알려줘.", [READ], "여행 블록 목표 달성률은 25%야."),
    ("카페 절약 목표 달성했어?", [SAVINGS], "카페 절약 목표의 현재 진행률은 50%야."),
    ("내 절약 목표 알려줘.", [SAVINGS], "카페 절약 목표가 진행 중이야."),
    ("여행 자금과 카페 절약 목표를 비교해 줘.", [READ, SAVINGS],
     "여행 블록은 목표의 25%를 모았고 카페 절약 목표의 진행률은 50%야."),
])
def test_competing_financial_goals(queue_api, prompt, reads, answer):
    client, sqs = queue_api
    receipt = submit(client, prompt, **proposal_case(blocks=[TRAVEL], savingGoals=[CAFE_GOAL]))
    step = plan_step("목표 진척 확인", description="사용자가 물어본 목표의 현황을 확인한다.")
    decision = plan(sqs, step)
    assert all(name not in str(decision) for name in (READ, SAVINGS, PROPOSE, MOVE, ASK))
    work = invoke(sqs, *(call(r) for r in reads))["payload"]
    for payload in (decision, work):
        system = payload["messages"][0]["content"]
        assert "블록 목표" in system and "절약 목표" in system and "은행 계좌 송금" in system
    assert_execution_tools(work)
    assert json.loads(work["messages"][-1]["content"])["plan"]["steps"] == [step]
    review = reply(sqs, answer)
    outputs = {m["tool_call_id"]: json.loads(m["content"])["data"]
               for m in review["messages"] if m["role"] == "tool"}
    assert set(outputs) == set(reads)
    if READ in reads:
        assert outputs[READ]["blocks"] == [TRAVEL]
    if SAVINGS in reads:
        assert outputs[SAVINGS]["savingGoals"] == [CAFE_GOAL]
    assert check(client, sqs, receipt, reads, 3) == answer


@pytest.mark.parametrize("topic,read", [("여행 자금 모으기", READ), ("카페 지출 줄이기", SAVINGS)])
def test_ambiguous_goal_uses_prior_dialogue_but_a_fresh_snapshot(queue_api, topic, read):
    client, sqs = queue_api
    earlier = submit(client, topic + " 얘기를 해보자.")
    sqs.reply(sqs.next_llm(), result=direct_result("좋아, 같이 살펴보자."))
    assert finished(client, earlier)["plan"] is None
    receipt = submit(client, "그 목표는 얼마나 진행됐어?", blocks=[TRAVEL], savingGoals=[CAFE_GOAL])
    decision = plan(sqs, plan_step("앞서 이야기한 목표 현황"))
    request = invoke(sqs, call(read))["payload"]
    for payload in (decision, request):
        assert topic in payload["messages"][1]["content"]
        assert "그 목표" in payload["messages"][-1]["content"]
        assert "250000" not in str(payload["messages"])
    result = reply(sqs)
    assert json.loads(result["messages"][-1]["content"])["data"]["available"]
    check(client, sqs, receipt, [read], 3)


@pytest.mark.parametrize("saving", [False, True])
def test_read_only_request_rejects_an_unrequested_action_even_after_valid_reads(queue_api, saving):
    client, sqs = queue_api
    if saving:
        receipt = submit(client, "내 절약 목표 알려줘.", **proposal_case())
        reads, action, args = ["get_categories", SAVINGS], PROPOSE, GOAL
    else:
        receipt = submit(client, "생활비 블록 잔액 알려줘.")
        reads, action, args = [READ], MOVE, ARGS
    plan(sqs, plan_step("현황 조회"))
    invoke(sqs, *(call(r) for r in reads))
    invoke(sqs, call(action, args))
    response = reply(sqs, CLAIM)
    assert json.loads(response["messages"][-1]["content"]) == {"ok": False, "error": "PROPOSAL_NOT_REQUESTED"}
    check(client, sqs, receipt, [*reads, action], 4)


@pytest.mark.parametrize("saving", [False, True])
def test_action_requires_verified_sources_and_can_be_retried_after_reading(queue_api, saving):
    client, sqs = queue_api
    if saving:
        receipt = submit(client, "교통비 절약 목표를 제안해 줘.", **proposal_case())
        reads, action, args = ["get_categories", SAVINGS], PROPOSE, GOAL
    else:
        receipt = submit(client)
        reads, action, args = [READ], MOVE, ARGS
    plan(sqs, plan_step("제안 준비"))
    invoke(sqs, call(action, args, "premature"))
    correction = invoke(sqs, *(call(r) for r in reads))["payload"]
    assert json.loads(correction["messages"][-1]["content"])["error"] == "PROPOSAL_SOURCE_MISSING"
    invoke(sqs, call(action, args))
    reply(sqs, "오늘은 제안을 준비하지 못했어.")
    check(client, sqs, receipt, [action, *reads, action], 5,
          saving=GOAL if saving else None, transfer=None if saving else TRANSFER)


@pytest.mark.parametrize("path", ["direct", "plan", "read", "replan", "recovery"])
@pytest.mark.parametrize("claim", [CLAIM, FALSE_REPLY, "절약 목표 제안을 준비했어. 확인해 줘!",
                                  '{"transfer":{"fromBlockId":1,"toBlockId":2,"amount":50000}}'])
def test_no_proposal_receipt_never_accepts_fake_success(queue_api, path, claim):
    client, sqs = queue_api
    receipt = submit(client)
    if path == "direct":
        decision = sqs.next_llm()
        assert_goal_schema(decision["payload"])
        sqs.reply(decision, result=direct_result(claim))
    else:
        plan(sqs, plan_step("이동 가능 여부 확인"))
        if path != "plan":
            invoke(sqs, call(READ))
        if path == "replan":
            invoke(sqs, call(MOVE, ARGS))
            stale = sqs.next_llm()
            assert submit(client, "취소해 줘.").json()["appended"]
            sqs.reply(stale, result=chat_result(claim))
            decision = sqs.next_llm()
            assert_goal_schema(decision["payload"])
            sqs.reply(decision, result=direct_result(claim))
        else:
            if path == "recovery":
                sqs.reply(sqs.next_llm(), result={**chat_result("잘린 답"), "finish_reason": "length"})
            last = reply(sqs, claim)
            if path == "recovery":
                assert last["tools"] == []
    done = finished(client, receipt)
    assert done["status"] == "completed" and done["result"]["transfer"] is None
    assert "savingGoalProposal" not in done["result"] and done["result"]["text"] != claim
    assert "준비했어" not in done["result"]["text"] and sqs.sent.empty()


def test_valid_proposal_survives_a_broken_final_reply_with_no_tool_reauthorization(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    plan(sqs, plan_step("이동 제안"))
    invoke(sqs, call(READ))
    invoke(sqs, call(MOVE, ARGS))
    sqs.reply(sqs.next_llm(), result={**chat_result("잘린 답"), "finish_reason": "length"})
    recovery = sqs.next_llm()
    assert recovery["payload"]["tools"] == []
    sqs.reply(recovery, result=chat_result(None, [call(ASK, {"question": "승인할까?"})]))
    check(client, sqs, receipt, [READ, MOVE], 5, transfer=TRANSFER)


@pytest.mark.parametrize("queue_api", [{"chat_max_model_calls": 3}], indirect=True)
def test_proposal_on_last_model_call_is_kept_without_extra_inference(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    plan(sqs, plan_step("이동 제안"))
    invoke(sqs, call(READ))
    invoke(sqs, call(MOVE, ARGS))
    check(client, sqs, receipt, [READ, MOVE], 3, transfer=TRANSFER)


def test_amount_followup_cannot_bypass_confirmation_guard_after_replan(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "생활비에서 여행으로 돈 좀 옮겨줘.")
    plan(sqs, plan_step("이동 조건 확인"))
    invoke(sqs, call(READ))
    invoke(sqs, question("얼마를 옮길까?"))
    waiting(client, receipt)
    assert submit(client, "5만원").json()["appended"]
    plan(sqs, plan_step("변경 조건 반영"))
    invoke(sqs, question("이대로 진행할까?", options=["네", "아니요"]))
    resumed = invoke(sqs, call(MOVE, ARGS))["payload"]
    assert json.loads(resumed["messages"][-1]["content"])["error"] == "PROPOSAL_CONFIRMATION_NOT_ALLOWED"
    reply(sqs)
    check(client, sqs, receipt, [READ, ASK, ASK, MOVE], 7, waits=1, version=2, transfer=TRANSFER)
