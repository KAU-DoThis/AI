"""One logical user agent per process. The manager knows only the Agent protocol."""
from __future__ import annotations
import asyncio
import json
import logging
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from uuid import uuid4
from app.core.errors import ServiceError
from app.agent.chat_session import ChatExecution, UserSession
from app.modules.agent.contracts import Agent, AgentError, AgentInput, AgentResult
from app.modules.agent.tools import ToolContext, ToolExecutor, ToolRegistry
from app.schemas.coach_chat import CoachChatRequest

log = logging.getLogger(__name__)

class ChatError(ServiceError):
    pass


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
                 result_processor: Callable[[ChatExecution], ChatExecution] | None = None):
        self._factory = agent_factory
        self._tools = tools if tools is not None else ToolRegistry([])
        self._limits = limits or ManagerLimits()
        self._on_idle = on_idle
        self._has_pending = has_pending or (lambda _: False)
        self._result_processor = result_processor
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

    async def chat(self, request: CoachChatRequest, *, job_id=None, progress=None) -> ChatExecution:
        if self._factory is None:
            raise ChatError("NOT_CONFIGURED")
        user, _ = self._get_or_create(request.user_id)
        # Runtime registers chat as user-serialized. No detached worker or second job queue.
        if user.running:
            raise ChatError("CAPACITY")
        if request.session_id not in user.rooms and len(user.rooms) >= self._limits.max_sessions_per_user:
            raise ChatError("CAPACITY")
        user.running = True
        try:
            if user.engine is None:
                user.engine = self._factory()
            turns = user.rooms.setdefault(request.session_id, [])
            history = [deepcopy(m) for turn in turns for m in turn
                       if m["role"] in {"user", "assistant"} and not m.get("tool_calls")]
            execution_id = job_id or uuid4().hex
            context = ToolContext(user.user_id, request.session_id, execution_id, request.snapshot())
            executor = ToolExecutor(self._tools, context)
            result = await user.engine.run(AgentInput(request.text, history, progress), executor)
            if not isinstance(result, AgentResult) or not result.message.strip():
                raise AgentError("INVALID_RESPONSE")
            execution = ChatExecution(execution_id, user.user_id, request.session_id, user.agent_id,
                                      result, executor.executions())
            if self._result_processor:
                execution = self._result_processor(execution)
            # Store only the exchange the user saw, including the verified proposal wording.
            turns.append([{"role": "user", "content": request.text},
                          {"role": "assistant", "content": execution.result.message}])
            while (len(turns) > self._limits.max_history_turns or
                   (turns and len(json.dumps(turns, ensure_ascii=False)) > self._limits.max_history_chars)):
                turns.pop(0)
            return execution
        except AgentError as exc:
            public_codes = {"INVALID_RESPONSE", "PROVIDER_ERROR", "STEP_LIMIT",
                            "STEP_EVIDENCE_MISSING", "TOOL_EXECUTION_FAILED"}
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
            user.last_activity = time.monotonic()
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

    async def cleanup_idle(self) -> int:
        now = time.monotonic()
        async with self._lock:
            stale = [u for u in self._agents.values()
                     if not u.retiring and not u.running and not u.inbox and not self._has_pending(u.user_id)
                     and now - u.last_activity >= self._limits.idle_seconds]
            for user in stale:
                user.retiring = True
        removed = 0
        for user in stale:
            try:
                if self._on_idle is not None:
                    await self._on_idle({"userId": user.user_id, "agentId": user.agent_id,
                                         "sessions": deepcopy(user.rooms)})
            except Exception:
                # Never discard history after a configured persistence hook fails.
                user.retiring = False
                user.last_activity = time.monotonic()
                log.warning("Agent archive hook failed; retaining in-memory state")
                continue
            await self._stop_user(user)
            async with self._lock:
                if self._agents.get(user.user_id) is user:
                    del self._agents[user.user_id]
                    removed += 1
        return removed

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(self._limits.cleanup_interval_seconds)
            await self.cleanup_idle()

    async def _stop_user(self, user: UserSession) -> None:
        if user.engine is not None:
            try:
                await user.engine.aclose()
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
        await asyncio.gather(*(self._stop_user(u) for u in list(self._agents.values())))
        self._agents.clear()
