"""Exercise the registered question policy through HTTP, the planner and FakeSQS."""
import json

import pytest

from tests.chat_transfer.test_chat_transfer import ARGS, BLOCKS
from tests.fakes import assert_execution_tools, assert_goal_schema, chat_result, direct_result, finished, plan_result, plan_step
from tests.test_ask_user import CHAT, action, answer, tool_call, waiting
from tests.test_finance import BASE, CAFE, PROPOSE, proposal_case
from tests.test_web_chat import WEB, next_web

ASK = "ask_user"
MOVE = "propose_block_transfer"
READ = "get_blocks"
GOAL = {"categoryId": 92}
TRANSFER = {"fromBlockId": 1, "toBlockId": 2, "amount": 50000}
MOVE_TEXT = "생활비에서 여행으로 5만 원 옮겨줘."
SAVE_TEXT = "교통비 절약 목표를 제안해 줘."
CLAIM = "이동 제안을 준비했어. 확인해 줘!"
FALSE_REPLY = "이동 제안 준비됐어. 확인해 줘!"


def submit(client, text=MOVE_TEXT, **fields):
    receipt = client.post(CHAT, json={**BASE, "text": text, "blocks": BLOCKS, **fields})
    assert receipt.status_code == 202
    return receipt


def plan(sqs, *steps):
    req = sqs.next_llm()
    payload = req["payload"]
    assert payload["response_format"]["type"] == "json_schema"
    assert ASK not in payload["messages"][0]["content"]
    assert ASK not in json.dumps(payload["response_format"]["schema"])
    assert not payload.get("tools")
    assert_goal_schema(payload)
    assert all(set(s) == {"title", "description"} for s in steps)
    sqs.reply(req, result=plan_result(list(steps)))
    return payload


def call(name, args=None, key=None):
    return tool_call(key or name, name, args or {})


def question(text, key="ask", **args):
    return call(ASK, {"question": text, **args}, key)


def invoke(sqs, *calls):
    req = sqs.next_llm()
    assert {c["name"] for c in calls} <= {t["name"] for t in req["payload"]["tools"]}
    sqs.reply(req, result=chat_result(None, list(calls)))
    return req


def reply(sqs, text="확인했어."):
    req = sqs.next_llm()
    sqs.reply(req, result=chat_result(text))
    return req["payload"]


def check(client, sqs, receipt, tools, models, *, waits=0, version=1, transfer=None, saving=None):
    done = finished(client, receipt)
    assert done["status"] == "completed" and done["interaction"] is None
    assert done["acceptedInputSeq"] == done["appliedInputSeq"] == version
    page = client.get(action(receipt, "events") + "&limit=100").json()
    assert not page["hasMore"] and not page["historyLost"]
    events = page["events"]
    assert [e["data"]["name"] for e in events if e["type"] == "tool.running"] == tools
    assert sum(e["type"] == "model.request" for e in events) == models
    assert sum(e["data"].get("status") == "waiting_for_user" for e in events) == waits
    assert sqs.sent.empty()
    result = done["result"]
    assert result["transfer"] == transfer
    assert result.get("savingGoalProposal") == saving
    assert result["text"] and result["text"] != FALSE_REPLY
    if transfer:
        assert f"{transfer['amount']:,}원" in result["text"] and "변경되지 않았어요" in result["text"]
    if saving:
        category = "카페" if saving["categoryId"] == CAFE["categoryId"] else "교통"
        assert category in result["text"] and "아직 목표는 설정되지 않았어요" in result["text"]
    return result["text"]


