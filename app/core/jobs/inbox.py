from __future__ import annotations

from dataclasses import dataclass, field
from uuid import uuid4


@dataclass(frozen=True)
class ChatMessage:
    seq: int
    text: str
    message_id: str = field(default_factory=lambda: str(uuid4()))
    request_key: str | None = None


class ChatInbox:
    """One ordered input stream, owned by the Job's event loop until retention expires."""

    def __init__(self):
        self.messages: list[ChatMessage] = []
        self.applied = 0
        self.characters = 0
        self.memory_invalidated = False

    @property
    def version(self):
        return len(self.messages)

    def append(self, text: str, *, request_key: str | None = None) -> ChatMessage:
        message = ChatMessage(self.version + 1, text, request_key=request_key)
        self.messages.append(message)
        self.characters += len(text)
        return message

    def mark_applied(self, version: int):
        if not self.applied <= version <= self.version:
            raise ValueError("Input cursor outside the accepted range")
        self.applied = version
