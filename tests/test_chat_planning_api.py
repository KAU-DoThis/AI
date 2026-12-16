"""Drive planner and step Worker replies through the real chat and polling API."""
import json

import pytest

from tests.fakes import assert_execution_tools, chat_result, direct_result, finished, plan_result, plan_step, until


CHAT = "/internal/ai/coach/chat"
BODY = {"userId": 42, "sessionId": "budget", "text": "블록과 미배분 자금을 확인해 줘."}
BLOCKS = [{"blockId": 1, "name": "생활비", "balance": 20000}, {"blockId": 2, "name": "여행", "balance": 0}]
TRANSFER = "propose_block_transfer"
ARGS = {"from_block_id": 1, "to_block_id": 2, "amount": 5000}


def tool_call(name, call_id, **arguments):
    return {"name": name, "id": call_id, "arguments": arguments}


def start_plan(client, sqs, steps, **body):
    receipt = client.post(CHAT, json={**BODY, **body})
    assert receipt.status_code == 202
    sqs.reply(sqs.next_llm(), result=plan_result(steps))
    return receipt, sqs.next_llm()


def tool_outputs(request):
    return {message["tool_call_id"]: json.loads(message["content"]) for message in request["payload"]["messages"]
            if message["role"] == "tool"}


@pytest.mark.parametrize("text,clarification", [
    ("생활비에서 여행으로 5만 원을 옮겼어요.", False),
    ("옮겼어요.", False),
    ("어느 블록에서 어느 블록으로 얼마를 옮길까요?", True),
])
def test_direct_transfer_language_respects_real_receipts(queue_api, text, clarification):
    client, sqs = queue_api
    receipt = client.post(CHAT, json={**BODY, "text": "돈 옮겨줘."})
    sqs.reply(sqs.next_llm(), result=direct_result(text))
    done = finished(client, receipt)
    assert done["status"] == "completed" and done["plan"] is done["result"]["transfer"] is None
    reply = done["result"]["text"]
    if clarification:
        assert reply == text
    else:
        assert reply != text and "이동 제안" in reply
    assert sqs.sent.empty()
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BODY["userId"])
    assert user.rooms[BODY["sessionId"]][0][-1]["content"] == reply


