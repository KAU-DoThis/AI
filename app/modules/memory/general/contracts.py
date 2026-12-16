"""Detached owner snapshots. No database resources are held during inference."""
from dataclasses import dataclass, field
from datetime import date, datetime


class ConflictError(Exception):
    """The proposed change is based on obsolete or partially replayed input."""


@dataclass
class Record:
    id: str
    kind: str
    content: str
    status: str
    session_id: str
    source_id: str
    created_at: datetime
    updated_at: datetime
    version: int = 1
    topic_id: str | None = None
    title: str | None = None
    key: str | None = None
    keywords: tuple[str, ...] = ()
    valid_from: date | None = None
    valid_to: date | None = None
    scheduled_at: date | None = None
    replaces: str | None = None


@dataclass(frozen=True)
class Embedding:
    encoder: str
    version: str
    dimension: int
    data: bytes


@dataclass
class Snapshot:
    user_id: int
    version: int = 0
    epoch: int = 0
    records: dict[str, Record] = field(default_factory=dict)
    embeddings: dict[str, Embedding] = field(default_factory=dict)
