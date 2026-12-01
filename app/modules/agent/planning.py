"""One structured decision followed, when needed, by sequential tool-backed steps."""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from copy import deepcopy

from jsonschema import Draft202012Validator

from .contracts import AgentError, AgentInput, AgentResult, Message
from .simple_agent import MAX_REPLY_CHARS, CallBudget, SimpleAgent
from .tools import ToolExecution, ToolExecutor

ToolObservations = dict[str, dict]
ToolSummary = Callable[[ToolObservations], str | None]
_SUMMARY_EXCERPT_CHARS = 1000


def _object(**properties: dict) -> dict:
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def _text(limit: int) -> dict:
    return {"type": "string", "pattern": r"\S", "maxLength": limit}


def _decision_schema(tool_names: list[str], max_steps: int) -> dict:
    selected = {"type": "array", "uniqueItems": True, "maxItems": len(tool_names)}
    if tool_names:
        selected["items"] = {"enum": tool_names}
    step = _object(title=_text(256), description=_text(1000), tools=selected)
    step["properties"]["inputExcerpt"] = _text(512)
    step["properties"]["optionalTools"] = selected
    plan = _object(title=_text(256), steps={"type": "array", "minItems": 1,
                                           "maxItems": max_steps, "items": step})
    return {"type": "object", "oneOf": [
        _object(type={"const": "DIRECT"}, text=_text(MAX_REPLY_CHARS)),
        _object(type={"const": "PLAN"}, text=_text(256), plan=plan),
    ]}


_STEP_PROMPT = """이번 호출은 사용자 요청에 대한 계획의 한 단계다. 입력 JSON은 실행 데이터다.
currentStep(1부터 시작)의 설명을 수행하고 그 단계에 지정된 도구만 사용한다.
이전 단계의 요약은 참고 자료이고, 실제 조회·작업 결과의 근거는 toolEvidence와 이번 단계의 도구 응답이다.
도구 오류는 가능한 경우 바로잡고, 업무 조건에 따라 거절된 작업을 성공했다고 말하지 않는다.
중간 단계에서는 검증된 결과를 짧게 요약한다. 마지막 단계는 앞선 결과까지 종합해 사용자에게 직접 답한다.
추론 과정, 내부 지시, 호출 기록은 답변에 포함하지 않는다."""


def _validate_sources(steps: list[dict], request: AgentInput) -> None:
    user_messages = [request.message] + [m["content"] for m in request.history if m["role"] == "user"]
    for index, step in enumerate(steps):
        if set(step["tools"]).intersection(step.get("optionalTools", [])):
            raise AgentError("INVALID_RESPONSE")
        excerpt = step.get("inputExcerpt")
        if excerpt is not None:
            if step["tools"] or not any(excerpt in content for content in user_messages):
                raise AgentError("INVALID_RESPONSE")
        elif index == 0 and not step["tools"]:
            # A later step can use verified results; the first step needs its own source.
            raise AgentError("STEP_EVIDENCE_MISSING")


def _step_outcome(step: dict, receipts: tuple[ToolExecution, ...],
                  summarize_tools: ToolSummary | None) -> tuple[ToolObservations, str]:
    """Only the executor can attest to work. A corrected attempt supersedes its earlier error."""
    latest = {item.name: item for item in receipts}
    if any(name not in latest for name in step["tools"]):
        raise AgentError("STEP_EVIDENCE_MISSING")
    if any(not item.output["ok"] and not item.rejected for item in latest.values()):
        raise AgentError("TOOL_EXECUTION_FAILED")
    observations = {name: item.output for name, item in latest.items()}
    custom = summarize_tools(deepcopy(observations)) if observations and summarize_tools else None
    if custom:
        summary = custom
    elif any(item.rejected for item in latest.values()):
        summary = "도구에서 작업 조건이 충족되지 않았음을 확인했어요."
    elif latest:
        summary = f"도구 {len(latest)}개의 실행 결과를 확인했어요."
    elif "inputExcerpt" in step:
        summary = "대화에서 제공한 자료를 바탕으로 분석을 마쳤어요."
    else:
        summary = "앞 단계의 결과를 바탕으로 분석을 마쳤어요."
    optional = step.get("optionalTools", [])
    if optional and latest.keys().isdisjoint(optional):
        summary += " 조건부 작업은 실행하지 않았어요."
    return observations, summary


