"""Sparse word/character-vector index over canonical, owner-scoped SQLite records."""
import sqlite3

from ...contracts import MemoryHit, MemoryQuery, MemoryRecord, identity, owner_key
from . import encoder

_UPSERT = """INSERT INTO memory_vectors(user_id, memory_id, embedding, encoder_version, source_updated_at)
    VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id, memory_id) DO UPDATE SET
    embedding = excluded.embedding, encoder_version = excluded.encoder_version,
    source_updated_at = excluded.source_updated_at"""


class VectorMemoryEngine:
    def initialize(self, db: sqlite3.Connection) -> None:
        db.execute("""CREATE TABLE IF NOT EXISTS memory_vectors (
            user_id TEXT NOT NULL, memory_id INTEGER NOT NULL, embedding BLOB NOT NULL,
            encoder_version INTEGER NOT NULL, source_updated_at TEXT NOT NULL,
            PRIMARY KEY(user_id, memory_id),
            FOREIGN KEY(user_id, memory_id) REFERENCES memories(user_id, memory_id) ON DELETE CASCADE
        ) WITHOUT ROWID""")
        # Also repairs records created or edited while another engine was selected.
        stale = db.execute("""SELECT m.user_id, m.memory_id, m.content, m.updated_at FROM memories m
            LEFT JOIN memory_vectors v ON v.user_id = m.user_id AND v.memory_id = m.memory_id
            WHERE v.memory_id IS NULL OR v.encoder_version <> ? OR v.source_updated_at <> m.updated_at""",
                           (encoder.ENCODER_VERSION,)).fetchall()
        db.executemany(_UPSERT, ((owner, key, encoder.encode(text), encoder.ENCODER_VERSION, updated)
                                 for owner, key, text, updated in stale))

    def index(self, db, user_id: int, records: list[MemoryRecord]) -> None:
        owner = owner_key(user_id)
        for record in records:
            if record.user_id != user_id:
                raise ValueError("Wrong owner for memory index")
            db.execute(_UPSERT, (owner, record.memory_id, encoder.encode(record.content),
                                 encoder.ENCODER_VERSION, record.updated_at.isoformat()))

    def search(self, db, query: MemoryQuery) -> list[MemoryHit]:
        owner = owner_key(query.user_id)
        needle = encoder.vector(query.message[-4000:])
        if not needle:
            return []
        sql = """SELECT m.memory_id, m.content, v.embedding FROM memories m JOIN memory_vectors v
            ON v.user_id = m.user_id AND v.memory_id = m.memory_id
            WHERE m.user_id = ? AND v.encoder_version = ?"""
        params = [owner, encoder.ENCODER_VERSION]
        if query.scope == "session":
            sql += " AND m.session_id = ?"
            params.append(query.session_id)
        matches = []
        for key, content, embedding in db.execute(sql, params):
            score = encoder.similarity(needle, embedding)
            if score >= 0.22:
                matches.append((score, key, content))
        seen = {identity(text) for text in query.exclude}
        hits = []
        for score, key, content in sorted(matches, reverse=True):
            fingerprint = identity(content)
            if fingerprint not in seen:
                hits.append(MemoryHit(key, score))
                seen.add(fingerprint)
                if len(hits) == query.limit:
                    break
        return hits

    def remove(self, db, user_id: int, memory_ids: list[int]) -> None:
        owner = owner_key(user_id)
        db.executemany("DELETE FROM memory_vectors WHERE user_id = ? AND memory_id = ?",
                       ((owner, key) for key in memory_ids))
