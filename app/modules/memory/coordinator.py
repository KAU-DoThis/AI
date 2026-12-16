"""Combine trusted owner-scoped sources without granting memory any execution authority."""
import asyncio
import json
import logging
import re
from dataclasses import replace
from datetime import datetime

from .general.actions import MemorySearch
from .general.manager import CLOSED_PLANS, KST, OPEN_PLANS, public_record
from .general.policies import ReplyContext, anchors, changed_residence, normalized, private, residence, forbidden_memory
from .general.retrieval import is_current
from .general.service import Outcome, _refresh_time
from .general.selection import fits_memory, project

log = logging.getLogger(__name__)
_PROFILE = {"profile.name": "name", "profile.preferred_name": "preferredName",
            "profile.conversation_style": "conversationStyle", "profile.job": "job", "profile.language": "language"}
_REFERENTIAL = re.compile(r"그거|그때|저번|지난번|전에|드디어|말했던|어디까지|어떻게 됐|기억나|그 일|그걸|다시|뭐였")
_HISTORICAL = re.compile(r"예전|과거|옛날|전(?:에|엔|까지)|지난|이전|어디까지|기억나|그때|잊어|지워|삭제|계속|아직|취소했|그만뒀")
_RESIDENCE_QUERY = re.compile(r"(?:어디|어느|어떤).{0,12}(?:살|거주|이사)|(?:살고|사는|거주지|이사).{0,16}(?:어디|도시|동네)")


def _fits(data, budget):
    return len(json.dumps(data, ensure_ascii=False)) <= budget


def _profile(values, budget):
    result = {}
    for key, name in _PROFILE.items():
        if key in values and _fits({**result, name: values[key]}, budget):
            result[name] = values[key]
    return result


def _project(state, retriever, settings, message, recent):
    _refresh_time(state)
    today = datetime.now(KST).date()
    records = list(state.records.values())
    profile = {r.key: r.content for r in records if r.kind == "profile" and not forbidden_memory(r.content)}
    budget = settings.general_memory_context_max_chars
    if settings.memory_selection != "classic":
        return project(state, retriever, settings, message, recent, _profile(profile, budget))
    context = {}
    if profile:
        context["userProfile"] = _profile(profile, budget - 40)
    plans = [r for r in records if r.status in OPEN_PLANS]
    plans.sort(key=lambda r: (abs((r.scheduled_at - today).days) if r.scheduled_at else float("inf"),
                              -r.updated_at.timestamp()))
    query = message[-512:].strip()
    indirect = _REFERENTIAL.search(message)
    if indirect and recent:
        query = (recent[-140:] + " " + query)[-512:]
    hits = retriever.search(state, MemorySearch(query=query, limit=10, includePast=bool(_HISTORICAL.search(message))))
    if not hits and indirect:
        hits = retriever.search(state, MemorySearch(limit=3))
    relevant = [r for r in hits if r.kind == "plan" and r.status in OPEN_PLANS]
    relevant.extend(plans)
    topics = [state.records[r.topic_id] if r.topic_id else r for r in hits + relevant]
    facts = [r for r in hits if r.kind == "fact"]
    if (changed_residence(message) or _RESIDENCE_QUERY.search(message)) and not re.search(r"친구|가족|동료|부모", message):
        # A move has two temporal views, even if the new and old cities share no words.
        places = [r for r in records if r.kind == "fact" and residence(r.content)
                  and r.status in {"ACTIVE", "CONFIRMED", "SUPERSEDED"}]
        current = [r for r in places if is_current(r, today)]
        if len(current) == 1:
            place = current[0]
            if _HISTORICAL.search(message) and place.replaces:
                facts = [r for r in places if r.id == place.replaces] + facts
            facts = [place] + facts
    past = [r for r in hits if r.kind == "plan" and r.status not in OPEN_PLANS]
    if re.search(r"계획|준비|예정|진행|일정|갈\s*거|하고\s*있", message):
        # An open related goal does not imply that a closed plan is current.
        terms = anchors(message) - {"계획", "예정", "일정", "목표", "진행", "준비"}
        closed = [r for r in records if r.kind == "plan" and r.status in CLOSED_PLANS
                  and terms.intersection(anchors(r.title or ""))]
        past = sorted(closed, key=lambda r: r.updated_at, reverse=True) + past
    seen, texts = set(), set()
    for field, group, limit in [
        ("activePlans", relevant, settings.general_memory_active_plan_limit),
        ("relevantFacts", facts, settings.general_memory_recall_limit),
        ("relevantTopics", topics, settings.general_memory_topic_limit),
        ("pastPlans", past, settings.general_memory_active_plan_limit),
    ]:
        for row in group:
            if len(context.get(field, [])) >= limit:
                break
            if row.id in seen or forbidden_memory(row.content) or forbidden_memory(row.title or ""):
                continue
            item = public_record(row, state)
            if forbidden_memory(item.get("topic", "")):
                continue
            # Prefer addressable child facts. A duplicate summary only needs its title and ID.
            if field == "relevantTopics" and any(text in normalized(row.content) for text in texts):
                item.pop("content")
            elif item["content"]:
                item["content"] = item["content"][:480]
            candidate = [*context.get(field, []), item]
            if fits_memory({"memory": {**context, field: candidate}}, settings):
                context[field] = candidate
                seen.add(row.id)
                if row.content:
                    texts.add(normalized(row.content))
    return {"memory": context} if context and fits_memory({"memory": context}, settings) else {}


