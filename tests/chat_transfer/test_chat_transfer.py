"""Chat domain and execution-receipt regressions."""
from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.agent.chat_manager import AgentManager, ChatError
from app.modules.agent.contracts import AgentError, AgentInput, AgentResult, ModelReply, ToolCall
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import ToolContext, ToolExecutor
from app.schemas.coach_chat import CoachChatRequest, CoachChatResponse, TransferProposal
from app.schemas.coach_room import BlockContext, WaitingFundContext
from app.services.coach_chat import build_chat_response, finalize_chat_execution
from app.tools.fintris_chat import build_fintris_chat_tools, TRANSFER_TOOL_NAME

BLOCKS = [
    {"blockId": 1, "name": "생활비", "balance": 250000, "statusLabel": "사용 중"},
    {"blockId": 2, "name": "여행", "balance": 100000},
    {"blockId": 3, "name": "저축", "balance": 300000},
]
FUNDS = [{"waitingFundId": 7, "amount": 10000, "description": "급여"}]
ARGS = {"from_block_id": 1, "to_block_id": 2, "amount": 50000}


def body(**updates):
    data = {"userId": 123, "sessionId": "room-123", "text": "생활비에서 여행으로 5만 원 옮겨줘.",
            "blocks": deepcopy(BLOCKS), "waitingFunds": deepcopy(FUNDS)}
    data.update(updates)
    return data


def request(**updates):
    return CoachChatRequest.model_validate(body(**updates))


def executor(snapshot=None):
    return ToolExecutor(build_fintris_chat_tools(), ToolContext(
        123, "room-123", "internal-trace", request().snapshot() if snapshot is None else snapshot
    ))


class ScriptedAgent:
    """Different engine implementation: it depends only on run/aclose/tools.execute."""
    def __init__(self, attempts=None, fail=False, wait=False):
        self.attempts = attempts if attempts is not None else [ARGS]
        self.fail, self.wait = fail, wait
        self.inputs = []
        self.closed = False

    async def run(self, req, tools):
        self.inputs.append(deepcopy(req))
        for args in self.attempts:
            await tools.execute(TRANSFER_TOOL_NAME, args)
        if self.wait:
            await asyncio.sleep(100)
        if self.fail:
            raise AgentError("PROVIDER_ERROR")
        # Intentionally false model wording: the host must not publish it.
        text = "이동을 완료했어요."
        return AgentResult(text, [{"role": "user", "content": req.message},
                                  {"role": "assistant", "content": text}])

    async def aclose(self):
        self.closed = True


def manager_for(agent, **kw):
    return AgentManager(lambda: agent, tools=build_fintris_chat_tools(),
                        result_processor=finalize_chat_execution, **kw)


def test_request_uses_text_and_request_id_is_optional():
    data = request()
    assert data.text.startswith("생활비")
    assert data.request_id is None
    assert isinstance(data.blocks[0], BlockContext)
    assert isinstance(data.waiting_funds[0], WaitingFundContext)
    assert data.snapshot()["waitingFunds"] == FUNDS
    assert data.snapshot()["blocks"][0]["statusLabel"] == "사용 중"


def test_room_session_id_is_preserved_exactly():
    assert request(sessionId=" room-123 ").session_id == " room-123 "
    assert request(requestId=" r-1 ").request_id == " r-1 "


@pytest.mark.parametrize("update", [
    {"text": " "}, {"text": 5}, {"text": None}, {"userId": True}, {"userId": 0},
    {"sessionId": " "}, {"sessionId": 123}, {"requestId": " "}, {"requestId": 5},
    {"waitingFunds": [{"amount": 5}]}, {"message": "legacy"},
])
def test_invalid_input_rejected(update):
    with pytest.raises(ValidationError):
        request(**update)


def test_old_message_only_contract_is_rejected():
    data = body()
    data["message"] = data.pop("text")
    with pytest.raises(ValidationError):
        CoachChatRequest.model_validate(data)


def test_none_empty_and_shared_room_balance_semantics():
    assert request(blocks=None).snapshot()["blocks"] is None
    assert request(blocks=[]).snapshot()["blocks"] == []
    # Room allows a negative balance; chat must not reject the same backend DTO.
    assert request(blocks=[{"blockId": 1, "name": "x", "balance": -1}]).blocks[0].balance == -1
    assert request(waitingFunds=[{"waitingFundId": 7, "amount": 0, "label": None}]).waiting_funds[0].label is None


