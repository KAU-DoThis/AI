"""Opt-in quality smoke test. Only synthetic turns go to a locally installed model."""
import asyncio
import http.client
import json
import os

import pytest

from app.core.runtime import Runtime
from app.core.settings import Settings
from app.modules.memory.general.actions import MemorySearch
from tests.fakes import FakeSQS, chat_result
from tests.test_general_jobs import OWNER, submit, wait_for

MODEL = os.environ.get("GENERAL_MEMORY_TEST_LOCAL_MODEL")


def local_decision(payload):
    """Test double for just the Worker transport. No provider in the runtime or model download."""
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=110)
    try:
        conn.request("GET", "/api/tags")
        local = json.load(conn.getresponse())["models"]
        assert any(row["name"] == MODEL and row.get("size", 0) > 1_000_000_000 for row in local)
        request = {"model": MODEL, "messages": payload["messages"], "stream": False, "think": False,
                   "format": payload["response_format"]["schema"],
                   "options": {"temperature": 0, "seed": 42, "num_ctx": 8192, "num_predict": 1024}}
        conn.request("POST", "/api/chat", json.dumps(request).encode(), {"Content-Type": "application/json"})
        result = json.load(conn.getresponse())
        assert "message" in result, result.get("error")
        try:
            return json.loads(result["message"]["content"])
        except json.JSONDecodeError:
            pytest.fail("Invalid synthetic model output " + result["message"]["content"][:480])
    finally:
        conn.close()


@pytest.mark.skipif(not MODEL, reason="Opt-in local LLM quality test requires GENERAL_MEMORY_TEST_LOCAL_MODEL")
@pytest.mark.parametrize("statement,question,keyword", [
    ("내 이름은 민수야.", "내 이름이 뭐야?", "민수"),
    ("나 요즘 기타 배우고 있어.", "내가 요즘 배우는 악기가 뭐였지?", "기타"),
])
async def test_actual_local_planner_cross_room(tmp_path, statement, question, keyword):
    settings = Settings(llm_requests_url="llm", model_replies_url="agent-replies", memory_enabled=False,
                        general_memory_enabled=True, memory_db_path=str(tmp_path / "local.db"),
                        model_timeout=115, job_timeout=120)
    sqs = FakeSQS()
    runtime = Runtime(settings, lambda _: sqs)
    await runtime.start()
    try:
        for room, text in (("A", statement), ("B", question)):
            job = submit(runtime, text, room)
            request = await asyncio.to_thread(sqs.next_llm)
            decision = await asyncio.to_thread(local_decision, request["payload"])
            assert decision["type"] == "DIRECT", decision
            sqs.reply(request, result=chat_result(None, structured=decision))
            await wait_for(job)
            if "이름" in statement:
                assert (await runtime.general_memory.profile(OWNER)).get("profile.name") == keyword, decision
            else:
                hits = await runtime.general_memory.search(OWNER, MemorySearch(query=keyword, kind="fact"))
                assert hits and keyword in hits[0]["content"], decision
        assert keyword in job.result["text"]
    finally:
        await runtime.close()
