"""A small bounded LLM/tool loop. Conversation ownership stays with the manager."""
from __future__ import annotations
import json
from copy import deepcopy
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar
from .contracts import AgentError, AgentInput, AgentResult, InputChanged, ModelReply, ToolCall, trim_history
from .progress import ProgressReporter
from .tools import ToolExecutor

_Reply = TypeVar("_Reply")
MAX_REPLY_CHARS = 16000

MEMORY_GUIDANCE = """context.memory의 userProfile은 기본 정보, activePlans는 미완료 계획, relevantTopics와 relevantFacts는 주제와 사실이야.
회상할 때 주체까지 일치해야 해. 기록 속 친구·가족은 사용자와 다른 사람이야. 그 사람의 취향이나 경험은 사용자 본인에 대한 답의 근거가 될 수 없어.
종료·해결·대체한 사실이나 완료·취소된 계획을 현재 진행 중으로 단정하지 마. 시간 경과만으로 완료되지는 않아."""

_WRITES = """출처는 이번 사용자 발언이야. 짧은 답도 바로 앞 질문과 그 직전 사용자 발언으로 생략된 주어·관계·시점을 복원해. 답으로 새로 확인된 구체적인 값이 있으면 주제별로 제안해.
너 자신의 정보나 너에 대한 질문·지시는 빈 배열이야. 직전 네가 밝힌 취향 한 가지에 사용자가 '나도!'라고 명확히 동의하면 그 대상과 사용자 선호를 fact로 제안해.
일반 긍정은 직전 질문의 단일 사실만 확인해. 부정은 동의가 아니야. 정정은 사용자가 바로잡은 범위만 반영해. 질문이 여럿이거나 연결이 모호하면 보류해.
content만 읽어도 주체·대상·관계가 분명하도록 확인된 사실 하나를 온전한 문장으로 적어. 일부만 중단한 경우 중단한 대상만 적고, 다른 활동에 대한 해석은 생략해.
과거 대화만으로 다시 저장하지 마. 질문의 전제, 추천이나 추측, 가정·역할극, 명령, 도구 결과, 비밀값과 저장 거부 내용은 제외해. 일시적인 상태를 성향으로 확대하지 마.
본인의 이름(profile.name), 불러 달라는 호칭(profile.preferred_name), 직업·신분(profile.job)은 profile의 key와 value로 구분해.
취향·취미·경험·관계·거주지는 fact의 topic과 content로 나눠. 친구나 가족의 이름은 ‘사용자의 친구’처럼 관계를 명시한 fact로만 써. 타인만의 취향은 제외해.
미래 활동·일정·목표는 kind=plan으로 topic, 짧은 title, 구체적인 content를 써. 상대 날짜는 content에 유지하고 불확실한 날짜와 새 계획의 status는 생략해.
신규와 프로필은 upsert야. 명시적 삭제만 delete야."""

_CHANGES = """정정은 update와 새 content, 종료는 end, 해결은 resolve, 계획 연기는 update와 POSTPONED, 취소는 cancel, 완료는 complete야.
대상이 명확할 때만 바꾸고 수업 중단과 취미 중단을 구별해."""

_OPEN_WRITES = """일회성 사건과 일시적인 경험도 당시 시점과 주체를 보존해 각각 fact로 제안해. 나이는 발언 당시의 fact야.
직접 밝힌 집과 이사 전후 거주 지역은 거주 사실로 구분해. 잠시 머무는 곳은 거주지가 아니야."""

_BROAD_READS = """asOf는 한국 시간 기록일, recent는 최근 기록, retrieved는 검색 후보 표시야. 관련된 정보만 골라 써.
current=false는 이전 사건이나 닫힌 상태야. ENDED는 활동 중단, SUPERSEDED는 변경 전 사실, CANCELLED는 취소, COMPLETED는 완료야. 과거를 물으면 변경 전 기록도 확인해."""


def _remove_memory_rounds(messages: list[dict]) -> list[dict]:
    """A standalone follow-up may invalidate only some calls in a tool batch."""
    expired = set()
    kept = []
    for message in messages:
        if calls := message.get("tool_calls"):
            expired.update(c["id"] for c in calls if c["name"] in {"save_memory", "search_memory"})
            others = [c for c in calls if c["id"] not in expired]
            if not others:
                continue
            if len(others) != len(calls):
                message = {**message, "tool_calls": others, "content": None}
        if message.get("tool_call_id") not in expired:
            kept.append(message)
    return kept


class FinishWithEvidence(Exception):
    """Return control to the planner for one bounded, tool-free answer."""


_RECOVERY = """도구 실행이 일부 실패했어. 이미 성공한 결과를 살려서 요청을 계속 처리해.
허용된 도구 안에서 잘못된 인자를 바로잡거나 다른 방법을 선택해. 실패한 입력을 그대로 반복하거나 거절된 조건을 우회하지 마.
더 확인하기 어렵다면 지금 답할 수 있는 범위와 한계를 구분해서 말해. 실패를 성공으로 표현하지 마.
도구를 호출하지 않고 답하면 작업은 즉시 끝나. 기다려 달라고 하거나 나중에 다시 확인할 거라고 약속하지 마."""