@pytest.mark.parametrize("queue_api", [{}, WEB], indirect=True)
def test_planner_catalog_and_execution_permissions(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    steps = [plan_step("출발과 도착"), plan_step("이동"), plan_step("답변 정리")]
    planner = plan(sqs, *steps)
    expected = {READ, "get_waiting_funds", MOVE, "get_transactions", "analyze_spending",
                "get_categories", "get_saving_goals", "get_saving_suggestions", PROPOSE}
    if client.app.state.runtime.settings.search_requests_url:
        expected.update({"web_search", "web_fetch"})
    assert not any(name in str(planner) for name in expected)
    for name, args in [(READ, {}), (MOVE, ARGS)]:
        payload = invoke(sqs, call(name, args))["payload"]
        assert {t["name"] for t in payload["tools"]} == expected | {ASK}
        assert json.loads(payload["messages"][-1]["content"])["plan"]["steps"] == steps
        assert ASK in payload["messages"][0]["content"]
        reply(sqs)
    final = reply(sqs)
    assert {t["name"] for t in final["tools"]} == expected | {ASK}
    check(client, sqs, receipt, [READ, MOVE], 6, transfer=TRANSFER)


@pytest.mark.parametrize("field,name", [("tools", ASK), ("optionalTools", ASK),
                                        ("tools", "unknown"), ("optionalTools", "unknown")])
@pytest.mark.parametrize("replan", [False, True])
def test_invalid_planner_tool_fails_before_registration(queue_api, field, name, replan):
    client, sqs = queue_api
    receipt = submit(client)
    if replan:
        plan(sqs, plan_step("블록 조회"), plan_step("이동"))
        invoke(sqs, call(READ))
        reply(sqs)
        stale = sqs.next_llm()
        assert submit(client, "3만원으로 바꿔줘.").json()["appended"]
        sqs.reply(stale, result=chat_result(None, [call(MOVE, ARGS)]))
    request = sqs.next_llm()
    assert ASK not in request["payload"]["messages"][0]["content"]
    assert ASK not in json.dumps(request["payload"]["response_format"])
    step = plan_step("조회")
    step.setdefault(field, []).append(name)
    sqs.reply(request, result=plan_result([step]))
    done = finished(client, receipt)
    assert done["status"] == "failed" and done["error"]["code"] == "INVALID_MODEL_RESULT"
    assert done["interaction"] is done["result"] is None
    if replan:
        assert done["plan"]["planRevision"] == 1
    else:
        assert done["plan"] is None
    assert sqs.sent.empty()


@pytest.mark.parametrize("saving", [False, True])
def test_missing_proposal_argument_is_never_filled_in_by_the_host(queue_api, saving):
    client, sqs = queue_api
    if saving:
        receipt = submit(client, "절약 목표 하나 만들어줘.", **proposal_case())
        reads, name, incomplete = ["get_categories", "get_saving_goals"], PROPOSE, {}
    else:
        receipt = submit(client, "생활비에서 여행으로 돈 좀 옮겨줘.")
        reads, name, incomplete = [READ], MOVE, {"from_block_id": 1, "to_block_id": 2}
    plan(sqs, plan_step("조회와 제안"))
    invoke(sqs, *(call(r) for r in reads))
    invoke(sqs, call(name, incomplete))
    recovery = reply(sqs, "조건을 확인하지 못했어.")
    assert recovery["tools"] == []
    assert set(json.loads(recovery["messages"][-1]["content"])["toolEvidence"]) == set(reads)
    check(client, sqs, receipt, reads, 4)


@pytest.mark.parametrize("ambiguous", [False, True])
def test_resume_mid_plan_with_missing_amount_or_similar_destinations(queue_api, ambiguous):
    client, sqs = queue_api
    blocks = BLOCKS
    text, prompt, response = "생활비에서 여행으로 돈 좀 옮겨줘.", "생활비에서 여행으로 얼마를 옮길까?", "5만원"
    if ambiguous:
        blocks = [BLOCKS[0], dict(BLOCKS[1], name="일본 여행"), dict(BLOCKS[2], name="유럽 여행")]
        text, prompt, response = MOVE_TEXT, "일본 여행과 유럽 여행 중 어디로 옮길까?", "유럽 여행"
    receipt = submit(client, text, blocks=blocks)
    steps = [plan_step("블록 확인"), plan_step("이동"), plan_step("답변")]
    plan(sqs, *steps)
    invoke(sqs, call(READ))
    reply(sqs)
    ask = invoke(sqs, question(prompt))["payload"]
    context = json.loads(ask["messages"][-1]["content"])
    assert context["toolEvidence"][READ]["data"]["blocks"] == blocks
    assert context["currentStep"] == 2 and context["plan"]["steps"] == steps
    assert_execution_tools(ask)
    snap = waiting(client, receipt)
    assert snap["result"] is None and sqs.sent.empty()
    assert [s["status"] for s in snap["plan"]["steps"]] == ["completed", "running", "pending"]
    resumed = answer(client, receipt, snap["interaction"]["questionId"], response)
    assert resumed.status_code == 200 and resumed.json()["jobId"] == snap["jobId"]
    target = 3 if ambiguous else 2
    feedback = invoke(sqs, call(MOVE, dict(ARGS, to_block_id=target)))["payload"]
    assert json.loads(feedback["messages"][-1]["content"])["data"]["answer"] == response
    assert "현재 목표" in feedback["messages"][1]["content"]
    reply(sqs)
    assert_execution_tools(reply(sqs))
    check(client, sqs, receipt, [READ, ASK, MOVE], 7, waits=1, transfer=dict(TRANSFER, toBlockId=target))


@pytest.mark.parametrize("ambiguous", [True, False])
def test_cafe_goal_after_category_lookup(queue_api, ambiguous):
    client, sqs = queue_api
    text = "나 절약 목표 하나 만들어줘." if ambiguous else "카페 지출을 줄이는 절약 목표 만들어줘."
    receipt = submit(client, text, **proposal_case())
    reads = ["get_categories", "get_saving_goals"]
    plan(sqs, plan_step("카테고리와 기존 목표"), plan_step("목표 제안"))
    invoke(sqs, *(call(r) for r in reads))
    if ambiguous:
        invoke(sqs, question("어느 지출을 줄일까?", options=["카페", "교통"]))
        snap = waiting(client, receipt)
        assert answer(client, receipt, snap["interaction"]["questionId"], "카페").status_code == 200
    reply(sqs)
    goal = {"categoryId": CAFE["categoryId"]}
    invoke(sqs, call(PROPOSE, goal))
    reply(sqs)
    calls = [*reads, *([ASK] if ambiguous else []), PROPOSE]
    text = check(client, sqs, receipt, calls, 5 + int(ambiguous), waits=int(ambiguous), saving=goal)
    assert "카페" in text


def test_replan_keeps_answer_as_context_only_and_can_ask_again(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "생활비에서 돈 좀 옮겨줘.")
    plan(sqs, plan_step("이동"))
    invoke(sqs, call(READ))
    invoke(sqs, question("얼마를 옮길까?"))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "5만원").status_code == 200
    stale = sqs.next_llm()
    assert submit(client, "여행이나 저축으로 옮겨줘.").json()["jobId"] == snap["jobId"]
    sqs.reply(stale, result=chat_result(None, [call(MOVE, ARGS)]))
    planner = plan(sqs, plan_step("대상 선택과 이동"))
    state = json.loads(next(m["content"] for m in planner["messages"] if m["role"] == "assistant"))
    assert "availableEvidence" not in state and READ not in str(planner)
    assert state["previousAnswers"][0]["answer"] == "5만원"
    props = planner["response_format"]["schema"]["oneOf"][1]["properties"]["plan"]["properties"]
    assert set(props["steps"]["items"]["properties"]) == {"title", "description"}
    revised = invoke(sqs, question("어느 블록을 선택할까?", options=["여행", "저축"]))["payload"]
    context = json.loads(revised["messages"][1]["content"])
    assert context["previousAnswers"] == state["previousAnswers"]
    assert_execution_tools(revised)
    assert set(context["toolEvidence"]) == {READ, ASK}
    second = waiting(client, receipt)
    assert second["interaction"]["questionId"] != snap["interaction"]["questionId"]
    assert answer(client, receipt, second["interaction"]["questionId"], "여행").status_code == 200
    invoke(sqs, call(MOVE, ARGS))
    reply(sqs)
    check(client, sqs, receipt, [READ, ASK, ASK, MOVE], 8, waits=2, version=2, transfer=TRANSFER)


