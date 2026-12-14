"""Checks at the generic agent boundary, including models other than the SQS adapter."""
import json
from unittest.mock import AsyncMock, Mock

import pytest

from app.modules.agent.contracts import AgentError, AgentInput, ModelReply, ToolCall
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import Tool, ToolContext, ToolExecutor, ToolRegistry


def step(*tools, **extra):
    return {"title": "검토", "description": "자료를 검토한다.", "tools": list(tools), **extra}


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
    steps = [step(inputExcerpt=source)] + ([step()] if synthesize else [])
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


@pytest.mark.parametrize("first", [step(), step(inputExcerpt="fabricated"), step(inputExcerpt="model-only"),
                                   step(inputExcerpt=" "), step(inputExcerpt="a" * 513)])
async def test_first_step_rejects_missing_or_fabricated_sources_before_execution(first):
    planner, _, model = agent([first], [])
    request = AgentInput("input", [{"role": "assistant", "content": "model-only"}])
    with pytest.raises(AgentError):
        await planner.run(request, executor())
    model.assert_not_awaited()


async def test_undeclared_call_in_batch_rejects_before_any_tool_runs():
    read = Tool("read", "read a value", {"type": "object"}, dict, AsyncMock(return_value=7))
    unplanned = Tool("other", "other action", {"type": "object"}, dict, AsyncMock(return_value=2))
    calls = [ToolCall("a", "read", {}), ToolCall("b", "other", {})]
    planner, decision, model = agent([step("read")], [ModelReply(None, calls)])
    tools = executor(read, unplanned)
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await planner.run(AgentInput("show me"), tools)
    assert [s["name"] for s in model.await_args.args[1]] == ["read"]
    assert "other action" in decision.await_args.args[0][0]["content"]
    assert not tools.executions()


async def test_next_step_gets_latest_verified_data_and_explicit_excerpt():
    first_summary = "sample " * 200
    read = Tool("read", "read a value", {"type": "object"}, dict,
                AsyncMock(side_effect=[{"value": "obsolete"}, {"value": "current"}]))
    calls = [ToolCall("one", "read", {}), ToolCall("two", "read", {})]
    planner, _, model = agent([step("read"), step()], [ModelReply(None, calls),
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
    step_spec = step("read", optionalTools=["act"])
    format_summary = Mock(return_value="현재 조건을 확인했어요.")
    planner, _, _ = agent([step_spec], [ModelReply(None, [ToolCall("one", "read", {})]),
                                        ModelReply("조건이 충족되지 않았어요.")],
                          summarize_tools=format_summary)
    progress = Mock()
    progress.steps.return_value = [{"stepId": "server-step"}]
    result = await planner.run(AgentInput("조건을 확인해줘.", progress=progress), executor(read, act))
    format_summary.assert_called_once_with({"read": {"ok": True, "data": {"eligible": False}}})
    assert result.tools_used == ["read"]
    assert result.omitted_tools == ("act",)
    progress.step.assert_called_with("server-step", "completed", summary="현재 조건을 확인했어요. 추가 작업은 진행하지 않았어요.")
    act.handler.assert_not_awaited()


@pytest.mark.parametrize("prepare_again", [False, True])
async def test_only_latest_conditional_omission_is_reported(prepare_again):
    action = Tool("act", "prepare action", {"type": "object"}, dict, AsyncMock(return_value="prepared"))
    steps = [step("act"), step(optionalTools=["act"])]
    first = ModelReply(None, [ToolCall("one", "act", {})])
    replies = [first, ModelReply("prepared"), ModelReply("new condition prevents action")]
    if prepare_again:
        steps.append(step(optionalTools=["act"]))
        replies.extend([ModelReply(None, [ToolCall("two", "act", {})]), ModelReply("updated proposal")])
    planner, _, _ = agent(steps, replies)
    tools = executor(action)
    result = await planner.run(AgentInput("check both conditions"), tools)
    assert result.omitted_tools == (() if prepare_again else ("act",))
    assert len(tools.executions()) == (2 if prepare_again else 1)


@pytest.mark.parametrize("first", [step(optionalTools=["read"]),
                                   step("read", optionalTools=["read"]),
                                   step("read", optionalTools=["unavailable"])])
async def test_optional_tools_validate_authority_and_actual_source(first):
    read = Tool("read", "read the condition", {"type": "object"}, dict, AsyncMock())
    planner, _, model = agent([first], [])
    with pytest.raises(AgentError):
        await planner.run(AgentInput("show me"), executor(read))
    model.assert_not_awaited()


@pytest.mark.parametrize("error", [RuntimeError("private"), TimeoutError("private"), ValueError("private")])
async def test_failed_tool_does_not_erase_success_or_leak_details(error):
    good = Tool("read", "read", {}, dict, AsyncMock(return_value={"number": 5}))
    bad = Tool("broken", "other source", {}, dict, AsyncMock(side_effect=error))
    batch = [ToolCall("a", "broken", {}), ToolCall("b", "read", {})]
    planner, _, model = agent([step("broken", "read"), step()],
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
    planner, _, model = agent([step("read"), step()],
                              [ModelReply(None, calls), ModelReply("첫 번째만 확인"), ModelReply("7")])
    await planner.run(AgentInput("compare"), executor(read))
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert context["toolEvidence"]["read"]["data"] == 7
    assert context["toolFailures"] == {"read": "TOOL_FAILED"}


async def test_error_can_be_repaired_and_does_not_taint_later_evidence():
    read = Tool("read", "read", {}, dict, AsyncMock(side_effect=[TimeoutError(), "ok"]))
    planner, _, model = agent([step("read"), step()], [
        ModelReply(None, [ToolCall("one", "read", {"q": 1})]),
        ModelReply(None, [ToolCall("two", "read", {"q": 2})]), ModelReply("확인"), ModelReply("완료")])
    await planner.run(AgentInput("read"), executor(read))
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert context["toolEvidence"]["read"]["data"] == "ok" and "toolFailures" not in context


async def test_cancellation_from_tool_is_never_a_partial_answer():
    import asyncio
    read = Tool("read", "read", {}, dict, AsyncMock(side_effect=asyncio.CancelledError()))
    planner, _, model = agent([step("read")], [ModelReply(None, [ToolCall("one", "read", {})])])
    with pytest.raises(asyncio.CancelledError):
        await planner.run(AgentInput("read"), executor(read))
    assert model.await_count == 1


async def test_redundant_real_excerpt_never_replaces_a_tool_receipt():
    read = Tool("read", "read", {}, dict, AsyncMock(return_value=5))
    planner, _, model = agent([step("read", inputExcerpt="내 자료")],
                              [ModelReply(None, [ToolCall("a", "read", {})]), ModelReply("확인했어.")])
    await planner.run(AgentInput("내 자료 확인"), executor(read))
    assert "inputExcerpt" not in model.await_args_list[0].args[0][-1]["content"]
    read.handler.assert_awaited_once()
    planner, _, model = agent([step("read", inputExcerpt="invented")],
                              [ModelReply("근거 없는 답"), ModelReply("근거 없는 답"), ModelReply("확인할 수 없어.")])
    result = await planner.run(AgentInput("내 자료 확인"), executor(read))
    context = json.loads(model.await_args.args[0][-1]["content"])
    assert not result.tools_used and result.message == "확인할 수 없어."
    assert not model.await_args.args[1] and context["toolFailures"] == {"read": "NOT_EXECUTED"}
    assert "invented" not in str(model.await_args_list) and "근거 없는 답" not in str(model.await_args_list)
