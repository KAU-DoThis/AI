"""Generic tools with request-scoped execution receipts; no financial concepts."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable

from .contracts import AgentError, ToolCall
from .memory_contract import TurnReferences


@dataclass(frozen=True)
class ToolContext:
    user_id: int
    session_id: str
    request_id: str
    snapshot: dict[str, Any]


class InvalidToolArguments(ValueError):
    pass


class ToolRejected(Exception):
    """A safe, deliberately public code, never an exception/SDK error string."""
    def __init__(self, code: str):
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code):
            raise ValueError("Invalid public tool error code")
        self.code = code
        super().__init__(code)


class ToolNotApplicable(ToolRejected):
    """A disallowed operation, not a failed prerequisite or a source of evidence."""


@dataclass(frozen=True)
class ToolScope:
    """Host-only context for a tool's preflight check. Never sent to the worker."""
    user_inputs: tuple[str, ...] = ()
    succeeded: frozenset[str] = frozenset()
    verified: frozenset[str] = frozenset()
    batch: frozenset[str] = frozenset()
    input_version: int = 0
    answered_questions: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    validate: Callable[[dict[str, Any]], dict[str, Any]]
    handler: Callable[[dict[str, Any], ToolContext], Awaitable[Any]]
    reusable_across_inputs: bool | Callable[[Any], bool] = True
    check: Callable[[dict, ToolScope], None] | None = None
    interaction: bool = False  # Registered by the host, never part of a worker schema.
    defer_until_answer: frozenset[str] = frozenset()

    def can_reuse(self, output: dict[str, Any]) -> bool:
        if not output["ok"]:
            return False
        policy = self.reusable_across_inputs
        return policy(output["data"]) if callable(policy) else policy


@dataclass(frozen=True)
class ToolExecution:
    """A receipt created by the executor, never reconstructed from LLM prose."""
    name: str
    output: dict[str, Any]
    rejected: bool = False  # A deliberate outcome reported by the registered tool.
    arguments: dict[str, Any] = field(default_factory=dict)
    input_version: int = 0
    call_id: str | None = None
    reusable_across_inputs: bool = True
    not_applicable: bool = False


class ToolRegistry:
    def __init__(self, tools: list[Tool]):
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", tool.name):
                raise ValueError("Invalid tool name")
            if tool.name in self._tools:
                raise ValueError("Duplicate tool name")
            self._tools[tool.name] = tool
        self.interactions = frozenset(t.name for t in self._tools.values() if t.interaction)
        self.names = frozenset(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return deepcopy([
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in self._tools.values()
        ])

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)