def test_multiple_answers_in_a_lookup_reach_the_proposal_step(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "생활비에서 돈 좀 옮겨줘.")
    plan(sqs, plan_step("출발과 대상"), plan_step("이동"))
    invoke(sqs, call(READ))
    for key, prompt, value in [("target", "어느 블록으로 옮길까?", "여행"), ("amount", "얼마를 옮길까?", "5만원")]:
        invoke(sqs, question(prompt, key=key))
        snap = waiting(client, receipt)
        assert answer(client, receipt, snap["interaction"]["questionId"], value).status_code == 200
    reply(sqs)
    proposal = invoke(sqs, call(MOVE, ARGS))
    context = json.loads(proposal["payload"]["messages"][-1]["content"])
    assert [item["answer"] for item in context["previousAnswers"]] == ["여행", "5만원"]
    reply(sqs)
    check(client, sqs, receipt, [READ, ASK, ASK, MOVE], 7, waits=2, transfer=TRANSFER)


@pytest.mark.parametrize("ask_first", [True, False])
def test_missing_category_defers_same_batch_goal(queue_api, ask_first):
    client, sqs = queue_api
    receipt = submit(client, "절약 목표 만들어줘.", **proposal_case())
    plan(sqs, plan_step("카테고리 확인과 제안"))
    invoke(sqs, call("get_categories"), call("get_saving_goals"))
    calls = [question("어떤 지출을 줄일까?", options=["카페", "교통"]), call(PROPOSE, GOAL)]
    invoke(sqs, *(calls if ask_first else reversed(calls)))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "카페").status_code == 200
    goal = {"categoryId": CAFE["categoryId"]}
    invoke(sqs, call(PROPOSE, goal, "new"))
    reply(sqs)
    check(client, sqs, receipt, ["get_categories", "get_saving_goals", ASK, PROPOSE], 5, waits=1, saving=goal)


