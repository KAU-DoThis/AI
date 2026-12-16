"""One D8 runtime for all users. Only detached, owner-scoped candidates enter a rollout."""
import json
import logging
import struct
import time
from threading import Lock

import sqlalchemy as sa

from app.character.profile import PROFILE
from ...contracts import MemoryHit, identity
from ...general.embeddings.qwen import QwenEncoder
from ...general.policies import forbidden_memory, private
from .repository import owner, visible
from .schema_v1 import events, nodes

log = logging.getLogger(__name__)
_VECTOR = struct.Struct("<1024f")
_FORMAT = "fintris-utterance-status-v1/qwen3-97b0c614/bf16"


def _recent(value):
    if not value:
        return ""
    try:
        turns = json.loads(value)
    except ValueError:
        return "사용자 " + value[-1500:]
    if not isinstance(turns, list):
        return ""
    return "\n".join(("사용자" if t["role"] == "user" else PROFILE.name) + " " + t["content"]
                     for t in turns[-6:] if t.get("role") in {"user", "assistant"}
                     and isinstance(t.get("content"), str) and not forbidden_memory(t["content"]))


class MindMapEngine:
    def __init__(self, settings):
        self.settings = settings
        self.encoder = QwenEncoder(settings.memory_embedding_model, settings.mindmap_device,
                                   settings.memory_embedding_revision, trained_precision=True)
        self.model = None
        self._lock = Lock()
        self.status = {"state": "starting", "variant": "D8", "inferences": 0, "failures": 0}

    def failure(self, stage, exc):
        self.status.update(state="degraded", stage=stage, error=type(exc).__name__,
                           failures=self.status["failures"] + 1)
        log.warning("MindMap %s failed (%s)", stage, type(exc).__name__)

    def load(self):
        with self._lock:
            if self.model is not None:
                return
            start = time.perf_counter()
            from .model import load
            model, enc = load(self.settings.mindmap_model_path, self.settings.mindmap_device)
            loaded = time.perf_counter()
            self.encoder.prepare_mindmap(enc["snapshot_files"])
            self.model = model
            self.prefix = enc["query_prefix"]
            self.status.update(state="ready", checkpoint_ms=round(1000 * (loaded - start), 2),
                               encoder_ms=round(1000 * (time.perf_counter() - loaded), 2))
            log.info("MindMap D8 ready on %s", self.settings.mindmap_device)

    def initialize(self, db):
        db.execute(sa.select(nodes).limit(0))

    def prepare_index(self, texts):
        if not texts:
            return {}
        unique = list(dict.fromkeys(texts))
        vectors = self.encoder.encode_mindmap(unique)
        return {text: _VECTOR.pack(*v) for text, v in zip(unique, vectors, strict=True)}

    def index(self, db, user_id, records, prepared=None):
        if not records:
            return
        if any(r.user_id != user_id or forbidden_memory(r.content) or private(r.content) for r in records):
            raise ValueError("Invalid MindMap record")
        if prepared is None:
            prepared = self.prepare_index([r.content for r in records])
        self.remove(db, user_id, [r.memory_id for r in records])
        db.execute(nodes.insert(), [dict(user_key=owner(user_id), memory_id=r.memory_id,
                                        features=prepared[r.content], encoder=_FORMAT) for r in records])

    def remove(self, db, user_id, memory_ids):
        db.execute(nodes.delete().where(nodes.c.user_key == owner(user_id), nodes.c.memory_id.in_(memory_ids)))

    def candidates(self, db, query):
        rows = (visible(query.user_id).join_from(events, nodes).add_columns(nodes.c.features)
                .where(nodes.c.encoder == _FORMAT).order_by(events.c.memory_id))
        seen = {identity(x) for x in query.exclude}
        result = []
        for row in db.execute(rows):
            if query.scope == "session" and row.session_id != query.session_id:
                continue
            text = identity(row.content)
            if text in seen or forbidden_memory(text) or private(text):
                continue
            seen.add(text)
            result.append((row.memory_id, row.content, row.features))
        return result

    def infer(self, rows, query):
        if not rows:
            return []
        with self._lock:
            start = time.perf_counter()
            recent = _recent(query.recent_context)
            texts = [self.prefix + query.message] + ([recent] if recent else [])
            vecs = self.encoder.encode_mindmap(texts)
            vectors = [_VECTOR.unpack(row[2]) for row in rows]
            encoded = time.perf_counter()
            limit = min(query.limit or 6, self.settings.mindmap_recall_limit)
            picks, stop = self.model.retrieve(vecs[0], vecs[1] if recent else [0.] * 1024, vectors, limit)
            end = time.perf_counter()
            self.status.update(inferences=self.status["inferences"] + 1,
                               last_stop=stop, last_reads=len(picks), last_d8_ms=round((end - encoded) * 1000, 3),
                               last_query_ms=round((end - start) * 1000, 3))
            if self.status.get("stage") == "inference":
                self.status.update(state="ready")
                self.status.pop("error", None)
                self.status.pop("stage", None)
            return [MemoryHit(rows[i][0], score) for i, score in picks]

    def search(self, db, query):
        return self.infer(self.candidates(db, query), query)