@pytest.mark.parametrize("queue_api", [{"chat_plan_use_model_titles": False}], indirect=True)
def test_snapshot_progress_and_context_across_steps_with_server_titles(queue_api):
    client, sqs = queue_api
    marker = "snapshot-only-fund"
    private_instruction = "internal-step-instruction"
    steps = [plan_step("자료 확인", description=private_instruction),
             plan_step("결과 안내")]
    receipt, first = start_plan(client, sqs, steps, blocks=BLOCKS,
                                waitingFunds=[{"waitingFundId": 3, "label": marker, "amount": 100}])
    url = receipt.json()["statusUrl"]
    snapshot = client.get(url).json()
    assert snapshot["status"] == "running" and snapshot["result"] is None
    assert snapshot["message"] == "요청 내용을 확인하고 있어요."
    plan = snapshot["plan"]
    one, two = plan["steps"]
    assert plan["title"] == "요청 내용 확인하기" and plan["status"] == "running"
    assert [one["title"], two["title"]] == ["요청 내용 확인하기 (1/2)", "요청 내용 확인하기 (2/2)"]
    assert len({plan["planId"], one["stepId"], two["stepId"]}) == 3
    assert plan["currentStepId"] == one["stepId"] and one["status"] == "running"
    assert one["startedAt"] and one["endedAt"] is None
    assert two["status"] == "pending" and two["startedAt"] is two["endedAt"] is None
    assert private_instruction not in json.dumps(plan, ensure_ascii=False)
    assert private_instruction in json.dumps(first["payload"]["messages"], ensure_ascii=False)
    assert client.get(url).json()["plan"] == plan and sqs.sent.empty()

    calls = [tool_call("get_blocks", "blocks"), tool_call("get_waiting_funds", "funds")]
    sqs.reply(first, result=chat_result(None, calls))
    after_tools = sqs.next_llm()
    outputs = tool_outputs(after_tools)
    assert outputs["blocks"]["data"]["blocks"] == BLOCKS
    assert outputs["funds"]["data"]["waitingFunds"][0]["label"] == marker
    evidence = "생활비와 여행 블록, 미배분 100원을 확인했어요."
    sqs.reply(after_tools, result=chat_result(evidence))

    last = sqs.next_llm()
    context = json.dumps(last["payload"]["messages"], ensure_ascii=False)
    assert evidence in context and marker in context
    assert client.get(url).json()["message"] == "요청 내용을 확인하고 있어요."
    running = client.get(url).json()["plan"]
    previous, current = running["steps"]
    assert running["planId"] == plan["planId"] and running["currentStepId"] == two["stepId"]
    assert previous["status"] == "completed" and previous["summary"]
    assert previous["startedAt"] <= previous["endedAt"] <= current["startedAt"]
    assert current["status"] == "running" and current["endedAt"] is None
    public_plan = json.dumps(running, ensure_ascii=False)
    assert all(value not in public_plan for value in (marker, private_instruction, evidence))

    final_text = "생활비에 20,000원, 미배분 자금에 100원이 있어요."
    sqs.reply(last, result=chat_result(final_text))
    snapshot = finished(client, receipt)
    assert snapshot["status"] == snapshot["plan"]["status"] == "completed"
    assert snapshot["result"] == {"text": final_text, "transfer": None}
    assert snapshot["plan"]["currentStepId"] is None
    assert all(step["status"] == "completed" and step["endedAt"] for step in snapshot["plan"]["steps"])
    assert sqs.sent.empty()  # The last step produced the final reply.
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BODY["userId"])
    assert user.rooms[BODY["sessionId"]] == [[{"role": "user", "content": BODY["text"]},
                                             {"role": "assistant", "content": final_text}]]
    events = client.get(url.split("?")[0] + "/events", params={"userId": 42, "sessionId": "budget"}).json()["events"]
    assert sum(event["type"] == "step.completed" for event in events) == 2
    assert marker not in json.dumps(events) and private_instruction not in json.dumps(events)


def test_default_plan_keeps_model_titles_and_omits_instructions(queue_api):
    client, sqs = queue_api
    titles = ["블록별 잔액 확인", "지출을 줄일 방법 찾기"]
    steps = [plan_step(t, description="internal-only") for t in titles]
    receipt, first = start_plan(client, sqs, steps, blocks=BLOCKS, text="내 블록을 보면 어떻게 돈을 아낄 수 있을까?")
    url = receipt.json()["statusUrl"]
    initial = client.get(url).json()["plan"]
    assert initial["title"] == "블록 점검"
    assert [s["title"] for s in initial["steps"]] == titles
    assert [s["status"] for s in initial["steps"]] == ["running", "pending"]
    assert "internal-only" in str(first["payload"]["messages"])

    sqs.reply(first, result=chat_result(None, [tool_call("get_blocks", "read")]))
    sqs.reply(sqs.next_llm(), result=chat_result("조회 완료"))
    last = sqs.next_llm()
    running = client.get(url).json()["plan"]
    assert [s["status"] for s in running["steps"]] == ["completed", "running"]
    sqs.reply(last, result=chat_result("확인한 내용을 정리했어요."))
    done = finished(client, receipt)
    assert done["status"] == "completed"
    for plan in (initial, running, done["plan"]):
        assert plan["title"] == "블록 점검"
        assert [s["title"] for s in plan["steps"]] == titles
        assert "internal-only" not in str(plan)