class MemoryTurn:
    def __init__(self, coordinator, owner, session, history, operations=None):
        self.coordinator = coordinator
        self.owner, self.session = owner, session
        self.version = None
        self.failed = False
        self.last_context = {}
        self.replayed = False
        self.operations = operations
        self.reply_to = ReplyContext.from_history(history)
        self.recent = " ".join(m["content"] for m in history[-4:] if m["role"] == "user")
        self.legacy = coordinator.legacy.recall_for(owner, session, history) if coordinator.legacy else None

    async def _primary(self, message):
        general = self.coordinator.general
        settings = self.coordinator.settings
        result, known, profile_keys = {}, [], set()
        if general is None:
            return result, known, profile_keys
        try:
            if self.operations and self.legacy:
                keys = self.operations()
                if keys:
                    self.replayed = bool(await general.run(general.repository.processed, self.owner, keys))
            state = await general.run(general.repository.load, self.owner)
            if self.version is None:
                self.version = state.version
            result = await general.run(_project, state, general.retriever, settings, message, self.recent)
            if self.coordinator.mindmap:
                primary = result.get("memory", {})
                known = [normalized(r["content"]) for block in primary.values() if isinstance(block, list)
                         for r in block if r.get("content")]
            else:
                known = [normalized(r.content) for r in state.records.values() if r.content]
            profile_keys = {r.key for r in state.records.values() if r.key}
        except Exception as exc:
            self.failed = True
            log.warning("General memory read unavailable (%s)", type(exc).__name__)
        return result, known, profile_keys

    async def _events(self, message):
        try:
            return await self.legacy(message)
        except Exception as exc:
            log.warning("Auxiliary memory unavailable (%s)", type(exc).__name__)
            return []

    async def __call__(self, message):
        settings = self.coordinator.settings
        if self.coordinator.mindmap:
            primary, events = await asyncio.gather(self._primary(message), self._events(message))
            result, known, profile_keys = primary
        else:
            result, known, profile_keys = await self._primary(message)
            events = (await self._events(message)
                      if self.legacy and not result.get("memory", {}).get("relevantTopics") else [])
        if events:
            try:
                for hit in events:
                    text = normalized(hit)
                    if ("profile.name" in profile_keys and "이름" in text
                            or "profile.preferred_name" in profile_keys and re.search("호칭|불러|닉네임", text)):
                        continue
                    duplicate = any(text == other if self.coordinator.mindmap else
                                    (text in other or other in text) for other in known)
                    if private(text) or forbidden_memory(text) or duplicate:
                        continue
                    candidate = [*result.get("recalledMemories", []), hit]
                    if fits_memory({**result, "recalledMemories": candidate}, settings):
                        result["recalledMemories"] = candidate
                        known.append(text)
            except Exception as exc:
                log.warning("Auxiliary memory unavailable (%s)", type(exc).__name__)
        self.last_context = result
        return result

    async def commit(self, messages, actions, answers):
        if self.failed or self.version is None:
            return Outcome(False)
        try:
            # Only the first input follows the previous assistant. Appends and ask_user
            # answers retain their own ordinal / question binding and operation identity.
            if messages and self.reply_to:
                messages = [replace(messages[0], reply_to=self.reply_to), *messages[1:]]
            return await self.coordinator.general.save(self.owner, self.session, messages, actions,
                                                        answers=answers, expected_version=self.version)
        except Exception as exc:
            log.warning("General memory commit not confirmed (%s)", type(exc).__name__)
            return Outcome(False)


