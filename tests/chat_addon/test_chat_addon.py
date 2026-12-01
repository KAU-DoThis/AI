"""Runtime regressions updated for text/transfer. No real backend/LLM calls."""
from __future__ import annotations
import asyncio
import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.agent.chat_manager import AgentManager, ChatError, ManagerLimits
from app.modules.agent.contracts import AgentError, AgentInput, AgentResult, ModelReply, ToolCall
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import Tool, ToolContext, ToolExecutor, ToolRegistry
from app.schemas.coach_chat import CoachChatRequest
from app.tools.fintris_chat import build_fintris_chat_tools


def request(n=1, user=1, session="room-1", message=None, **kwargs):
    return CoachChatRequest(userId=user, sessionId=session, requestId=f"request-{n}",
                            text=message or f"message-{n}", **kwargs)


class FakeAgent:
    def __init__(self, gate=None):
        self.requests = []
        self.gate = gate
        self.started = asyncio.Event()
        self.active = 0
        self.max_active = 0
        self.closed = False

    async def run(self, req, tools):
        self.requests.append(deepcopy(req))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.started.set()
        try:
            if self.gate is not None:
                await self.gate.wait()
            text = f"reply:{req.message}"
            return AgentResult(text, [{"role": "user", "content": req.message},
                                      {"role": "assistant", "content": text}])
        finally:
            self.active -= 1

    async def aclose(self):
        self.closed = True


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.closed = False

    async def __call__(self, messages, tools):
        self.calls.append((deepcopy(messages), deepcopy(tools)))
        value = self.replies.pop(0)
        if isinstance(value, Exception):
            raise value
        return value

    async def aclose(self):
        self.closed = True


def executor(snapshot=None):
    return ToolExecutor(build_fintris_chat_tools(), ToolContext(1, "s1", "r1", snapshot or {}))


@pytest.mark.asyncio
async def test_same_user_reuses_engine_and_complete_history():
    agent = FakeAgent()
    factory = Mock(return_value=agent)
    manager = AgentManager(factory)
    try:
        a = await manager.chat(request(1))
        b = await manager.chat(request(2))
        assert a.agent_id == b.agent_id
        assert factory.call_count == 1
        assert len(agent.requests[1].history) == 2
        assert agent.requests[1].history[0]["content"] == "message-1"
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_other_sessions_share_identity_but_not_history():
    agent = FakeAgent()
    manager = AgentManager(lambda: agent)
    try:
        a = await manager.chat(request(1, session="a"))
        b = await manager.chat(request(2, session="b"))
        assert a.agent_id == b.agent_id
        assert agent.requests[1].history == []
        await manager.chat(request(3, session="a"))
        assert len(agent.requests[2].history) == 2
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_history_bounded_in_complete_turns():
    agent = FakeAgent()
    manager = AgentManager(lambda: agent, limits=ManagerLimits(max_history_turns=1))
    try:
        for i in range(3):
            await manager.chat(request(i))
        assert len(agent.requests[-1].history) == 2
        assert agent.requests[-1].history[0]["content"] == "message-1"
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_history_character_cap():
    agent = FakeAgent()
    manager = AgentManager(lambda: agent, limits=ManagerLimits(max_history_chars=10))
    try:
        await manager.chat(request())
        await manager.chat(request(2))
        assert agent.requests[-1].history == []
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_capacity_limits():
    manager = AgentManager(FakeAgent, limits=ManagerLimits(max_users=1, max_sessions_per_user=1))
    try:
        await manager.chat(request())
        with pytest.raises(ChatError, match="CAPACITY"):
            await manager.chat(request(2, user=2))
        with pytest.raises(ChatError, match="CAPACITY"):
            await manager.chat(request(2, session="second"))
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_idle_cleanup_and_new_agent_after_eviction():
    created = []
    def factory():
        agent = FakeAgent()
        created.append(agent)
        return agent
    manager = AgentManager(factory, limits=ManagerLimits(idle_seconds=.01))
    try:
        one = await manager.chat(request())
        user = await manager.get_agent(1)
        user.last_activity -= 1
        assert await manager.cleanup_idle() == 1
        assert created[0].closed
        assert await manager.get_agent(1) is None
        two = await manager.chat(request(2))
        assert one.agent_id != two.agent_id
        assert created[1].requests[0].history == []
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_cleanup_never_removes_busy_agent():
    gate = asyncio.Event()
    agent = FakeAgent(gate)
    manager = AgentManager(lambda: agent, limits=ManagerLimits(idle_seconds=.01))
    try:
        call = asyncio.create_task(manager.chat(request()))
        await agent.started.wait()
        (await manager.get_agent(1)).last_activity -= 10
        assert await manager.cleanup_idle() == 0
        gate.set()
        await call
    finally:
        gate.set()
        await manager.aclose()


@pytest.mark.asyncio
async def test_archive_hook_receives_history_and_failed_archive_retains_it():
    archived = []
    async def archive(data):
        archived.append(data)
        raise RuntimeError("database offline")
    manager = AgentManager(FakeAgent, on_idle=archive, limits=ManagerLimits(idle_seconds=.01))
    try:
        await manager.chat(request())
        user = await manager.get_agent(1)
        user.last_activity -= 1
        assert await manager.cleanup_idle() == 0
        assert user is await manager.get_agent(1)
        assert not user.retiring
        assert archived[0]["sessions"]["room-1"][0][0]["content"] == "message-1"
        archived[0]["sessions"].clear()
        assert user.rooms
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_automatic_sweeper_lifecycle():
    manager = AgentManager(FakeAgent, limits=ManagerLimits(idle_seconds=.01, cleanup_interval_seconds=.01))
    await manager.start()
    try:
        await manager.chat(request())
        await asyncio.sleep(.06)
        assert await manager.get_agent(1) is None
    finally:
        await manager.aclose()
    assert manager._sweeper.done()


