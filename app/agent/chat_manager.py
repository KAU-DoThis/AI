"""One logical user agent per process. The manager knows only the Agent protocol."""
from __future__ import annotations
import asyncio
import logging
import re
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable
from uuid import uuid4
from app.core.errors import ServiceError
from app.modules.memory.contracts import ConversationSnapshot
from app.modules.memory.coordinator import MemoryCoordinator
from app.modules.memory.general.policies import (
    anchors, forbidden_memory, forget, other_subject, private, restricted, save_requested,
)
from app.modules.memory.general.service import Outcome, evidence
from app.modules.memory.service import MemoryService
from app.modules.memory.speakers import about_coach, personal_preference, recalls_own_choice, user_statement
from app.agent.chat_prompts import financial_guidance
from app.agent.chat_session import ChatExecution, UserSession
from app.agent.mood import coach_voice
from app.modules.agent.contracts import Agent, AgentError, AgentInput, AgentResult, InputInbox
from app.modules.agent.tools import ToolContext, ToolExecution, ToolExecutor, ToolRegistry
from app.schemas.coach_chat import CoachChatRequest
from app.tools.web import reply_sources, web_sources

log = logging.getLogger(__name__)

_CLAIM = re.compile(
    r"(?:기억|저장|기록|메모)\s*(?:해\s*)?(?:했|할게|할께|하고\s*있을게|해둘|해뒀|해놨|완료|두었|둘게|둘께|뒀|놨|됐|줄게|놓을게|두겠)"
    r"|(?:삭제|잊어|지워)\s*(?:했|해\s*뒀|할게|줄게|줬|뒀|완료|됐)|지웠|잊었어"
    r"|\b(?:saved|stored|forgotten|deleted|will remember)\b", re.I)
_DELETE_CLAIM = re.compile(r"지웠|지워|잊어|잊었|삭제|deleted|forgotten", re.I)


_ASK_RECALL = re.compile(r"기억(?:나|해|하니|하지|하고)|말했(?:지|었)|했다고\s*했|얘기했|remember", re.I)
_AFFIRMS = re.compile(r"기억(?:나(?!면)|하고\s*있|하지)(?!\s*[?？])|했(?:었)?잖아|말했었어|[다라]고\s*했(?:었)?어|말해\s*줬었", re.I)
_UNSURE = re.compile(r"모르|몰라|기억.{0,12}(?:안|없|못|않)|들은\s*적.{0,6}없|확인.{0,8}(?:못|없|어렵)")
_PROFILE_QUESTIONS = {
    "name": r"이름|성명|본명", "preferredName": r"호칭|별명|닉네임|불러|부르",
    "job": r"직업|하는\s*일|일하|신분", "language": r"언어", "conversationStyle": r"말투|대화\s*스타일",
}


def _unsupported_recall(question, reply, history, context, receipts):
    if not _AFFIRMS.search(reply) or _UNSURE.search(reply):
        return False
    if not _ASK_RECALL.search(question) and not question.rstrip().endswith(("?", "？")):
        return False
    if recalls_own_choice(question, reply, history):
        return False
    evidence = [user_statement(m["content"]) for m in history if m["role"] == "user"
                and not _ASK_RECALL.search(m["content"]) and not private(m["content"])
                and not m["content"].rstrip().endswith(("?", "？"))]
    memory = context.get("memory", {})
    # In open questions the value may only occur in the answer (e.g. a nickname).
    for key, value in memory.get("userProfile", {}).items():
        if value and value in reply and key in _PROFILE_QUESTIONS and re.search(_PROFILE_QUESTIONS[key], question):
            return False
    evidence.extend(context.get("recalledMemories", []))
    rows = [row for entries in memory.values() if isinstance(entries, list) for row in entries]
    for r in receipts:
        if r.name == "search_memory" and r.output["ok"]:
            rows.extend(r.output["data"]["results"])
    evidence.extend(str(row.get(field) or "") for row in rows for field in ("content", "title"))
    terms = anchors(question + " " + reply) - {
        "기억", "내가", "혹시", "예전", "전에", "그때", "했던", "말했", "얘기", "배웠", "배운", "하던", "했다", "적이",
    }
    for item in evidence:
        subject = other_subject(item)
        if terms & anchors(item) and (not subject or subject in question + reply):
            return False
    return True