@pytest.mark.parametrize("second_amount, expected_transfer", [
    (5000, {"fromBlockId": 1, "toBlockId": 2, "amount": 5000}), (6000, None),
])
def test_proposals_from_different_steps_share_one_receipt_history(queue_api, second_amount, expected_transfer):
    client, sqs = queue_api
    steps = [plan_step("블록 확인과 제안"), plan_step("제안 검토")]
    receipt, first = start_plan(client, sqs, steps, blocks=BLOCKS, text="생활비에서 여행으로 옮겨줘.")
    sqs.reply(first, result=chat_result(None, [tool_call("get_blocks", "read")]))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [tool_call(TRANSFER, "first", **ARGS)]))
    proposal = sqs.next_llm()
    assert tool_outputs(proposal)["first"]["data"]["requiresUserConfirmation"]
    sqs.reply(proposal, result=chat_result("이동 제안을 준비했어요."))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [tool_call(TRANSFER, "second", **{**ARGS, "amount": second_amount})]))
    last = sqs.next_llm()
    assert tool_outputs(last)["second"]["ok"]
    sqs.reply(last, result=chat_result("이동을 완료했어요."))
    done = finished(client, receipt)
    assert done["plan"]["status"] == "completed" and done["result"]["transfer"] == expected_transfer
    assert ("한 건" if expected_transfer is None else "잔액은 변경되지 않았어요") in done["result"]["text"]
    assert "이동을 완료" not in done["result"]["text"]


def test_conditional_transfer_is_a_verified_business_outcome(queue_api):
    client, sqs = queue_api
    receipt, model = start_plan(client, sqs, [plan_step("잔액 확인 후 이동 제안")],
                                text="잔액이 충분하면 50만 원 옮겨줘.", blocks=BLOCKS)
    sqs.reply(model, result=chat_result(None, [tool_call("get_blocks", "read")]))
    args = {**ARGS, "amount": 500000, "require_sufficient_balance": True}
    sqs.reply(sqs.next_llm(), result=chat_result(None, [tool_call(TRANSFER, "conditional", **args)]))
    feedback = sqs.next_llm()
    assert tool_outputs(feedback)["conditional"] == {"ok": False, "error": "INSUFFICIENT_SNAPSHOT_BALANCE"}
    sqs.reply(feedback, result=chat_result("이동을 완료했어요."))
    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "completed"
    assert done["result"]["transfer"] is None and "잔액" in done["result"]["text"]
    assert "이동을 완료" not in done["result"]["text"]


def test_failed_prerequisite_blocks_an_otherwise_valid_proposal(queue_api):
    client, sqs = queue_api
    steps = [plan_step("블록 조회"), plan_step("이동 제안")]
    blocks = [*BLOCKS, {"blockId": 3, "name": "a" * 33000, "balance": 0}]
    receipt, model = start_plan(client, sqs, steps, blocks=blocks)
    sqs.reply(model, result=chat_result(None, [tool_call("get_blocks", "read")]))
    after = sqs.next_llm()
    assert tool_outputs(after)["read"]["error"] == "TOOL_RESULT_TOO_LARGE"
    sqs.reply(after, result=chat_result("블록을 확인하지 못했어."))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [tool_call(TRANSFER, "candidate", **ARGS)]))
    prepared = sqs.next_llm()
    assert tool_outputs(prepared)["candidate"] == {"ok": False, "error": "PROPOSAL_SOURCE_MISSING"}
    sqs.reply(prepared, result=chat_result("이동 제안을 준비했어."))
    done = finished(client, receipt)
    assert done["status"] == "completed"
    assert done["result"]["transfer"] is None and "보류" in done["result"]["text"]


def test_step_can_recover_from_invalid_proposal_arguments(queue_api):
    client, sqs = queue_api
    receipt, model = start_plan(client, sqs, [plan_step("이동 제안")], blocks=BLOCKS,
                                  text="생활비에서 여행으로 5천원 옮겨줘.")
    sqs.reply(model, result=chat_result(None, [tool_call("get_blocks", "read")]))
    wrong = tool_call(TRANSFER, "same_block", **{**ARGS, "to_block_id": ARGS["from_block_id"]})
    sqs.reply(sqs.next_llm(), result=chat_result(None, [wrong]))
    correction = sqs.next_llm()
    assert tool_outputs(correction)["same_block"] == {"ok": False, "error": "INVALID_ARGUMENTS"}
    sqs.reply(correction, result=chat_result(None, [tool_call(TRANSFER, "corrected", **ARGS)]))
    sqs.reply(sqs.next_llm(), result=chat_result("제안을 확인해 주세요."))
    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "completed"
    assert done["result"]["transfer"] == {"fromBlockId": 1, "toBlockId": 2, "amount": 5000}


