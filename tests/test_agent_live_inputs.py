import asyncio
from unittest.mock import AsyncMock

import pytest

from app.agent.chat_manager import AgentManager
from app.agent.chat_session import ChatExecution
from app.core.jobs.inbox import ChatInbox
from app.modules.agent.contracts import AgentError, AgentInput, ModelReply, ToolCall
from app.modules.agent.simple_agent import CallBudget, SimpleAgent
from app.modules.agent.tools import Tool, ToolContext, ToolExecutor, ToolRegistry
from app.protocols.worker import ChatPayload
from app.schemas.coach_chat import CoachChatRequest
from app.services.coach_chat import build_chat_response, finalize_chat_execution
from app.tools.ask_user import build_ask_user_tool
from app.tools.fintris_chat import TRANSFER_TOOL_NAME, build_fintris_chat_tools


def live_request(text):
    inbox = ChatInbox()
    inbox.append(text)
    return AgentInput(text, inbox=inbox)


@pytest.mark.parametrize("stale", ["tool", "text", "error"])
async def test_followups_during_inference_replace_only_the_stale_reply(stale):
    request = live_request("상품을 찾아줘")
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def model(messages, schemas):
        calls.append(messages)
        if len(calls) == 1:
            entered.set()
            await release.wait()
            if stale == "error":
                raise AgentError("PROVIDER_ERROR")
            if stale == "tool":
                return ModelReply(None, [ToolCall("obsolete", "read", {})])
            return ModelReply("기존 최종 답변")
        return ModelReply("1년 이내 대학생 상품이에요.")

    handler = AsyncMock()
    read = Tool("read", "read", {"type": "object"}, dict, handler)
    tools = ToolExecutor(ToolRegistry([read]), ToolContext(1, "room", "job", {}))
    budget = CallBudget(2, 1)
    run = asyncio.create_task(SimpleAgent(model, "system").run_loop(request, tools, budget))
    await asyncio.wait_for(entered.wait(), 2)
    assert request.inbox.applied == 1
    request.inbox.append("대학생이야.")
    request.inbox.append("1년 이내로.")
    release.set()
    result = await asyncio.wait_for(run, 2)
    expected = ["상품을 찾아줘", "대학생이야.", "1년 이내로."]
    assert [m["content"] for m in calls[-1] if m["role"] == "user"] == expected
    assert [m["content"] for m in result.messages] == [*expected, "1년 이내 대학생 상품이에요."]
    assert result.input_version == request.inbox.applied == 3
    assert (budget.models, budget.tools) == (0, 1)
    handler.assert_not_awaited()


async def test_update_inside_a_batch_preserves_only_executed_pairs_and_budget():
    request = live_request("두 항목을 확인해줘")
    entered, release = asyncio.Event(), asyncio.Event()

    async def read(args, _):
        if args["item"] == 1:
            entered.set()
            await release.wait()
        return args["item"]

    tool = Tool("read", "read", {"type": "object"}, dict, read)
    tools = ToolExecutor(ToolRegistry([tool]), ToolContext(1, "room", "job", {}))
    model = AsyncMock(side_effect=[
        ModelReply(None, [ToolCall("first", "read", {"item": 1}), ToolCall("second", "read", {"item": 2})]),
        ModelReply("첫 항목은 1이에요."),
    ])
    budget = CallBudget(2, 2)
    run = asyncio.create_task(SimpleAgent(model, "system").run_loop(request, tools, budget))
    await asyncio.wait_for(entered.wait(), 2)
    request.inbox.append("첫째 항목만 알려줘")
    release.set()
    result = await asyncio.wait_for(run, 2)
    messages, schemas = model.await_args.args
    ChatPayload(model="model", messages=messages, tools=schemas)
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "user"]
    assert [c["id"] for c in messages[2]["tool_calls"]] == ["first"]
    assert messages[3]["tool_call_id"] == "first"
    assert messages[-1]["content"] == "첫째 항목만 알려줘"
    assert result.messages[:-1] == messages[1:]
    assert [(e.call_id, e.arguments, e.input_version) for e in tools.executions()] == [
        ("first", {"item": 1}, 1),
    ]
    assert (budget.models, budget.tools) == (0, 1)