@pytest.mark.parametrize("text,prompt,response", [
    ("생활비에서 여행으로 옮겨줘", "얼마를 옮길까?", "5만원"),
    ("여행으로 5만원 옮겨줘", "어느 블록에서 옮길까?", "생활비"),
    ("생활비에서 5만원 옮겨줘", "어느 블록으로 이동할까?", "여행"),
    (MOVE_TEXT, "여행 블록이 두 개인데 어느 블록을 말하는 거야?", "잔액이 10만원인 여행"),
    ("생활비에서 여행으로 옮기고 저축도 해줘", "여러 이동 중 어떤 것을 먼저 진행할까?", "여행으로 5만원"),
])
def test_transfer_collects_input_then_replans_on_chat(queue_api, text, prompt, response):
    client, sqs = queue_api
    blocks = [*BLOCKS, dict(blockId=4, name="여행", balance=0)] if text == MOVE_TEXT else BLOCKS
    receipt = submit(client, text, blocks=blocks)
    plan(sqs, plan_step("대상 확인"), plan_step("이동 제안"))
    invoke(sqs, call(READ))
    invoke(sqs, question(prompt))
    assert waiting(client, receipt)["interaction"]["question"] == prompt
    follow = submit(client, response)
    assert follow.json()["appended"] and follow.json()["jobId"] == receipt.json()["jobId"]
    plan(sqs, plan_step("조건 반영"))
    req = invoke(sqs, call(MOVE, ARGS))
    assert req["payload"]["messages"][-1]["content"] == response
    reply(sqs)
    check(client, sqs, receipt, [READ, ASK, MOVE], 6, waits=1, version=2, transfer=TRANSFER)


@pytest.mark.parametrize("cancel", [False, True])
def test_change_or_cancel_instead_of_answer(queue_api, cancel):
    client, sqs = queue_api
    receipt = submit(client, "생활비에서 여행으로 옮겨줘")
    plan(sqs, plan_step("출발·도착 확인"), plan_step("이동"))
    invoke(sqs, question("얼마를 옮길까?"))
    waiting(client, receipt)
    submit(client, "취소해" if cancel else "저축으로 3만원 옮겨줘")
    if cancel:
        sqs.reply(sqs.next_llm(), result=direct_result("취소했어."))
        assert check(client, sqs, receipt, [ASK], 3, waits=1, version=2) == "취소했어."
    else:
        plan(sqs, plan_step("다른 블록"))
        invoke(sqs, call(READ))
        invoke(sqs, call(MOVE, {**ARGS, "to_block_id": 3, "amount": 30000}))
        reply(sqs)
        check(client, sqs, receipt, [ASK, READ, MOVE], 6, waits=1, version=2,
              transfer={**TRANSFER, "toBlockId": 3, "amount": 30000})


@pytest.mark.parametrize("ask_first", [True, False])
@pytest.mark.parametrize("explicit", [True, False])
def test_real_question_and_premature_proposal_in_same_batch(queue_api, ask_first, explicit):
    client, sqs = queue_api
    receipt = submit(client, "생활비에서 여행으로 옮겨줘")
    plan(sqs, plan_step("금액 확인과 이동"))
    invoke(sqs, call(READ))
    calls = [question("얼마를 옮길까?"), call(MOVE, ARGS)]
    invoke(sqs, *(calls if ask_first else reversed(calls)))
    snap = waiting(client, receipt)
    assert snap["interaction"]["question"] == "얼마를 옮길까?"
    if explicit:
        assert answer(client, receipt, snap["interaction"]["questionId"], "3만원").status_code == 200
    else:
        submit(client, "3만원")
        plan(sqs, plan_step("최신 금액"))
    resumed = invoke(sqs, call(MOVE, {**ARGS, "amount": 30000}, "corrected"))
    if explicit:
        assert all("PROPOSAL_PREPARED" not in m["content"] for m in resumed["payload"]["messages"]
                   if m["role"] == "tool")
    reply(sqs)
    check(client, sqs, receipt, [READ, ASK, MOVE], 5 if explicit else 6, waits=1,
          version=1 if explicit else 2, transfer={**TRANSFER, "amount": 30000})