def test_unmet_condition_can_skip_optional_proposal_with_observed_data(queue_api):
    client, sqs = queue_api
    steps = [plan_step("블록 확인"),
             plan_step("조건에 맞으면 이동 제안")]
    receipt, model = start_plan(client, sqs, steps, blocks=BLOCKS,
                                text="생활비가 3만 원 넘으면 여행으로 5천 원 옮겨줘.")
    sqs.reply(model, result=chat_result(None, [tool_call("get_blocks", "read")]))
    after_read = sqs.next_llm()
    assert tool_outputs(after_read)["read"]["data"]["blocks"][0]["balance"] == 20000
    sqs.reply(after_read, result=chat_result("현재 블록을 조회했어요."))
    conditional = sqs.next_llm()
    assert_execution_tools(conditional["payload"])
    assert "20000" in conditional["payload"]["messages"][-1]["content"]
    answer = "생활비 잔액이 2만 원이라 3만 원 초과 조건에 맞지 않아 이동을 제안하지 않았어요."
    sqs.reply(conditional, result=chat_result(answer))
    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "completed"
    assert done["result"] == {"text": answer, "transfer": None} and sqs.sent.empty()


def test_later_verified_rejection_suppresses_earlier_transfer_candidate(queue_api):
    client, sqs = queue_api
    steps = [plan_step("블록 확인 및 후보 준비"),
             plan_step("잔액 조건을 확인해 제안 결정")]
    receipt, first = start_plan(client, sqs, steps, blocks=BLOCKS,
                                text="생활비가 3만 원 넘을 때만 여행 블록에 5천 원을 옮겨줘.")
    sqs.reply(first, result=chat_result(None, [tool_call("get_blocks", "read")]))
    read = sqs.next_llm()
    assert tool_outputs(read)["read"]["data"]["blocks"][0]["balance"] == 20000
    sqs.reply(read, result=chat_result(None, [tool_call(TRANSFER, "candidate", **ARGS)]))
    prepared = sqs.next_llm()
    assert tool_outputs(prepared)["candidate"]["data"]["transfer"]["amount"] == 5000
    sqs.reply(prepared, result=chat_result("이동 후보를 준비했어요."))
    final_check = sqs.next_llm()
    assert_execution_tools(final_check["payload"])
    failed = tool_call(TRANSFER, "check", **{**ARGS, "amount": 30000, "require_sufficient_balance": True})
    sqs.reply(final_check, result=chat_result(None, [failed]))
    sqs.reply(sqs.next_llm(), result=chat_result("생활비가 3만 원을 넘지 않아 이동하지 않을게요."))

    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "completed"
    assert all(step["status"] == "completed" for step in done["plan"]["steps"])
    assert done["result"]["transfer"] is None and "잔액" in done["result"]["text"]
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BODY["userId"])
    assert user.rooms[BODY["sessionId"]][0][-1]["content"] == done["result"]["text"]
    assert sqs.sent.empty()


@pytest.mark.parametrize("planner_reply", [
    pytest.param(None, id="worker-failure"),
    pytest.param(chat_result("ordinary free text"), id="unstructured"),
    pytest.param(chat_result(None, structured={"type": "DIRECT", "text": " "}), id="empty-direct"),
    pytest.param(plan_result([]), id="empty-plan"),
    pytest.param(plan_result([{**plan_step("지원하지 않는 기능"), "tools": ["withdraw_cash"]}]), id="unknown-tool"),
    pytest.param(plan_result([{**plan_step("가짜 상태"), "status": "completed"}]), id="model-owned-status"),
])
def test_initial_worker_failure_or_invalid_decision_never_publishes_plan(queue_api, planner_reply):
    client, sqs = queue_api
    receipt = client.post(CHAT, json=BODY)
    model = sqs.next_llm()
    sqs.reply(model, result=planner_reply, ok=planner_reply is not None)
    state = finished(client, receipt)
    assert state["status"] == "failed" and state["error"]["code"]
    assert state["plan"] is state["result"] is None
    assert "private reason" not in json.dumps(state)
    assert sqs.sent.empty()


