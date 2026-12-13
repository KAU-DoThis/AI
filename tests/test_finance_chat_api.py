"""Drive the registered Planner and Agent Loop, including HTTP suspension and replan."""
import json
from urllib.parse import quote

import pytest

from app.modules.agent.tools import ToolContext, ToolExecutor, ToolRegistry
from app.tools.web import build_web_tools, public_input
from tests.fakes import chat_result, direct_result, finished, plan_result, plan_step, until
from tests.test_finance import ARGS, BASE, CHAT, PROPOSE, proposal_case, request

READS = ["get_categories", "get_saving_goals", "get_saving_suggestions", "get_transactions", "analyze_spending"]


def call(name, **kwargs):
    return dict(name=name, id="call_" + name, arguments=kwargs)


def last(req):
    return json.loads(req["payload"]["messages"][-1]["content"])


def test_live_planning_analysis_ask_resume_and_proposal(queue_api):
    client, sqs = queue_api
    case = proposal_case()
    receipt = client.post(CHAT, json={**BASE, **case, "requestId": "test-live",
                                     "text": "여행을 위해 교통비를 줄일래. 금액을 물어봐 줘."})
    assert receipt.status_code == 202
    url = receipt.headers["Location"]
    planner = sqs.next_llm()
    assert all(value not in str(planner) for value in ("안전택시", "252002"))
    schema = planner["payload"]["response_format"]["schema"]
    enum = schema["oneOf"][1]["properties"]["plan"]["properties"]["steps"]["items"]["properties"]["tools"]["items"]
    assert set(READS + [PROPOSE]) <= set(enum["enum"])
    steps = [plan_step("지출 확인", *READS, "get_blocks"), plan_step("질문", "ask_user"),
             plan_step("절약 제안", PROPOSE)]
    sqs.reply(planner, result=plan_result(steps, title="안전택시", text="252002원"))
    query = sqs.next_llm()
    assert "안전택시" not in query["payload"]["messages"][0]["content"]
    calls = [call(n) for n in READS[:-1]] + [call("analyze_spending", categoryCode="TRANSPORT",
                                                  groupBy="MONTH"), call("get_blocks")]
    sqs.reply(query, result=chat_result(None, calls))
    observed = sqs.next_llm()
    data = [json.loads(m["content"])["data"] for m in observed["payload"]["messages"] if m["role"] == "tool"]
    assert data[3]["transactions"][0]["merchantOrPayee"] == "안전택시"
    assert data[4]["monthlyAverage"] == 84000
    sqs.reply(observed, result=chat_result("조회 완료"))
    ask = sqs.next_llm()
    assert last(ask)["toolEvidence"]["analyze_spending"]["data"]["totalSpending"] == 252002
    sqs.reply(ask, result=chat_result(None, [call("ask_user", question="교통비 목표 지출액은 얼마야?")]))
    until(lambda: client.get(url).json()["status"] == "waiting_for_user", timeout=2)
    state = client.get(url).json()
    response = client.post(url.replace("?", "/answer?"), json={
        "questionId": state["interaction"]["questionId"], "answer": "6만원"})
    assert response.status_code == 200
    sqs.reply(sqs.next_llm(), result=chat_result("목표 지출액 확인"))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call(PROPOSE, **ARGS)]))
    proposal = sqs.next_llm()
    assert last(proposal)["data"]["savingGoalProposal"]["expectedSaving"] == 24000
    sqs.reply(proposal, result=chat_result("택시 목표를 설정했어요."))
    done = finished(client, receipt)
    assert done["status"] == "completed" and done["plan"]["status"] == "completed"
    assert done["result"]["savingGoalProposal"]["baseAmount"] == 84000
    assert "교통" in done["result"]["text"] and "택시" not in done["result"]["text"]
    assert done["result"]["transfer"] is None
    events = client.get(url.replace("?", "/events?")).json()
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BASE["userId"])
    assert user.rooms["r"][-1][-1]["content"] == done["result"]["text"]
    for private in ("안전택시", "252002"):
        assert private not in str((events, state, done["plan"], user.rooms, user.unarchived))
    assert sqs.sent.empty()


