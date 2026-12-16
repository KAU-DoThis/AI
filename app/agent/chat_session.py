"""Host-owned user identity, session histories, and receive-only event inbox."""
from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from collections import deque
from typing import Any
from uuid import uuid4
from app.modules.agent.contracts import Agent, AgentResult
from app.modules.agent.tools import ToolExecution
from app.schemas.coach_chat import MoodType

@dataclass(frozen=True)
class ChatExecution:
    request_id: str
    user_id: int
    session_id: str
    agent_id: str
    result: AgentResult
    tool_executions: tuple[ToolExecution, ...] = ()
    mood: MoodType = "neutral"

@dataclass
class UserSession:
    user_id: int
    agent_id: str = field(default_factory=lambda: str(uuid4()))
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    inbox: deque[Any] = field(default_factory=deque)
    event_ids: set[str] = field(default_factory=set)
    rooms: dict[str, list[list[dict[str, Any]]]] = field(default_factory=dict)
    # An omitted/cancelled exchange must not make an older question adjacent again.
    context_gaps: set[str] = field(default_factory=set)
    # One turn, scoped to the room and kept out of dialogue and memory archives.
    previous_web_sources: dict[str, list[dict]] = field(default_factory=dict)
    # Completed dialogue since the last idle archive, independent of the model history window.
    unarchived: dict[str, list[tuple[str, list[dict[str, str]]]]] = field(default_factory=dict)
    engine: Agent | None = None
    running: bool = False
    archiving: bool = False
    summary_task: asyncio.Task[bool] | None = None
    memory_generation: int = 0
    retiring: bool = False
    last_activity: float = field(default_factory=time.monotonic)

    def mark_active(self) -> None:
        self.last_activity = time.monotonic()
        if self.summary_task is not None:
            self.summary_task.cancel()

    def enqueue(self, event: Any) -> bool:
        if event.event_id in self.event_ids:
            return False
        self.event_ids.add(event.event_id)
        self.inbox.append(event)
        return True

    def drain_inbox(self) -> list[Any]:
        events = list(self.inbox)
        self.inbox.clear()
        return events

    def status(self):
        from app.models import AgentStatus
        return AgentStatus(user_id=self.user_id, agent_id=self.agent_id,
                           created_at=self.created_at.isoformat(),
                           pending_events=len(self.inbox),
                           status="busy" if self.running else ("idle" if self.engine else "idle_stub"))
