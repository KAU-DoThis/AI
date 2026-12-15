import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.core.jobs.inbox import ChatInbox
from app.modules.agent.contracts import AgentError, AgentInput, ModelReply
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import ToolContext, ToolExecutor, ToolRegistry
from app.services.coach_chat import FINTRIS_CHAT_PROMPT, FINTRIS_PLANNER_PROMPT


def executor():
    return ToolExecutor(ToolRegistry([]), ToolContext(1, "room", "job", {}))


def plan():
    return {"type": "PLAN", "text": "살펴볼게요.", "plan": {"title": "안내", "steps": [
        {"title": "검토", "description": "입력 확인"},
        {"title": "답변", "description": "최종 안내"},
    ]}}


def planner(decide, model, max_calls=8):
    return PlanningAgent(SimpleAgent(model, FINTRIS_CHAT_PROMPT), decide, FINTRIS_PLANNER_PROMPT,
                         max_plan_steps=2, max_model_calls=max_calls, max_tool_calls=1)


def user_contents(messages):
    return [m["content"] for m in messages if m["role"] == "user"]


async def test_planner_refreshes_recall_on_replan_and_reuses_it_through_the_steps():
    first, update = "여행 계획", "노트북 구매로 바꿔줘"
    recall = AsyncMock(side_effect=[["기차 여행을 선호해."], ["가벼운 제품을 선호해."]])
    inbox = ChatInbox()
    inbox.append(first)
    request = AgentInput(first, context={"todayKst": "2026-12-14"}, inbox=inbox, recall=recall,
                         system_context="초불이의 말투")
    decide = AsyncMock(side_effect=[plan(), plan()])
    calls = []

    async def complete(messages, tools):
        calls.append(messages)
        if len(calls) == 1:
            inbox.append(update)
        return ModelReply("계획을 확인했어요.")

    result = await planner(decide, complete).run(request, executor())
    assert [c.args[0] for c in recall.await_args_list] == [first, update]
    decisions = [c.args[0] for c in decide.await_args_list]
    for messages, expected in [(decisions[0], "기차 여행을 선호해."), (calls[0], "기차 여행을 선호해."),
                               (decisions[1], "가벼운 제품을 선호해."), (calls[1], "가벼운 제품을 선호해."),
                               (calls[2], "가벼운 제품을 선호해.")]:
        model_input = json.loads(user_contents(messages)[0])
        assert model_input["context"] == {**request.context, "recalledMemories": [expected]}
        assert messages[0]["content"].count(request.system_context) == 1
        assert expected not in messages[0]["content"]
    assert user_contents(calls[-1])[1:] == [update]
    assert user_contents(result.messages) == [first, update]
    assert request.context == {"todayKst": "2026-12-14"}


@pytest.mark.parametrize("planned", [False, True])
async def test_input_arriving_during_recall_drops_old_hits_before_inference(planned):
    original, update = "이전 목표", "새 주제"
    inbox = ChatInbox()
    inbox.append(original)
    started, release = asyncio.Event(), asyncio.Event()
    queries = []

    async def recall(query):
        queries.append(query)
        if query == original:
            started.set()
            await release.wait()
            return ["이전 목표의 기억"]
        return []

    model = AsyncMock(return_value=ModelReply("답변"))
    decide = AsyncMock(return_value={"type": "DIRECT", "text": "답변"})
    agent = planner(decide, model, max_calls=1) if planned else SimpleAgent(model, FINTRIS_CHAT_PROMPT, max_steps=1)
    task = asyncio.create_task(agent.run(AgentInput(original, inbox=inbox, recall=recall), executor()))
    await asyncio.wait_for(started.wait(), 2)
    inbox.append(update)
    release.set()
    result = await asyncio.wait_for(task, 2)
    inference = decide if planned else model
    assert queries == [original, update] and inference.await_count == 1
    assert user_contents(inference.await_args.args[0]) == [original, update]
    assert result.input_version == inbox.applied == 2


async def test_recalled_text_cannot_supply_a_plans_verbatim_user_source():
    memory = "이전 대화에서 정한 금액"
    request = AgentInput("오늘 계획은?", recall=AsyncMock(return_value=[memory]))
    forged = plan()
    forged["plan"]["steps"][0]["inputExcerpt"] = memory
    decide, model = AsyncMock(return_value=forged), AsyncMock()
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await planner(decide, model).run(request, executor())
    assert memory in user_contents(decide.await_args.args[0])[0]
    model.assert_not_awaited()
