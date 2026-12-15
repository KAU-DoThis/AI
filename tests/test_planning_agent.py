"""Checks at the generic agent boundary, including models other than the SQS adapter."""
import json
from unittest.mock import AsyncMock, Mock

import pytest

from app.modules.agent.contracts import AgentError, AgentInput, ModelReply, ToolCall
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import Tool, ToolContext, ToolExecutor, ToolRegistry
from app.tools.ask_user import build_ask_user_tool


def step(title="검토", **extra):
    return {"title": title, "description": "자료를 검토한다.", **extra}


def agent(steps, replies, *, summarize_tools=None):
    decision = AsyncMock(return_value={"type": "PLAN", "text": "검토할게요.",
                                       "plan": {"title": "검토 계획", "steps": steps}})
    model = AsyncMock(side_effect=replies)
    planner = PlanningAgent(SimpleAgent(model, "system"), decision, "planner",
                            max_plan_steps=3, max_model_calls=6, max_tool_calls=4,
                            summarize_tools=summarize_tools)
    return planner, decision, model


def executor(*tools):
    return ToolExecutor(ToolRegistry(list(tools)), ToolContext(1, "session", "job", {}))


@pytest.mark.parametrize("from_history,synthesize", [(False, False), (True, True)])
async def test_analysis_can_use_verified_user_data_without_a_tool(from_history, synthesize):
    source = "식비 20,000원, 교통비 10,000원"
    history = [{"role": "user", "content": source}, {"role": "assistant", "content": "알겠어요."}]
    request = AgentInput("합계와 항목별 비율을 알려줘." if from_history else source, history if from_history else [])
    steps = [step("제공 자료 분석")] + ([step()] if synthesize else [])
    answers = ["합계는 30,000원이에요."] + (["식비가 전체의 3분의 2예요."] if synthesize else [])
    planner, decision, model = agent(steps, [ModelReply(text) for text in answers])
    result = await planner.run(request, executor())
    assert result.message == answers[-1] and not result.tools_used
    assert result.messages == [{"role": "user", "content": request.message},
                               {"role": "assistant", "content": answers[-1]}]
    assert decision.await_count == 1 and model.await_count == len(steps)
    if synthesize:
        context = json.loads(model.await_args.args[0][-1]["content"])
        assert context["previousSteps"][0]["summary"] == answers[0]
        assert context["request"] == request.message


@pytest.mark.parametrize("invalid", [
    step(inputExcerpt="fabricated"), step(tools=["read"]), step(optionalTools=["ask_user"]),
    step(requiredActions=["read"]), step(capabilities=[]), step(description=" "), step(title=""),
    {"completedStep": 1}, {"title": "누락"}, step(reuseEvidence=[1]),
])
async def test_invalid_step_never_becomes_an_execution_grant(invalid):
    planner, _, model = agent([invalid], [])
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await planner.run(AgentInput("input"), executor(build_ask_user_tool(AsyncMock())))
    model.assert_not_awaited()


async def test_whole_batch_rejected_before_any_handler_for_unregistered_call():
    read = Tool("read", "read", {}, dict, AsyncMock())
    handler = AsyncMock(return_value={"answer": "A"})
    ask = build_ask_user_tool(handler)
    tools = executor(read, ask)
    calls = [ToolCall("q", ask.name, {"question": "어떤 항목을 볼까?"}), ToolCall("x", "foreign", {})]
    planner, decision, model = agent([step()], [ModelReply(None, calls)])
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await planner.run(AgentInput("show me"), tools)
    assert {t["name"] for t in model.await_args.args[1]} == {"read", ask.name}
    assert "ask_user" not in str(decision.await_args.args)
    permitted = tools.step_permissions()
    for grant in (permitted, permitted | {"foreign"}, None):
        with pytest.raises(AgentError, match="INVALID_RESPONSE"):
            await tools.execute("foreign", {}, allowed_tools=grant)
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await tools.execute(ask.name, calls[0].arguments, allowed_tools=frozenset())
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await tools.execute("read", {}, input_version=10, allowed_tools=permitted)
    assert not tools.executions()
    handler.assert_not_awaited()
    read.handler.assert_not_awaited()


