"""Owner-scoped memory records and extension points. Engines share the repository transaction."""
from __future__ import annotations

import unicodedata
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol, TypeVar

from pydantic import StringConstraints

Scope = Literal["user", "session"]
EventText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1,
                                          max_length=320, pattern=r"^[^\r\n]*[가-힣][^\r\n]*$")]


def owner_key(user_id: int) -> str:
    # HTTP allows positive integers beyond SQLite's signed 64-bit INTEGER range.
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("A positive user_id is required")
    return str(user_id)


def identity(content: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", content.strip()[:1000]).casefold().split())


@dataclass(frozen=True)
class ConversationSnapshot:
    user_id: int
    session_id: str
    snapshot_id: str
    messages: list[dict[str, str]]

    def __post_init__(self):
        owner_key(self.user_id)
        if any(not isinstance(s, str) or not s.strip() for s in (self.session_id, self.snapshot_id)):
            raise ValueError("Session and snapshot identifiers are required")


@dataclass(frozen=True)
class MemoryQuery:
    user_id: int
    message: str
    session_id: str | None = None
    scope: Scope | None = None  # None uses the configured default.
    limit: int | None = None
    recent_context: str | None = None
    exclude: frozenset[str] = frozenset()

    def __post_init__(self):
        owner_key(self.user_id)
        if self.scope not in (None, "user", "session"):
            raise ValueError("Unknown memory scope")
        if self.scope == "session" and not (isinstance(self.session_id, str) and self.session_id.strip()):
            raise ValueError("Session-scoped search requires a session_id")
        if self.limit is not None and (type(self.limit) is not int or self.limit < 1):
            raise ValueError("Memory limit must be positive")


@dataclass(frozen=True)
class MemoryRecord:
    memory_id: int
    user_id: int
    session_id: str
    batch_id: str
    event_index: int
    content: str
    created_at: datetime
    updated_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MemoryHit:
    memory_id: int
    score: float | None = None


class MemoryExtractor(Protocol):
    async def extract(self, snapshot: ConversationSnapshot) -> list[str]: ...


Tx = TypeVar("Tx")


class MemoryEngine(Protocol[Tx]):
    """All synchronous methods run on a worker within the caller's transaction."""
    def initialize(self, tx: Tx) -> None: ...
    def index(self, tx: Tx, user_id: int, records: list[MemoryRecord]) -> None: ...
    def search(self, tx: Tx, query: MemoryQuery) -> list[MemoryHit]: ...
    def remove(self, tx: Tx, user_id: int, memory_ids: list[int]) -> None: ...


class MemoryRepository(Protocol[Tx]):
    def prepare(self) -> None: ...
    def transaction(self, *, write: bool) -> AbstractContextManager[Tx]: ...
    def initialize(self, tx: Tx) -> None: ...
    def has_batch(self, tx: Tx, snapshot: ConversationSnapshot) -> bool: ...
    def claim(self, tx: Tx, snapshot: ConversationSnapshot) -> bool: ...
    def insert(self, tx: Tx, snapshot: ConversationSnapshot, index: int, content: str) -> MemoryRecord: ...
    def get(self, tx: Tx, user_id: int, memory_id: int) -> MemoryRecord | None: ...
    def list_user(self, tx: Tx, user_id: int) -> list[MemoryRecord]: ...
    def update(self, tx: Tx, user_id: int, memory_id: int, content: str) -> MemoryRecord | None: ...
    def remove(self, tx: Tx, user_id: int, memory_ids: list[int]) -> None: ...
    def forget_batches(self, tx: Tx, user_id: int) -> None: ...
    def excess_for_user(self, tx: Tx, user_id: int, maximum: int) -> list[int]: ...
    def global_excess(self, tx: Tx, maximum: int) -> dict[int, list[int]]: ...