def _guard_reply(execution, outcome, texts, *, history=(), context=None):
    # Only a verified commit can justify an acknowledgement. Preserve server-rendered proposals.
    if any(r.input_version == execution.result.input_version and
           r.name in {"propose_block_transfer", "propose_saving_goal"} for r in execution.tool_executions):
        return execution
    deleting = any(forget(t) for t in texts)
    requested = deleting or any(save_requested(t) for t in texts)
    accepted = requested and outcome.accepted and deleting == outcome.deleted
    original = execution.result.message
    if context is not None and not requested and _unsupported_recall(
            texts[-1], original, history, context, execution.tool_executions):
        original = "그건 지금 기억나지 않아."
    if original == execution.result.message and not _CLAIM.search(original) and (accepted or not requested):
        return execution
    kept = []
    for part in re.split(r"(?<=[.!?。！？\n])\s*", original):
        claim = _CLAIM.search(part)
        if requested and not accepted and re.search(r"부를게|수정했어", part):
            continue
        if not claim or (accepted and deleting == bool(_DELETE_CLAIM.search(part))) or re.search(
            r"(?:못|안)\s*(?:기억|저장|삭제)|(?:저장|기록|기억)하지\s*(?:못|않)|했는지", part
        ):
            kept.append(part)
            continue
        # A final promise may share a sentence with a useful answer.
        prefix = re.split(r"[,，]\s*", part[:claim.start()])
        if len(prefix) > 1 and prefix[-2].endswith(("어", "아", "네", "다", "야", "지", "나", "요")):
            kept.append(", ".join(prefix[:-1]).strip())
    text = " ".join(p.strip() for p in kept if p.strip())
    if requested and not accepted:
        notice = ("어떤 기억을 지울지 확인하지 못했어. 대상을 조금 더 구체적으로 알려 줘."
                  if deleting else "이번 대화의 장기 기억 저장을 확인하지 못했어.")
        text = f"{text} {notice}".strip()
    elif not text:
        text = "알겠어."
    return _with_reply(execution, text)


def _with_reply(execution, text):
    if text == execution.result.message:
        return execution
    messages = deepcopy(execution.result.messages)
    if messages and messages[-1].get("role") == "assistant":
        messages[-1]["content"] = text
    return replace(execution, result=replace(execution.result, message=text, messages=messages))