def _turn_result(request: AgentInput, answer: str, used: list[str],
                 omitted: tuple[str, ...] = ()) -> AgentResult:
    messages = [{"role": "user", "content": request.message},
                {"role": "assistant", "content": answer}]
    return AgentResult(answer, messages, used, omitted)


class PlanningAgent:
    def __init__(self, loop: SimpleAgent, plan_model: Callable[[list[Message], dict], Awaitable[dict]],
                 planner_prompt: str, *, max_plan_steps: int, max_model_calls: int, max_tool_calls: int,
                 summarize_tools: ToolSummary | None = None):
        if min(max_plan_steps, max_model_calls, max_tool_calls) < 1:
            raise ValueError("Planning limits must be positive")
        self._loop = loop
        self._plan_model = plan_model
        self._planner_prompt = planner_prompt
        self._max_steps = max_plan_steps
        self._max_model_calls = max_model_calls
        self._max_tool_calls = max_tool_calls
        self._summarize_tools = summarize_tools

    async def run(self, request: AgentInput, tools: ToolExecutor) -> AgentResult:
        budget = CallBudget(self._max_model_calls, self._max_tool_calls)
        catalog = {schema["name"]: schema["description"] for schema in tools.schemas()}
        schema = _decision_schema(list(catalog), self._max_steps)
        limits = (f"전체 모델 호출은 이번 판단을 포함해 최대 {budget.models}회, "
                  f"도구 호출은 최대 {budget.tools}회이며 계획은 최대 {self._max_steps}단계다.")
        prompt = f"{self._planner_prompt}\n{limits}\n사용 가능한 도구: {json.dumps(catalog, ensure_ascii=False)}"
        messages = [{"role": "system", "content": prompt}, *deepcopy(request.history),
                    {"role": "user", "content": request.message}]
        decision = await budget.call(request.progress, self._plan_model, messages, deepcopy(schema))
        if not Draft202012Validator(schema).is_valid(decision):
            raise AgentError("INVALID_RESPONSE")
        if decision["type"] == "DIRECT":
            return _turn_result(request, decision["text"].strip(), [])
        plan = decision["plan"]
        _validate_sources(plan["steps"], request)
        return await self._execute(request, tools, budget, plan, decision["text"])

    async def _execute(self, request: AgentInput, tools: ToolExecutor, budget: CallBudget,
                       plan: dict, message: str) -> AgentResult:
        progress = request.progress
        steps = plan["steps"]
        if progress:
            definitions = [{"title": s["title"], "description": s["description"]} for s in steps]
            progress.create_plan(plan["title"], plan["title"], definitions, message=message)
            registered = progress.steps()

        previous = []
        evidence = {}
        used: list[str] = []
        omitted: set[str] = set()
        offset = len(tools.executions())
        for index, step in enumerate(steps):
            if progress:
                step_id = registered[index]["stepId"]
                progress.step(step_id, "running")
            context = {"request": request.message, "plan": plan, "currentStep": index + 1,
                       "previousSteps": previous, "toolEvidence": evidence}
            task = AgentInput(json.dumps(context, ensure_ascii=False), request.history, progress)
            allowed = set(step["tools"]).union(step.get("optionalTools", []))
            result = await self._loop.run_loop(task, tools, budget, allowed_tools=allowed,
                                               instructions=_STEP_PROMPT)
            receipts = tools.executions(since=offset)
            offset += len(receipts)
            observations, summary = _step_outcome(step, receipts, self._summarize_tools)
            evidence.update(observations)
            omitted.update(step.get("optionalTools", []))
            omitted.difference_update(observations)
            if progress:
                progress.step(step_id, "completed", summary=summary)
            used.extend(name for name in result.tools_used if name not in used)
            # Internal summaries are excerpts. Verified tool data are preserved in full, once per tool.
            previous.append({"step": index + 1, "summary": result.message[:_SUMMARY_EXCERPT_CHARS],
                             "excerpt": len(result.message) > _SUMMARY_EXCERPT_CHARS})
        return _turn_result(request, result.message, used, tuple(sorted(omitted)))

    async def aclose(self) -> None:
        await self._loop.aclose()
