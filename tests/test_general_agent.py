"""Exercise the real agent, tool and worker contracts without a live LLM."""
import json
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.agent.chat_session import ChatExecution
from app.core.jobs.inbox import ChatInbox
from app.modules.agent.contracts import AgentError, AgentInput, ModelReply, ToolCall
from app.modules.agent.planning import PlanningAgent
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import ToolContext, ToolExecutor, ToolRegistry
from app.modules.memory.general.actions import MemorySearch
from app.protocols.worker import REQUEST, ChatPayload, validate_result
from app.services.coach_chat import ChatModel, FINTRIS_CHAT_PROMPT, FINTRIS_PLANNER_PROMPT, finalize_chat_execution
from app.tools.ask_user import build_ask_user_tool
from app.tools.fintris_chat import build_fintris_chat_tools
from app.tools.memory import build_memory_tools
from tests.fakes import chat_result, plan_result, plan_step


OWNER = 2**90 + 1
CONTEXT = ToolContext(OWNER, "room", "job", {"blocks": [{"blockId": 7, "balance": 92}]})
NAME = {"kind": "profile", "key": "profile.name", "value": "민수", "sourceMessageSeq": 1}
PLAN = plan_result([plan_step("기억 확인")])["structured_output"]


def executor(general=None, *extra):
    return ToolExecutor(build_fintris_chat_tools([*build_memory_tools(general), *extra]), CONTEXT)


def planner(decide, complete):
    return PlanningAgent(SimpleAgent(complete, FINTRIS_CHAT_PROMPT), decide, FINTRIS_PLANNER_PROMPT,
                         max_plan_steps=3, max_model_calls=8, max_tool_calls=4)


@pytest.mark.parametrize("actions", [None, [], [NAME]])
async def test_direct_worker_schema_and_host_finalizer(actions):
    async def fake_request(task, payload):
        request = REQUEST.validate_python({
            "version": 1, "task": task, "request_id": str(uuid4()), "reply_to": "test",
            "expires_at": 123, "payload": payload,
        })
        assert not request.payload.tools
        assert "memoryActions" in request.payload.messages[0].content
        decision = {"type": "DIRECT", "text": "반가워!"}
        if actions is not None:
            decision["memoryActions"] = actions
        return validate_result(request, chat_result(None, structured=decision))

    adapter = ChatModel(fake_request, "fake")
    result = await planner(adapter.decide, adapter.complete).run(AgentInput("내 이름은 민수야."), executor())
    final = finalize_chat_execution(ChatExecution("job", OWNER, "room", "agent", result))
    assert final.result.memory_actions == tuple(actions or [])
    assert not final.result.memory_rejected and not result.tools_used
    assert "memoryActions" not in str(final.result.messages)


async def test_no_injected_identity_or_disabled_capability_in_planner():
    complete = AsyncMock()
    for tools, action in [(executor(), {**NAME, "userId": 88}),
                          (ToolExecutor(ToolRegistry([]), CONTEXT), NAME)]:
        decide = AsyncMock(return_value={"type": "DIRECT", "text": "응", "memoryActions": [action]})
        with pytest.raises(AgentError, match="INVALID_RESPONSE"):
            await planner(decide, complete).run(AgentInput("이름이야"), tools)
    complete.assert_not_awaited()


async def test_plan_preserves_financial_tool_and_only_queues_changes():
    hit = {"kind": "fact", "id": "b" * 32, "version": 1, "status": "ACTIVE",
           "content": "배드민턴 강습을 받아."}
    general = Mock(search=AsyncMock(return_value=[hit]), save=AsyncMock())
    tools = executor(general)
    action = {"action": "end", "targetId": hit["id"], "targetVersion": 1}
    complete = AsyncMock(side_effect=[
        ModelReply(None, [ToolCall("one", "search_memory", {"query": "강습"}),
                          ToolCall("two", "get_blocks", {})]),
        ModelReply(None, [ToolCall("three", "save_memory", action)]),
        ModelReply("강습을 그만뒀구나."),
    ])
    result = await planner(AsyncMock(return_value=PLAN), complete).run(
        AgentInput("배드민턴 강습 그만뒀어. 블록도 확인해 줘."), tools)
    general.search.assert_awaited_once_with(OWNER, MemorySearch(query="강습"))
    general.save.assert_not_awaited()
    assert result.memory_actions == (action,) and not result.memory_rejected
    search, blocks, pending = tools.executions()
    assert search.output == {"ok": True, "data": {"results": [hit]}}
    assert blocks.output["data"]["blocks"] == CONTEXT.snapshot["blocks"]
    assert pending.output == {"ok": True, "data": {"status": "pending"}}
    assert not search.reusable_across_inputs and not pending.reusable_across_inputs
    for call in complete.await_args_list:
        messages, schemas = call.args
        ChatPayload(model="fake", messages=messages, tools=schemas)
        assert hit["content"] not in messages[0]["content"]