@pytest.mark.parametrize("change", ["cancel", "revise", "omit"])
def test_no_stale_proposal(queue_api, change):
    client, sqs = queue_api
    receipt = client.post(CHAT, json={**BASE, **proposal_case()})
    steps = [plan_step("목표 제안", PROPOSE)]
    if change == "omit":
        steps.append({**plan_step("조건 재검토", "get_saving_goals"), "optionalTools": [PROPOSE]})
    sqs.reply(sqs.next_llm(), result=plan_result(steps))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call(PROPOSE, **ARGS)]))
    old = sqs.next_llm()
    assert last(old)["data"]["savingGoalProposal"]["targetAmount"] == 60000
    if change == "omit":
        sqs.reply(old, result=chat_result("다시 검토"))
        sqs.reply(sqs.next_llm(), result=chat_result(None, [call("get_saving_goals")]))
        sqs.reply(sqs.next_llm(), result=chat_result("생략"))
    else:
        follow = client.post(CHAT, json={**BASE, "text": "그만" if change == "cancel" else "5만원으로",
                                         "transactions": [], "categories": []})
        assert follow.json()["appended"] and follow.json()["jobId"] == receipt.json()["jobId"]
        sqs.reply(old, result=chat_result("이전 제안"))
        planner = sqs.next_llm()
        if change == "cancel":
            sqs.reply(planner, result=direct_result("중단했어요."))
        else:
            sqs.reply(planner, result=plan_result(steps))
            sqs.reply(sqs.next_llm(), result=chat_result(None, [call(PROPOSE, **dict(ARGS, targetAmount=50000))]))
            sqs.reply(sqs.next_llm(), result=chat_result("제안"))
    result = finished(client, receipt)["result"]
    if change == "revise":
        assert result["savingGoalProposal"]["targetAmount"] == 50000
        assert result["savingGoalProposal"]["baseAmount"] == 84000
    else:
        assert "savingGoalProposal" not in result


def test_job_and_user_isolation(queue_api):
    client, sqs = queue_api
    for user, fields, expected in [(31, proposal_case(), 252002), (31, {}, None), (32, {}, None)]:
        receipt = client.post(CHAT, json={**BASE, **fields, "userId": user})
        sqs.reply(sqs.next_llm(), result=plan_result([plan_step("지출 조회", "analyze_spending")]))
        sqs.reply(sqs.next_llm(), result=chat_result(None, [call("analyze_spending")]))
        response = sqs.next_llm()
        assert last(response)["data"]["totalSpending"] == expected
        sqs.reply(response, result=chat_result("조회 결과를 확인했어."))
        assert finished(client, receipt)["status"] == "completed"


async def test_external_boundary_blocks_private_inputs():
    sent = []
    async def send(*args):
        sent.append(args)
        return {"results": []}

    async def recall(_):
        return ["남에게 말하지 않은 소중한 비밀"]

    context = ToolContext(31, "room-private", "job", request(**proposal_case()).snapshot())
    executor = ToolExecutor(ToolRegistry(build_web_tools(send)), context)
    with public_input(lambda: ("서울 전시 안전택시 소중한 비밀",), True, recall) as guarded:
        await guarded("test")
        for query in ("안전택시", "252,002원", "소중한 비밀", "여행", "임의 검색어", "room-private"):
            assert (await executor.execute("web_search", dict(query=query)))["error"] == "PRIVATE_WEB_INPUT"
        url = "https://example.org/?q=" + quote("안전택시")
        assert (await executor.execute("web_fetch", dict(url=url)))["error"] == "PRIVATE_WEB_INPUT"
        assert not sent
        assert (await executor.execute("web_search", dict(query="서울 전시")))["ok"]
        assert len(sent) == 1


def test_partial_snapshot_cannot_be_published_as_a_full_amount(queue_api):
    client, sqs = queue_api
    case = proposal_case()
    case["transactionCoverage"]["complete"] = False
    receipt = client.post(CHAT, json={**BASE, **case})
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("지출 조회", "analyze_spending")]))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call("analyze_spending")]))
    sqs.reply(sqs.next_llm(), result=chat_result("총지출은 999원이에요."))
    text = finished(client, receipt)["result"]["text"]
    assert "일부" in text and "252,002원" in text and "999원" not in text


def test_cancel_after_successful_tool_does_not_save_a_proposal(queue_api):
    client, sqs = queue_api
    receipt = client.post(CHAT, json={**BASE, **proposal_case()})
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("절약 목표", PROPOSE)]))
    sqs.reply(sqs.next_llm(), result=chat_result(None, [call(PROPOSE, **ARGS)]))
    final = sqs.next_llm()
    assert last(final)["data"]["requiresUserConfirmation"]
    cancelled = client.post(receipt.headers["Location"].replace("?", "/cancel?")).json()
    assert cancelled["status"] == "cancelled" and cancelled["result"] is None
    sqs.reply(final, result=chat_result("제안"))
    user = client.portal.call(client.app.state.runtime.agents.get_agent, BASE["userId"])
    assert not user.rooms["r"] and not user.unarchived
