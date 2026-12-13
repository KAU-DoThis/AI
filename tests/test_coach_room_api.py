import json

import pytest

from tests.fakes import finished, chat_result

ROOM_PATH = "/internal/ai/coach/room"
ROOM_RESULT = {"greeting": "반가워!", "suggestions": ["블록 보여줘", "목표 확인해줘", "잔액 알려줘"]}


@pytest.fixture
def room_context():
    return {
        "userId": 42,
        "sessionId": "room-session-test",
        "blocks": [
            {"blockId": 10, "name": "생활비", "balance": 150000, "statusSubLabel": "예산 안에서 사용 중"},
            {"blockId": 11, "name": "여행", "balance": 200000},
        ],
        "waitingFunds": [{"waitingFundId": 20, "amount": 100000, "label": "급여"}],
    }



@pytest.mark.parametrize("empty", [True, False])
def test_room_generates_from_current_context(queue_api, room_context, empty):
    client, sqs = queue_api
    if empty:
        room_context.update(blocks=[], waitingFunds=[])
    response = client.post(ROOM_PATH, json=room_context)
    queue, envelope = sqs.sent.get(timeout=1)
    payload = envelope["payload"]
    assert queue == "llm" and payload["response_format"]["type"] == "json_schema"
    context = json.loads(payload["messages"][1]["content"])
    assert not payload["tools"] and "sessionId" not in context and "userId" not in context
    assert len(context["blocks"]) == len(room_context["blocks"])
    if not empty:
        assert context["blocks"][0] == {"name": "생활비", "balance": 150000}
    sqs.reply(envelope, result=chat_result(None, structured=ROOM_RESULT))
    snapshot = finished(client, response)
    assert snapshot["result"] == ROOM_RESULT
    assert snapshot["details"] is None and snapshot["progress"] is None


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("userId", True),
        ("userId", 0),
        ("sessionId", "  "),
        ("blocks", None),
        ("waitingFunds", None),
        ("waitingFunds", [{"waitingFundId": 1, "amount": -1}]),
    ],
)
def test_invalid_context_is_rejected_before_provider(
    queue_api, room_context, field, invalid_value
):
    client, sqs = queue_api
    room_context[field] = invalid_value
    assert client.post(ROOM_PATH, json=room_context).status_code == 422
    assert sqs.sent.empty()


@pytest.mark.parametrize("field", ["blocks", "waitingFunds"])
def test_context_lists_are_required(queue_api, room_context, field):
    client, sqs = queue_api
    del room_context[field]
    assert client.post(ROOM_PATH, json=room_context).status_code == 422
    assert sqs.sent.empty()


def test_validation_error_does_not_echo_financial_snapshot(queue_api, room_context):
    client, sqs = queue_api
    room_context["waitingFunds"][0]["description"] = "PRIVATE_FINANCIAL_DETAIL_912"
    del room_context["blocks"]
    response = client.post(ROOM_PATH, json=room_context)
    assert response.status_code == 422
    assert "PRIVATE_FINANCIAL_DETAIL_912" not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "blocks"]
    assert set(response.json()["detail"][0]) == {"loc", "type", "msg"}
    assert sqs.sent.empty()



@pytest.mark.parametrize("output", [None, {}, {"greeting": " ", "suggestions": ["a","b","c"]},
                                    {"greeting": "hello", "suggestions": ["a","a","b"]},
                                    {"greeting": "hello", "suggestions": ["a","b"]}])
def test_invalid_output_fails_job(queue_api, room_context, output):
    client, sqs = queue_api
    response = client.post(ROOM_PATH, json=room_context)
    _, envelope = sqs.sent.get(timeout=1)
    sqs.reply(envelope, result=chat_result(None, structured=output))
    snapshot = finished(client, response)
    assert snapshot["status"] == "failed" and snapshot["result"] is None


def test_unconfigured_room(client, room_context):
    assert client.post(ROOM_PATH, json=room_context).status_code == 503