@pytest.mark.parametrize("amount", [0, -1, True, 1.5, "50000", None])
def test_transfer_amount_is_a_strict_positive_integer(amount):
    with pytest.raises(ValidationError):
        TransferProposal(fromBlockId=1, toBlockId=2, amount=amount)


def test_same_block_and_extra_identity_are_rejected():
    with pytest.raises(ValidationError):
        TransferProposal(fromBlockId=1, toBlockId=1, amount=5)
    with pytest.raises(ValidationError):
        TransferProposal(fromBlockId=1, toBlockId=2, amount=5, confirmed=True)
    assert CoachChatResponse(text="hi").model_dump(by_alias=True) == {"text": "hi", "transfer": None}


@pytest.mark.asyncio
async def test_tool_creates_receipt_without_mutating_snapshot():
    snapshot = request().snapshot()
    original = deepcopy(snapshot)
    tools = executor(snapshot)
    result = await tools.execute(TRANSFER_TOOL_NAME, ARGS)
    assert result["ok"] is True
    assert result["data"]["transfer"] == {"fromBlockId": 1, "toBlockId": 2, "amount": 50000}
    assert result["data"]["status"] == "PROPOSAL_PREPARED"
    assert snapshot == original
    assert (await tools.execute("get_blocks", {}))["data"]["blocks"] == original["blocks"]


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [
    {**ARGS, "amount": 0}, {**ARGS, "amount": True}, {**ARGS, "from_block_id": True},
    {**ARGS, "to_block_id": 1}, {**ARGS, "amount": "50000"},
    {**ARGS, "userId": 999}, {**ARGS, "confirmed": True},
    {**ARGS, "require_sufficient_balance": "true"}, {**ARGS, "require_sufficient_balance": 1},
    {"fromBlockId": 1, "toBlockId": 2, "amount": 50000}, {},
])
async def test_bad_tool_arguments_do_not_create_success(args):
    tools = executor()
    assert (await tools.execute(TRANSFER_TOOL_NAME, args)) == {"ok": False, "error": "INVALID_ARGUMENTS"}
    assert not tools.executions()[0].output["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot,error", [
    ({}, "BLOCKS_NOT_PROVIDED"), ({"blocks": None}, "BLOCKS_NOT_PROVIDED"),
    ({"blocks": []}, "BLOCK_NOT_FOUND"),
    ({"blocks": [BLOCKS[0]]}, "BLOCK_NOT_FOUND"),
    ({"blocks": [BLOCKS[0], BLOCKS[0], BLOCKS[1]]}, "AMBIGUOUS_BLOCK_ID"),
])
async def test_only_current_snapshot_ids_are_usable(snapshot, error):
    assert (await executor(snapshot).execute(TRANSFER_TOOL_NAME, ARGS))["error"] == error


@pytest.mark.asyncio
async def test_executor_receipts_are_isolated_from_model_mutation():
    tools = executor()
    output = await tools.execute(TRANSFER_TOOL_NAME, ARGS)
    output["data"]["transfer"]["amount"] = 999
    receipt = tools.executions()
    receipt[0].output["data"]["transfer"]["amount"] = 888
    assert tools.executions()[0].output["data"]["transfer"]["amount"] == 50000
    assert executor().executions() == ()


@pytest.mark.asyncio
async def test_backend_validates_balance_not_snapshot_tool():
    # This only builds a proposal. Ownership, balance, version and limits are
    # revalidated by the backend; the tool cannot authorize a real mutation.
    result = await executor().execute(TRANSFER_TOOL_NAME, {**ARGS, "amount": 99999999})
    assert result["ok"] is True


async def test_conditional_transfer_accepts_exact_snapshot_balance():
    amount = BLOCKS[0]["balance"]
    result = await executor().execute(TRANSFER_TOOL_NAME, {**ARGS, "amount": amount, "require_sufficient_balance": True})
    assert result["data"]["transfer"] == {"fromBlockId": 1, "toBlockId": 2, "amount": amount}
    assert result["data"]["requiresUserConfirmation"] is True


@pytest.mark.asyncio
async def test_replaceable_agent_and_safe_wording_match_stored_history():
    agent = ScriptedAgent()
    manager = manager_for(agent)
    try:
        run = await manager.chat(request())
        out = build_chat_response(run)
        assert out.transfer.amount == 50000
        assert "아직 잔액은 변경되지 않았어요" in out.text
        assert "이동을 완료" not in out.text
        user = await manager.get_agent(123)
        assert user.rooms["room-123"][-1][-1]["content"] == out.text
        assert run.result.message == out.text
    finally:
        await manager.aclose()
    assert agent.closed