@pytest.mark.parametrize("saving", [False, True])
@pytest.mark.parametrize("mode", ["normal", "after", "next_step", "first", "last"])
def test_proposal_survives_only_an_inapplicable_confirmation(queue_api, saving, mode):
    client, sqs = queue_api
    name, args = (PROPOSE, GOAL) if saving else (MOVE, ARGS)
    prompt = "이 목표를 등록할까?" if saving else "이대로 이동할까?"
    receipt = submit(client, SAVE_TEXT, **proposal_case()) if saving else submit(client)
    reads = ["get_categories", "get_saving_goals"] if saving else [READ]
    ask_step = mode == "next_step"
    steps = [plan_step("조회 후 제안")]
    if ask_step:
        steps.append(plan_step("필요하면 미배분 자금 확인"))
    plan(sqs, *steps)
    invoke(sqs, *(call(r) for r in reads))
    calls = [call(name, args)]
    if mode in {"first", "last"}:
        calls.insert(0 if mode == "first" else 1, question(prompt))
    invoke(sqs, *calls)
    if mode in {"after", "next_step"}:
        if ask_step:
            reply(sqs)
        invoke(sqs, question(prompt))
    feedback = reply(sqs, FALSE_REPLY)
    outputs = {m["tool_call_id"]: json.loads(m["content"]) for m in feedback["messages"] if m["role"] == "tool"}
    if mode != "normal":
        assert outputs["ask"] == {"ok": False, "error": (
            "PROPOSAL_CONFIRMATION_NOT_ALLOWED" if mode == "first" else "PROPOSAL_ALREADY_PREPARED")}
    order = reads + [c["name"] for c in calls] + ([ASK] if mode in {"after", "next_step"} else [])
    check(client, sqs, receipt, order, 4 + {"after": 1, "next_step": 2}.get(mode, 0),
          transfer=None if saving else TRANSFER, saving=GOAL if saving else None)
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BASE["userId"])
    assert prompt not in str(user.unarchived)


@pytest.mark.parametrize("text,prompt", [
    (MOVE_TEXT, CLAIM),
    (MOVE_TEXT, "생활비에서 여행으로 5만원 옮기는 제안을 만들어도 될까?"),
    (MOVE_TEXT, "이동을 승인하시겠어요?"),
    ("돈을 옮겨 줘", "이동을 승인하시겠어요?"),
    (MOVE_TEXT, "승인 여부를 알려 줘."),
    (MOVE_TEXT, "이동 제안 카드를 확인해 줄래?"),
    (SAVE_TEXT, "절약 목표 제안을 준비했어. 확인해 줘!"),
    (SAVE_TEXT, "절약 목표를 승인하시겠어요?"),
    (SAVE_TEXT, "제안 카드를 확인해 줄래?"),
    (SAVE_TEXT, "목표 금액은 얼마로 할까?"),
    (SAVE_TEXT, "교통 카테고리의 목표 금액은 얼마로 할까?"),
    (SAVE_TEXT, "한 달에 몇 번으로 줄일까?"),
])
def test_no_proposal_no_question_or_false_fallback(queue_api, text, prompt):
    client, sqs = queue_api
    receipt = submit(client, text)
    plan(sqs, plan_step("현황 확인"))
    invoke(sqs, question(prompt))
    feedback = reply(sqs, FALSE_REPLY)
    assert not json.loads(feedback["messages"][-1]["content"])["ok"]
    assert "전달되지 않았" in feedback["messages"][1]["content"]
    assert "만들지 못했어" in check(client, sqs, receipt, [ASK], 3)


