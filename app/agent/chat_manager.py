"""One logical user agent per process. The manager knows only the Agent protocol."""
from __future__ import annotations
import asyncio
import logging
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from uuid import uuid4
from app.core.errors import ServiceError
from app.modules.memory.contracts import ConversationSnapshot
from app.modules.memory.service import MemoryService
from app.agent.chat_prompts import financial_guidance
from app.agent.chat_session import ChatExecution, UserSession
from app.agent.mood import coach_voice
from app.modules.agent.contracts import Agent, AgentError, AgentInput, AgentResult, InputInbox
from app.modules.agent.tools import ToolContext, ToolExecution, ToolExecutor, ToolRegistry
from app.schemas.coach_chat import CoachChatRequest
from app.tools.web import web_sources

log = logging.getLogger(__name__)

class ChatError(ServiceError):
    pass


def _archive_dialogue(exchange: list[dict], receipts: tuple[ToolExecution, ...]) -> list[dict]:
    """Place questions displayed by ask_user and their answers between the ordinary chat messages."""
    questions: dict[int, list[dict]] = {}
    for receipt in receipts:
        if receipt.name != "ask_user" or not receipt.output.get("ok"):
            continue
        data = receipt.output["data"]
        if not isinstance(data, dict) or not isinstance(data.get("question"), str):
            continue
        messages = questions.setdefault(max(1, receipt.input_version), [])
        messages.append({"role": "assistant", "content": data["question"]})
        if isinstance(data.get("answer"), str):
            messages.append({"role": "user", "content": data["answer"]})
    if not questions:
        return exchange
    dialogue = []
    for index, message in enumerate(exchange, 1):
        dialogue.append(message)
        dialogue.extend(questions.get(index, []))
    return dialogue


@dataclass(frozen=True)
class ManagerLimits:
    idle_seconds: float = 1800
    cleanup_interval_seconds: float = 30
    max_users: int = 256
    max_sessions_per_user: int = 16
    max_history_turns: int = 12
    max_history_chars: int = 48000
    max_inbox: int = 256

    def __post_init__(self):
        if any(value <= 0 for value in vars(self).values()):
            raise ValueError("Manager limits must be positive")