@pytest.mark.parametrize("queue_api", [{"chat_plan_max_steps": 1}], indirect=True)
def test_plan_step_limit_is_enforced_before_registration(queue_api):
    client, sqs = queue_api
    receipt = client.post(CHAT, json=BODY)
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("블록"), plan_step("정리")]))
    state = finished(client, receipt)
    assert state["status"] == "failed" and state["plan"] is None
    assert not client.app.state.runtime.plans.plans and sqs.sent.empty()


def test_large_tool_output_is_a_gap_and_an_independent_step_still_runs(queue_api):
    client, sqs = queue_api
    steps = [plan_step("블록"), plan_step("나눌 돈"), plan_step("정리")]
    receipt, model = start_plan(client, sqs, steps, blocks=[{**BLOCKS[0], "name": "a" * 33000}],
                                waitingFunds=[{"waitingFundId": 3, "label": "기타", "amount": 34000}])
    sqs.reply(model, result=chat_result(None, [tool_call("get_blocks", "overflow")]))
    after = sqs.next_llm()
    assert tool_outputs(after)["overflow"] == {"ok": False, "error": "TOOL_RESULT_TOO_LARGE"}
    sqs.reply(after, result=chat_result("블록은 확인하지 못했어."))
    read = sqs.next_llm()
    data = json.loads(read["payload"]["messages"][-1]["content"])
    assert data["toolFailures"] == {"get_blocks": "TOOL_RESULT_TOO_LARGE"} and not data["toolEvidence"]
    sqs.reply(read, result=chat_result(None, [tool_call("get_waiting_funds", "fund")]))
    sqs.reply(sqs.next_llm(), result=chat_result("나눌 돈은 확인했어."))
    final = sqs.next_llm()
    data = json.loads(final["payload"]["messages"][-1]["content"])
    assert data["toolFailures"] == {"get_blocks": "TOOL_RESULT_TOO_LARGE"}
    assert list(data["toolEvidence"]) == ["get_waiting_funds"]
    text = "블록 잔액은 못 봤지만 나눌 돈은 34,000원이야."
    sqs.reply(final, result=chat_result(text))
    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "completed"
    assert done["result"] == {"text": text, "transfer": None}
    assert "못했어요" in done["plan"]["steps"][0]["summary"]
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BODY["userId"])
    assert user.rooms[BODY["sessionId"]][-1][-1]["content"] == text
    assert "TOOL_RESULT_TOO_LARGE" not in str(user.rooms)


def test_no_tool_step_cannot_attest_to_a_lookup(queue_api):
    client, sqs = queue_api
    receipt, model = start_plan(client, sqs, [plan_step("조회")], blocks=BLOCKS)
    sqs.reply(model, result=chat_result("블록 잔액을 확인했어요. 20,000원이에요."))
    done = finished(client, receipt)
    assert "확인하지 못했어" in done["result"]["text"] and "20,000" not in done["result"]["text"]
    assert "조회" not in done["plan"]["steps"][0]["summary"]
    assert sqs.sent.empty()


def test_failed_model_before_any_tool_does_not_run_later_step_or_commit_history(queue_api):
    client, sqs = queue_api
    receipt, active = start_plan(client, sqs, [plan_step("블록 조회"), plan_step("정리")], blocks=BLOCKS)
    sqs.reply(active, ok=False)
    state = finished(client, receipt)
    assert state["status"] == state["plan"]["status"] == "failed"
    assert state["result"] is None and state["plan"]["currentStepId"] is None
    first, later = state["plan"]["steps"]
    assert first["status"] == "failed" and first["endedAt"]
    assert later["status"] == "pending" and later["startedAt"] is None
    assert sqs.sent.empty()
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BODY["userId"])
    assert not user.rooms[BODY["sessionId"]]