@pytest.mark.parametrize("planned", [False, True])
async def test_followup_discards_candidates_and_reloads_context(planned):
    inbox = ChatInbox()
    texts = ["내 이름은 민수야", "아니 잘못 말했다. 민준이야."]
    inbox.append(texts[0])
    recall = AsyncMock(side_effect=[{"memory": {"userProfile": {"name": name}},
                                    "dailyGuide": {"invalid": True}} for name in ["A", "B"]])
    request = AgentInput(texts[0], inbox=inbox, recall=recall, context={"dailyGuide": {"budget": 5}})
    tools = executor()
    corrected = {**NAME, "sourceMessageSeq": 2, "value": "민준"}
    count = 0

    async def complete(messages, schemas):
        nonlocal count
        count += 1
        ChatPayload(model="fake", messages=messages, tools=schemas)
        data = json.loads(messages[1]["content"])["context"]
        assert data["dailyGuide"] == {"budget": 5}
        assert data["memory"]["userProfile"]["name"] == ("A" if count < 3 else "B")
        if count == 1:
            return ModelReply(None, [ToolCall("old", "save_memory", NAME)])
        if count == 2:
            inbox.append(texts[1])
            return ModelReply("이전 응답")
        assert "old" not in [c["id"] for m in messages for c in m.get("tool_calls", [])]
        if count == 3:
            return ModelReply(None, [ToolCall("new", "save_memory", corrected)])
        return ModelReply("민준이구나.")

    if planned:
        agent = planner(AsyncMock(side_effect=[{**PLAN, "memoryActions": [NAME]}, PLAN]), complete)
    else:
        agent = SimpleAgent(complete, "test")
    result = await agent.run(request, tools)
    assert result.input_version == inbox.applied == 2
    assert result.memory_actions == (corrected,)
    assert [call.args[0] for call in recall.await_args_list] == texts
    assert [r.input_version for r in tools.executions()] == [1, 2]


@pytest.mark.parametrize("answered,question_id,valid", [(True, "q1", True), (True, "q2", False),
                                                        (False, "q1", False)])
async def test_only_real_answer_can_be_an_action_source(answered, question_id, valid):
    answer = {"questionId": "q1", **({"answer": "진아"} if answered else {"interruptedBy": "user_message"})}
    ask = build_ask_user_tool(AsyncMock(return_value=answer))
    tools = executor(None, ask)
    action = {"kind": "profile", "key": "profile.name", "value": "진아", "questionId": question_id}
    complete = AsyncMock(side_effect=[
        ModelReply(None, [ToolCall("ask", "ask_user", {"question": "이름이 뭐야?"})]),
        ModelReply(None, [ToolCall("save", "save_memory", action)]),
        ModelReply("알겠어."),
    ])
    result = await planner(AsyncMock(return_value=PLAN), complete).run(AgentInput("이름을 물어봐 줘."), tools)
    assert result.memory_actions == ((action,) if valid else ())
    assert result.memory_rejected != valid
    if not valid:
        assert tools.executions()[-1].output["error"] == "INVALID_MEMORY_SOURCE"


async def test_planner_cannot_use_a_future_answer_as_evidence():
    tools = executor(None, build_ask_user_tool(AsyncMock(return_value={"questionId": "q", "answer": "민수"})))
    proposal = {"kind": "profile", "key": "profile.name", "value": "민수", "questionId": "q"}
    complete = AsyncMock(side_effect=[
        ModelReply(None, [ToolCall("ask", "ask_user", {"question": "이름이 뭐야?"})]), ModelReply("잘 들었어."),
    ])
    decision = AsyncMock(return_value={**PLAN, "memoryActions": [proposal]})
    result = await planner(decision, complete).run(AgentInput("이름을 물어봐 줘."), tools)
    assert tools.answers() == [{"questionId": "q", "answer": "민수"}]
    assert result.memory_rejected and not result.memory_actions


@pytest.mark.parametrize("name,args", [
    ("save_memory", {"user_id": 2, **NAME}), ("search_memory", {"userId": 2}),
    ("save_memory", {"sessionId": "elsewhere", **NAME}), ("search_memory", {"limit": 99}),
    ("search_memory", {"limit": True}), ("search_memory", {"since": "2025-02-29"}),
    ("search_memory", {"since": "2025-03-04", "until": "2025-03-01"}),
    ("save_memory", {"action": "delete", "kind": "fact"}),
    ("save_memory", {"action": "resolve", "targetId": "a" * 32}),
    ("save_memory", {**NAME, "questionId": "q"}),
])
async def test_strict_memory_tool_arguments(name, args):
    assert await executor().execute(name, args) == {"ok": False, "error": "INVALID_ARGUMENTS"}


async def test_tool_result_does_not_forward_unexpected_metadata():
    row = {"id": "b" * 32, "version": 1, "kind": "profile", "status": "ACTIVE",
           "key": "profile.name", "content": "진아", "sessionId": "secret"}
    tools = executor(Mock(search=AsyncMock(return_value=[row])))
    assert await tools.execute("search_memory", {"key": "profile.name"}) == {"ok": False, "error": "TOOL_FAILED"}


async def test_worker_budget_removes_only_old_turns_and_bad_source_is_rejected():
    history = [{"role": role, "content": "가" * 8000} for _ in range(3) for role in ("user", "assistant")]
    inbox = ChatInbox()
    for _ in range(4):
        inbox.append("지" * 8000)
    original = AgentInput(inbox.messages[0].text, history, inbox=inbox,
                          recall=AsyncMock(return_value={"memory": {"context": "기" * 3200}}))
    decide = AsyncMock(return_value={"type": "DIRECT", "text": "답변", "memoryActions": [
        {**NAME, "sourceMessageSeq": 99},
    ]})
    result = await planner(decide, AsyncMock()).run(original, executor())
    messages, schema = decide.await_args.args
    assert len(json.dumps([messages, schema], ensure_ascii=False).encode()) <= 240 * 1024
    assert len(history) == 6 and len(messages) in (5, 7, 9)
    assert [m["content"] for m in result.messages[:-1]] == [m.text for m in inbox.messages]
    assert not result.memory_actions and result.memory_rejected