class AgentManager:
    def __init__(self, agent_factory: Callable[[], Agent] | None = None,
                 tools: ToolRegistry | None = None, limits: ManagerLimits | None = None,
                 on_idle: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
                 has_pending: Callable[[int], bool] | None = None,
                 result_processor: Callable[[ChatExecution], ChatExecution] | None = None,
                 memory: MemoryService | None = None):
        self._factory = agent_factory
        self._tools = tools if tools is not None else ToolRegistry([])
        self._limits = limits or ManagerLimits()
        self._on_idle = on_idle
        self._has_pending = has_pending or (lambda _: False)
        self._result_processor = result_processor
        self._memory = memory
        self._agents: dict[int, UserSession] = {}
        self._lock = asyncio.Lock()
        self._closing = False
        self._sweeper: asyncio.Task | None = None

    async def start(self) -> None:
        if self._closing:
            raise ChatError("UNAVAILABLE")
        if self._sweeper is None:
            self._sweeper = asyncio.create_task(self._sweep(), name="fintris-agent-idle-cleanup")

    def _get_or_create(self, user_id: int) -> tuple[UserSession, bool]:
        # All session mutations run on the server event loop.
        if self._closing:
            raise ChatError("UNAVAILABLE")
        existing = self._agents.get(user_id)
        if existing is not None:
            if existing.retiring:
                raise ChatError("UNAVAILABLE")
            return existing, False
        if len(self._agents) >= self._limits.max_users:
            raise ChatError("CAPACITY")
        user = UserSession(user_id=user_id)
        self._agents[user_id] = user
        return user, True

    async def chat(self, request: CoachChatRequest, *, job_id=None, progress=None,
                   inbox: InputInbox | None = None) -> ChatExecution:
        if self._factory is None:
            raise ChatError("NOT_CONFIGURED")
        user, _ = self._get_or_create(request.user_id)
        # Runtime registers chat as user-serialized. No detached worker or second job queue.
        if user.running:
            raise ChatError("CAPACITY")
        if request.session_id not in user.rooms and len(user.rooms) >= self._limits.max_sessions_per_user:
            raise ChatError("CAPACITY")
        user.running = True
        user.mark_active()
        try:
            if user.engine is None:
                user.engine = self._factory()
            turns = user.rooms.setdefault(request.session_id, [])
            history = [deepcopy(m) for turn in turns for m in turn
                       if m["role"] in {"user", "assistant"} and not m.get("tool_calls")]
            execution_id = job_id or uuid4().hex
            context = ToolContext(user.user_id, request.session_id, execution_id, request.snapshot())
            executor = ToolExecutor(self._tools, context)
            recall = None
            if self._memory is not None:
                recall = self._memory.recall_for(user.user_id, request.session_id, history)
            mood = request.mood.type if request.mood else "neutral"
            model_context = request.model_context()
            voice = coach_voice(mood, has_history=bool(history))
            guidance = financial_guidance(model_context.get("dailyGuide", {}), has_history=bool(history))

            def user_texts():
                messages = tuple(m.text for m in inbox.messages) if inbox else (request.text,)
                return messages + tuple(item["answer"] for item in executor.answers())

            with web_sources(user_texts):
                turn = AgentInput(
                    request.text, history, progress, context=model_context, inbox=inbox,
                    recall=recall, system_context=f"{voice}\n{guidance}",
                )
                result = await user.engine.run(turn, executor)
            if not isinstance(result, AgentResult) or not result.message.strip():
                raise AgentError("INVALID_RESPONSE")
            # Admission and completion run on one event loop. From the engine's
            # final version check through history commit and JobManager._finish
            # the production chat handler must not yield.
            if inbox is not None and not (result.input_version == inbox.applied == inbox.version):
                raise AgentError("INVALID_RESPONSE")
            execution = ChatExecution(execution_id, user.user_id, request.session_id, user.agent_id,
                                      result, executor.executions(), mood=mood)
            if self._result_processor:
                execution = self._result_processor(execution)
            exchange = turn.user_messages(result.input_version)
            exchange.append({"role": "assistant", "content": execution.result.message})
            turns.append(exchange)
            if self._memory is not None:
                dialogue = _archive_dialogue(exchange, execution.tool_executions)
                user.unarchived.setdefault(request.session_id, []).append((execution_id, dialogue))
            while (len(turns) > self._limits.max_history_turns or
                   sum(len(m["content"]) for turn in turns for m in turn) > self._limits.max_history_chars):
                turns.pop(0)
            return execution
        except AgentError as exc:
            public_codes = {"INVALID_RESPONSE", "PROVIDER_ERROR", "STEP_LIMIT",
                            "TOOL_EXECUTION_FAILED"}
            code = exc.code if exc.code in public_codes else "AGENT_FAILED"
            raise ChatError(code) from None
        finally:
            user.running = False
            user.last_activity = time.monotonic()

    # Receive-only events share the logical user identity with chat.
    async def accept(self, event):
        from app.models import EventReceipt
        async with self._lock:
            user, created = self._get_or_create(event.user_id)
            if event.event_id not in user.event_ids and len(user.event_ids) >= self._limits.max_inbox:
                raise ChatError("CAPACITY")
            accepted = user.enqueue(event)
            user.mark_active()
            return EventReceipt(event_id=event.event_id, user_id=event.user_id,
                                agent_id=user.agent_id, agent_created=created,
                                duplicate=not accepted, pending_events=len(user.inbox))

    async def get_status(self, user_id: int):
        async with self._lock:
            user = self._agents.get(user_id)
            return None if user is None else user.status()

    async def get_agent(self, user_id: int) -> UserSession | None:
        async with self._lock:
            return self._agents.get(user_id)

    def _idle(self, user: UserSession) -> bool:
        # Receive-only events can live indefinitely. They pin their inbox, not archived chat history.
        can_release = not user.inbox or (self._memory is not None and user.engine is not None)
        return (can_release and not user.running and not self._has_pending(user.user_id)
                and time.monotonic() - user.last_activity >= self._limits.idle_seconds)

    async def _archive_idle(self, user: UserSession) -> bool:
        last_activity = user.last_activity

        def begin_write() -> bool:
            if user.last_activity != last_activity or not self._idle(user):
                return False
            # New chat can interrupt inference. Once a write starts it must acknowledge its prefix.
            user.summary_task = None
            return True

        if self._memory is not None:
            for room in list(user.unarchived):
                turns = user.unarchived[room]
                count = len(turns)
                archive_id = turns[-1][0]
                messages = [message for _, dialogue in turns for message in dialogue]
                snapshot = ConversationSnapshot(user.user_id, room, archive_id, messages)
                archive = asyncio.create_task(self._memory.remember(snapshot, begin_write=begin_write))
                user.summary_task = archive
                try:
                    saved = await asyncio.shield(archive)
                except asyncio.CancelledError:
                    if not asyncio.current_task().cancelling():
                        return False  # New activity cancelled inference.
                    if user.summary_task is not None:
                        archive.cancel()
                        await asyncio.gather(archive, return_exceptions=True)
                        raise
                    # The store owns an in-flight transaction. Acknowledge exactly its prefix before shutdown.
                    try:
                        saved = await archive
                    except Exception as exc:
                        log.warning("Idle chat archive failed during shutdown (%s)", type(exc).__name__)
                        raise asyncio.CancelledError from None
                finally:
                    user.summary_task = None
                if not saved:
                    return False
                # A new turn may have been appended while SQLite committed this prefix.
                del turns[:count]
                if not turns:
                    del user.unarchived[room]
                if asyncio.current_task().cancelling():
                    raise asyncio.CancelledError
                if user.last_activity != last_activity or not self._idle(user):
                    return False
        if self._on_idle is not None:
            await self._on_idle({"userId": user.user_id, "agentId": user.agent_id,
                                 "sessions": deepcopy(user.rooms)})
        return user.last_activity == last_activity and self._idle(user)

    async def cleanup_idle(self) -> int:
        removed = 0
        for user in list(self._agents.values()):
            if self._agents.get(user.user_id) is not user or user.archiving or not self._idle(user):
                continue
            user.archiving = True
            try:
                if not await self._archive_idle(user):
                    continue
            except Exception as exc:
                log.warning("Idle chat archive failed (%s); retaining dialogue for retry", type(exc).__name__)
                continue
            finally:
                user.archiving = False
            # No await between the final idle check and detaching this generation.
            engine, user.engine = user.engine, None
            if user.inbox:
                user.rooms.clear()
            else:
                user.retiring = True
                del self._agents[user.user_id]
                removed += 1
            await self._stop_engine(engine)
        return removed

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(self._limits.cleanup_interval_seconds)
            await self.cleanup_idle()

    async def _stop_engine(self, engine: Agent | None) -> None:
        if engine is not None:
            try:
                await engine.aclose()
            except Exception:
                log.warning("Agent close failed")

    async def aclose(self) -> None:
        async with self._lock:
            if self._closing:
                return
            self._closing = True
        if self._sweeper is not None:
            self._sweeper.cancel()
            await asyncio.gather(self._sweeper, return_exceptions=True)
        await asyncio.gather(*(self._stop_engine(u.engine) for u in list(self._agents.values())))
        self._agents.clear()
