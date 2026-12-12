"""Canonical SQLite records. Every caller supplies the transaction and owner."""
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .contracts import ConversationSnapshot, MemoryRecord, owner_key


def _record(row: sqlite3.Row) -> MemoryRecord:
    return MemoryRecord(row["memory_id"], int(row["user_id"]), row["session_id"], row["batch_id"],
                        row["event_index"], row["content"], datetime.fromisoformat(row["created_at"]),
                        datetime.fromisoformat(row["updated_at"]), json.loads(row["metadata"]))


class SQLiteMemoryRepository:
    def __init__(self, path: str | Path):
        if not str(path).strip() or str(path) == ":memory:":
            raise ValueError("Memory storage requires a file path")
        self.path = Path(path).expanduser()

    def prepare(self) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return
        os.close(fd)

    @contextmanager
    def transaction(self, *, write: bool):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def initialize(self, db):
        db.execute("""CREATE TABLE IF NOT EXISTS memory_batches (
            user_id TEXT NOT NULL, session_id TEXT NOT NULL, batch_id TEXT NOT NULL,
            PRIMARY KEY(user_id, session_id, batch_id)
        ) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS memories (
            memory_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL, session_id TEXT NOT NULL, batch_id TEXT NOT NULL,
            event_index INTEGER NOT NULL, content TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}',
            UNIQUE(user_id, memory_id), UNIQUE(user_id, session_id, batch_id, event_index),
            FOREIGN KEY(user_id, session_id, batch_id) REFERENCES memory_batches(user_id, session_id, batch_id)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS ix_memories_session ON memories(user_id, session_id, memory_id)")

    def has_batch(self, db, snapshot: ConversationSnapshot) -> bool:
        return db.execute("""SELECT 1 FROM memory_batches WHERE user_id = ? AND session_id = ? AND batch_id = ?""",
                          (owner_key(snapshot.user_id), snapshot.session_id, snapshot.snapshot_id)).fetchone() is not None

    def claim(self, db, snapshot: ConversationSnapshot) -> bool:
        inserted = db.execute("""INSERT INTO memory_batches(user_id, session_id, batch_id) VALUES (?, ?, ?)
            ON CONFLICT DO NOTHING""", (owner_key(snapshot.user_id), snapshot.session_id, snapshot.snapshot_id))
        return inserted.rowcount == 1

    def insert(self, db, snapshot: ConversationSnapshot, index: int, content: str) -> MemoryRecord:
        now = datetime.now(timezone.utc)
        cursor = db.execute("""INSERT INTO memories(user_id, session_id, batch_id, event_index, content,
            created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                            (owner_key(snapshot.user_id), snapshot.session_id, snapshot.snapshot_id,
                             index, content, now.isoformat(), now.isoformat()))
        return MemoryRecord(cursor.lastrowid, snapshot.user_id, snapshot.session_id, snapshot.snapshot_id,
                            index, content, now, now)

    def get(self, db, user_id: int, memory_id: int) -> MemoryRecord | None:
        row = db.execute("SELECT * FROM memories WHERE user_id = ? AND memory_id = ?",
                         (owner_key(user_id), memory_id)).fetchone()
        return _record(row) if row else None

    def list_user(self, db, user_id: int) -> list[MemoryRecord]:
        return [_record(row) for row in db.execute(
            "SELECT * FROM memories WHERE user_id = ? ORDER BY memory_id", (owner_key(user_id),))]

    def update(self, db, user_id: int, memory_id: int, content: str) -> MemoryRecord | None:
        cursor = db.execute("""UPDATE memories SET content = ?, updated_at = ?
            WHERE user_id = ? AND memory_id = ?""",
                            (content, datetime.now(timezone.utc).isoformat(), owner_key(user_id), memory_id))
        return self.get(db, user_id, memory_id) if cursor.rowcount else None

    def remove(self, db, user_id: int, memory_ids: list[int]) -> None:
        owner = owner_key(user_id)
        db.executemany("DELETE FROM memories WHERE user_id = ? AND memory_id = ?",
                       ((owner, key) for key in memory_ids))

    def forget_batches(self, db, user_id: int) -> None:
        db.execute("DELETE FROM memory_batches WHERE user_id = ?", (owner_key(user_id),))

    def excess_for_user(self, db, user_id: int, maximum: int) -> list[int]:
        return [r[0] for r in db.execute("""SELECT memory_id FROM memories WHERE user_id = ?
            ORDER BY memory_id DESC LIMIT -1 OFFSET ?""", (owner_key(user_id), maximum))]

    def global_excess(self, db, maximum: int) -> dict[int, list[int]]:
        victims: dict[int, list[int]] = {}
        for owner, key in db.execute("""SELECT user_id, memory_id FROM memories
                ORDER BY memory_id DESC LIMIT -1 OFFSET ?""", (maximum,)):
            victims.setdefault(int(owner), []).append(key)
        return victims
