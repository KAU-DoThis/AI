"""Async public boundary. Only opaque request receipts and changed records reach the DB."""
import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from secrets import token_hex

from .actions import MemoryAction, MemorySearch
from .contracts import ConflictError, Record, Snapshot
from .manager import GeneralMemoryManager, KST, public_record, summary
from .policies import Evidence, forbidden_memory, forget, independent_additions, private, superseded
from .retrieval import HybridRetriever


def evidence(session_id: str, request_id: str, text: str) -> Evidence:
    if not session_id.strip() or not request_id.strip() or not text.strip():
        raise ValueError("A session, request and user statement are required")
    key = json.dumps(["coach.chat", session_id, request_id], ensure_ascii=False)
    return Evidence(text, hashlib.sha256(key.encode()).hexdigest())


@dataclass(frozen=True)
class Outcome:
    accepted: bool
    deleted: bool = False
    replay: bool = False


def _refresh_time(state: Snapshot):
    """Apply day changes to derived text without treating the registration day as an event."""
    today = datetime.now(KST).date()
    groups = {}
    for item in state.records.values():
        if item.topic_id:
            groups.setdefault(item.topic_id, []).append(item)
    for key, children in groups.items():
        row = state.records[key]
        current = summary(children, today)
        if row.content != current:
            row.content = current
            row.keywords = ()
            row.status = "ACTIVE" if current else "ENDED"
            state.embeddings.pop(key, None)


def _select(snapshot, retriever, query):
    if query.key or query.kind == "profile":
        rows = [r for r in snapshot.records.values() if r.kind == "profile"
                and (not query.key or query.key == r.key) and (not query.status or query.status == r.status)
                and not query.since and not query.until
                and (not query.query or query.query.casefold() in r.content.casefold())]
    else:
        _refresh_time(snapshot)
        rows = retriever.search(snapshot, query)
    result = []
    for row in rows[:query.limit]:
        hit = public_record(row, snapshot)
        if not any(forbidden_memory(hit.get(key) or "") for key in ("content", "title", "topic")):
            result.append(hit)
    return result