async def test_question_is_context_and_cannot_unlock_recovery_or_fabricate_a_read():
    read = Tool("read", "read", {}, dict, AsyncMock())
    ask = build_ask_user_tool(AsyncMock(return_value={"answer": "A"}))
    tools = executor(read, ask)
    planner, _, model = agent([step()], [
        ModelReply(None, [ToolCall("q", ask.name, {"question": "어떤 항목을 볼까?"})]),
        ModelReply(None, finish_reason="length"), ModelReply("조회하지 못했어."),
    ])
    result = await planner.run(AgentInput("show me"), tools)
    assert result.message == "조회하지 못했어."
    assert [r.name for r in tools.executions()] == [ask.name]
    recovery, schemas = model.await_args.args
    assert schemas == []
    assert set(json.loads(recovery[-1]["content"])["toolEvidence"]) == {ask.name}
    read.handler.assert_not_awaited()


async def test_next_step_gets_latest_verified_data_and_bounded_summary():
    first_summary = "sample " * 200
    read = Tool("read", "read a value", {"type": "object"}, dict,
                AsyncMock(side_effect=[{"value": "obsolete"}, {"value": "current"}]))
    calls = [ToolCall("one", "read", {}), ToolCall("two", "read", {})]
    planner, _, model = agent([step("자료 확인"), step()], [ModelReply(None, calls),
                                                       ModelReply(first_summary), ModelReply("done")])
    tools = executor(read)
    await planner.run(AgentInput("show me"), tools)
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert len(tools.executions()) == 2
    assert context["toolEvidence"]["read"] == {"ok": True, "data": {"value": "current"}}
    assert context["previousSteps"][0]["excerpt"] is True
    assert first_summary.startswith(context["previousSteps"][0]["summary"])
    assert context["previousSteps"][0]["summary"] != first_summary


async def test_conditional_action_can_be_skipped_after_a_verified_observation():
    read = Tool("read", "read the condition", {"type": "object"}, dict,
                AsyncMock(return_value={"eligible": False}))
    act = Tool("act", "prepare action", {"type": "object"}, dict, AsyncMock())
    step_spec = step("조건 확인")
    format_summary = Mock(return_value="현재 조건을 확인했어요.")
    planner, _, _ = agent([step_spec], [ModelReply(None, [ToolCall("one", "read", {})]),
                                        ModelReply("조건이 충족되지 않았어요.")],
                          summarize_tools=format_summary)
    progress = Mock()
    progress.steps.return_value = [{"stepId": "server-step"}]
    result = await planner.run(AgentInput("조건을 확인해줘.", progress=progress), executor(read, act))
    format_summary.assert_called_once_with({"read": {"ok": True, "data": {"eligible": False}}})
    assert result.tools_used == ["read"]
    progress.step.assert_called_with("server-step", "completed", summary="현재 조건을 확인했어요.")
    act.handler.assert_not_awaited()


async def test_registry_supplies_new_tool_and_combined_evidence_without_a_planned_list():
    read = Tool("read", "read a value", {}, dict, AsyncMock(return_value=7))
    extra = Tool("new_service_tool", "new service capability", {}, dict, AsyncMock(return_value=8))
    steps = [step("값 확인"), step("비교")]
    planner, decide, model = agent(steps, [
        ModelReply(None, [ToolCall("a", "read", {})]),
        ModelReply(None, [ToolCall("b", extra.name, {"value": 7})]),
        ModelReply("확인"), ModelReply("둘째 값이 더 커요."),
    ])
    tools = executor(read, extra)
    result = await planner.run(AgentInput("compare"), tools)
    assert result.tools_used == ["read", extra.name]
    assert extra.name not in str(decide.await_args.args)
    for messages, schemas in (c.args for c in model.await_args_list):
        assert {t["name"] for t in schemas} == {"read", extra.name}
        assert json.loads(messages[1]["content"])["plan"]["steps"] == steps
    final = json.loads(model.await_args.args[0][-1]["content"])
    assert final["currentStep"] == 2 and set(final["toolEvidence"]) == {"read", extra.name}
    assert len(tools.executions()) == 2


