"""Exercise actual chat admission, worker messages and SQLite across fresh runtimes."""
import json
import sqlite3
import struct
from contextlib import closing, contextmanager

import pytest
from fastapi.testclient import TestClient

from app.agent.mood import MOOD_PROMPTS
from app.core.settings import Settings
from app.main import create_app
from tests.conftest import TEST_TOKEN
from tests.fakes import FakeSQS, chat_result, direct_result, finished

CHAT = "/internal/ai/coach/chat"
OWNER = {"userId": 42, "sessionId": "goals"}


@contextmanager
def server(path):
    sqs = FakeSQS()
    settings = Settings(llm_requests_url="llm", model_replies_url="agent-replies", chat_memory_path=str(path))
    app = create_app(settings, lambda _: sqs)
    with TestClient(app, headers={"X-Internal-Token": TEST_TOKEN}) as client:
        yield client, sqs


def stored_events(path):
    with closing(sqlite3.connect(path)) as db:
        return [row[0] for row in db.execute("SELECT content FROM memories ORDER BY memory_id")]


def test_idle_archive_recalls_in_new_room_of_same_user_after_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("FINTRIS_INTERNAL_TOKEN", TEST_TOKEN)
    path = tmp_path / "data" / "memory.sqlite3"
    goal = "제주도 자전거 여행이 저축 목표야."
    preference = "그리고 월세는 매달 25일에 내."
    events = ["제주도 자전거 여행을 저축 목표로 정했다.", "월세 납부일은 매월 25일이다."]
    with server(path) as (client, sqs):
        first = client.post(CHAT, json={**OWNER, "text": goal, "mood": {"type": "angry"},
                                        "blocks": [{"blockId": 27, "name": "snapshot-only", "balance": 70000}]})
        stale = sqs.next_llm()
        assert MOOD_PROMPTS["angry"] in stale["payload"]["messages"][0]["content"]
        followup = client.post(CHAT, json={**OWNER, "requestId": "rent", "text": preference})
        assert followup.json()["jobId"] == first.json()["jobId"]
        sqs.reply(stale, result=direct_result("이전 응답"))
        final_reply = "여행 저축과 월세 일정을 확인했어요."
        sqs.reply(sqs.next_llm(), result=direct_result(final_reply))
        assert finished(client, first)["status"] == "completed"
        agents = client.app.state.runtime.agents
        assert client.portal.call(agents.cleanup_idle) == 0
        assert stored_events(path) == [] and sqs.sent.empty()
        user = client.portal.call(agents.get_agent, OWNER["userId"])
        user.last_activity -= 3600
        retiring = client.portal.start_task_soon(agents.cleanup_idle)
        summary_request = sqs.next_llm()
        transcript = summary_request["payload"]["messages"][-1]["content"]
        assert all(p not in str((user.rooms, user.unarchived, summary_request)) for p in MOOD_PROMPTS.values())
        assert '"mood"' not in transcript
        assert all(text in transcript for text in [goal, preference, final_reply])
        assert "snapshot-only" not in transcript and "이전 응답" not in transcript
        assert stored_events(path) == []
        sqs.reply(summary_request, result=chat_result(None, structured={"events": events}))
        assert retiring.result(timeout=3) == 1 and stored_events(path) == events
        assert client.portal.call(agents.get_agent, OWNER["userId"]) is None

    assert path.is_file()
    with server(path) as (client, sqs):
        question = "제주도 자전거 여행 목표는 뭐였지?"
        other = {**OWNER, "userId": 43}
        receipt = client.post(CHAT, json={**other, "text": question})
        planner = sqs.next_llm()
        assert planner["payload"]["messages"][-1] == {"role": "user", "content": question}
        sqs.reply(planner, result=direct_result("새 대화예요."))
        assert finished(client, receipt)["status"] == "completed"

        for query, event in zip([question, "월세 납부일은 언제야?"], events):
            receipt = client.post(CHAT, json={**OWNER, "sessionId": "new-room", "text": query})
            planner = sqs.next_llm()
            hits = json.loads(planner["payload"]["messages"][-1]["content"])["context"]["recalledMemories"]
            assert hits == [event]
            sqs.reply(planner, result=direct_result(event))
            assert finished(client, receipt)["result"] == {"text": event, "transfer": None}


def test_failed_and_cancelled_chats_do_not_supply_memories(monkeypatch, tmp_path):
    monkeypatch.setenv("FINTRIS_INTERNAL_TOKEN", TEST_TOKEN)
    path = tmp_path / "memory.sqlite3"
    query = "부산 마라톤 준비"
    with server(path) as (client, sqs):
        failed = client.post(CHAT, json={**OWNER, "text": query + " 실패 메시지"})
        sqs.reply(sqs.next_llm(), ok=False)
        assert finished(client, failed)["status"] == "failed"
        stopped = client.post(CHAT, json={**OWNER, "text": query + " 취소 메시지"})
        sqs.next_llm()
        url, scope = stopped.headers["Location"].split("?")
        assert client.post(url + "/cancel?" + scope).json()["status"] == "cancelled"
        agents = client.app.state.runtime.agents
        user = client.portal.call(agents.get_agent, OWNER["userId"])
        user.last_activity -= 3600
        assert client.portal.call(agents.cleanup_idle) == 1
        assert sqs.sent.empty() and stored_events(path) == []

    with server(path) as (client, sqs):
        check = client.post(CHAT, json={**OWNER, "text": query})
        planner = sqs.next_llm()
        assert planner["payload"]["messages"][-1]["content"] == query
        sqs.reply(planner, result=direct_result("어떤 준비를 할까요?"))
        assert finished(client, check)["status"] == "completed"


@pytest.mark.parametrize("read_error", [sqlite3.OperationalError, struct.error])
def test_read_failure_preserves_chat_and_logs_no_private_text(queue_api, monkeypatch, caplog, read_error):
    client, sqs = queue_api

    def unavailable(*args, **kwargs):
        raise read_error("private-storage-detail")

    monkeypatch.setattr("app.modules.memory.engines.vector.engine.VectorMemoryEngine.search", unavailable)
    receipt = client.post(CHAT, json={**OWNER, "text": "일반 질문"})
    planner = sqs.next_llm()
    assert planner["payload"]["messages"][-1]["content"] == "일반 질문"
    sqs.reply(planner, result=direct_result("안녕하세요."))
    assert finished(client, receipt)["status"] == "completed"
    assert "Chat memory read failed" in caplog.text and "private-storage-detail" not in caplog.text
