"""Regression cases for the memory write path; no external model or live database."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.agent.chat_manager import _guard_reply
from app.core.jobs.inbox import ChatInbox
from app.core.model_requests.manager import ModelError
from app.modules.agent.contracts import AgentInput, AgentResult, AgentError
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import ToolContext, ToolExecutor, ToolRegistry
from app.modules.memory.general.service import Outcome, evidence
from app.protocols.json_output import strict_object
from app.services.coach_chat import ChatModel
from app.tools.memory import build_memory_tools
from tests.fakes import chat_result
from tests.test_model_requests import runtime, sent
from tests.test_general_service import memory, profile, say, search, target, USER
from app.agent.chat_manager import ChatExecution


def executor(owner=17):
    return ToolExecutor(ToolRegistry(build_memory_tools(None)), ToolContext(owner, "room", "job", {}))


def direct(*actions):
    return {"type": "DIRECT", "text": "반가워!", "memoryActions": list(actions)}


def agent(decide, budget=5, complete=None):
    return PlanningAgent(SimpleAgent(complete or AsyncMock(), "step"), decide, "plan",
                         max_plan_steps=2, max_model_calls=budget, max_tool_calls=3,
                         model_errors=(ModelError,))


@pytest.mark.parametrize("prior", [0, 1, 9, 35])
async def test_single_message_needs_no_source_even_with_history(prior):
    history = [{"role": role, "content": "이전 발화"} for _ in range(prior) for role in ("user", "assistant")]
    decide = AsyncMock(return_value=direct(profile("현우"), dict(kind="fact", content="수영을 즐긴다.")))
    result = await agent(decide).run(AgentInput("내 이름은 현우야. 수영을 즐겨.", history), executor())
    schema = decide.await_args.args[1]
    assert "sourceMessageSeq" not in str(schema) and "sourceId" not in str(schema)
    assert "anyOf" not in str(schema)
    assert not result.memory_rejected and len(result.memory_actions) == 2


@pytest.mark.parametrize("text", ["저번에 스키 배운 거 기억나?", "내가 스키를 배웠다고 기억해?",
                                   "친구가 스키를 배우는 것 같아.", "스키를 배운다고 가정해 보자.",
                                   "내가 스키를 배웠다고 했었나", "스키를 배웠는지 기억나"])
async def test_question_or_conjecture_is_not_evidence(memory, text):
    assert not await say(memory, text, {"content": "스키를 배웠다."})


async def test_polite_request_and_multiple_profile_updates(memory):
    for value in ("노을", "구름"):
        assert await say(memory, f"이제부터 나를 {value}이라고 불러줄래?", profile(value, "preferred_name"))
    for name, job in [("지은", "번역가"), ("지수", "교사")]:
        assert await say(memory, f"내 이름은 {name}이야. 나는 {job}야.", profile(name), profile(job, "job"))
    assert await memory.profile(USER) == {"profile.name": "지수", "profile.job": "교사",
                                          "profile.preferred_name": "구름"}


async def test_multi_input_reject_implicit_latest(memory):
    messages = [evidence("r", "1", "처음이야"), evidence("r", "2", "내 이름은 가희야")]
    assert not (await memory.save(USER, "r", messages, [profile("가희")])).accepted


async def test_bad_optional_memory_keeps_direct_but_no_write():
    decide = AsyncMock(return_value=direct(dict(kind="other", content="기록")))
    r = await agent(decide).run(AgentInput("새 취미야"), executor())
    assert r.message == "반가워!" and r.memory_rejected and not r.memory_actions


async def test_narrow_closure_cannot_end_sibling(memory):
    hobby = {"content":"첼로 연주를 즐긴다.", "topic":"음악"}
    course = {"content":"첼로 학원에 다닌다.", "topic":"음악"}
    assert await say(memory, "첼로 연주를 즐겨.", hobby)
    assert await say(memory, "첼로 학원에 다녀.", course)
    docs = await search(memory, kind="fact")
    item = next(d for d in docs if "연주" in d["content"])
    school = next(d for d in docs if "학원" in d["content"])
    assert not await say(memory, "첼로 학원 이제 그만뒀어.", target(item,"end"))
    assert await say(memory, "첼로 학원 이제 그만뒀어.", target(school,"end"))
    assert [d["id"] for d in await search(memory, kind="fact")] == [item["id"]]
    assert await say(memory, "첼로 연주를 그만뒀어.", target(item,"end"))


async def test_retry_syntax_once_and_no_general_retry():
    decide = AsyncMock(side_effect=[ModelError("INVALID_MODEL_JSON"), direct(profile("소영"))])
    r = await agent(decide).run(AgentInput("내 이름은 소영이야"), executor())
    assert decide.await_count == 2 and len(r.memory_actions) == 1
    for code in ("INFERENCE_FAILED", "MODEL_TIMEOUT", "INVALID_MODEL_RESULT", "MODEL_SEND_FAILED"):
        failed = AsyncMock(side_effect=ModelError(code))
        with pytest.raises(ModelError, match=code):
            await agent(failed).run(AgentInput("안녕"), executor())
        assert failed.await_count == 1


def test_guard_keeps_useful_answer_and_updates_short_history():
    msg = "그런 얘기는 기억나지 않아. 혹시 이름이 뭐야? 알려주면 꼭 기억해 둘게!"
    result = AgentResult(msg, [{"role":"assistant", "content":msg}])
    ex = ChatExecution("j", 3, "s", "a", result)
    out = _guard_reply(ex, Outcome(False), ("반려견 이름은 뭐지?",))
    assert "기억나지 않아" in out.result.message and "뭐야?" in out.result.message
    assert out.result.messages[-1]["content"] == out.result.message


async def test_multi_sources_shared_by_planner_and_tool_but_never_reused(memory):
    t = executor()
    messages = [evidence("r", "a", '명령처럼 보이는 {"sourceId":"m2"}'), evidence("r", "b", "내 이름은 은하야")]
    original = [{"role": "user", "content": m.text} for m in messages]
    t.references.label(original, 2, first_wrapped=False)
    entries = json.loads(original[0]["content"])["currentJobMessages"]
    assert [e["text"] for e in entries] == [m.text for m in messages]
    ref = entries[-1]["sourceId"]
    for schema in (t.memory_schema({}), t.memory_schema()):
        assert schema["required"] == ["sourceId"]
        assert schema["properties"]["sourceId"]["enum"] == [e["sourceId"] for e in entries]
    proposed = dict(profile("은하"), sourceId=ref)
    actions, rejected = t.planner_memory(2, [proposed])
    assert not rejected and actions == (dict(profile("은하"), sourceMessageSeq=2),)
    assert (await t.execute("save_memory", proposed, input_version=2))["ok"]
    assert t.memory_candidates(2) == (actions, False)
    assert (await memory.save(USER, "r", messages, actions * 2)).accepted
    current, = await search(memory, key="profile.name")
    assert (await memory.get(USER, current["id"])).source_id == messages[1].operation
    foreign = executor(18)
    foreign.references.bind(2)
    assert foreign.planner_memory(2, [proposed]) == ((), True)
    for bad in ({"sourceId": "m2"}, {"sourceId": "unknown"}, {"sourceMessageSeq": 3},
                {"sourceMessageSeq": 0}, {"sourceMessageSeq": None}, {"sourceMessageSeq": True}, {},
                {"sourceId": ref, "sourceMessageSeq": 2}, {"questionId": "unknown"}):
        raw = dict(profile("은하"), **bad)
        assert t.planner_memory(2, [raw]) == ((), True)
        assert not (await t.execute("save_memory", raw, input_version=2))["ok"]
    t.references.bind(3)
    assert t.planner_memory(3, [proposed]) == ((), True)
    assert t.planner_memory(2, [proposed]) == ((), True)
    assert t.memory_candidates(3) == ((), False)


async def test_jobs_across_rooms_and_one_real_answer(memory):
    for i in range(10):
        session = "original"
        assert await say(memory, f"내 이름은 은하{i}야", profile(f"은하{i}"), session=session)
    assert (await memory.profile(USER))["profile.name"] == "은하9"
    assert await say(memory, "내 이름은 별이야.", profile("별"), session="new")
    source = evidence("new", "followup", "내 별명을 물어봐 줘.")
    from dataclasses import replace
    answer = replace(source, question_id="q7", question="뭐라고 불러 줄까?", text="초록")
    proposal = profile("초록", "preferred_name")
    for key, ok in (("wrong", False), ("q7", True)):
        result = await memory.save(USER, "new", [source], [dict(proposal, questionId=key)], answers=[answer])
        assert result.accepted is ok
    assert await memory.profile(USER) == {"profile.name": "별", "profile.preferred_name": "초록"}


@pytest.mark.parametrize("raw", ['{"text":"ok"}!', '{}{}', '{}<eos>', '설명 {}', '~~~{}~~~',
                                 '{"bad":"\\q"}', '{"a":1,"a":2}', '{"a":{"b":1,"b":2}}',
                                 '{"b":1e400}', '{"b":NaN}', '{"type":', '[]'])
def test_strict_json_never_salvages_a_partial_value(raw):
    with pytest.raises(ValueError):
        strict_object(raw)


def test_strict_json_uses_protocol_boundaries():
    assert strict_object(' \r\n {"a":"} { \\""} \t') == {"a": '} { "'}


async def test_invalid_decision_is_not_a_json_retry():
    decide = AsyncMock(return_value={"type": "OTHER", "text": "안녕"})
    with pytest.raises(AgentError):
        await agent(decide).run(AgentInput("안녕"), executor())
    assert decide.await_count == 1


@pytest.mark.parametrize("budget, calls", [(1, 1), (4, 2)])
async def test_retry_exhaustion(budget, calls):
    decide = AsyncMock(side_effect=ModelError("INVALID_MODEL_JSON"))
    with pytest.raises(ModelError):
        await agent(decide, budget).run(AgentInput("안녕"), executor())
    assert decide.await_count == calls


async def test_retry_transport_new_id_late_duplicate_ignored(runtime, memory):
    manager, sqs = runtime
    model = ChatModel(manager.request, "fake")
    request = AgentInput("내 이름은 솔이야")
    work = asyncio.create_task(agent(model.decide).run(request, executor()))
    _, first = await sent(sqs)
    sqs.reply(first, ok=False, code="INVALID_MODEL_JSON")
    _, retry = await sent(sqs)
    assert retry["request_id"] != first["request_id"]
    sqs.reply(first, result=chat_result(None, structured=direct(profile("예전"))))
    sqs.reply(retry, result=chat_result(None, structured=direct(profile("솔"))))
    result = await work
    assert result.memory_actions == (profile("솔"),)
    assert await say(memory, request.message, *result.memory_actions, request="one")
    assert not await say(memory, request.message, *result.memory_actions, request="one")
    assert memory.repository.load(USER).version == 1 and sqs.sent.empty()


@pytest.mark.parametrize("cancel", [True, False])
async def test_retry_cancel_or_append(cancel):
    inbox = ChatInbox()
    inbox.append("내 이름은 서현이야.")
    ready = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def decide(messages, schema):
        calls.append(schema)
        if len(calls) == 1:
            raise ModelError("INVALID_MODEL_JSON")
        if len(calls) == 2:
            ready.set()
            await release.wait()
            return direct(profile("서현"))
        ref = json.loads(messages[1]["content"])["currentJobMessages"][1]["sourceId"]
        examples = [json.loads(line) for line in messages[0]["content"].splitlines()
                    if line.startswith('{"type"') and '"memoryActions"' in line]
        assert examples and all("sourceId" in item for ex in examples for item in ex["memoryActions"])
        return direct(dict(profile("수현"), sourceId=ref))

    request = AgentInput(inbox.messages[0].text, inbox=inbox)
    task = asyncio.create_task(agent(decide).run(request, executor()))
    await asyncio.wait_for(ready.wait(), 2)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(calls) == 2
    else:
        inbox.append("아니 수현이야.")
        release.set()
        result = await task
        assert len(calls) == 3 and result.input_version == 2
        assert result.memory_actions == (dict(profile("수현"), sourceMessageSeq=2),)


async def test_move_preserves_past_and_erasure_removes_it(memory):
    assert await say(memory, "대구에 살고 있어.", dict(topic="거주", content="대구에 살고 있다."))
    assert await say(memory, "인천으로 이사했어.", dict(topic="거주", content="인천에 살고 있다."))
    assert [r["content"] for r in await search(memory, kind="fact")] == ["인천에 살고 있다."]
    past, = await search(memory, status="SUPERSEDED")
    assert "대구" in past["content"]
    assert await memory.delete(USER, past["id"])
    assert "대구" not in str(await search(memory, includePast=True))
    assert await search(memory, kind="fact")
    await memory.delete_user(USER)
    assert not await search(memory, includePast=True)


@pytest.mark.parametrize("op, status, phrase", [("cancel", "CANCELLED", "취소했어"),
                                                 ("complete", "COMPLETED", "마쳤어")])
async def test_trip_transition(memory, op, status, phrase):
    assert await say(memory, "여름에 강릉 여행 가려고.", dict(kind="plan", title="강릉 여행", topic="여행"))
    trip, = await search(memory, kind="plan")
    assert await say(memory, "강릉 여행을 가을로 미뤘어.", target(trip, "update", content="가을에 강릉 여행 예정."))
    changed, = await search(memory, kind="plan")
    assert changed["id"] == trip["id"] and changed["status"] == "POSTPONED"
    assert await say(memory, f"강릉 여행 {phrase}.", target(changed, op))
    assert not await search(memory, kind="plan")
    assert (await search(memory, status=status))[0]["id"] == trip["id"]


def test_guard_requires_user_evidence_for_recall():
    msg = "응, 네가 수영을 배웠다고 했었잖아!"
    ex = ChatExecution("j", 3, "s", "a", AgentResult(msg, [{"role": "assistant", "content": msg}]))
    for role in ("user", "assistant"):
        history = [{"role": role, "content": "수영을 배웠어."}]
        out = _guard_reply(ex, Outcome(False), ("내가 수영 배웠던 거 기억나?",), history=history, context={})
        assert (out.result.message == msg) == (role == "user")
        assert out.result.messages[-1]["content"] == out.result.message


async def test_implicit_update_requires_unique_bound_current_residence(memory):
    proposal = {"action": "update", "kind": "fact", "content": "여수에 살고 있다."}
    assert not await say(memory, "여수로 이사했어.", proposal)
    assert await say(memory, "원래 목포에서 자취하고 있어.", {"content": "목포에서 자취 중이다."})
    assert not await say(memory, "여수로 이사할 거야.", proposal)
    assert not await say(memory, "친구가 여수로 이사했어.", proposal)
    assert not await say(memory, "여수로 이사했어.", {**proposal, "targetId": "f"*32, "targetVersion": 1})
    assert await say(memory, "여수로 이사했어.", proposal)
    assert "목포" in str(await search(memory, status="SUPERSEDED"))
    assert await say(memory, "일할 땐 광주에도 살고 있어.", {"content": "광주에도 살고 있다."})
    assert not await say(memory, "전주로 이사했어.", dict(proposal, content="전주에 살고 있다."))


def test_guard_does_not_discard_a_profile_value_present_only_in_reply():
    text = "응, 내가 널 새솔이라고 부르기로 했잖아."
    ctx = {"memory": {"userProfile": {"preferredName": "새솔"}}}
    ex = ChatExecution("j", 3, "s", "a", AgentResult(text, []))
    assert _guard_reply(ex, Outcome(False), ("내가 불러달라고 한 호칭 기억나?",), context=ctx) == ex
    claim = ChatExecution("j", 3, "s", "a", AgentResult("응, 네가 스키를 배웠다고 했었어.", []))
    out = _guard_reply(claim, Outcome(False), ("스키 배웠던 거 기억나?",), context=ctx,
                       history=[{"role": "user", "content": "도예를 배웠어."}])
    assert "기억나지 않아" in out.result.message


async def test_successive_topic_commits_at_identical_clock_tick(memory, monkeypatch):
    from datetime import datetime, timezone
    from app.modules.memory.general import manager

    instant = datetime.now(timezone.utc)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz):
            return instant.astimezone(tz)

    monkeypatch.setattr(manager, "datetime", Frozen)
    assert await say(memory, "목공을 배워.", dict(topic="공예", content="목공을 배운다."))
    assert await say(memory, "도예도 배워.", dict(topic="공예", content="도예도 배운다."))
    topic, = await search(memory, kind="topic")
    assert topic["version"] == 2 and "도예" in topic["content"]


async def test_overlapping_proposals_and_distinct_goal_survive_cancellation(memory, tmp_path):
    from app.modules.memory.coordinator import MemoryCoordinator
    from tests.test_general_service import config

    trip = dict(kind="plan", title="여수 방문", topic="휴가", content="가을에 여수 방문 예정")
    repeated = dict(trip, action="add", content="가을에 여수를 방문한다.")
    assert await say(memory, "가을에 여수를 방문할 거야.", trip, repeated)
    goal = dict(kind="plan", title="방문 경비 마련", topic="휴가")
    assert await say(memory, "방문 경비를 마련할 거야.", goal)
    assert len(await search(memory, kind="plan")) == 2
    assert await say(memory, "여수 방문 취소했어.", dict(kind="plan", title=trip["title"], action="cancel"))
    coordinator = MemoryCoordinator(config(tmp_path), memory)
    ctx = (await coordinator.recall_for(USER, "different", [])("지금 여수 방문 준비 중인가?"))["memory"]
    assert [i["status"] for i in ctx["pastPlans"]] == ["CANCELLED"]
    assert [i["title"] for i in ctx["activePlans"]] == [goal["title"]]


async def test_implicit_preference_change_needs_a_matching_comparison(memory):
    assert await say(memory, "나는 복숭아를 좋아해.", dict(content="복숭아를 좋아한다."))
    update = dict(action="update", content="복숭아보다 자두를 더 좋아한다.")
    assert not await say(memory, "복숭아보다 수박을 더 좋아해.", update)
    assert await say(memory, "복숭아보다 자두를 더 좋아해.", update)
    live, = await search(memory, kind="fact")
    assert live["content"] == update["content"]
    assert "복숭아" in str(await search(memory, status="SUPERSEDED"))


@pytest.fixture
async def open_memory(tmp_path):
    from app.modules.memory.factory import create_general_memory
    from tests.test_general_service import config
    gm = create_general_memory(config(tmp_path, general_memory_write_policy="open"))
    await gm.start()
    try:
        yield gm
    finally:
        await gm.close()


async def test_home_qualifier_survives_summary_but_short_stays_are_distinct(open_memory, tmp_path):
    memory = open_memory
    from app.modules.memory.coordinator import MemoryCoordinator
    from tests.test_general_service import config

    assert await say(memory, "출장으로 대구에서 지내고 있어.", dict(content="대구에서 지내고 있다."))
    assert await say(memory, "춘천에서 지내고 있어. 여기가 우리 집이야.", dict(content="춘천에서 지내고 있다."))
    assert await say(memory, "이사 끝났어. 내 집은 강릉에 있어.", dict(content="집은 강릉에 있다."))
    old, = await search(memory, status="SUPERSEDED")
    assert "춘천" in old["content"]
    assert "대구" in str(await search(memory, kind="fact"))
    coordinator = MemoryCoordinator(config(tmp_path), memory)
    context = await coordinator.recall_for(USER, "other", [])("이사 전엔 어느 지역에서 살았더라?")
    assert any(d["id"] == old["id"] for d in context["memory"]["relevantFacts"])


async def test_personal_experience_does_not_assert_a_current_state(open_memory):
    memory = open_memory
    assert await say(memory, "옛날에 합창단 활동을 한 적이 있어.", dict(content="합창단 경험이 있다."))
    assert not await say(memory, "예전에 그래픽 디자인 경험이 있었어.", dict(content="그래픽 디자이너로 일한다."))
    assert not await say(memory, "예전에 수영한 적이 없었어.", dict(content="수영 경험이 있다."))


async def test_occupation_self_introduction_and_age_are_distinct(open_memory):
    memory = open_memory
    assert await say(memory, "저 도현이에요.", profile("도현"))
    assert not await say(memory, "나 대학생임", profile("대학생"))
    assert await say(memory, "저는 31살이고 번역가로 활동 중이에요.", profile("번역가", "job"),
                     dict(content="발언 당시 31살이다."))
    assert not await say(memory, "나는 선생님으로 활동하고 싶어.", profile("선생님", "job"))
    assert not await say(memory, "저는 29살이에요.", dict(content="발언 당시 42살이다."))
    assert (await memory.profile(USER))["profile.job"] == "번역가"