@pytest.mark.parametrize("queue_api, cancel", [({}, True), ({"job_timeout": 1}, False)], indirect=["queue_api"])
def test_cancel_or_deadline_during_step_ignores_late_model_reply(queue_api, cancel):
    client, sqs = queue_api
    receipt, model = start_plan(client, sqs, [plan_step("블록 조회"), plan_step("정리")])
    url = receipt.json()["statusUrl"]
    assert client.get(url).json()["plan"]["steps"][0]["status"] == "running"
    if cancel:
        path, query = url.split("?")
        assert client.post(path + "/cancel?" + query).status_code == 200
    terminal = finished(client, receipt)
    expected = "cancelled" if cancel else "failed"
    assert terminal["status"] == terminal["plan"]["status"] == expected
    if not cancel:
        assert terminal["error"]["code"] == "JOB_TIMEOUT"
    first, later = terminal["plan"]["steps"]
    assert terminal["plan"]["currentStepId"] is None and terminal["result"] is None
    assert first["status"] == ("interrupted" if cancel else "failed") and first["endedAt"]
    assert later["startedAt"] is None
    sqs.reply(model, result=chat_result("늦은 답변"))
    until(lambda: model["request_id"] in sqs.deleted)
    assert not client.app.state.runtime.models.pending.items and sqs.sent.empty()
    assert client.get(url).json() == terminal


def test_two_concurrent_plans_isolate_tool_receipts_and_snapshots(queue_api):
    client, sqs = queue_api
    steps = [plan_step("현재 블록 조회")]
    first, first_model = start_plan(client, sqs, steps, blocks=[BLOCKS[0]])
    other_block = {"blockId": 1, "name": "다른 사용자의 블록", "balance": 97}
    second, second_model = start_plan(client, sqs, steps, userId=43, blocks=[other_block])
    assert client.get(first.json()["statusUrl"].replace("userId=42", "userId=43")).status_code == 404
    call = tool_call("get_blocks", "same_call_id")
    # Complete in the opposite order, reusing a tool ID that belongs only to this turn.
    sqs.reply(second_model, result=chat_result(None, [call]))
    result = sqs.next_llm()
    assert tool_outputs(result)["same_call_id"]["data"]["blocks"] == [other_block]
    sqs.reply(result, result=chat_result("다른 블록 97원"))
    other = finished(client, second)
    sqs.reply(first_model, result=chat_result(None, [call]))
    result = sqs.next_llm()
    assert tool_outputs(result)["same_call_id"]["data"]["blocks"] == [BLOCKS[0]]
    assert other_block["name"] not in json.dumps(result["payload"]["messages"], ensure_ascii=False)
    sqs.reply(result, result=chat_result("생활비 20,000원"))
    home = finished(client, first)
    assert home["plan"]["planId"] != other["plan"]["planId"]
    assert home["result"]["text"] == "생활비 20,000원" and other["result"]["text"] == "다른 블록 97원"


@pytest.mark.parametrize("queue_api,tool_limit", [
    ({"chat_max_model_calls": 3}, False), ({"chat_max_tool_calls": 1}, True),
], indirect=["queue_api"])
def test_whole_chat_budget_includes_planner_and_previous_steps(queue_api, tool_limit):
    client, sqs = queue_api
    receipt, first = start_plan(client, sqs, [plan_step("블록"),
                                              plan_step("대기 자금")], blocks=BLOCKS)
    sqs.reply(first, result=chat_result(None, [tool_call("get_blocks", "read")]))
    sqs.reply(sqs.next_llm(), result=chat_result("블록을 확인했어요."))
    if tool_limit:
        next_step = sqs.next_llm()
        sqs.reply(next_step, result=chat_result(None, [tool_call("get_waiting_funds", "funds")]))
    done = finished(client, receipt)
    assert done["status"] == done["plan"]["status"] == "failed" and done["result"] is None
    assert done["error"]["code"] == "STEP_LIMIT"
    assert done["plan"]["steps"][0]["status"] == "completed"
    assert done["plan"]["currentStepId"] is None and sqs.sent.empty()