def test_blocked_question_without_required_proposal(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    plan(sqs, plan_step("이동"))
    invoke(sqs, question("승인하시겠어요?", options=["승인할래", "나중에"], allowFreeText=False))
    reply(sqs, FALSE_REPLY)
    assert "만들지 못했어" in check(client, sqs, receipt, [ASK], 3)


@pytest.mark.parametrize("options,code", [
    (["승인", "거절"], "PROPOSAL_CONFIRMATION_NOT_ALLOWED"),
    (["월 5만원", "월 10만원"], "SAVING_TERMS_NOT_REQUIRED"),
    (["주 3회", "주 4회"], "SAVING_TERMS_NOT_REQUIRED"),
])
def test_choice_only_approval_or_saving_terms(queue_api, options, code):
    client, sqs = queue_api
    receipt = submit(client, SAVE_TEXT, **proposal_case())
    plan(sqs, plan_step("목표"), plan_step("절약 제안"))
    invoke(sqs, question("어떤 걸 선택할래?", options=options, allowFreeText=False))
    feedback = invoke(sqs, call("get_categories"), call("get_saving_goals"))["payload"]
    assert json.loads(feedback["messages"][-1]["content"]) == {"ok": False, "error": code}
    reply(sqs)
    invoke(sqs, call(PROPOSE, GOAL))
    reply(sqs)
    check(client, sqs, receipt, [ASK, "get_categories", "get_saving_goals", PROPOSE], 6, saving=GOAL)


def test_blocked_question_can_be_corrected_to_collect_missing_input(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "생활비에서 여행으로 옮겨줘")
    plan(sqs, plan_step("이동"))
    invoke(sqs, call(READ))
    invoke(sqs, question(CLAIM))
    invoke(sqs, question("얼마를 옮길까?", key="amount"))
    snap = waiting(client, receipt)
    assert snap["interaction"]["question"] == "얼마를 옮길까?"
    assert answer(client, receipt, snap["interaction"]["questionId"], "5만원").status_code == 200
    invoke(sqs, call(MOVE, ARGS))
    reply(sqs)
    check(client, sqs, receipt, [READ, ASK, ASK, MOVE], 6, waits=1, transfer=TRANSFER)


@pytest.mark.parametrize("saving", [False, True])
def test_recover_with_real_tool_after_blocked_question(queue_api, saving):
    client, sqs = queue_api
    receipt = submit(client, SAVE_TEXT, **proposal_case()) if saving else submit(client)
    name, args = (PROPOSE, GOAL) if saving else (MOVE, ARGS)
    plan(sqs, plan_step("조건 확인"))
    reads = ["get_categories", "get_saving_goals"] if saving else [READ]
    invoke(sqs, *(call(r) for r in reads))
    invoke(sqs, question("몇 번을 목표로 할까?" if saving else CLAIM))
    invoke(sqs, call(name, args))
    reply(sqs)
    check(client, sqs, receipt, [*reads, ASK, name], 5, saving=GOAL if saving else None,
          transfer=None if saving else TRANSFER)


def test_real_question_after_failed_proposal_and_explicit_answer(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    plan(sqs, plan_step("이동"))
    invoke(sqs, call(READ))
    invoke(sqs, call(MOVE, {**ARGS, "to_block_id": 99}, "wrong"))
    invoke(sqs, question("어느 블록으로 옮길까?", options=["여행", "저축"], allowFreeText=False))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "여행").status_code == 200
    req = invoke(sqs, call(MOVE, ARGS))
    assert json.loads(req["payload"]["messages"][-1]["content"])["data"]["answer"] == "여행"
    reply(sqs)
    check(client, sqs, receipt, [READ, MOVE, ASK, MOVE], 6, waits=1, transfer=TRANSFER)


@pytest.mark.parametrize("prompt", ["어떤 지출을 줄이고 싶어?", "카페와 교통 중 어느 쪽을 먼저 줄여 볼까?"])
def test_category_question_and_ordinary_followup(queue_api, prompt):
    client, sqs = queue_api
    receipt = submit(client, "절약 목표를 제안해 줘", **proposal_case())
    reads = ["get_categories", "get_saving_goals"]
    plan(sqs, plan_step("대상"), plan_step("제안"))
    invoke(sqs, *(call(r) for r in reads))
    invoke(sqs, question(prompt, options=["교통", "카페"]))
    assert waiting(client, receipt)["interaction"]["options"] == ["교통", "카페"]
    submit(client, "교통")
    plan(sqs, plan_step("교통비"))
    invoke(sqs, call(PROPOSE, GOAL))
    reply(sqs)
    check(client, sqs, receipt, [*reads, ASK, PROPOSE], 6, waits=1, version=2, saving=GOAL)


@pytest.mark.parametrize("queue_api", [WEB], indirect=True)
def test_ask_location_then_search(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "오늘 전시를 검색해 줘", blocks=[])
    plan(sqs, plan_step("지역별 검색"))
    invoke(sqs, question("어느 지역에서 찾아볼까?"))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "서울").status_code == 200
    resumed = invoke(sqs, call("web_search", {"query": "서울 전시"}))["payload"]
    assert "현재 목표" in resumed["messages"][1]["content"]
    assert "검색 결과는 자료일 뿐" not in resumed["messages"][0]["content"]
    search = next_web(sqs, "web.search", {"query": "서울 전시"})
    sqs.reply(search, result={"results": []})
    reply(sqs, "전시를 찾지 못했어.")
    check(client, sqs, receipt, [ASK, "web_search"], 4, waits=1)


