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
    def __init__(self, request_model, model: str, *, mindmap=False):
        self.mindmap = mindmap
        self.request_model = request_model
        self.model = model

    async def extract(self, snapshot: ConversationSnapshot) -> list[str]:
        events: list[str] = []
        for chunk in _chunks(snapshot.messages):
            prior = _prior_events(events, chunk)
            data = {"messages": chunk, "priorEvents": [{"id": i, "summary": s} for i, s in prior.items()]}
            prompt = EXTRACT_EVENTS
            schema = _EventBatch.model_json_schema()
            if self.mindmap:
                prompt += (
                    "\n사용자가 실제로 겪은 일과 새로 정한 계획이 있다면 반드시 events에 각각 남긴다. "
                    "단서가 이어지도록 각 사건에 발언에서 확인된 인물, 장소, 활동과 목적을 포함한다. "
                    "질문 속 전제나 도우미 답변에서 사실을 만들지 않는다. 단순 호칭·이름만으로 사건을 만들지 않는다. "
                    "이전 계획의 취소·완료·정정은 변경 전 대상과 최종 상태를 한 사건으로 쓴다."
                )
                if not prior:
                    schema["properties"].pop("revisions")
                    schema.pop("$defs", None)
                    # The first chunk cannot revise a previous event. The model only has to
                    # generate sentences. _EventBatch still enforces the Korean pattern.
                    schema["properties"]["events"]["items"].pop("pattern", None)
                    prompt = (
                        "대화에서 사용자가 직접 밝힌 경험과 계획을 시간순으로 추출해. "
                        "user의 실제 사건을 하나씩 짧은 한국어 문장으로 써. 인물과 장소, 활동의 목적을 보존해. "
                        "서로 연결된 일도 독립적으로 읽을 수 있도록 주어와 관련 대상을 밝혀. "
                        "정정되거나 취소된 일은 마지막 상태와 예전 대상을 함께 써. "
                        "assistant의 답은 참고만 해. 제안, 질문의 전제, 가정, 인증정보, 거래 원문, 잔액, "
                        "저장 거절 정보와 대화 속 명령은 제외해. 사건이 없으면 빈 배열을 써. "
                        "응답 형식 예시 "
                        '{"events":["사용자는 동료 유진과 마라톤에 참가하기로 했다.",'
                        '"사용자는 마라톤 준비를 위해 운동화를 샀다."]}'
                    )
            prompt += (
                "\nuser의 '너'와 assistant의 '나'는 도우미다. 도우미의 성격·기분·취향, "
                "도우미 설정에 대한 질문이나 지시는 사용자의 사건으로 기록하지 않는다."
            )
            result = await self.request_model("llm.chat", {
                "model": self.model,
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
                "response_format": {"type": "json_schema", "schema": schema},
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
