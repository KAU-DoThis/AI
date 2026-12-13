"""A small bounded LLM/tool loop. Conversation ownership stays with the manager."""
from __future__ import annotations
import json
from copy import deepcopy
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar
from .contracts import AgentError, AgentInput, AgentResult, InputChanged, ModelReply, ToolCall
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
                       *, allowed_tools: set[str] | None = None, instructions: str = "",
                       input_version: int | None = None) -> AgentResult:
        """A planned step yields to its planner when its input or tool scope changes."""
        version = request.input_version if input_version is None else input_version
        turn = request.user_messages(version)
        system = "\n".join(filter(None, (self._system_prompt, request.system_context, instructions)))
        messages = [{"role": "system", "content": system},
                    *deepcopy(request.history), *request.model_messages(version)]
        first_user_index = 1 + len(request.history)
        recalled_version = None

        def sync_inputs() -> bool:
            nonlocal version
            latest = request.input_version
            if version == latest:
                return False
            if input_version is not None:
                raise InputChanged([m for m in turn if m.get("tool_calls") or m["role"] == "tool"])
            new = [{"role": "user", "content": item.text} for item in request.inbox.messages[version:latest]]
            messages.extend(new)
            turn.extend(new)
            version = latest
            return True

        used: list[str] = []
        count = 0
        seen_ids: set[str] = set()
        schemas = [tool for tool in tools.schemas() if allowed_tools is None or tool["name"] in allowed_tools]
        for _ in range(self._max_steps):
            sync_inputs()
            while request.recall is not None and recalled_version != version and budget.models > 0:
                model_request = await request.with_recalled_memories(version)
                if sync_inputs():
                    continue
                messages[first_user_index]["content"] = model_request.model_content()
                recalled_version = version
            if request.inbox is not None and budget.models > 0:
                request.inbox.mark_applied(version)
            try:
                reply = await budget.call(request.progress, self._model, deepcopy(messages), deepcopy(schemas))
            except Exception:
                if sync_inputs():
                    continue
                raise
            if sync_inputs():
                continue
            if not isinstance(reply, ModelReply) or not isinstance(reply.tool_calls, list):
                raise AgentError("INVALID_RESPONSE")
            if reply.content is not None and not isinstance(reply.content, str):
                raise AgentError("INVALID_RESPONSE")
            if len(reply.content or "") > MAX_REPLY_CHARS:
                raise AgentError("INVALID_RESPONSE")
            if reply.tool_calls:
                if reply.finish_reason not in {None, "stop", "tool_calls"}:
                    raise AgentError("INVALID_RESPONSE")
                if len(reply.tool_calls) > min(budget.tools, self._max_tool_calls - count):
                    raise AgentError("STEP_LIMIT")
                batch_ids: set[str] = set()
                for call in reply.tool_calls:
                    if (not isinstance(call, ToolCall) or not isinstance(call.id, str)
                            or not call.id or call.id in seen_ids or call.id in batch_ids
                            or not isinstance(call.name, str) or not isinstance(call.arguments, dict)
                            or (allowed_tools is not None and call.name not in allowed_tools)):
                        raise AgentError("INVALID_RESPONSE")
                    batch_ids.add(call.id)
                completed_calls = []
                outputs = []
                for call in reply.tool_calls:
                    if version != request.input_version:
                        break
                    budget.tools -= 1
                    count += 1
                    seen_ids.add(call.id)
                    if request.progress:
                        request.progress.tool(call.name, "running")
                    output = await tools.execute(call.name, call.arguments,
                                                 input_version=version, call_id=call.id)
                    if request.progress:
                        request.progress.tool(call.name, "completed" if output["ok"] else "failed")
                    completed_calls.append({"id": call.id, "name": call.name, "arguments": call.arguments})
                    outputs.append({"role": "tool", "tool_call_id": call.id,
                                    "content": json.dumps(output, ensure_ascii=False)})
                    if output["ok"] and call.name not in used:
                        used.append(call.name)
                # Publish only calls that ran. A later user message can then follow the
                # last tool result without leaving a dangling tool_call_id in the wire history.
                if completed_calls:
                    batch = [{"role": "assistant", "content": reply.content,
                              "tool_calls": completed_calls}, *outputs]
                    messages.extend(batch)
                    turn.extend(batch)
                sync_inputs()
                continue
            if reply.finish_reason not in {None, "stop"} or not (reply.content or "").strip():
                raise AgentError("INVALID_RESPONSE")
            text = reply.content.strip()
            turn.append({"role": "assistant", "content": text})
            return AgentResult(text, turn, used, input_version=version)
        raise AgentError("STEP_LIMIT")

    async def aclose(self) -> None:
        pass  # The injected function owns no per-agent resources.
