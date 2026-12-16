"""Real HTTP, scheduler, agent, SQLite and worker schemas with deterministic SQS replies."""
import json
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.main import create_app
from app.modules.memory.general.actions import MemorySearch
from tests.conftest import TEST_TOKEN
from tests.fakes import FakeSQS, chat_result, direct_result, finished, plan_result, plan_step
from tests.test_ask_user import CHAT, action, answer, tool_call, waiting
from tests.test_coach_room_api import ROOM_PATH, ROOM_RESULT


USER = 2**73 + 1
NAME = {"action": "upsert", "kind": "profile", "key": "profile.name", "value": "민수", "sourceMessageSeq": 1}


@pytest.fixture
def memory_api(tmp_path, monkeypatch):
    monkeypatch.setenv("FINTRIS_INTERNAL_TOKEN", TEST_TOKEN)
    settings = Settings(llm_requests_url="llm", model_replies_url="agent-replies", memory_enabled=False,
                        general_memory_enabled=True, memory_db_path=str(tmp_path / "memory.sqlite3"))
    sqs = FakeSQS()
    with TestClient(create_app(settings, lambda _: sqs), headers={"X-Internal-Token": TEST_TOKEN}) as client:
        yield client, sqs
    assert sqs.closed


def chat(client, text, session="A", user=USER, **fields):
    receipt = client.post(CHAT, json={"userId": user, "sessionId": session, "text": text,
                                     "requestId": uuid4().hex, **fields})
    assert receipt.status_code == 202, receipt.text
    return receipt


def profile(client):
    return client.portal.call(client.app.state.runtime.general_memory.profile, USER)


def direct(text, *actions):
    return chat_result(None, structured={"type": "DIRECT", "text": text, "memoryActions": list(actions)})


def invoke(sqs, *calls):
    request = sqs.next_llm()
    payload = request["payload"]
    assert not payload.get("response_format")
    assert {c["name"] for c in calls} <= {t["name"] for t in payload["tools"]}
    sqs.reply(request, result=chat_result(None, list(calls)))
    return payload


def test_direct_name_in_next_session_and_minimal_room_greeting(memory_api):
    client, sqs = memory_api
    first = chat(client, "내 이름은 민수야. 앞으로 모래라고 불러줘. 취미는 수영이야.")
    planner = sqs.next_llm()
    assert not planner["payload"]["tools"]
    assert "memoryActions" in planner["payload"]["response_format"]["schema"]["oneOf"][0]["properties"]
    sqs.reply(planner, result=direct(
        "모래야, 반가워!", NAME,
        {"kind": "profile", "key": "profile.preferred_name", "value": "모래"},
        {"topic": "수영", "content": "사용자의 취미는 수영이다."},
    ))
    done = finished(client, first)
    assert done["status"] == "completed" and done["plan"] is None and sqs.sent.empty()
    assert profile(client) == {"profile.name": "민수", "profile.preferred_name": "모래"}
    assert "민수" not in client.get(action(first, "events")).text

    second = chat(client, "내 이름이 뭐야?", "B")
    recalled = sqs.next_llm()
    messages = recalled["payload"]["messages"]
    assert "민수" not in messages[0]["content"]
    current = json.loads(messages[-1]["content"])
    assert current["context"]["memory"]["userProfile"] == {"name": "민수", "preferredName": "모래"}
    sqs.reply(recalled, result=direct_result("네 이름은 민수야."))
    assert finished(client, second)["result"]["text"] == "네 이름은 민수야."

    room = client.post(ROOM_PATH, json={"userId": USER, "sessionId": "C", "blocks": [], "waitingFunds": []})
    greeting = sqs.next_llm()
    context = json.loads(greeting["payload"]["messages"][-1]["content"])
    assert context["userProfile"] == {"name": "민수", "preferredName": "모래"}
    assert "수영" not in str(context) and "userId" not in context
    sqs.reply(greeting, result=chat_result(None, structured={**ROOM_RESULT, "greeting": "모래야, 안녕!"}))
    assert finished(client, room)["result"]["greeting"] == "모래야, 안녕!"

    other = chat(client, "내 이름은?", "A", user=USER + 1)
    isolated = sqs.next_llm()
    assert "민수" not in str(isolated) and "모래" not in str(isolated)
    sqs.reply(isolated, result=direct_result("아직 몰라."))
    assert finished(client, other)["status"] == "completed" and sqs.sent.empty()


