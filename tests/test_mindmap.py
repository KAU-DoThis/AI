"""Small, isolated checks. TEST_MINDMAP_PATH opts in to real offline D8 verification."""
import asyncio
import os
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from app.core.runtime import Runtime
from app.core.settings import Settings
from app.modules.memory.contracts import ConversationSnapshot, MemoryQuery
from app.modules.memory.engines.mindmap.engine import MindMapEngine, _recent
from app.modules.memory.engines.mindmap.schema_v1 import batches, events, nodes
from app.modules.memory.factory import create_general_memory, create_memory
from tests.fakes import FakeSQS, chat_result
from tests.test_general_coordinator import converse, extract
from tests.test_general_jobs import OWNER
from tests.test_general_service import say
from app.modules.memory.general.actions import MemorySearch

SOURCE = ["친구 소라와 섬 여행을 준비한다.", "소라가 함께 연습할 노래를 골랐다.",
          "어제 집에서 커피를 내렸다.", "다음 달 여행에 가져갈 카메라를 샀다."]


def config(tmp_path, **kwargs):
    return Settings(memory_db_path=str(tmp_path / "dual.sqlite"), memory_enabled=False,
                    mindmap_enabled=True, llm_requests_url="llm", model_replies_url="agent-replies", **kwargs)


def snap(uid=OWNER, batch="one"):
    return ConversationSnapshot(uid, "room", batch, [{"role": "user", "content": s} for s in SOURCE])


def fake_model(monkeypatch):
    class FakePolicy:
        def retrieve(self, q, recent, documents, limit):
            return [(i, 1.) for i in range(min(limit, len(documents)))], "sufficient_evidence"

    def load(self):
        self.status.update(state="ready")
        self.prefix = "Query: "
        self.model = FakePolicy()
        self.encoder.encode_mindmap = lambda texts: [[1.] + [0.] * 1023 for t in texts]
    monkeypatch.setattr(MindMapEngine, "load", load)


def rows(mm, table):
    with mm._repository.transaction(write=False) as db:
        return db.scalar(sa.select(sa.func.count()).select_from(table))


@pytest.mark.parametrize("gm,mm", [(False,False),(True,False),(False,True),(True,True)])
async def test_feature_matrix(tmp_path, monkeypatch, gm, mm):
    fake_model(monkeypatch)
    cfg = config(tmp_path, general_memory_enabled=gm).model_copy(update={"mindmap_enabled": mm})
    rt = Runtime(cfg, lambda _: FakeSQS())
    await rt.start()
    try:
        assert bool(rt.general_memory) == gm and bool(rt.memory) == mm
        assert rt.mindmap_status["state"] == ("ready" if mm else "disabled")
        assert cfg.chat_idle_seconds == 1800
        if mm:
            assert rt.memory.is_mindmap and rt.memory._recall_limit == 5
    finally:
        await rt.close()


@pytest.mark.parametrize("gm", [True, False])
async def test_missing_checkpoint_does_not_break_chat(tmp_path, gm):
    cfg = config(tmp_path, general_memory_enabled=gm, mindmap_model_path=str(tmp_path/"missing.pt"))
    rt = Runtime(cfg, lambda _: FakeSQS())
    await rt.start()
    try:
        assert rt.memory is None and rt.agents and rt.mindmap_status["state"] == "degraded"
        if gm:
            assert await say(rt.general_memory, SOURCE[0], {"content":SOURCE[0]})
    finally:
        await rt.close()


async def test_idle_capture_recall_failure_and_erasure(tmp_path, monkeypatch):
    fake_model(monkeypatch)
    cfg = config(tmp_path, general_memory_enabled=True, chat_idle_seconds=0.5)
    sqs = FakeSQS()
    rt = Runtime(cfg, lambda _: sqs)
    await rt.start()
    try:
        await converse(rt, sqs, "사용자는 기타 연습을 한다. 친구랑 악보도 골랐어.", "기타 연습을 한다.")
        mm, coord = rt.memory, rt.memory_coordinator
        assert rows(mm, events) == 0
        first = await coord.recall_for(OWNER, "B", [])("기타")
        assert first["memory"]["relevantFacts"]
        task, req = await extract(rt, sqs)
        sqs.reply(req, result=chat_result(None, structured={"events": ["기타 연습을 한다.", "친구랑 악보를 골랐다."]}))
        assert await task == 1 and rows(mm, nodes) == 2
        ctx = await coord.recall_for(OWNER, "B", [])("기타")
        assert ctx["recalledMemories"] == ["친구랑 악보를 골랐다."]
        assert mm.status["inferences"] == 1
        mm._engine.model.retrieve = lambda *_: 1 / 0
        degraded = await coord.recall_for(OWNER, "B", [])("기타")
        assert degraded.get("memory") and "recalledMemories" not in degraded
        assert mm.status["state"] == "degraded"
        await converse(rt, sqs, "기타 연습을 더 했어.", "기타 연습을 더 했다.", room="B")
        old, prompt = await extract(rt, sqs)
        fact = first["memory"]["relevantFacts"][0]
        assert await coord.delete(OWNER, fact["id"])
        sqs.reply(prompt, result=chat_result(None, structured={"events": ["기타 연습을 한다."]}))
        assert await asyncio.wait_for(old, 4) == 0
        assert not (await rt.agents.get_agent(OWNER)).unarchived
        with mm._repository.transaction(write=False) as db:
            assert not mm._repository.list_user(db, OWNER)
        await mm.rebuild_user(OWNER)
        await coord.delete_user(OWNER)
        assert all(rows(mm, t) == 0 for t in (events, nodes, batches))
    finally:
        await rt.close()