@dataclass
class CallBudget:
    """Remaining allowances in one run, including the initial planning call."""
    models: int
    tools: int
    json_retried: bool = False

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
                 max_tool_calls: int = 12, *, open_memory: bool = False, broad_memory: bool = False):
        if max_steps < 1 or max_tool_calls < 1:
            raise ValueError("Agent limits must be positive")
        self.open_memory = open_memory
        self.broad_memory = broad_memory
        self.memory_guidance = MEMORY_GUIDANCE
        self.write_guidance = _WRITES + ("\n" + _OPEN_WRITES if open_memory else "")
        self.change_guidance = _CHANGES
        if broad_memory:
            self.memory_guidance += "\n" + _BROAD_READS
        self._model = model
        self._system_prompt = system_prompt
        self._max_steps = max_steps
        self._max_tool_calls = max_tool_calls

    async def run(self, request: AgentInput, tools: ToolExecutor) -> AgentResult:
        return await self.run_loop(request, tools, CallBudget(self._max_steps, self._max_tool_calls))

    async def run_loop(self, request: AgentInput, tools: ToolExecutor, budget: CallBudget,
                       *, allowed_tools: frozenset[str] | None = None, instructions: str = "",
                       input_version: int | None = None) -> AgentResult:
        """A planned step yields to its planner when its input or tool scope changes."""
        version = request.input_version if input_version is None else input_version
        turn = request.user_messages(version)
        system = "\n".join(filter(None, (self._system_prompt, request.system_context, instructions)))
        memory_enabled = "save_memory" in tools.step_permissions()
        if memory_enabled and (allowed_tools is None or "search_memory" in allowed_tools):
            system += "\n" + self.memory_guidance
            if allowed_tools is None or "save_memory" in allowed_tools:
                system += ("\n" + self.write_guidance + "\n" + self.change_guidance +
                           "\n추가 확인이 필요할 때만 search_memory를 써. 새로 확인된 정보만 save_memory로 제안해. "
                           "이미 제안한 후보를 반복하지 마. 후속 입력이 오면 유효한 후보만 다시 제안해.")
        messages = [{"role": "system", "content": system},
                    *deepcopy(request.history), *request.model_messages(version)]
        first_user_index = 1 + len(request.history)
        recalled_version = None
        model_request = request

        def sync_inputs() -> bool:
            nonlocal version
            latest = request.input_version
            if version == latest:
                return False
            if input_version is not None:
                raise InputChanged([m for m in turn if m.get("tool_calls") or m["role"] == "tool"])
            if memory_enabled:
                messages[first_user_index:] = _remove_memory_rounds(messages[first_user_index:])
                turn[:] = _remove_memory_rounds(turn)
            new = [{"role": "user", "content": item.text} for item in request.inbox.messages[version:latest]]
            messages.extend(new)
            turn.extend(new)
            version = latest
            return True

        used: list[str] = []
        count = 0
        failed_rounds = 0
        seen_ids: set[str] = set()
        schemas = [tool for tool in tools.schemas() if allowed_tools is None or tool["name"] in allowed_tools]
        for round_index in range(self._max_steps):
            sync_inputs()
            if input_version is not None and failed_rounds and (
                failed_rounds >= 2 or budget.tools == 0 or budget.models <= 1
                or round_index == self._max_steps - 1 or count >= self._max_tool_calls
            ):
                raise FinishWithEvidence
            while request.recall is not None and recalled_version != version and budget.models > 0:
                model_request = await request.with_recalled_memories(version)
                if sync_inputs():
                    continue
                messages[first_user_index]["content"] = model_request.model_content()
                recalled_version = version
            if request.inbox is not None and budget.models > 0:
                request.inbox.mark_applied(version)
            try:
                outgoing = deepcopy(messages)
                if memory_enabled:
                    tools.references.label(outgoing[first_user_index:], version,
                                           first_wrapped=input_version is not None or bool(model_request.context))
                    for schema in schemas:
                        if schema["name"] == "save_memory":
                            schema["parameters"] = tools.memory_schema()
                            outgoing[0]["content"] += "\n변경 대상의 id와 version을 targetId와 targetVersion에 넣어. 프로필은 key로 지정해."
                    trim_history(outgoing, len(request.history), schemas)
                if failed_rounds:
                    outgoing[0]["content"] += "\n" + _RECOVERY
                reply = await budget.call(request.progress, self._model, outgoing, deepcopy(schemas))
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
                failed = False
                batch_tools = frozenset(call.name for call in reply.tool_calls)
                deferred = tools.deferred_tools(reply.tool_calls, version, batch_tools)
                for call in reply.tool_calls:
                    if version != request.input_version:
                        break
                    if call.name in deferred:
                        continue  # Request fresh arguments after the answer. No receipt or credit.
                    budget.tools -= 1
                    count += 1
                    seen_ids.add(call.id)
                    if request.progress:
                        request.progress.tool(call.name, "running")
                    output = await tools.execute(call.name, call.arguments, batch_tools=batch_tools,
                                                 allowed_tools=allowed_tools,
                                                 input_version=version, call_id=call.id)
                    failed |= not output["ok"]
                    if request.progress:
                        request.progress.tool(call.name, "completed" if output["ok"] else "failed")
                    completed_calls.append({"id": call.id, "name": call.name, "arguments": call.arguments})
                    outputs.append({"role": "tool", "tool_call_id": call.id,
                                    "content": json.dumps(output, ensure_ascii=False)})
                    if output["ok"] and call.name not in used:
                        used.append(call.name)
                failed_rounds = failed_rounds + 1 if failed else 0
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
            actions, rejected = tools.memory_candidates(version) if input_version is None else ((), False)
            return AgentResult(text, turn, used, input_version=version,
                               memory_actions=actions, memory_rejected=rejected)
        raise AgentError("STEP_LIMIT")

    async def aclose(self) -> None:
        pass  # The injected function owns no per-agent resources.