def test_plan_save_pending_then_lookup_and_fresh_financial_evidence(memory_api):
    client, sqs = memory_api
    first = chat(client, "내 이름은 민수야. 기억해 줘.")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("요청 확인")]))
    invoke(sqs, tool_call("save", "save_memory", NAME))
    pending = sqs.next_llm()
    assert json.loads(pending["payload"]["messages"][-1]["content"]) == {
        "ok": True, "data": {"status": "pending"},
    }
    assert profile(client) == {}
    sqs.reply(pending, result=chat_result("반가워!"))
    assert finished(client, first)["status"] == "completed"
    assert profile(client) == {"profile.name": "민수"}

    blocks = [{"blockId": 3, "name": "식비", "balance": 38000}]
    second = chat(client, "내 이름이 뭐야? 지금 식비에 얼마 남았어?", "B", blocks=blocks)
    planner = sqs.next_llm()
    assert "반드시 PLAN" in planner["payload"]["messages"][0]["content"]
    sqs.reply(planner, result=plan_result([plan_step("조회")]))
    step = invoke(sqs, tool_call("search", "search_memory", {"key": "profile.name"}),
                  tool_call("balance", "get_blocks", {}))
    assert json.loads(step["messages"][1]["content"])["context"]["memory"]["userProfile"]["name"] == "민수"
    received = sqs.next_llm()
    data = {m["tool_call_id"]: json.loads(m["content"])["data"]
            for m in received["payload"]["messages"] if m["role"] == "tool"}
    assert data["balance"]["blocks"] == blocks
    hit, = data["search"]["results"]
    assert hit["content"] == "민수" and hit["key"] == "profile.name"
    assert not {"userId", "sessionId", "source"} & hit.keys()
    sqs.reply(received, result=chat_result("민수야, 식비 블록에 38,000원 남았어."))
    done = finished(client, second)
    assert done["result"] == {"text": "민수야, 식비 블록에 38,000원 남았어.", "transfer": None}
    assert sqs.sent.empty()


@pytest.mark.parametrize("valid_source,value", [(True, "민수"), (True, "지수"), (False, "민수")])
def test_ask_resume_binds_save_to_the_actual_answer(memory_api, valid_source, value):
    client, sqs = memory_api
    receipt = chat(client, "내 이름을 물어보고 기억해 줘.")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("호칭 확인")]))
    invoke(sqs, tool_call("ask", "ask_user", {"question": "이름이 뭐야?"}))
    question_id = waiting(client, receipt)["interaction"]["questionId"]
    assert profile(client) == {}
    assert answer(client, receipt, str(uuid4()), "세라").status_code == 409
    assert answer(client, receipt, question_id, "민수").status_code == 200
    proposal = {"kind": "profile", "key": "profile.name", "value": value,
                "questionId": question_id if valid_source else str(uuid4())}
    resumed = invoke(sqs, tool_call("save", "save_memory", proposal))
    actual = json.loads(resumed["messages"][-1]["content"])["data"]
    assert (actual["questionId"], actual["answer"]) == (question_id, "민수")
    final = sqs.next_llm()
    result = json.loads(final["payload"]["messages"][-1]["content"])
    assert result["ok"] == valid_source
    if not valid_source:
        assert result["error"] == "INVALID_MEMORY_SOURCE"
    sqs.reply(final, result=chat_result("반가워!"))
    assert finished(client, receipt)["status"] == "completed"
    assert profile(client) == ({"profile.name": "민수"} if valid_source and value == "민수" else {})


def test_correction_after_pending_tool_and_late_sqs_response(memory_api):
    client, sqs = memory_api
    first = chat(client, "내 이름은 민수야.")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("입력 확인")]))
    invoke(sqs, tool_call("stale", "save_memory", NAME))
    stale = sqs.next_llm()
    assert profile(client) == {}
    amended = chat(client, "아니 잘못 말했다. 민준이야.")
    assert amended.json()["appended"] and amended.json()["jobId"] == first.json()["jobId"]
    sqs.reply(stale, result=chat_result("민수로 기억할게."))
    revised = sqs.next_llm()
    assert revised["payload"]["messages"][-1]["content"] == "아니 잘못 말했다. 민준이야."
    assert "pending" not in str(revised["payload"]["messages"][1:])
    sqs.reply(stale, result=chat_result(None, [tool_call("late", "save_memory", NAME)]), receipt="late")
    sqs.reply(revised, result=direct("민준이구나!", {**NAME, "sourceMessageSeq": 2, "value": "민준"}))
    done = finished(client, first)
    assert done["status"] == "completed" and done["acceptedInputSeq"] == done["appliedInputSeq"] == 2
    assert profile(client) == {"profile.name": "민준"} and sqs.sent.empty()


