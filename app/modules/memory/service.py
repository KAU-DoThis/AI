"""One memory service per runtime. The event loop owns extraction, workers own transactions."""
import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import replace
from typing import Generic

from pydantic import TypeAdapter

from .general.policies import restricted
from .contracts import (ConversationSnapshot, EventText, MemoryEngine, MemoryExtractor, MemoryQuery,
                        MemoryRecord, MemoryRepository, Scope, Tx, identity, owner_key)

log = logging.getLogger(__name__)
_EVENTS = TypeAdapter(list[EventText])
_EVENT = TypeAdapter(EventText)


class MemoryService(Generic[Tx]):
    def __init__(self, repository: MemoryRepository[Tx], engine: MemoryEngine[Tx], extractor: MemoryExtractor,
                 *, scope: Scope = "user", recall_limit: int = 3, max_per_user: int = 256, max_total: int = 20000):
        if scope not in ("user", "session") or min(recall_limit, max_per_user, max_total) < 1:
            raise ValueError("Invalid memory configuration")
        self._repository = repository
        self._engine = engine
        self._extractor = extractor
        self._scope = scope
        self._recall_limit = recall_limit
        self._max_per_user = max_per_user
        self._max_total = max_total
        self.write_lock = None

    async def start(self) -> None:
        def initialize():
            self._repository.prepare()
            with self._repository.transaction(write=True) as tx:
                self._repository.initialize(tx)
                self._engine.initialize(tx)

        await asyncio.to_thread(initialize)

    def _remove(self, tx: Tx, user_id: int, keys: list[int]) -> None:
        if keys:
            self._engine.remove(tx, user_id, keys)
            self._repository.remove(tx, user_id, keys)

    async def remember(self, snapshot: ConversationSnapshot, *, begin_write: Callable[[], bool] | None = None) -> bool:
        """True acknowledges this exact prefix, including an empty or previously committed batch."""
        def committed():
            with self._repository.transaction(write=False) as tx:
                return self._repository.has_batch(tx, snapshot)

        if await asyncio.to_thread(committed):
            return True
        events = await self._extractor.extract(snapshot)
        async with self.write_lock(snapshot.user_id) if self.write_lock else nullcontext():
            return await self._write_events(snapshot, events, begin_write)

    async def _write_events(self, snapshot, events, begin_write):
        if begin_write is not None and not begin_write():
            return False
        write = asyncio.create_task(asyncio.to_thread(self._persist, snapshot, events))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            # SQLite cannot cancel an already executing commit. Settle it before releasing this caller.
            await write
            raise
        return True

    def _persist(self, snapshot: ConversationSnapshot, events: list[str]) -> None:
        events = [event for event in _EVENTS.validate_python(events, strict=True) if not restricted(event)]
        owner = snapshot.user_id
        prepare = getattr(self._engine, "prepare_index", None)
        prepared = prepare(events) if prepare else None
        with self._repository.transaction(write=True) as tx:
            if not self._repository.claim(tx, snapshot):
                return
            first = max(0, len(events) - min(self._max_per_user, self._max_total))
            records = [self._repository.insert(tx, snapshot, index, content)
                       for index, content in enumerate(events[first:], start=first + 1)]
            if records:
                if prepared is None:
                    self._engine.index(tx, owner, records)
                else:
                    self._engine.index(tx, owner, records, prepared)
            self._remove(tx, owner, self._repository.excess_for_user(tx, owner, self._max_per_user))
            for victim, keys in self._repository.global_excess(tx, self._max_total).items():
                self._remove(tx, victim, keys)

    def recall_for(self, user_id: int, session_id: str,
                   history: list[dict]) -> Callable[[str], Awaitable[list[str]]]:
        owner_key(user_id)
        excluded = frozenset(message["content"] for message in history if message["role"] == "user")
        context = json.dumps(history, ensure_ascii=False) if history else None

        async def recall(message: str) -> list[str]:
            records = await self.recall(MemoryQuery(user_id, message, session_id=session_id,
                                                    recent_context=context, exclude=excluded))
            return [record.content for record in records]

        return recall

    async def recall(self, query: MemoryQuery) -> list[MemoryRecord]:
        try:
            resolved = replace(query, scope=query.scope or self._scope, limit=query.limit or self._recall_limit)
            return await asyncio.to_thread(self._recall, resolved)
        except Exception as exc:
            log.warning("Chat memory read failed (%s)", type(exc).__name__)
            return []

    def _recall(self, query: MemoryQuery) -> list[MemoryRecord]:
        with self._repository.transaction(write=False) as tx:
            hits = self._engine.search(tx, query)
            seen = {identity(text) for text in query.exclude}
            records = []
            for hit in hits:
                record = self._repository.get(tx, query.user_id, hit.memory_id)
                if record is None or record.user_id != query.user_id or record.memory_id != hit.memory_id:
                    continue
                if query.scope == "session" and record.session_id != query.session_id:
                    continue
                key = identity(record.content)
                if key not in seen and not restricted(record.content):
                    seen.add(key)
                    records.append(record)
                    if len(records) == query.limit:
                        break
            return records

    async def get(self, user_id: int, memory_id: int) -> MemoryRecord | None:
        owner_key(user_id)

        def load():
            with self._repository.transaction(write=False) as tx:
                record = self._repository.get(tx, user_id, memory_id)
                return record if record and record.user_id == user_id and record.memory_id == memory_id else None

        return await asyncio.to_thread(load)

    async def update(self, user_id: int, memory_id: int, content: str) -> bool:
        owner_key(user_id)
        content = _EVENT.validate_python(content)

        def change():
            with self._repository.transaction(write=True) as tx:
                record = self._repository.update(tx, user_id, memory_id, content)
                if record is None:
                    return False
                self._engine.index(tx, user_id, [record])
                return True

        return await asyncio.to_thread(change)

    async def delete(self, user_id: int, memory_id: int) -> None:
        owner_key(user_id)

        def remove():
            with self._repository.transaction(write=True) as tx:
                if self._repository.get(tx, user_id, memory_id):
                    self._remove(tx, user_id, [memory_id])

        await asyncio.to_thread(remove)

    async def delete_user(self, user_id: int) -> None:
        owner_key(user_id)

        def remove():
            with self._repository.transaction(write=True) as tx:
                records = self._repository.list_user(tx, user_id)
                self._remove(tx, user_id, [r.memory_id for r in records])
                self._repository.forget_batches(tx, user_id)

        await asyncio.to_thread(remove)

    async def delete_matching(self, user_id: int, matches: Callable[[str], bool]) -> None:
        owner_key(user_id)

        def remove():
            with self._repository.transaction(write=True) as tx:
                records = self._repository.list_user(tx, user_id)
                self._remove(tx, user_id, [r.memory_id for r in records if matches(r.content)])

        await asyncio.to_thread(remove)

    async def rebuild_user(self, user_id: int) -> None:
        owner_key(user_id)

        def rebuild():
            with self._repository.transaction(write=True) as tx:
                records = self._repository.list_user(tx, user_id)
                self._engine.remove(tx, user_id, [r.memory_id for r in records])
                self._engine.index(tx, user_id, records)

        await asyncio.to_thread(rebuild)