class ToolExecutor:
    def __init__(self, registry: ToolRegistry, context: ToolContext,
                 max_result_chars: int = 32000):
        if max_result_chars < 1:
            raise ValueError("max_result_chars must be positive")
        self._registry = registry
        self._context = deepcopy(context)
        self._max_result_chars = max_result_chars
        self._executions: list[ToolExecution] = []
        self._plan_version: int | None = None
        self._scope = ToolScope()
        self.references = TurnReferences()

    def set_plan_scope(self, version: int, user_inputs: tuple[str, ...]) -> None:
        self._plan_version = version
        self._scope = ToolScope(user_inputs=user_inputs)

    def schemas(self) -> list[dict[str, Any]]:
        return self._registry.schemas()

    @property
    def interactions(self) -> frozenset[str]:
        return self._registry.interactions

    def step_permissions(self) -> frozenset[str]:
        """This request's service registry is the authority for all ordinary steps."""
        return self._registry.names

    def _tool_scope(self, version: int, batch: frozenset[str]) -> ToolScope:
        scope = self._scope if version == self._plan_version else ToolScope()
        succeeded = frozenset(r.name for r in self._executions if r.input_version == version and r.output["ok"])
        latest = {r.name: r for r in self._executions if r.input_version == version or r.reusable_across_inputs}
        verified = frozenset(name for name, r in latest.items() if r.output["ok"])
        questions = frozenset(r.output["data"]["questionId"] for r in self._executions
                              if r.name == "ask_user" and r.name in self.interactions and r.input_version <= version
                              and r.reusable_across_inputs and r.output["ok"]
                              and isinstance(r.output["data"], dict)
                              and isinstance(r.output["data"].get("answer"), str)
                              and isinstance(r.output["data"].get("questionId"), str)
                              and "interruptedBy" not in r.output["data"])
        return replace(scope, succeeded=succeeded, verified=verified, batch=batch,
                       input_version=version, answered_questions=questions)

    def memory_schema(self, planner_context=None) -> dict | None:
        tool = self._registry.get("save_memory")
        if not tool:
            return None
        scope = self._tool_scope(self.references.version or 0, frozenset())
        return self.references.describe(tool.parameters, planner_context=planner_context,
                                        answers=scope.answered_questions)

    def planner_memory(self, version: int, planned: list[dict]) -> tuple[tuple[dict, ...], bool]:
        """Only answers already available at planning time can support these actions."""
        tool = self._registry.get("save_memory")
        if tool is None or not planned:
            return (), False
        actions = []
        rejected = False
        scope = self._tool_scope(version, frozenset())
        for proposal in planned:
            try:
                action = tool.validate(self.references.resolve(proposal, version, planner=True))
                if tool.check:
                    tool.check(action, scope)
            except (ToolRejected, ValueError, TypeError):
                rejected = True
            else:
                actions.append(action)
        return tuple(actions), rejected

    def memory_candidates(self, version: int) -> tuple[tuple[dict, ...], bool]:
        tool = self._registry.get("save_memory")
        if tool is None:
            return (), False
        actions = []
        rejected = False
        # Old receipts remain in the audit trail, never in the final proposal set.
        for receipt in self._executions:
            if receipt.name != tool.name or receipt.input_version != version:
                continue
            if receipt.output["ok"]:
                actions.append(tool.validate(self.references.resolve(receipt.arguments, version)))
            else:
                rejected = True
        return tuple(actions), rejected

    def deferred_tools(self, calls: list[ToolCall], version: int, batch: frozenset[str]) -> set[str]:
        """Arguments emitted alongside a question cannot incorporate its answer."""
        deferred = set()
        for call in calls:
            tool = self._registry.get(call.name)
            if not tool or not tool.interaction or batch.isdisjoint(tool.defer_until_answer):
                continue
            # Check before either sibling runs, regardless of the model's call order.
            # The real call still gets checked with the latest successes and recorded.
            try:
                if tool.check:
                    tool.check(tool.validate(deepcopy(call.arguments)), self._tool_scope(version, batch))
            except ToolNotApplicable:
                continue  # A prohibited confirmation must not suppress a valid sibling.
            except (ToolRejected, ValueError, TypeError):
                pass  # An invalid request for input cannot establish a required condition.
            deferred.update(tool.defer_until_answer)
        return deferred

    def executions(self, since: int = 0) -> tuple[ToolExecution, ...]:
        """Return isolated receipts for THIS turn only; callers cannot edit them."""
        return tuple(deepcopy(self._executions[since:]))

    def answers(self) -> list:
        """Keep all explicit answers in order, excluding interrupted or refused calls."""
        return [deepcopy(r.output["data"]) for r in self._executions
                if r.name in self.interactions and r.reusable_across_inputs and r.output["ok"]]

    def interrupted_question(self, version: int) -> dict | None:
        for r in reversed(self._executions):
            if r.input_version == version and r.name in self.interactions and r.output["ok"]:
                data = r.output["data"]
                if isinstance(data, dict) and "interruptedBy" in data:
                    return deepcopy(data)
        return None

    async def execute(self, name: str, arguments: dict[str, Any], *,
                      input_version: int = 0, call_id: str | None = None,
                      batch_tools: frozenset[str] = frozenset(),
                      allowed_tools: frozenset[str] | None = None) -> dict[str, Any]:
        # Recheck the same immutable grant used to advertise and preflight the batch.
        if self._plan_version is not None and (allowed_tools is None or input_version != self._plan_version):
            raise AgentError("INVALID_RESPONSE")
        if allowed_tools is not None and (name not in allowed_tools or not allowed_tools <= self.step_permissions()):
            raise AgentError("INVALID_RESPONSE")
        rejected = False
        not_applicable = False
        try:
            output = await self._execute(name, arguments, input_version, batch_tools)
        except ToolRejected as exc:
            rejected = True
            not_applicable = isinstance(exc, ToolNotApplicable)
            output = {"ok": False, "error": exc.code}
        except Exception:
            # asyncio cancellation is a BaseException and must propagate.
            output = {"ok": False, "error": "TOOL_FAILED"}
        # Keep an isolated copy before the agent sees or mutates the return value.
        tool = self._registry.get(name) if isinstance(name, str) else None
        self._executions.append(ToolExecution(
            name, deepcopy(output), rejected, deepcopy(arguments), input_version, call_id,
            reusable_across_inputs=bool(tool and tool.can_reuse(output)),
            not_applicable=not_applicable,
        ))
        return output

    async def _execute(self, name: str, arguments: dict[str, Any], version: int,
                       batch: frozenset[str]) -> dict[str, Any]:
        if not isinstance(name, str):
            return {"ok": False, "error": "TOOL_NOT_FOUND"}
        tool = self._registry.get(name)
        if tool is None:
            return {"ok": False, "error": "TOOL_NOT_FOUND"}
        if not isinstance(arguments, dict):
            return {"ok": False, "error": "INVALID_ARGUMENTS"}
        try:
            raw = self.references.resolve(arguments, version) if name == "save_memory" else deepcopy(arguments)
            validated = tool.validate(raw)
        except (ValueError, TypeError):
            return {"ok": False, "error": "INVALID_ARGUMENTS"}
        if tool.check:
            tool.check(validated, self._tool_scope(version, batch))
        # Identity is host-owned; changes to the copied context do not persist.
        result = await tool.handler(validated, deepcopy(self._context))
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(encoded) > self._max_result_chars:
            return {"ok": False, "error": "TOOL_RESULT_TOO_LARGE"}
        return {"ok": True, "data": json.loads(encoded)}
