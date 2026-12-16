"""Preserve the idle snapshot/retry contract. Do not retain any user's rollout between calls."""
import asyncio

from ...general.policies import anchors, forbidden_memory, private
from ...service import MemoryService
from ...speakers import about_coach, personal_preference, ungrounded_favorite, user_statement
from .engine import MindMapEngine
from .repository import MindMapRepository, owner
from .schema_v1 import batches


class MindMapService(MemoryService):
    is_mindmap = True

    def __init__(self, settings, extractor):
        super().__init__(MindMapRepository(settings), MindMapEngine(settings), extractor,
                         scope=settings.memory_recall_scope, recall_limit=settings.mindmap_recall_limit,
                         max_per_user=settings.memory_max_per_user, max_total=settings.memory_max_total)
        self.status = self._engine.status
        self.encoder = self._engine.encoder
        self._locks = [asyncio.Lock() for _ in range(128)]
        self.write_lock = lambda uid: self._locks[uid % len(self._locks)]

    async def start(self):
        await super().start()
        await asyncio.to_thread(self._engine.load)

    async def close(self):
        await asyncio.to_thread(self._repository.close)
        await asyncio.to_thread(self.encoder.close)

    def _persist(self, snapshot, events):
        # Do not convert agent suggestions, questions, current balances or instructions to events.
        sources = [user_statement(m["content"]) for m in snapshot.messages if m["role"] == "user"
                   and not m["content"].rstrip().endswith(("?", "？"))
                   and not private(m["content"]) and not forbidden_memory(m["content"])]
        terms = set().union(*(anchors(t) for t in sources))
        # Shared words like '노래' are not evidence for an assistant-only choice.
        coach_only = set().union(*(anchors(m["content"]) for m in snapshot.messages
                                   if m["role"] == "assistant" and personal_preference(m["content"]))) - terms
        source = " ".join(sources)
        kept = [s for s in events if not private(s) and not forbidden_memory(s)
                and not about_coach(s) and not ungrounded_favorite(s, source)
                and terms & anchors(s) and not coach_only & anchors(s)]
        super()._persist(snapshot, kept)

    async def remember(self, snapshot, *, begin_write=None):
        try:
            acknowledged = await super().remember(snapshot, begin_write=begin_write)
            if acknowledged and self.status.get("stage") == "archive":
                self.status.update(state="ready")
                self.status.pop("error", None)
                self.status.pop("stage", None)
            return acknowledged
        except Exception as exc:
            self._engine.failure("archive", exc)
            raise

    def _recall(self, query):
        try:
            with self._repository.transaction(write=False) as db:
                rows = self._engine.candidates(db, query)
            # Never hold a pooled DB connection while running the language encoder or the policy.
            hits = self._engine.infer(rows, query)
            originals = {key: text for key, text, _ in rows}
            result = []
            with self._repository.transaction(write=False) as db:
                for hit in hits:
                    row = self._repository.get(db, query.user_id, hit.memory_id)
                    if (row and row.user_id == query.user_id and row.content == originals.get(hit.memory_id)
                            and (query.scope != "session" or row.session_id == query.session_id)):
                        result.append(row)
            return result
        except Exception as exc:
            self._engine.failure("inference", exc)
            raise

    async def suppress_prior(self, user_id):
        """An unbound explicit forget request cannot safely be matched to paraphrased idle summaries."""
        def suppress():
            with self._repository.transaction(write=True) as db:
                db.execute(batches.update().where(batches.c.user_key == owner(user_id)).values(epoch=-1))
        async with self.write_lock(user_id):
            await asyncio.to_thread(suppress)