@pytest.mark.asyncio
async def test_chat_requires_configured_engine():
    with pytest.raises(ChatError, match="NOT_CONFIGURED"):
        await AgentManager().chat(request())


@pytest.mark.parametrize("kwargs", [{"idle_seconds": 0}, {"max_inbox": -1}])
def test_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        ManagerLimits(**kwargs)


@pytest.mark.asyncio
async def test_generic_loop_reads_tools_and_preserves_protocol():
    model = FakeModel([ModelReply(None, [ToolCall("call-1", "get_blocks", {})], "tool_calls"),
                       ModelReply("생활비 잔액은 10만 원이에요.", finish_reason="stop")])
    result = await SimpleAgent(model, "test system").run(AgentInput("잔액 알려줘"),
            executor({"blocks": [{"blockId": 1, "name": "생활비", "balance": 100000}]}))
    assert result.tools_used == ["get_blocks"]
    assert [x["role"] for x in result.messages] == ["user", "assistant", "tool", "assistant"]
    assert model.calls[0][1][0]["name"] == "get_blocks"
    assert "function" not in model.calls[0][1][0]
    tool_message = model.calls[1][0][-1]
    assert tool_message["tool_call_id"] == "call-1"
    assert json.loads(tool_message["content"])["data"]["blocks"][0]["balance"] == 100000


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [ModelReply(""), ModelReply(None), ModelReply("partial", finish_reason="length"),
                                   ModelReply("x" * 16001)])
async def test_invalid_model_outputs_rejected(reply):
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await SimpleAgent(FakeModel([reply]), "test").run(AgentInput("hi"), executor())


@pytest.mark.asyncio
async def test_unknown_write_tool_is_not_executed():
    model = FakeModel([ModelReply(None, [ToolCall("1", "transfer_funds", {"amount": 50000})]),
                       ModelReply("아직 이동 기능은 연결되지 않았어요.")])
    result = await SimpleAgent(model, "test").run(AgentInput("옮겨줘"), executor())
    assert result.tools_used == []
    assert json.loads(result.messages[2]["content"])["error"] == "TOOL_NOT_FOUND"


@pytest.mark.asyncio
async def test_tool_limit_and_duplicate_ids():
    repeating = [ModelReply(None, [ToolCall(str(i), "get_blocks", {})]) for i in range(2)]
    with pytest.raises(AgentError, match="STEP_LIMIT"):
        await SimpleAgent(FakeModel(repeating), "test", max_steps=2).run(AgentInput("hi"), executor())
    duplicate = ModelReply(None, [ToolCall("same", "get_blocks", {}), ToolCall("same", "get_blocks", {})])
    with pytest.raises(AgentError, match="INVALID_RESPONSE"):
        await SimpleAgent(FakeModel([duplicate]), "test").run(AgentInput("hi"), executor())


@pytest.mark.asyncio
async def test_snapshot_unknown_and_empty_are_different():
    unknown = await executor().execute("get_blocks", {})
    empty = await executor({"blocks": []}).execute("get_blocks", {})
    assert unknown["data"] == {"available": False, "source": "current_request_snapshot", "blocks": None}
    assert empty["data"]["available"] is True and empty["data"]["blocks"] == []


@pytest.mark.asyncio
async def test_tool_identity_cannot_be_supplied_by_llm_and_results_are_copied():
    tools = executor({"blocks": [{"name": "private", "balance": 1}]})
    assert (await tools.execute("get_blocks", {"userId": 999}))["error"] == "INVALID_ARGUMENTS"
    result = await tools.execute("get_blocks", {})
    result["data"]["blocks"].clear()
    assert (await tools.execute("get_blocks", {}))["data"]["blocks"]


@pytest.mark.asyncio
async def test_tool_failure_hides_raw_exception():
    async def broken(args, ctx):
        raise RuntimeError("token=SUPERSECRET")
    registry = ToolRegistry([Tool("fail", "test", {}, lambda x: x, broken)])
    result = await ToolExecutor(registry, ToolContext(1, "s", "r", {})).execute("fail", {})
    assert result == {"ok": False, "error": "TOOL_FAILED"}


@pytest.mark.parametrize("update", [
    {"userId": True}, {"userId": 0}, {"text": "  "}, {"requestId": ""},
    {"sessionId": ""}, {"token": "not-accepted"}, {"blocks": [{"blockId": 1, "name": "x", "balance": 1.2}]},
])
def test_schema_rejects_invalid_requests(update):
    body = {"userId": 1, "sessionId": "s", "requestId": "r", "text": "hello"}
    body.update(update)
    with pytest.raises(ValidationError):
        CoachChatRequest.model_validate(body)


def test_snapshot_ignores_unknown_sensitive_fields_and_accepts_backend_block_id():
    req = request(blocks=[{"blockId": 5, "name": "living", "balance": 42, "bankPassword": "SECRET"}])
    assert req.snapshot()["blocks"][0] == {"blockId": 5, "name": "living", "balance": 42}
