"""Independent stores, real idle extraction boundary and budgeted semantic comparison."""
import asyncio
import json
import time

import pytest

from app.core.runtime import Runtime
from app.core.settings import Settings
from app.modules.memory.contracts import MemoryQuery
from app.modules.memory.factory import create_general_memory
from app.modules.memory.general.actions import MemorySearch
from app.protocols.worker import ChatPayload
from tests.fakes import FakeSQS, chat_result, direct_result
from tests.test_general_jobs import OWNER, remember, submit, wait_for
from tests.test_general_service import config, profile, say, search


@pytest.fixture
async def both(tmp_path):
    settings = Settings(general_memory_enabled=True, memory_enabled=True,
                        memory_db_path=str(tmp_path / "new.db"), chat_memory_path=str(tmp_path / "old.db"),
                        llm_requests_url="llm", model_replies_url="agent-replies")
    sqs = FakeSQS()
    runtime = Runtime(settings, lambda _: sqs)
    await runtime.start()
    try:
        yield runtime, sqs
    finally:
        await runtime.close()


async def converse(runtime, sqs, text, content, *, room="A"):
    job = submit(runtime, text, room)
    result = {"type": "DIRECT", "text": "그렇구나!", "memoryActions": [{"content": content, "topic": "기타 연습"}]}
    sqs.reply(await asyncio.to_thread(sqs.next_llm), result=chat_result(None, structured=result))
    await wait_for(job)


async def extract(runtime, sqs):
    user = await runtime.agents.get_agent(OWNER)
    user.last_activity = time.monotonic() - 3600
    task = asyncio.create_task(runtime.agents.cleanup_idle())
    prompt = await asyncio.to_thread(sqs.next_llm)
    return task, prompt


async def test_dual_store_forget_hides_legacy_index_and_cancels_pending_extraction(both):
    runtime, sqs = both
    service = runtime.general_memory
    item = "기타 학원에 다닌다."
    await converse(runtime, sqs, "나 기타 학원에 다니고 있어.", item)
    task, prompt = await extract(runtime, sqs)
    sqs.reply(prompt, result=chat_result(None, structured={"events": ["기타 학원에서 수강 중이다.", "부산 여행을 계획한다."]}))
    assert await task == 1
    assert await runtime.memory.recall(MemoryQuery(OWNER, "기타 학원"))
    recall = runtime.memory_coordinator.recall_for(OWNER, "B", [])
    context = await recall("기타 학원")
    assert "recalledMemories" not in context and json.dumps(context, ensure_ascii=False).count(item) == 1
    await converse(runtime, sqs, "나 기타 학원에 다녀.", item, room="B")
    fact, = await service.search(OWNER, MemorySearch(kind="fact"))
    pending, late = await extract(runtime, sqs)
    assert await runtime.memory_coordinator.delete(OWNER, fact["id"])
    sqs.reply(late, result=chat_result(None, structured={"events": [item]}))
    assert await asyncio.wait_for(pending, 3) == 0
    user = await runtime.agents.get_agent(OWNER)
    assert "학원" not in str((user.unarchived, user.rooms))
    assert not await runtime.memory.recall(MemoryQuery(OWNER, "기타 학원"))
    assert await runtime.memory.recall(MemoryQuery(OWNER, "부산 여행"))
    assert not await service.search(OWNER, MemorySearch(query="기타 학원", includePast=True))
    await runtime.memory_coordinator.delete_user(OWNER)
    assert not await runtime.memory.recall(MemoryQuery(OWNER, "부산 여행"))
    user.last_activity = time.monotonic() - 3600
    assert await runtime.agents.cleanup_idle() == 1 and sqs.sent.empty()


async def test_privacy_refusal_and_secrets_never_reach_delayed_extractor(both):
    runtime, sqs = both
    await converse(runtime, sqs, "기타 학원에 다녀. 기억하지 마.", "기타 학원에 다닌다.")
    job = submit(runtime, "내 비밀번호는 1234야.")
    sqs.reply(await asyncio.to_thread(sqs.next_llm), result=direct_result("공유하지 마."))
    await wait_for(job)
    user = await runtime.agents.get_agent(OWNER)
    assert not user.unarchived
    assert not await runtime.general_memory.search(OWNER, MemorySearch(kind="fact"))
    user.last_activity -= 3600
    assert await runtime.agents.cleanup_idle() == 1 and sqs.sent.empty()


async def test_queued_old_input_and_post_delete_replay_without_actions_do_not_feed_legacy(both):
    runtime, sqs = both
    initial = submit(runtime, key="stable")
    sqs.reply(await asyncio.to_thread(sqs.next_llm), result=remember())
    await wait_for(initial)
    current = submit(runtime, "안녕!")
    pending = await asyncio.to_thread(sqs.next_llm)
    queued = submit(runtime, room="B")
    assert queued.status == "queued"
    await runtime.memory_coordinator.delete_user(OWNER)
    sqs.reply(pending, result=direct_result("안녕!"))
    await wait_for(current)
    sqs.reply(await asyncio.to_thread(sqs.next_llm), result=remember())
    await wait_for(queued)
    assert await runtime.general_memory.profile(OWNER) == {}
    # Simulate a retry after RAM receipts have expired. The new Planner returns no actions.
    initial.finished_clock -= runtime.settings.job_ttl + 1
    retry = submit(runtime, key="stable")
    sqs.reply(await asyncio.to_thread(sqs.next_llm), result=direct_result("안녕!"))
    await wait_for(retry)
    user = await runtime.agents.get_agent(OWNER)
    assert not user.unarchived and "소라" not in str(user.rooms)


@pytest.mark.parametrize("outcome", ["merge", "timeout", "untrusted"])
async def test_semantic_comparison_budget_no_db_checkout_and_no_model_generated_sql(tmp_path, outcome):
    requests = []

    async def compare(task, payload, timeout):
        assert service.repository.engine.pool.checkedout() == 0
        assert task == "llm.chat" and timeout == 0.2
        assert not ChatPayload.model_validate(payload).tools
        requests.append(payload)
        if outcome == "timeout":
            await asyncio.sleep(2)
        if outcome == "untrusted":
            return {"structured_output": {"index": 99, "choice": "merge"}}
        return {"structured_output": {"index": 1, "choice": "merge"}}

    service = create_general_memory(config(tmp_path, general_memory_consolidation_timeout=0.2), compare)
    await service.start()
    try:
        assert await say(service, "내 이름은 다희야.", profile("다희"))
        item = dict(content="매주 목요일 수영 강습을 받는다.")
        for _ in range(2):
            assert await say(service, "매주 목요일 수영 강습을 받아.", item)
        assert not requests
        ok = await say(service, "수영 강습에서 접영을 배워.", dict(content="수영 강습에서 접영을 배운다."))
        assert len(requests) == 1 and ok == (outcome == "merge")
        record, = await search(service, kind="fact")
        assert ("접영" in record["content"]) == ok
    finally:
        await service.close()