@pytest.mark.parametrize("updated_amount", [None, 20000])
async def test_transfer_response_uses_only_proposals_computed_after_latest_input(updated_amount):
    request = live_request("5만원 옮겨줘")
    tools = ToolExecutor(build_fintris_chat_tools(), ToolContext(1, "room", "job", {
        "blocks": [{"blockId": 1, "name": "생활비"}, {"blockId": 2, "name": "여행"}],
    }))
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    def proposal(amount, call_id):
        return ModelReply(None, [ToolCall(call_id, TRANSFER_TOOL_NAME,
                                          {"from_block_id": 1, "to_block_id": 2, "amount": amount})])

    async def model(messages, schemas):
        calls.append(messages)
        if len(calls) == 1:
            return proposal(50000, "old")
        if len(calls) == 2:
            entered.set()
            await release.wait()
            return ModelReply("기존 제안을 확인해주세요.")
        if len(calls) == 3 and updated_amount:
            return proposal(updated_amount, "new")
        return ModelReply("요청을 확인했어요.")

    run = asyncio.create_task(SimpleAgent(model, "system").run(request, tools))
    await asyncio.wait_for(entered.wait(), 2)
    request.inbox.append("2만원으로 해줘" if updated_amount else "옮기지 마")
    release.set()
    result = await asyncio.wait_for(run, 2)
    receipts = tools.executions()
    response = build_chat_response(ChatExecution("job", 1, "room", "agent", result, receipts))
    assert (response.transfer.amount if response.transfer else None) == updated_amount
    assert [e.input_version for e in receipts] == ([1, 2] if updated_amount else [1])
    assert receipts[0].output["data"]["transfer"]["amount"] == 50000
    assert all(not e.reusable_across_inputs for e in receipts)


async def test_discarded_inference_consumes_the_last_model_call():
    request = live_request("원래 조건")

    async def model(*_):
        request.inbox.append("새 조건")
        return ModelReply("폐기되어야 할 답변")

    with pytest.raises(AgentError, match="STEP_LIMIT"):
        await SimpleAgent(model, "system", max_steps=1).run(
            request, ToolExecutor(ToolRegistry([]), ToolContext(1, "room", "job", {})))
    assert request.inbox.applied == 1


@pytest.mark.parametrize("result,reusable", [
    ({"questionId": "q", "answer": "대학생"}, True),
    ({"questionId": "q", "interruptedBy": "user_message"}, False),
])
async def test_completed_answer_can_supply_evidence_after_a_later_input(result, reusable):
    ask = build_ask_user_tool(AsyncMock(return_value=result))
    tools = ToolExecutor(ToolRegistry([ask]), ToolContext(1, "room", "job", {}))
    await tools.execute("ask_user", {"question": "직업은?", "allowFreeText": True},
                        input_version=1, call_id="ask")
    receipt, = tools.executions()
    assert receipt.output == {"ok": True, "data": result}
    assert receipt.reusable_across_inputs == reusable


async def test_large_block_names_preserve_the_complete_user_exchange_and_transfer():
    inputs = ["가" * 8000, "나" * 8000, "다" * 8000, "라" * 8000]
    inbox = ChatInbox()
    for text in inputs:
        inbox.append(text)
    request = CoachChatRequest(userId=1, sessionId="room", text=inputs[0],
                               blocks=[{"blockId": 1, "name": "출" * 9000, "balance": 50000},
                                       {"blockId": 2, "name": "도" * 9000, "balance": 0}])
    args = {"from_block_id": 1, "to_block_id": 2, "amount": 50000}
    model = AsyncMock(side_effect=[ModelReply(None, [ToolCall("proposal", TRANSFER_TOOL_NAME, args)]),
                                   ModelReply("이동 제안을 확인해 주세요.")])
    manager = AgentManager(lambda: SimpleAgent(model, "system"), tools=build_fintris_chat_tools(),
                           result_processor=finalize_chat_execution)
    try:
        result = build_chat_response(await manager.chat(request, inbox=inbox))
        assert result.transfer.model_dump() == args
        assert "50,000원" in result.text and len(result.text) < 100
        session = await manager.get_agent(1)
        assert [m["content"] for m in session.rooms["room"][0]] == [*inputs, result.text]
    finally:
        await manager.aclose()