class MemoryCoordinator:
    def __init__(self, settings, general, legacy=None):
        self.settings = settings
        self.general = general
        self.legacy = legacy
        self.invalidate = None
        self.invalidate_pending = None
        self.mindmap = getattr(legacy, "is_mindmap", False) is True
        if general:
            general.before_delete = self._erase_related
        if general and legacy:
            legacy.write_lock = general.lock

    def recall_for(self, user_id, session_id, history, operations=None):
        return MemoryTurn(self, user_id, session_id, history, operations)

    async def greeting(self, user_id):
        if not self.general:
            return {}
        try:
            async with self.general.lock(user_id):
                values = await self.general.profile(user_id)
            return _profile({k: v for k, v in values.items() if k in ("profile.name", "profile.preferred_name")},
                            min(400, self.settings.general_memory_context_max_chars))
        except Exception as exc:
            log.warning("Greeting memory unavailable (%s)", type(exc).__name__)
            return {}

    async def _erase_related(self, user_id, removed, entire):
        # The service holds the same owner lock used at the idle writer's final begin_write check.
        ids = [r.id for r in removed if r.kind != "topic"]
        prior = [] if entire else await self.general.run(self.general.repository.prior_contents, user_id, ids)
        values = [normalized(text) for text in prior if text]
        values.extend(normalized(r.content) for r in removed if r.content)
        subjects = [anchors(r.content + " " + (r.title or "")) for r in removed if r.kind != "profile"]

        def matches(text):
            if entire or any(value in normalized(text) for value in values):
                return True
            terms = anchors(text)
            return any(subject and len(terms & subject) >= min(2, len(subject)) for subject in subjects)

        if self.invalidate_pending:
            self.invalidate_pending(user_id)
        if self.invalidate:
            self.invalidate(user_id, (lambda _: True) if self.mindmap else matches, entire)
        if self.legacy:
            if entire:
                await self.legacy.delete_user(user_id)
            else:
                await self.legacy.delete_matching(user_id, matches)

    async def suppress_events(self, user_id):
        if self.mindmap:
            if self.invalidate_pending:
                self.invalidate_pending(user_id)
            if self.invalidate:
                self.invalidate(user_id, lambda _: True, False)
            await self.legacy.suppress_prior(user_id)

    async def delete_user(self, user_id: int):
        if self.general:
            await self.general.delete_user(user_id)
        elif self.mindmap:
            await self.suppress_events(user_id)
            await self.legacy.delete_user(user_id)

    async def delete(self, user_id: int, record_id: str, *, version: int | None = None):
        if not self.general:
            return False
        return await self.general.delete(user_id, record_id, version=version)