def _guard_experience(execution, texts):
    """Keep a complete choice if its optional explanation invents a physical routine."""
    if execution.tool_executions or len(texts) != 1 or not about_coach(texts[0]):
        return execution
    parts = re.split(r"(?<=[.!。！])\s+", execution.result.message)
    if len(parts) != 2 or not personal_preference(parts[0]):
        return execution
    reason = parts[1]
    if (about_coach(reason) or re.search(r"상상|싶어|다면|텐데|못해|없어|[?？]", reason)
            or not re.search(r"먹을 때|먹어 봤|먹었|들을 때마다|자주 듣고 있|다녀왔", reason)):
        return execution
    return _with_reply(execution, parts[0])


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
                 memory: MemoryService | None = None, coordinator: MemoryCoordinator | None = None):
        self._factory = agent_factory
        self._tools = tools if tools is not None else ToolRegistry([])
        self._limits = limits or ManagerLimits()
        self._on_idle = on_idle
        self._has_pending = has_pending or (lambda _: False)
        self._result_processor = result_processor
        self._memory = memory
        self._coordinator = coordinator
        if coordinator:
            coordinator.invalidate = self._invalidate_memory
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

    def _invalidate_memory(self, user_id, matches, entire):
        user = self._agents.get(user_id)
        if not user:
            return
        user.memory_generation += 1
        user.context_gaps.update(user.rooms)
        user.mark_active()  # Invalidate any idle extraction that hasn't acquired its write lock.
        for room, turns in list(user.unarchived.items()):
            turns[:] = [(key, dialogue) for key, dialogue in turns
                        if not any(matches(m["content"]) for m in dialogue)]
            if not turns:
                del user.unarchived[room]
        for turns in user.rooms.values():
            turns[:] = [turn for turn in turns if not any(matches(m["content"]) for m in turn)]
        user.previous_web_sources.clear()

    async def chat(self, request: CoachChatRequest, *, job_id=None, progress=None,
                   inbox: InputInbox | None = None, finalize=None) -> ChatExecution:
        if self._factory is None:
            raise ChatError("NOT_CONFIGURED")
        user, _ = self._get_or_create(request.user_id)
        # Runtime registers chat as user-serialized. No detached worker or second job queue.
        if user.running:
            raise ChatError("CAPACITY")
        if request.session_id not in user.rooms and len(user.rooms) >= self._limits.max_sessions_per_user:
            raise ChatError("CAPACITY")
        user.running = True
        generation = user.memory_generation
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

            def inputs():
                if inbox:
                    return [evidence(request.session_id, item.request_key or item.message_id, item.text)
                            for item in inbox.messages]
                return [evidence(request.session_id, request.request_id or execution_id, request.text)]

            def invalidated():
                return user.memory_generation != generation or getattr(inbox, "memory_invalidated", False)

            recall = None
            if self._coordinator:
                recall = self._coordinator.recall_for(user.user_id, request.session_id, history,
                                                      lambda: [item.operation for item in inputs()])
                if request.session_id in user.context_gaps:
                    recall.reply_to = None
                user.context_gaps.add(request.session_id)
            elif self._memory is not None:
                recall = self._memory.recall_for(user.user_id, request.session_id, history)
            mood = request.mood.type if request.mood else "neutral"
            model_context = request.model_context()
            if sources := user.previous_web_sources.get(request.session_id):
                model_context["previousWebSources"] = deepcopy(sources)
            voice = coach_voice(mood, has_history=bool(history))
            guidance = financial_guidance(model_context.get("dailyGuide", {}), has_history=bool(history))

            def user_texts():
                messages = tuple(m.text for m in inbox.messages) if inbox else (request.text,)
                return messages + tuple(item["answer"] for item in executor.answers())

            with web_sources(user_texts):
                turn = AgentInput(
                    request.text, history, progress, context=model_context, inbox=inbox,
                    recall=recall, system_context=f"{guidance}\n{voice}",
                )
                result = await user.engine.run(turn, executor)
            if not isinstance(result, AgentResult) or not result.message.strip():
                raise AgentError("INVALID_RESPONSE")
            # Do not yield between the last version check and the input fence.
            if inbox is not None and not (result.input_version == inbox.applied == inbox.version):
                raise AgentError("INVALID_RESPONSE")
            execution = ChatExecution(execution_id, user.user_id, request.session_id, user.agent_id,
                                      result, executor.executions(), mood=mood)
            if self._result_processor:
                execution = self._result_processor(execution)
            outcome = Outcome(False)
            if self._coordinator:
                if not invalidated() and result.memory_actions and not result.memory_rejected:
                    if finalize:
                        finalize(result.input_version)
                    sources = inputs()
                    answers = [replace(sources[-1], text=item["answer"], question_id=item["questionId"],
                                       question=item["question"]) for item in executor.answers()]
                    outcome = await recall.commit(sources, result.memory_actions, answers)
                if (self._coordinator.mindmap and not outcome.deleted and not invalidated()
                        and any(forget(t) for t in user_texts())):
                    if finalize and not result.memory_actions:
                        finalize(result.input_version)
                    await self._coordinator.suppress_events(user.user_id)
                execution = _guard_reply(execution, outcome, user_texts(), history=history,
                                         context=recall.last_context)
            texts = user_texts()
            execution = _guard_experience(execution, texts)
            exchange = turn.user_messages(result.input_version)
            exchange.append({"role": "assistant", "content": execution.result.message})
            if invalidated() or outcome.deleted or outcome.replay or (self._coordinator and recall.replayed):
                return execution
            if not (self._coordinator or self._memory) or not any(restricted(text) for text in texts):
                turns.append(exchange)
                user.context_gaps.discard(request.session_id)
            independent = getattr(self._memory, "is_mindmap", False) is True
            if (self._memory is not None and not any(private(text) or forbidden_memory(text) for text in texts)
                    and (independent or not (self._coordinator and (recall.failed or result.memory_rejected or
                         (result.memory_actions and not outcome.accepted))))):
                dialogue = _archive_dialogue(exchange, execution.tool_executions)
                if not independent or not any(forbidden_memory(m["content"]) for m in dialogue):
                    user.unarchived.setdefault(request.session_id, []).append((execution_id, dialogue))
            while (len(turns) > self._limits.max_history_turns or
                   sum(len(m["content"]) for turn in turns for m in turn) > self._limits.max_history_chars):
                turns.pop(0)
            sources = reply_sources(execution.tool_executions)
            if turns and sources:
                user.previous_web_sources[request.session_id] = sources
            else:
                user.previous_web_sources.pop(request.session_id, None)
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
                turns = user.unarchived.get(room)
                if not turns:
                    continue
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
                if not turns and user.unarchived.get(room) is turns:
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
                user.context_gaps.clear()
                user.previous_web_sources.clear()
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