class GeneralMemoryService:
    def __init__(self, repository, encoder, *, consolidate=True, workers=4, comparison=None, settings=None):
        self.repository = repository
        self.retriever = HybridRetriever(encoder, settings=settings)
        self.open_memory = bool(settings and settings.open_memory)
        self.settings = settings
        self.tool_limit = settings.general_memory_tool_limit if settings else 20
        self.consolidate = consolidate
        self.comparison = comparison
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="general-memory")
        # Bounded lock stripes also cover erasure of the optional legacy store.
        self._locks = [asyncio.Lock() for _ in range(128)]
        self.before_delete = None

    def lock(self, user_id: int):
        return self._locks[user_id % len(self._locks)]

    async def run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    async def start(self):
        await self.run(self.repository.initialize)

    async def close(self):
        await self.run(self.retriever.close)
        await self.run(self.repository.close)
        await asyncio.to_thread(self._pool.shutdown)

    async def get(self, user_id: int, record_id: str) -> Record | None:
        state = await self.run(self.repository.load, user_id)
        _refresh_time(state)
        return state.records.get(record_id)

    async def profile(self, user_id: int) -> dict[str, str]:
        state = await self.run(self.repository.load_profile, user_id)
        return {r.key: r.content for r in state.records.values() if r.kind == "profile" and not forbidden_memory(r.content)}

    async def search(self, user_id: int, search: MemorySearch) -> list[dict]:
        load = self.repository.load_profile if search.key or search.kind == "profile" else self.repository.load
        state = await self.run(load, user_id)
        return await self.run(_select, state, self.retriever, search)

    def _supports(self, text, summary):
        """Only for a non-literal paraphrase. No new model or remote generation."""
        encoder = self.retriever.encoder
        if encoder.name != "qwen3":
            return False
        try:
            left = encoder.encode_query(text)
            right, = encoder.encode_documents([summary])
            return encoder.similarity(left, right) >= encoder.threshold
        except Exception:
            return False

    def _prepare(self, before, session_id, messages, answers, actions):
        manager = GeneralMemoryManager(deepcopy(before), session_id, consolidate=self.consolidate,
                                       open_memory=self.open_memory, supports=self._supports)
        by_question = {item.question_id: item for item in answers if item.question_id}
        blocked = any(private(s.text) and not forget(s.text) for s in (*messages, *answers))
        deleting = any(forget(s.text) for s in (*messages, *answers))
        changes = []
        proposals = [MemoryAction.model_validate(raw) for raw in actions]
        for a in proposals:
            if a.action == "noop":
                continue
            if blocked or (deleting and a.action != "delete"):
                return None
            if len(messages) > 1 and a.sourceMessageSeq is None and not a.questionId:
                return None
            seq = a.sourceMessageSeq or len(messages)
            if seq > len(messages):
                return None
            if seq < len(messages) and superseded(a, messages[seq:]):
                if a.key and any(b.key == a.key and (b.sourceMessageSeq or len(messages)) > seq for b in proposals):
                    continue
                return None
            source = by_question.get(a.questionId) if a.questionId else messages[seq - 1]
            if source is None:
                return None
            changes.append((seq, a, source))
        if not changes:
            return None
        # A model may repeat a proposal both in the plan and as a tool call.
        separate = (self.open_memory and len(messages) == 1 and not answers
                    and independent_additions(messages[0].text, proposals))
        applied = False
        seen = set()
        for seq, action, source in sorted(changes, key=lambda entry: entry[0]):
            signature = action.model_dump_json(exclude={"sourceMessageSeq", "questionId"}), source
            if signature in seen:
                continue
            seen.add(signature)
            previous = messages[seq - 2].text if seq > 1 else ""
            if manager.apply(action, source, previous):
                applied = True
            elif not separate:
                return None  # Never commit half of a correction.
        return self._index(before, manager) if applied else None

    def _index(self, before, manager):
        manager.finish()
        after = manager.state
        changed = [key for key, row in after.records.items() if before.records.get(key) != row]
        self.retriever.index(after, changed)
        return after, manager.deleted

    async def _commit(self, before, after, operations, deleted, *, entire=False):
        if deleted or entire:
            if self.before_delete:
                await self.before_delete(before.user_id, deleted, entire)
            self.retriever.clear(before.user_id)
        commit = self.repository.commit
        if entire:
            from functools import partial
            commit = partial(commit, entire=True)
        write = asyncio.create_task(self.run(commit, before, after, operations))
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            # Even callers outside a Job cannot release the user lock in mid-commit.
            await write
            raise

    async def save(self, user_id: int, session_id: str, messages: list[Evidence], actions,
                   *, answers=(), expected_version: int | None = None) -> Outcome:
        if not messages or not actions:
            return Outcome(False)
        operations = [item.operation for item in messages]
        async with self.lock(user_id):
            processed = await self.run(self.repository.processed, user_id, operations)
            if processed:
                if processed == set(operations):
                    return Outcome(False, replay=True)
                raise ConflictError("Partial request replay")
            before = await self.run(self.repository.load, user_id)
            if expected_version is not None and before.version != expected_version:
                raise ConflictError("Memory changed during the turn")
            if self.comparison and not answers:
                actions = await self.comparison.compare(self, before, messages, actions)
            proposal = await self.run(self._prepare, before, session_id, messages, answers, actions)
            if not proposal:
                return Outcome(False)
            after, deleted = proposal
            applied = await self._commit(before, after, operations, deleted)
            return Outcome(applied, bool(deleted) and applied, replay=not applied)

    async def delete(self, user_id: int, record_id: str, *, version: int | None = None) -> bool:
        """Trusted host deletion. Model-originated deletions must use save with evidence."""
        async with self.lock(user_id):
            before = await self.run(self.repository.load, user_id)
            row = before.records.get(record_id)
            if not row or version is not None and version != row.version:
                return False
            manager = GeneralMemoryManager(deepcopy(before), row.session_id)
            manager.remove(row)
            after, deleted = await self.run(self._index, before, manager)
            return await self._commit(before, after, [token_hex(32)], deleted)

    async def delete_user(self, user_id: int):
        async with self.lock(user_id):
            before = await self.run(self.repository.load, user_id)
            after = Snapshot(user_id, before.version, before.epoch + 1)
            await self._commit(before, after, [token_hex(32)], list(before.records.values()), entire=True)

    async def rebuild_user(self, user_id: int):
        async with self.lock(user_id):
            before = await self.run(self.repository.load, user_id)
            after = deepcopy(before)
            await self.run(self.retriever.index, after, list(after.records))
            if any(row.kind != "profile" and key not in after.embeddings for key, row in after.records.items()):
                raise RuntimeError("Incomplete reindex")
            await self._commit(before, after, [token_hex(32)], [])