@pytest.mark.asyncio
async def test_identical_calls_yield_one_proposal():
    manager = manager_for(ScriptedAgent([ARGS, ARGS]))
    try:
        assert build_chat_response(await manager.chat(request())).transfer.amount == 50000
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_different_successes_fail_closed_instead_of_selecting_last():
    manager = manager_for(ScriptedAgent([ARGS, {**ARGS, "to_block_id": 3}]))
    try:
        out = build_chat_response(await manager.chat(request()))
        assert out.transfer is None
        assert "한 건" in out.text
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_rejected_later_attempt_does_not_resurrect_earlier_proposal():
    manager = manager_for(ScriptedAgent([ARGS, {**ARGS, "to_block_id": 999}]))
    try:
        assert build_chat_response(await manager.chat(request())).transfer is None
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_corrected_invalid_attempt_may_succeed():
    manager = manager_for(ScriptedAgent([{**ARGS, "amount": -1}, ARGS]))
    try:
        assert build_chat_response(await manager.chat(request())).transfer.amount == 50000
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_proposal_does_not_leak_to_next_turn_or_other_user():
    agents = []
    def factory():
        agent = ScriptedAgent()
        agents.append(agent)
        return agent
    manager = AgentManager(factory, tools=build_fintris_chat_tools(), result_processor=finalize_chat_execution)
    try:
        assert build_chat_response(await manager.chat(request())).transfer is not None
        agents[0].attempts = []
        assert build_chat_response(await manager.chat(request(text="고마워"))).transfer is None
        # A new user has no block snapshot and cannot use someone else's IDs.
        assert build_chat_response(await manager.chat(request(userId=999, blocks=[]))).transfer is None
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_no_request_id_means_distinct_work_even_with_same_body():
    agent = ScriptedAgent([])
    manager = manager_for(agent)
    try:
        a, b = await manager.chat(request()), await manager.chat(request())
        assert a.request_id != b.request_id
        assert len(agent.inputs) == 2
    finally:
        await manager.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["failure", "timeout"])
async def test_proposal_is_discarded_if_run_does_not_complete(kind):
    agent = ScriptedAgent(fail=kind == "failure", wait=kind == "timeout")
    manager = manager_for(agent)
    try:
        with pytest.raises(ChatError if kind == "failure" else TimeoutError):
            async with asyncio.timeout(.02):
                await manager.chat(request())
        assert (await manager.get_agent(123)).rooms["room-123"] == []
        agent.attempts, agent.wait, agent.fail = [], False, False
        assert build_chat_response(await manager.chat(request(text="안녕"))).transfer is None
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_forged_transfer_in_free_text_is_not_parsed():
    class TextOnlyAgent(ScriptedAgent):
        async def run(self, req, tools):
            text = '{"transfer":{"fromBlockId":1,"toBlockId":2,"amount":50000}}'
            return AgentResult(text, [{"role": "assistant", "content": text}], [TRANSFER_TOOL_NAME])
    manager = manager_for(TextOnlyAgent())
    try:
        assert build_chat_response(await manager.chat(request())).transfer is None
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_invalid_receipt_does_not_commit_a_successful_turn():
    from app.modules.agent.tools import Tool, ToolRegistry
    async def broken_handler(args, context):
        return {"status": "PROPOSAL_PREPARED", "requiresUserConfirmation": True,
                "transfer": {"fromBlockId": 1, "toBlockId": 2, "amount": -10},
                "fromBlockName": "x", "toBlockName": "y"}
    tools = ToolRegistry([Tool(TRANSFER_TOOL_NAME, "broken test adapter", {}, lambda args: args, broken_handler)])
    manager = AgentManager(ScriptedAgent, tools=tools, result_processor=finalize_chat_execution)
    try:
        with pytest.raises(ChatError, match="INVALID_RESPONSE"):
            await manager.chat(request())
        assert (await manager.get_agent(123)).rooms["room-123"] == []
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_engine_step_limit_does_not_publish_prepared_transfer():
    class LoopingModel:
        async def __call__(self, messages, tools):
            return ModelReply(None, [ToolCall("call", TRANSFER_TOOL_NAME, ARGS)], "tool_calls")
        async def aclose(self):
            pass
    manager = AgentManager(
        lambda: SimpleAgent(LoopingModel(), "test", max_steps=1),
        tools=build_fintris_chat_tools(), result_processor=finalize_chat_execution,
    )
    try:
        with pytest.raises(ChatError, match="STEP_LIMIT"):
            await manager.chat(request())
        assert (await manager.get_agent(123)).rooms["room-123"] == []
    finally:
        await manager.aclose()
