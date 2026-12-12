import json
from unittest.mock import AsyncMock

import pytest

from app.core.errors import ServiceError
from app.protocols.worker import REQUEST, validate_result
from app.modules.memory.contracts import ConversationSnapshot
from app.modules.memory.extraction import llm
from app.modules.memory.extraction.llm import LLMMemoryExtractor


async def extract(ask, user_id, session_id, messages):
    snapshot = ConversationSnapshot(user_id, session_id, "archive", messages)
    return await LLMMemoryExtractor(ask, "primary").extract(snapshot)


def user(text):
    return {"role": "user", "content": text}


def read_input(call):
    return json.loads(call.args[1]["messages"][1]["content"])


@pytest.mark.parametrize("events", [[], ["사용자가 제주 여행 예산을 정했다.", "사용자는 노트북 구매를 보류했다."]])
async def test_real_worker_schema_supports_zero_or_multiple_independent_events(events):
    ask = AsyncMock(return_value={"structured_output": {"events": events}})
    transcript = [user("제주도 여행 예산을 정했어."), {"role": "assistant", "content": "알겠어요."},
                  user("노트북은 보류할래.")]
    output = await extract(ask, 8765, "private-session-key", transcript)
    assert output == events
    task, payload = ask.await_args.args
    envelope = REQUEST.validate_python({"version": 1, "task": task, "request_id": "3822ab66-1153-464a-a222-34bd295824bf",
                                        "reply_to": "replies", "expires_at": 2000000000, "payload": payload})
    validate_result(envelope, {"content": None, "tool_calls": [], "finish_reason": "stop",
                               "structured_output": {"events": events}})
    assert task == "llm.chat" and payload["model"] == "primary" and not payload.get("tools")
    data = read_input(ask.await_args)
    assert [m["content"] for m in data["messages"]] == [m["content"] for m in transcript]
    assert data["priorEvents"] == []
    assert "private-session-key" not in str(payload) and "8765" not in str(payload)


async def test_later_chunk_can_correct_one_event_and_keeps_every_unmentioned_event(monkeypatch):
    monkeypatch.setattr(llm, "_CHUNK_MESSAGES", 1)
    initial = [f"사용자가 서로 다른 일정 {i}을 정했다." for i in range(32)]
    middle = [f"사용자가 별도 경험 {i}을 기록했다." for i in range(32)]
    final, changed = "사용자가 새 자전거를 주문했다.", "마지막 준비 일정은 취소됐다."
    ask = AsyncMock(side_effect=[
        {"structured_output": {"events": initial}},
        {"structured_output": {"events": middle}},
        {"structured_output": {"events": [final], "revisions": [{"id": 64, "summary": changed}]}},
    ])
    result = await extract(ask, 1, "s", [user("첫날"), user("중간"), user("마지막 날")])
    assert ask.await_count == 3 and len(read_input(ask.await_args)["priorEvents"]) <= 16
    assert result == [*initial, *middle[:-1], changed, final]


async def test_long_utterance_is_split_without_truncating_tail_or_losing_role():
    text = "처음" + "한" * llm._CHUNK_CHARS + "마지막 요청"
    ask = AsyncMock(return_value={"structured_output": {"events": []}})
    assert await extract(ask, 1, "s", [user(text)]) == []
    pieces = [m for call in ask.await_args_list for m in read_input(call)["messages"]]
    assert len(pieces) > 1
    assert "".join(m["content"] for m in pieces) == text
    assert all(m["role"] == "user" and m["message"] == 1 for m in pieces)


@pytest.mark.parametrize("result", [
    {}, {"structured_output": "plaintext"}, {"structured_output": {"events": "one"}},
    {"structured_output": {"events": [" "]}}, {"structured_output": {"events": ["a" * 321]}},
    {"structured_output": {"events": ["사용자: 질문\n도우미: 답변"]}},
    {"structured_output": {"events": [], "revisions": [{"id": 1, "summary": "임의 갱신"}]}},
])
async def test_rejects_malformed_result_and_unknown_revision(result):
    ask = AsyncMock(return_value=result)
    with pytest.raises(ServiceError, match="INVALID_MODEL_RESULT"):
        await extract(ask, 1, "s", [user("사용자 발언")])


async def test_model_can_select_a_complete_goal_stated_in_one_sentence():
    goal = "올해 안에 제주 자전거 여행 경비를 모으기로 했다."
    ask = AsyncMock(return_value={"structured_output": {"events": [goal]}})
    assert await extract(ask, 1, "s", [user(goal)]) == [goal]


async def test_transport_failure_after_partial_extraction_surfaces_to_caller(monkeypatch):
    monkeypatch.setattr(llm, "_CHUNK_MESSAGES", 1)
    ask = AsyncMock(side_effect=[{"structured_output": {"events": ["처음으로 달리기 대회에 신청했다."]}},
                                 ServiceError("MODEL_TIMEOUT")])
    with pytest.raises(ServiceError, match="MODEL_TIMEOUT"):
        await extract(ask, 1, "s", [user("마라톤 신청했어"), user("이어서")])
