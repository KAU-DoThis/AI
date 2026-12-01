"""A small bounded LLM/tool loop. Conversation ownership stays with the manager."""
from __future__ import annotations
import json
from copy import deepcopy
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar
from .contracts import AgentError, AgentInput, AgentResult, ModelReply, ToolCall
from .progress import ProgressReporter
from .tools import ToolExecutor

_Reply = TypeVar("_Reply")
MAX_REPLY_CHARS = 16000


@dataclass
class CallBudget:
    """Remaining allowances in one run, including the initial planning call."""
    models: int
    tools: int

    async def call(self, progress: ProgressReporter | None, model: Callable[..., Awaitable[_Reply]],
                   *args) -> _Reply:
        if self.models <= 0:
            raise AgentError("STEP_LIMIT")
        self.models -= 1
        if progress:
            progress.model("request")
        try:
            reply = await model(*args)
        except Exception:
            if progress:
                progress.model("failed")
            raise
        if progress:
            progress.model("response")
        return reply

    def reserve_tools(self, count: int) -> None:
        if count > self.tools:
            raise AgentError("STEP_LIMIT")
        self.tools -= count


class SimpleAgent:
    def __init__(self, model: Callable[..., Awaitable[ModelReply]], system_prompt: str, max_steps: int = 6,
                 max_tool_calls: int = 12):
        if max_steps < 1 or max_tool_calls < 1:
            raise ValueError("Agent limits must be positive")
        self._model = model
        self._system_prompt = system_prompt
        self._max_steps = max_steps
        self._max_tool_calls = max_tool_calls

    async def run(self, request: AgentInput, tools: ToolExecutor) -> AgentResult:
        return await self.run_loop(request, tools, CallBudget(self._max_steps, self._max_tool_calls))

    async def run_loop(self, request: AgentInput, tools: ToolExecutor, budget: CallBudget,
                       *, allowed_tools: set[str] | None = None, instructions: str = "") -> AgentResult:
        """Run a single conversation with a caller-owned budget and tool scope."""
        turn = [{"role": "user", "content": request.message}]
        system = "\n".join(filter(None, (self._system_prompt, instructions)))
        messages = [{"role": "system", "content": system},
                    *deepcopy(request.history), *deepcopy(turn)]
        used: list[str] = []
        count = 0
        seen_ids: set[str] = set()
        schemas = [tool for tool in tools.schemas() if allowed_tools is None or tool["name"] in allowed_tools]
        for _ in range(self._max_steps):
            reply = await budget.call(request.progress, self._model, deepcopy(messages), deepcopy(schemas))
            if not isinstance(reply, ModelReply) or not isinstance(reply.tool_calls, list):
                raise AgentError("INVALID_RESPONSE")
            if reply.content is not None and not isinstance(reply.content, str):
                raise AgentError("INVALID_RESPONSE")
            if len(reply.content or "") > MAX_REPLY_CHARS:
                raise AgentError("INVALID_RESPONSE")
            if reply.tool_calls:
                if reply.finish_reason not in {None, "stop", "tool_calls"}:
                    raise AgentError("INVALID_RESPONSE")
                count += len(reply.tool_calls)
                if count > self._max_tool_calls:
                    raise AgentError("STEP_LIMIT")
                budget.reserve_tools(len(reply.tool_calls))
                for call in reply.tool_calls:
                    if (not isinstance(call, ToolCall) or not isinstance(call.id, str)
                            or not call.id or call.id in seen_ids
                            or not isinstance(call.name, str) or not isinstance(call.arguments, dict)
                            or (allowed_tools is not None and call.name not in allowed_tools)):
                        raise AgentError("INVALID_RESPONSE")
                    seen_ids.add(call.id)
                assistant = {"role": "assistant", "content": reply.content,
                             "tool_calls": [{"id": c.id, "name": c.name,
                                             "arguments": c.arguments} for c in reply.tool_calls]}
                messages.append(deepcopy(assistant))
                turn.append(deepcopy(assistant))
                for call in reply.tool_calls:
                    if request.progress:
                        request.progress.tool(call.name, "running")
                    output = await tools.execute(call.name, call.arguments)
                    if request.progress:
                        request.progress.tool(call.name, "completed" if output["ok"] else "failed")
                    tool_message = {"role": "tool", "tool_call_id": call.id,
                                    "content": json.dumps(output, ensure_ascii=False)}
                    messages.append(tool_message)
                    turn.append(deepcopy(tool_message))
                    if output["ok"] and call.name not in used:
                        used.append(call.name)
                continue
            if reply.finish_reason not in {None, "stop"} or not (reply.content or "").strip():
                raise AgentError("INVALID_RESPONSE")
            text = reply.content.strip()
            turn.append({"role": "assistant", "content": text})
            return AgentResult(text, turn, used)
        raise AgentError("STEP_LIMIT")

    async def aclose(self) -> None:
        pass  # The injected function owns no per-agent resources.
