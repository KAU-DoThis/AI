"""Replaceable agent contract. No FastAPI, database or Fintris dependency."""
from __future__ import annotations
import json
from dataclasses import dataclass, field, replace
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol, TYPE_CHECKING
if TYPE_CHECKING:
    from .tools import ToolExecutor

from .progress import ProgressReporter

Message = dict[str, Any]

@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

@dataclass(frozen=True)
class ModelReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None


class UserInput(Protocol):
    @property
    def text(self) -> str: ...


class InputInbox(Protocol):
    @property
    def version(self) -> int: ...
    @property
    def applied(self) -> int: ...
    @property
    def messages(self) -> Sequence[UserInput]: ...
    def mark_applied(self, version: int) -> None: ...


class InputChanged(Exception):
    """Return control to the planner with complete, already executed tool rounds."""
    def __init__(self, tool_messages: list[Message]):
        super().__init__("New user input")
        self.tool_messages = tool_messages

@dataclass(frozen=True)
class AgentInput:
    message: str
    history: list[Message] = field(default_factory=list)
    progress: ProgressReporter | None = None
    context: dict[str, Any] = field(default_factory=dict)
    inbox: InputInbox | None = None
    recall: Callable[[str], Awaitable[list[str]]] | None = None
    system_context: str = ""  # Host instructions, separate from user data and history.

    @property
    def input_version(self) -> int:
        return self.inbox.version if self.inbox is not None else 0

    def user_messages(self, version: int | None = None) -> list[Message]:
        messages = [{"role": "user", "content": self.message}]
        if self.inbox is not None:
            messages.extend({"role": "user", "content": item.text}
                            for item in self.inbox.messages[1:version])
        return messages

    def model_messages(self, version: int | None = None) -> list[Message]:
        messages = self.user_messages(version)
        messages[0]["content"] = self.model_content()
        return messages

    def model_content(self) -> str:
        if not self.context:
            return self.message
        return json.dumps({"request": self.message, "context": self.context}, ensure_ascii=False)

    async def with_recalled_memories(self, version: int) -> AgentInput:
        """Look up background for the latest actual user message in this input version."""
        if self.recall is None:
            return self
        query = self.inbox.messages[version - 1].text if self.inbox is not None and version else self.message
        hits = await self.recall(query)
        if not hits:
            return self
        return replace(self, context={**self.context, "recalledMemories": hits})

@dataclass(frozen=True)
class AgentResult:
    message: str
    # A complete new turn, including tool calls/results, NOT the entire history.
    messages: list[Message]
    tools_used: list[str] = field(default_factory=list)
    # Conditional operations omitted after their last execution in this run.
    omitted_tools: tuple[str, ...] = ()
    input_version: int = 0
    # Failed or missing requirements in the final plan, excluding repaired attempts.
    unverified_tools: tuple[str, ...] = ()

class Agent(Protocol):
    async def run(self, request: AgentInput, tools: ToolExecutor) -> AgentResult: ...
    async def aclose(self) -> None: ...

class AgentError(Exception):
    """Only a public category; never put SDK responses or secrets in API errors."""
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
