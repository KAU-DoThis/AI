"""Place new chat turns on the two await boundaries of idle session archiving."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from app.agent.chat_manager import AgentManager, ManagerLimits
from app.core.jobs.inbox import ChatInbox
from app.models.agent_event import AgentEvent
from app.modules.agent.contracts import ModelReply, ToolCall
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.agent.tools import ToolRegistry
from app.schemas.coach_chat import CoachChatRequest
from app.tools.ask_user import build_ask_user_tool


def setup_manager(*, model=None, tools=None, history_turns=12):
    memory = SimpleNamespace(recall_for=Mock(return_value=None),
                             summarize=AsyncMock(return_value=["세션에서 확인한 사건"]),
                             save_events=AsyncMock())
    async def remember(snapshot, *, begin_write):
        events = await memory.summarize(snapshot.user_id, snapshot.session_id, snapshot.messages)
        if not begin_write():
            return False
        await memory.save_events(snapshot.user_id, snapshot.session_id, snapshot.snapshot_id, events)
        return True

    memory.remember = remember
    model = model or AsyncMock(return_value=ModelReply("확인했어요."))
    manager = AgentManager(lambda: SimpleAgent(model, "system"), tools=tools, memory=memory,
                           limits=ManagerLimits(idle_seconds=60, max_history_turns=history_turns))
    return manager, memory, model


def chat(manager, text, session="s", **kwargs):
    return manager.chat(CoachChatRequest(userId=1, sessionId=session, text=text), job_id=text, **kwargs)


def dialogue(text):
    return [{"role": "user", "content": text}, {"role": "assistant", "content": "확인했어요."}]


async def mark_idle(manager):
    user = await manager.get_agent(1)
    user.last_activity -= 120
    return user


@pytest.mark.parametrize("blocked", ["summarize", "save_events"])
async def test_new_chat_can_finish_during_idle_summary_or_storage(blocked):
    manager, memory, _ = setup_manager()
    entered, resume, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def gated(*_):
        entered.set()
        try:
            await resume.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return ["세션에서 확인한 사건"]

    getattr(memory, blocked).side_effect = gated
    try:
        first = await chat(manager, "처음")
        user = await mark_idle(manager)
        cleanup = asyncio.create_task(manager.cleanup_idle())
        try:
            async with asyncio.timeout(3):
                await entered.wait()
                assert await manager.cleanup_idle() == 0  # Another sweep cannot archive the same generation.
                second = await chat(manager, "새 요청")
                assert second.agent_id == first.agent_id and not resume.is_set()
                if blocked == "summarize":
                    await cancelled.wait()
                else:
                    assert not cleanup.done()
        finally:
            resume.set()
            removed = await asyncio.wait_for(cleanup, 3)
        assert removed == 0 and await manager.get_agent(1) is user
        if blocked == "summarize":
            # Returning during inference abandons its stale summary.
            memory.save_events.assert_not_awaited()
            next_dialogue = dialogue("처음") + dialogue("새 요청")
        else:
            # An in-flight write can commit the old prefix. The newly completed turn must survive.
            memory.save_events.assert_awaited_once_with(1, "s", "처음", ["세션에서 확인한 사건"])
            next_dialogue = dialogue("새 요청")
        await mark_idle(manager)
        assert await manager.cleanup_idle() == 1
        assert memory.summarize.await_args_list == [call(1, "s", dialogue("처음")), call(1, "s", next_dialogue)]
        assert memory.save_events.await_args == call(1, "s", "새 요청", ["세션에서 확인한 사건"])
        assert await manager.get_agent(1) is None
    finally:
        await manager.aclose()


@pytest.mark.parametrize("stage", ["summarize", "save_events"])
async def test_one_room_failure_keeps_only_uncommitted_rooms_for_retry(stage):
    manager, memory, _ = setup_manager()
    success = ["사건"] if stage == "summarize" else None
    getattr(memory, stage).side_effect = [success, OSError("temporarily unavailable"), success, success]
    try:
        for room in ("one", "two", "three"):
            await chat(manager, "요청 " + room, room)
        user = await mark_idle(manager)
        assert await manager.cleanup_idle() == 0
        assert await manager.get_agent(1) is user
        assert await manager.cleanup_idle() == 1
        assert [c.args[1] for c in memory.summarize.await_args_list].count("one") == 1
        expected_rooms = ["one", "two", "two", "three"] if stage == "save_events" else ["one", "two", "three"]
        assert [c.args[1] for c in memory.save_events.await_args_list] == expected_rooms
    finally:
        await manager.aclose()


async def test_unconsumed_event_preserves_identity_after_idle_chat_is_archived():
    manager, memory, _ = setup_manager()
    event = AgentEvent(event_id="external-event", user_id=1, event_type="monthly_report",
                       payload={"report": "수신 전용 데이터"})
    try:
        completed = await chat(manager, "아카이브할 대화")
        accepted = await manager.accept(event)
        assert not accepted.duplicate and accepted.pending_events == 1
        await mark_idle(manager)
        assert await manager.cleanup_idle() == 0
        memory.summarize.assert_awaited_once_with(1, "s", dialogue("아카이브할 대화"))
        memory.save_events.assert_awaited_once_with(1, "s", "아카이브할 대화", ["세션에서 확인한 사건"])
        user = await manager.get_agent(1)
        assert user.agent_id == completed.agent_id and user.engine is None
        assert not user.rooms and not user.unarchived
        assert list(user.inbox) == [event]
        replay = await manager.accept(event)
        assert replay.agent_id == completed.agent_id and replay.duplicate and replay.pending_events == 1
    finally:
        await manager.aclose()


async def test_archive_receives_full_dialogue_after_model_history_eviction():
    manager, memory, model = setup_manager(history_turns=1)
    try:
        for text in ("처음", "중간", "마지막"):
            await chat(manager, text)
        latest_model_users = [m["content"] for m in model.await_args.args[0] if m["role"] == "user"]
        assert latest_model_users == ["중간", "마지막"]
        memory.summarize.assert_not_awaited()
        memory.save_events.assert_not_awaited()
        await mark_idle(manager)
        assert await manager.cleanup_idle() == 1
        memory.summarize.assert_awaited_once_with(1, "s", dialogue("처음") + dialogue("중간") + dialogue("마지막"))
    finally:
        await manager.aclose()


async def test_archive_orders_displayed_questions_answers_and_interrupting_chat():
    inbox = ChatInbox()
    inbox.append("여행 계획")

    async def ask(job_id, user_id, session_id, arguments):
        question = arguments["question"]
        if question == "예산은?":
            inbox.append("여행 대신 노트북")
            return {"question": question, "interruptedBy": "user_message"}
        return {"question": question, "answer": {"어디로?": "부산", "크기는?": "14인치"}[question]}

    calls = [ToolCall("q" + str(i), "ask_user", {"question": text})
             for i, text in enumerate(("어디로?", "예산은?", "크기는?"))]
    model = AsyncMock(side_effect=[*(ModelReply(None, [q]) for q in calls), ModelReply("노트북을 살펴봤어요.")])
    manager, memory, _ = setup_manager(model=model, tools=ToolRegistry([build_ask_user_tool(ask)]))
    try:
        await chat(manager, "여행 계획", inbox=inbox)
        await mark_idle(manager)
        assert await manager.cleanup_idle() == 1
        assert memory.summarize.await_args.args[2] == [
            {"role": "user", "content": "여행 계획"},
            {"role": "assistant", "content": "어디로?"},
            {"role": "user", "content": "부산"},
            {"role": "assistant", "content": "예산은?"},
            {"role": "user", "content": "여행 대신 노트북"},
            {"role": "assistant", "content": "크기는?"},
            {"role": "user", "content": "14인치"},
            {"role": "assistant", "content": "노트북을 살펴봤어요."},
        ]
    finally:
        await manager.aclose()
