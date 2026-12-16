"""Search one detached owner snapshot. No SQL or model inference inside a transaction."""
import logging
import math
import struct
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

from ...contracts import identity, owner_key
from ..actions import MemorySearch
from ..contracts import Embedding, Record, Snapshot
from .ranking import bm25, rrf

if TYPE_CHECKING:
    from ..embeddings import EmbeddingEncoder

log = logging.getLogger(__name__)
_KST = timezone(timedelta(hours=9))
_PAST = {"ENDED", "RESOLVED", "SUPERSEDED", "COMPLETED", "CANCELLED"}


def is_current(record: Record, today: date) -> bool:
    # A scheduled date is not proof that a plan has been carried out.
    return (record.status not in _PAST
            and (record.valid_from is None or record.valid_from <= today)
            and (record.valid_to is None or today <= record.valid_to))


def _document(record: Record) -> str:
    return " ".join(filter(None, [record.title, record.content, *record.keywords]))


def _eligible(record: Record, request: MemorySearch, today: date) -> bool:
    if request.kind and record.kind != request.kind:
        return False
    if request.status and record.status != request.status:
        return False
    if not (request.includePast or request.status in _PAST or is_current(record, today)):
        return False
    if request.since or request.until:
        # Registration time and event time are independent. Missing dates do not
        # qualify for an event range, even if this turn just registered the fact.
        event = record.scheduled_at or record.valid_from
        if not event:
            return False
        day = event.isoformat()
        return (not request.since or request.since <= day) and (not request.until or day <= request.until)
    return True


class HybridRetriever:
    def __init__(self, encoder: "EmbeddingEncoder", settings=None):
        self.encoder = encoder
        self.policy = settings if settings and settings.memory_selection != "classic" else None

    def index(self, snapshot: Snapshot, ids: list[str]) -> None:
        """Refresh only changed documents. Identical inputs share one inference within this batch."""
        documents = {}
        for key in ids:
            snapshot.embeddings.pop(key, None)
            record = snapshot.records.get(key)
            if record and record.kind != "profile":
                documents[key] = _document(record)
        if not documents:
            return
        unique = list(dict.fromkeys(documents.values()))
        e = self.encoder
        try:
            rows = dict(zip(unique, e.encode_documents(unique), strict=True))
        except Exception as exc:
            # Leave stale vectors out of the commit. Keyword and temporal search
            # become available immediately, and a rebuild can fill missing rows.
            log.warning("Memory index unavailable (%s)", type(exc).__name__)
            return
        for key, text in documents.items():
            snapshot.embeddings[key] = Embedding(e.name, e.version, e.dimension, rows[text])

    def _vector_rank(self, snapshot: Snapshot, query: str, keys: list[str]) -> list[str]:
        e = self.encoder
        compatible = {}
        for key in keys:
            row = snapshot.embeddings.get(key)
            if row and (row.encoder, row.version, row.dimension) == (e.name, e.version, e.dimension):
                compatible[key] = row.data
        if not compatible:
            return []
        scores = {}
        try:
            vector = e.encode_query(query)
            for key, data in compatible.items():
                try:
                    score = e.similarity(vector, data)
                except (ValueError, struct.error):
                    continue
                cutoff = self.policy.general_memory_vector_min_score if self.policy else e.threshold
                if math.isfinite(score) and score >= cutoff:
                    scores[key] = score
        except Exception as exc:
            log.warning("Memory vector search unavailable (%s)", type(exc).__name__)
            return []
        return sorted(scores, key=scores.get, reverse=True)

    def search(self, snapshot: Snapshot, search: MemorySearch) -> list[Record]:
        owner_key(snapshot.user_id)
        if search.key or search.kind == "profile":
            return []  # Exact profile lookup is handled by the service.
        today = datetime.now(_KST).date()
        records = snapshot.records
        eligible = {k for k, row in records.items() if row.kind != "profile" and _eligible(row, search, today)}
        if not eligible:
            return []
        # Include topic titles as expansion anchors even for fact-only searches.
        topics = {k for k, row in records.items() if row.kind == "topic" and is_current(row, today)}
        recent = sorted(eligible | topics, key=lambda k: (records[k].updated_at, k), reverse=True)
        if search.query:
            docs = {}
            for key in recent:
                row = records[key]
                event = row.scheduled_at or row.valid_from
                docs[key] = _document(row) + (" " + event.isoformat() if event else "")
            lexical = bm25(search.query, docs)
            semantic = self._vector_rank(snapshot, search.query, recent)
            if self.policy:
                lexical = lexical[:self.policy.general_memory_bm25_candidates]
                semantic = semantic[:self.policy.general_memory_vector_candidates]
            matched = set(lexical) | set(semantic)
        else:
            lexical, semantic = [], []
            matched = eligible
        if self.policy and search.query:
            temporal = [k for k in recent if k in eligible and records[k].kind != "topic"]
            temporal = temporal[:self.policy.general_memory_recent_candidates]
            matched.update(temporal)
        else:
            temporal = [k for k in recent if k in matched]
        current = {k for k in matched if is_current(records[k], today)}
        plans = [k for k in temporal if k in current and records[k].kind == "plan"]
        plans.sort(key=lambda k: abs((records[k].scheduled_at - today).days)
                   if records[k].scheduled_at else math.inf)
        scores = rrf(lexical, semantic, temporal, plans)
        if self.policy and search.query:
            ranked = sorted((k for k in recent if k in matched),
                            key=lambda k: (scores[k], k in current), reverse=True)
        else:
            ranked = sorted(temporal, key=lambda k: (k in current, scores[k]), reverse=True)
        candidates = [k for k in ranked if k in eligible]
        if search.query:
            # One hop only. Never reintroduce filtered dates, statuses or kinds
            # when expanding a topic to its children or a fact to its parent.
            for key in ranked:
                parent = records[key].topic_id
                if parent in eligible and parent not in matched:
                    candidates.append(parent)
            expanded = Counter()
            for key in recent:
                parent = records[key].topic_id
                if (key in eligible and key not in matched and parent in topics and parent in matched
                        and expanded[parent] < 2):
                    candidates.append(key)
                    expanded[parent] += 1
        return _deduplicate([records[key] for key in candidates], search.limit)

    def clear(self, user_id: int) -> None:
        """The only persistent cache is snapshot.embeddings, deleted with its records."""
        owner_key(user_id)

    def close(self) -> None:
        self.encoder.close()


def _deduplicate(rows: list[Record], limit: int) -> list[Record]:
    result = {}
    for row in rows:
        text = identity(row.content or row.title or "")
        if text not in result or (result[text].kind == "topic" and row.kind != "topic"):
            result[text] = row
    return list(result.values())[:limit]