def test_room_can_open_during_question_without_exposing_uncommitted_profile(memory_api):
    client, sqs = memory_api
    first = chat(client, "내 이름은 민수야.")
    sqs.reply(sqs.next_llm(), result=direct("안녕!", NAME))
    assert finished(client, first)["status"] == "completed"
    second = chat(client, "앞으로 모래라고 불러줘. 다음 일정도 물어봐 줘.", "B")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("일정 확인")]))
    invoke(sqs, tool_call("save", "save_memory",
                          {"kind": "profile", "key": "profile.preferred_name", "value": "모래"}))
    invoke(sqs, tool_call("ask", "ask_user", {"question": "언제 시간이 돼?"}))
    pending = waiting(client, second)["interaction"]

    room = client.post(ROOM_PATH, json={"userId": USER, "sessionId": "C", "blocks": [], "waitingFunds": []})
    greeting = sqs.next_llm()
    context = json.loads(greeting["payload"]["messages"][-1]["content"])
    assert context["userProfile"] == {"name": "민수"}
    sqs.reply(greeting, result=chat_result(None, structured=ROOM_RESULT))
    assert finished(client, room)["status"] == "completed"
    assert waiting(client, second)["interaction"] == pending
    assert answer(client, second, pending["questionId"], "저녁").status_code == 200
    sqs.reply(sqs.next_llm(), result=chat_result("저녁에 시간이 되는구나!"))
    assert finished(client, second)["status"] == "completed"
    assert profile(client)["profile.preferred_name"] == "모래"


def test_targeted_forget_from_tool_lookup_survives_idle_cleanup(memory_api):
    client, sqs = memory_api
    runtime = client.app.state.runtime
    first = chat(client, "나 요즘 기타 학원에 다니고 있어.")
    sqs.reply(sqs.next_llm(), result=direct("요즘 어때?", {"topic": "기타 연습", "content": "기타 학원에 다닌다."}))
    assert finished(client, first)["status"] == "completed"
    second = chat(client, "내가 전에 이야기했던 기타 학원 관련 내용은 잊어줘.", "B")
    sqs.reply(sqs.next_llm(), result=plan_result([plan_step("대상 확인")]))
    invoke(sqs, tool_call("lookup", "search_memory", {"query": "기타 학원", "kind": "fact"}))
    lookup = sqs.next_llm()
    hit, = json.loads(lookup["payload"]["messages"][-1]["content"])["data"]["results"]
    target = {"kind": "fact", "action": "delete", "targetId": hit["id"], "targetVersion": hit["version"]}
    sqs.reply(lookup, result=chat_result(None, [tool_call("forget", "save_memory", target)]))
    pending = sqs.next_llm()
    assert json.loads(pending["payload"]["messages"][-1]["content"])["data"]["status"] == "pending"
    assert client.portal.call(runtime.general_memory.get, USER, hit["id"]) is not None
    sqs.reply(pending, result=chat_result("알겠어."))
    assert finished(client, second)["status"] == "completed"

    async def cleanup():
        user = await runtime.agents.get_agent(USER)
        user.last_activity = time.monotonic() - runtime.settings.chat_idle_seconds - 1
        assert await runtime.agents.cleanup_idle() == 1
        assert await runtime.general_memory.search(USER, MemorySearch(includePast=True)) == []

    client.portal.call(cleanup)
    third = chat(client, "예전에 내가 다닌 학원이 뭐였지?", "C")
    decision = sqs.next_llm()
    assert "기타 학원" not in str(decision["payload"]["messages"])
    sqs.reply(decision, result=direct_result("지금은 확인하기 어려워."))
    assert finished(client, third)["status"] == "completed"