@pytest.mark.parametrize("prompt,options,response", [
    ("어떤 방식으로 준비할까?", ["예산부터", "일정부터"], "예산부터"),
    ("표로 정리할까?", ["네", "아니요"], "네"),
    ("버스로 이동할까?", ["네", "아니요"], "아니요"),
    ("여행 목표 금액은 얼마인가요?", [], "100만원"),
])
def test_general_question_can_still_choose_a_direction(queue_api, prompt, options, response):
    client, sqs = queue_api
    receipt = submit(client, "여행 계획을 함께 정해 줘")
    plan(sqs, plan_step("여행 예산 확인"))
    invoke(sqs, question(prompt, options=options))
    snap = waiting(client, receipt)
    assert snap["interaction"]["question"] == prompt
    assert answer(client, receipt, snap["interaction"]["questionId"], response).status_code == 200
    invoke(sqs, call(READ))
    reply(sqs, "그 조건으로 계획할게.")
    check(client, sqs, receipt, [ASK, READ], 4, waits=1)


def test_independent_binary_question_in_proposal_plan(queue_api):
    client, sqs = queue_api
    receipt = submit(client, MOVE_TEXT + " 소비 분석 범위도 정해 줘.")
    plan(sqs, plan_step("제안과 분석 조건"))
    invoke(sqs, call(READ))
    invoke(sqs, call(MOVE, ARGS))
    invoke(sqs, question("분석에 주말도 포함할까?", options=["네", "아니요"]))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "네").status_code == 200
    reply(sqs)
    check(client, sqs, receipt, [READ, MOVE, ASK], 5, waits=1, transfer=TRANSFER)


def test_progress_notice_is_not_a_question(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "계획을 세워 줘")
    plan(sqs, plan_step("예산 확인"))
    invoke(sqs, question("작업을 진행 중이야. 잠시만 기다려 줘."))
    feedback = reply(sqs, "조건을 확인하지 못했어.")
    assert json.loads(feedback["messages"][-1]["content"])["error"] == "QUESTION_REQUIRES_INPUT"
    check(client, sqs, receipt, [ASK], 3)


def test_spending_period_before_analysis(queue_api):
    client, sqs = queue_api
    receipt = submit(client, "교통비를 분석해 줘", **proposal_case())
    plan(sqs, plan_step("기간별 교통비"))
    invoke(sqs, question("어느 기간을 분석할까?"))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "2026년 9월").status_code == 200
    invoke(sqs, call("analyze_spending", {"startDate": "2026-09-01", "endDate": "2026-09-30",
                                           "categoryCode": "TRANSPORT"}))
    feedback = reply(sqs, "교통비를 확인했어.")
    assert json.loads(feedback["messages"][-1]["content"])["ok"]
    check(client, sqs, receipt, [ASK, "analyze_spending"], 4, waits=1)


def test_old_proposal_cannot_suppress_new_question(queue_api):
    client, sqs = queue_api
    receipt = submit(client, SAVE_TEXT, **proposal_case())
    plan(sqs, plan_step("목표"))
    invoke(sqs, call("get_categories"), call("get_saving_goals"))
    invoke(sqs, call(PROPOSE, GOAL))
    stale = sqs.next_llm()
    submit(client, "그건 취소하고 여행 예산 계획을 세워 줘")
    sqs.reply(stale, result=chat_result("이전 제안"))
    plan(sqs, plan_step("예산 확인"))
    invoke(sqs, question("여행 목표 금액은 얼마인가요?"))
    snap = waiting(client, receipt)
    assert answer(client, receipt, snap["interaction"]["questionId"], "100만원").status_code == 200
    invoke(sqs, call(READ))
    reply(sqs, "100만원을 기준으로 계획할게.")
    check(client, sqs, receipt, ["get_categories", "get_saving_goals", PROPOSE, ASK, READ], 8, waits=1, version=2)


