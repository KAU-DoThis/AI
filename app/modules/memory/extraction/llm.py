"""Extract event memories from the visible transcript of one host-selected session."""
import json
import re
from collections.abc import Iterator, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.errors import ServiceError
from ..contracts import ConversationSnapshot, EventText
from .prompts import EXTRACT_EVENTS

# Character and message limits bound both the encoded data and per-message overhead.
_CHUNK_CHARS = 10000
_CHUNK_MESSAGES = 48
_PRIOR_LIMIT = 16
_WORDS = re.compile(r"[^\W_]{2,}")


class _Revision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: int = Field(ge=1)
    summary: EventText


class _EventBatch(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    events: list[EventText] = Field(max_length=32)
    revisions: list[_Revision] = Field(default_factory=list, max_length=_PRIOR_LIMIT)


def _chunks(messages: Sequence[dict[str, str]]) -> Iterator[list[dict]]:
    chunk = []
    chars = 0
    for index, message in enumerate(messages, start=1):
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant"):
            raise ServiceError("INVALID_SESSION_TRANSCRIPT")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip() or message.get("tool_calls"):
            raise ServiceError("INVALID_SESSION_TRANSCRIPT")
        for offset in range(0, len(content), _CHUNK_CHARS):
            piece = content[offset:offset + _CHUNK_CHARS]
            if chars + len(piece) > _CHUNK_CHARS or len(chunk) >= _CHUNK_MESSAGES:
                yield chunk
                chunk, chars = [], 0
            chunk.append({"message": index, "role": message["role"], "content": piece})
            chars += len(piece)
    if chunk:
        yield chunk


def _prior_events(events: list[str], chunk: list[dict]) -> dict[int, str]:
    indexed = list(enumerate(events, start=1))
    if len(events) <= _PRIOR_LIMIT:
        return dict(indexed)
    # Keep recent events for continuity and include older events mentioned again by name.
    recent_count = _PRIOR_LIMIT // 2
    words = set(_WORDS.findall(" ".join(m["content"] for m in chunk).casefold()))
    ranked = sorted(indexed[:-recent_count],
                    key=lambda item: (len(words.intersection(_WORDS.findall(item[1].casefold()))), item[0]),
                    reverse=True)
    return dict(sorted(ranked[:_PRIOR_LIMIT - recent_count] + indexed[-recent_count:]))


class LLMMemoryExtractor:
    def __init__(self, request_model, model: str):
        self.request_model = request_model
        self.model = model

    async def extract(self, snapshot: ConversationSnapshot) -> list[str]:
        events: list[str] = []
        for chunk in _chunks(snapshot.messages):
            prior = _prior_events(events, chunk)
            data = {"messages": chunk, "priorEvents": [{"id": i, "summary": s} for i, s in prior.items()]}
            result = await self.request_model("llm.chat", {
                "model": self.model,
                "messages": [{"role": "system", "content": EXTRACT_EVENTS},
                             {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
                "response_format": {"type": "json_schema", "schema": _EventBatch.model_json_schema()},
                "options": {"temperature": 0, "max_tokens": 4096},
            })
            try:
                batch = _EventBatch.model_validate(result["structured_output"])
            except (KeyError, TypeError, ValidationError):
                raise ServiceError("INVALID_MODEL_RESULT") from None
            updated = {r.id for r in batch.revisions}
            if len(updated) != len(batch.revisions) or not updated.issubset(prior):
                raise ServiceError("INVALID_MODEL_RESULT")
            for revision in batch.revisions:
                events[revision.id - 1] = revision.summary
            events.extend(batch.events)
            events = list(dict.fromkeys(events))
        return events