async def test_sql_round_trip_replay_isolation_and_disabled_erasure(tmp_path, monkeypatch):
    fake_model(monkeypatch)
    await verify_backend(config(tmp_path, general_memory_enabled=True))


async def verify_backend(cfg):
    async def open_service():
        mm = create_memory(cfg, AsyncMock())
        mm._extractor.extract = AsyncMock(return_value=SOURCE)
        await mm.start()
        return mm

    mm = await open_service()
    query = MemoryQuery(OWNER,"누구랑 여행을 준비하지?")
    try:
        assert await mm.remember(snap()) and await mm.remember(snap())
        assert mm._extractor.extract.await_count == 1
        assert not await mm.recall(MemoryQuery(OWNER+1,query.message))
        assert not await mm.recall(MemoryQuery(OWNER,query.message,"other","session"))
        assert len(await mm.recall(query)) == 4
    finally:
        await mm.close()
    gm = create_general_memory(cfg)
    await gm.start()
    try:
        mm = await open_service()
        try:
            assert (await mm.recall(query))[0].content == SOURCE[0]
            assert await say(gm, SOURCE[0], {"content":SOURCE[0]}, user=OWNER)
            item, = await gm.search(OWNER, MemorySearch(kind="fact"))
            # GM deletion while the auxiliary reader is disconnected.
            await gm.delete(OWNER,item["id"])
            await mm.rebuild_user(OWNER)
            assert not await mm.recall(query)
            assert await mm.remember(snap(batch="new"))
            assert len(await mm.recall(query)) == 4
            await gm.delete_user(OWNER)
            assert rows(mm, events) == rows(mm, nodes) == rows(mm, batches) == 0
        finally:
            await mm.close()
    finally:
        await gm.close()


async def test_mysql_round_trip(tmp_path, monkeypatch):
    port = os.environ.get("GENERAL_MEMORY_TEST_MYSQL_PORT")
    if not port:
        pytest.skip("Disposable local MySQL only")
    from tests.test_general_repository import _mysql, _config
    from alembic import command
    fake_model(monkeypatch)
    cfg = _mysql(int(port)).model_copy(update={"general_memory_enabled":True,"mindmap_enabled":True})
    command.upgrade(_config(cfg), "head")
    await verify_backend(cfg)


def test_status_is_internal_and_does_not_expose_events(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app

    fake_model(monkeypatch)
    monkeypatch.setenv("FINTRIS_INTERNAL_TOKEN", "local-status-test")
    app = create_app(config(tmp_path, general_memory_enabled=True), lambda _: FakeSQS())
    with TestClient(app) as client:
        url = "/internal/ai/memory/status"
        assert client.get(url).status_code == 401
        status = client.get(url, headers={"X-Internal-Token":"local-status-test"}).json()
        assert status["generalState"] == status["mindmap"]["state"] == "ready"
        assert "memory_id" not in str(status)


async def test_first_extraction_only_offers_new_events():
    from app.modules.memory.extraction.llm import LLMMemoryExtractor

    worker = AsyncMock(return_value={"structured_output":{"events":[SOURCE[0]]}})
    extracted = await LLMMemoryExtractor(worker, "local", mindmap=True).extract(snap())
    assert extracted == [SOURCE[0]] and worker.await_count == 1
    schema = worker.await_args.args[1]["response_format"]["schema"]
    assert set(schema["properties"]) == {"events"}


def test_role_format():
    assert _recent('[{"role":"user","content":"안녕"},{"role":"assistant","content":"어서 와"}]') == "사용자 안녕\n초불이 어서 와"


async def test_real_d8_cpu(tmp_path):
    path = os.environ.get("TEST_MINDMAP_PATH")
    if not path:
        pytest.skip("Set TEST_MINDMAP_PATH and install offline Qwen dependencies")
    cfg = config(tmp_path, mindmap_model_path=path)
    mm = create_memory(cfg, AsyncMock())
    mm._extractor.extract = AsyncMock(return_value=SOURCE)
    await mm.start()
    try:
        assert mm._engine.model.training is False
        assert all(not p.requires_grad for p in mm._engine.model.parameters())
        assert await mm.remember(snap())
        hits = await mm.recall(MemoryQuery(OWNER, "나 누구랑 여행 가려고 했지?"))
        assert [r.content for r in hits] == [SOURCE[0], SOURCE[3]]
        assert mm.status["last_stop"] == "sufficient_evidence"
        assert not await mm.recall(MemoryQuery(OWNER + 1, "나 누구랑 여행 가려고 했지?"))
        assert mm.status["inferences"] == 1
    finally:
        await mm.close()