@pytest.mark.parametrize("error", [RuntimeError("private"), TimeoutError("private"), ValueError("private")])
async def test_failed_tool_does_not_erase_success_or_leak_details(error):
    good = Tool("read", "read", {}, dict, AsyncMock(return_value={"number": 5}))
    bad = Tool("broken", "other source", {}, dict, AsyncMock(side_effect=error))
    batch = [ToolCall("a", "broken", {}), ToolCall("b", "read", {})]
    planner, _, model = agent([step("두 자료 확인"), step()],
                              [ModelReply(None, batch), ModelReply("일부만 확인"), ModelReply("5만 확인했어.")])
    tools = executor(good, bad)
    result = await planner.run(AgentInput("두 자료를 확인해 줘"), tools)
    assert result.message == "5만 확인했어." and result.tools_used == ["read"]
    assert not tools.executions()[0].reusable_across_inputs
    assert "private" not in str(model.await_args_list)
    data = json.loads(model.await_args.args[0][-1]["content"])
    assert data["toolFailures"] == {"broken": "TOOL_FAILED"}
    assert data["toolEvidence"] == {"read": {"ok": True, "data": {"number": 5}}}


async def test_later_failure_preserves_earlier_success_of_same_tool():
    read = Tool("read", "read", {}, dict, AsyncMock(side_effect=[7, RuntimeError()]))
    calls = [ToolCall("one", "read", {"q": 1}), ToolCall("two", "read", {"q": 2})]
    planner, _, model = agent([step("자료 확인"), step()],
                              [ModelReply(None, calls), ModelReply("첫 번째만 확인"), ModelReply("7")])
    await planner.run(AgentInput("compare"), executor(read))
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert context["toolEvidence"]["read"]["data"] == 7
    assert context["toolFailures"] == {"read": "TOOL_FAILED"}


async def test_error_can_be_repaired_and_does_not_taint_later_evidence():
    read = Tool("read", "read", {}, dict, AsyncMock(side_effect=[TimeoutError(), "ok"]))
    planner, _, model = agent([step("자료 확인"), step()], [
        ModelReply(None, [ToolCall("one", "read", {"q": 1})]),
        ModelReply(None, [ToolCall("two", "read", {"q": 2})]), ModelReply("확인"), ModelReply("완료")])
    await planner.run(AgentInput("read"), executor(read))
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert context["toolEvidence"]["read"]["data"] == "ok" and "toolFailures" not in context


async def test_cancellation_from_tool_is_never_a_partial_answer():
    import asyncio
    read = Tool("read", "read", {}, dict, AsyncMock(side_effect=asyncio.CancelledError()))
    planner, _, model = agent([step("자료 확인")], [ModelReply(None, [ToolCall("one", "read", {})])])
    with pytest.raises(asyncio.CancelledError):
        await planner.run(AgentInput("read"), executor(read))
    assert model.await_count == 1


async def test_model_summary_cannot_create_a_receipt_in_the_next_step():
    read = Tool("read", "read", {}, dict, AsyncMock(return_value=5))
    planner, _, model = agent([step(), step()], [ModelReply("조회했어."), ModelReply("근거가 없어.")])
    result = await planner.run(AgentInput("내 자료 확인"), executor(read))
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert not result.tools_used and result.message == "근거가 없어."
    assert context["toolEvidence"] == {} and "toolFailures" not in context
    read.handler.assert_not_awaited()