@pytest.mark.parametrize("queue_api", [{}, {"chat_max_tool_calls": 1}, {"chat_max_model_calls": 2}], indirect=True)
def test_repeated_disallowed_questions_stay_bounded(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    plan(sqs, plan_step("확인"))
    invoke(sqs, question(CLAIM))
    settings = client.app.state.runtime.settings
    count = 1
    if settings.chat_max_tool_calls > 1 and settings.chat_max_model_calls > 2:
        invoke(sqs, question("제안 카드를 확인해 줄래?", key="repeat"))
        count += 1
    if settings.chat_max_model_calls > 2:
        assert not reply(sqs, FALSE_REPLY)["tools"]
    text = check(client, sqs, receipt, [ASK] * count, min(count + 2, settings.chat_max_model_calls))
    assert "만들지 못했어" in text


def test_bad_arguments_are_not_repaired_by_refused_confirmation(queue_api):
    client, sqs = queue_api
    receipt = submit(client)
    plan(sqs, plan_step("이동"))
    invoke(sqs, call(READ))
    invoke(sqs, question("어느 블록이야?", options=["여행", " 여행 "], key="invalid"))
    retry = invoke(sqs, call(MOVE, ARGS))
    assert json.loads(retry["payload"]["messages"][-1]["content"])["error"] == "INVALID_ARGUMENTS"
    invoke(sqs, question(CLAIM))
    reply(sqs, FALSE_REPLY)
    assert "보류" in check(client, sqs, receipt, [READ, ASK, MOVE, ASK], 6)


@pytest.mark.parametrize("conflict", [True, False])
def test_saving_rejection_and_conflict_with_blocked_question(queue_api, conflict):
    client, sqs = queue_api
    receipt = submit(client, SAVE_TEXT, **proposal_case(blocks=BLOCKS))
    calls = [call(PROPOSE, GOAL if conflict else {"categoryId": 9999})]
    if conflict:
        calls.append(call(MOVE, ARGS))
    names = [c["name"] for c in calls]
    plan(sqs, plan_step("제안"))
    reads = ["get_categories", "get_saving_goals", READ]
    invoke(sqs, *(call(n) for n in reads))
    invoke(sqs, *calls, question("절약 목표를 승인할까?"))
    reply(sqs, FALSE_REPLY)
    text = check(client, sqs, receipt, [*reads, *names, ASK], 4)
    assert ("한 건" if conflict else "새 절약 목표는 만들지 않았어요") in text


@pytest.mark.parametrize("case", ["rejection", "conflict", "read", "missing", "mixed", "source", "omission"])
def test_refusing_approval_does_not_bypass_real_checks(queue_api, case):
    client, sqs = queue_api
    blocks = [*BLOCKS, dict(blockId=5, name="a" * 33000, balance=0)] if case == "read" else BLOCKS
    receipt = submit(client, blocks=blocks)
    steps = [plan_step("이동")]
    if case == "omission":
        steps.append(plan_step("조건 재검토"))
    plan(sqs, *steps)
    models = 4
    reads = [] if case == "missing" else [READ]
    if reads:
        invoke(sqs, call(READ))
        models += 1
    proposals = [call(MOVE, ARGS)]
    if case in {"rejection", "conflict"}:
        proposals.append(call(MOVE, {**ARGS, "to_block_id": 99 if case == "rejection" else 3}, "second"))
    extra = {"mixed": " 얼마를 옮길까?", "source": " 출발 블록을 알려 줘."}
    approval = question(CLAIM + extra.get(case, ""))
    if case == "read":
        # Two failed rounds reserve the next call for tool-free recovery.
        invoke(sqs, *proposals, approval)
        models -= 1
    else:
        invoke(sqs, *proposals)
        invoke(sqs, approval)
    reply(sqs, FALSE_REPLY)
    if case == "omission":
        # An extra summary without a new action cannot revoke a valid receipt.
        reply(sqs)
        check(client, sqs, receipt, [READ, MOVE, ASK], models + 1, transfer=TRANSFER)
        return
    text = check(client, sqs, receipt, [*reads, *([MOVE] * len(proposals)), ASK], models)
    expected = {"rejection": "찾지 못했어요", "conflict": "한 건"}
    assert expected.get(case, "보류") in text
