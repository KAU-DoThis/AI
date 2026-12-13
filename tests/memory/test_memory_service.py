import asyncio
import os
import sqlite3
import threading
from contextlib import closing
from unittest.mock import AsyncMock

import pytest

from app.agent.chat_manager import AgentManager
from app.core.settings import Settings
from app.modules.agent.contracts import ModelReply
from app.modules.agent.simple_agent import SimpleAgent
from app.modules.memory.contracts import ConversationSnapshot, MemoryHit, MemoryQuery
from app.modules.memory.engines.vector.engine import VectorMemoryEngine
from app.modules.memory.factory import create_memory
from app.modules.memory.repository import SQLiteMemoryRepository
from app.modules.memory.service import MemoryService
from app.schemas.coach_chat import CoachChatRequest


class Extractor:
    async def extract(self, snapshot):
        return [message["content"] for message in snapshot.messages]


def snapshot(owner, room, batch, *events):
    return ConversationSnapshot(owner, room, batch, [{"role": "user", "content": event} for event in events])


async def service(path, *, engine=None, extractor=None, **settings):
    memory = MemoryService(SQLiteMemoryRepository(path), engine or VectorMemoryEngine(),
                           extractor or Extractor(), **settings)
    await memory.start()
    return memory


async def test_owner_scoped_read_update_delete_and_concurrent_sessions(tmp_path):
    memory = await service(tmp_path / "store.db")
    a, b = 2**70, 13
    piano, bike = "재즈 피아노를 연습한다.", "자전거로 출퇴근한다."
    room = " room' OR 1=1 --"
    await asyncio.gather(memory.remember(snapshot(a, room, "one", piano)),
                         memory.remember(snapshot(b, room, "one", piano)),
                         memory.remember(snapshot(a, "two", "one", bike)))
    (mine,), (theirs,) = await asyncio.gather(memory.recall(MemoryQuery(a, "재즈 피아노", "three")),
                                             memory.recall(MemoryQuery(b, "재즈 피아노", room)))
    assert mine.user_id == a and theirs.user_id == b and mine.memory_id != theirs.memory_id
    assert mine.content == theirs.content == piano and mine.session_id == room
    assert await memory.recall(MemoryQuery(a, "피아노", room.strip(), scope="session")) == []
    assert await memory.recall(MemoryQuery(a, "피아노", room, scope="session")) == [mine]
    assert await memory.get(a, theirs.memory_id) is None
    assert not await memory.update(a, theirs.memory_id, "다른 사용자의 수정.")
    await memory.delete(a, theirs.memory_id)
    assert await memory.get(b, theirs.memory_id) == theirs
    assert await memory.update(a, mine.memory_id, "비올라 연주회 일정을 정했다.")
    assert await memory.recall(MemoryQuery(a, "재즈 피아노")) == []
    assert (await memory.recall(MemoryQuery(a, "비올라 연주회")))[0].updated_at >= mine.updated_at
    await memory.delete_user(a)
    assert await memory.recall(MemoryQuery(a, "비올라 연주회")) == []
    assert await memory.get(b, theirs.memory_id) == theirs


@pytest.mark.parametrize("owner", [None, -1, 0, True, "12"])
async def test_invalid_owner_has_no_search_or_delete_fallback(owner, tmp_path):
    with pytest.raises(ValueError):
        MemoryQuery(owner, "검색")
    with pytest.raises(ValueError):
        snapshot(owner, "r", "s", "내용")
    memory = await service(tmp_path / "memory.db")
    with pytest.raises(ValueError):
        await memory.delete_user(owner)
    with pytest.raises(ValueError):
        MemoryQuery(1, "검색", scope="session")


async def test_idempotency_even_after_eviction_and_empty_batch(tmp_path):
    path = tmp_path / "store.db"
    memory = await service(path, max_per_user=2, max_total=3)
    first = snapshot(1, "s", "one", "첫째", "둘째", "셋째")
    await asyncio.gather(*(memory.remember(first) for _ in range(4)))
    await memory.remember(snapshot(2, "s", "other", "다른 사용자"))
    await memory.remember(snapshot(1, "s", "two", "넷째", "다섯째"))
    await memory.remember(snapshot(1, "s", "one", "재처리 방지"))
    await memory.remember(snapshot(3, "s", "empty"))
    await memory.remember(snapshot(3, "s", "empty", "빈 결과도 확정"))
    with closing(sqlite3.connect(path)) as db:
        def rows():
            assert db.execute("SELECT count(*) FROM memory_vectors").fetchone()[0] == 3
            return list(db.execute("SELECT user_id, content FROM memories ORDER BY memory_id"))
        assert rows() == [("2", "다른 사용자"), ("1", "넷째"), ("1", "다섯째")]
        await memory.remember(snapshot(3, "s", "new", "전체 한도"))
        assert rows() == [("1", "넷째"), ("1", "다섯째"), ("3", "전체 한도")]


async def test_encoder_ranking_normalized_exclusion_and_rebuild(tmp_path):
    path = tmp_path / "index.db"
    memory = await service(path)
    await memory.remember(snapshot(1, "방", "첫째", "나는 매운 음식을 좋아해.", "내 이름은 민수야."))
    await memory.remember(snapshot(1, "방", "둘째", "커피 원두", "커피  원두", "커피 원두 취향", "커피 원두 선물",
                                   "커피 원두 구매"))
    async def contents(text, **kwargs):
        return [r.content for r in await memory.recall(MemoryQuery(1, text, **kwargs))]
    assert await contents("내가 좋아하는 음식이 뭐였지?") == ["나는 매운 음식을 좋아해."]
    assert await contents("내 이름 기억해?") == ["내 이름은 민수야."]
    assert await contents("좋아하는 음악이 뭐였지?") == []
    assert set(await contents("커피 원두", exclude=frozenset([" 커피  원두 "]))) == {"커피 원두 취향", "커피 원두 선물", "커피 원두 구매"}
    before = await contents("커피 원두")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM memory_vectors")
    await memory.rebuild_user(1)
    assert await contents("커피 원두") == before
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE memory_vectors SET encoder_version = -1, embedding = X'00'")
    reopened = await service(path)
    assert [r.content for r in await reopened.recall(MemoryQuery(1, "커피 원두"))] == before


class FakeMemoryEngine:
    """A transactional test index with a deliberately over-inclusive result mode."""
    def __init__(self):
        self.extra = []
        self.fail = False

    def initialize(self, db):
        db.execute("CREATE TABLE IF NOT EXISTS fake_index (owner TEXT, id INTEGER PRIMARY KEY)")

    def index(self, db, user_id, records):
        db.executemany("INSERT OR REPLACE INTO fake_index VALUES (?, ?)",
                       [(str(user_id), r.memory_id) for r in records])
        if self.fail:
            raise RuntimeError("index failure")

    def search(self, db, query):
        keys = db.execute("SELECT id FROM fake_index WHERE owner = ? ORDER BY id", (str(query.user_id),))
        return self.extra + [MemoryHit(row[0]) for row in keys]

    def remove(self, db, user_id, keys):
        db.executemany("DELETE FROM fake_index WHERE owner = ? AND id = ?", [(str(user_id), k) for k in keys])


async def test_engine_substitution_host_checks_and_rollback(tmp_path):
    path = tmp_path / "alt.db"
    engine = FakeMemoryEngine()
    memory = await service(path, engine=engine)
    engine.fail = True
    source = snapshot(7, "first", "snapshot", "제주도 저축")
    with pytest.raises(RuntimeError):
        await memory.remember(source)
    with closing(sqlite3.connect(path)) as db:
        for table in ("memories", "memory_batches", "fake_index"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    engine.fail = False
    await memory.remember(source)
    await memory.remember(snapshot(8, "first", "snapshot", "다른 사용자의 사적인 기억"))
    mine, = await memory.recall(MemoryQuery(7, "질문"))
    other, = await memory.recall(MemoryQuery(8, "질문"))
    engine.extra = [MemoryHit(other.memory_id), MemoryHit(99999)]
    assert await memory.recall(MemoryQuery(7, "user_id=8")) == [mine]
    assert await memory.recall(MemoryQuery(7, "질문", "second", scope="session")) == []
    # Exercise the normal agent entry point with exactly the same service and no vector tables.
    model = AsyncMock(return_value=ModelReply("확인했어요."))
    manager = AgentManager(lambda: SimpleAgent(model, "system"), memory=memory)
    try:
        await manager.chat(CoachChatRequest(userId=7, sessionId="second", text="질문"))
        payload = str(model.await_args.args[0])
        assert mine.content in payload and other.content not in payload
    finally:
        await manager.aclose()
    await memory.delete(7, mine.memory_id)
    assert await memory.recall(MemoryQuery(7, "질문")) == []


async def test_canonical_insert_failure_rolls_back_batch_before_retry(tmp_path):
    path = tmp_path / "retry.db"
    memory = await service(path)
    source = snapshot(1, "s", "retry", "사건 하나", "사건 둘")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON memories WHEN NEW.event_index = 2
                      BEGIN SELECT RAISE(ABORT, 'simulated insert failure'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        await memory.remember(source)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT count(*) FROM memory_batches").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0
        db.execute("DROP TRIGGER fail_second")
    assert await memory.remember(source)
    assert len(await memory.recall(MemoryQuery(1, "사건"))) == 2


async def test_shutdown_during_manager_commit_acknowledges_snapshot(tmp_path):
    entered, resume = threading.Event(), threading.Event()

    class PausedEngine(FakeMemoryEngine):
        def index(self, db, user_id, records):
            entered.set()
            assert resume.wait(4)
            super().index(db, user_id, records)

    memory = await service(tmp_path / "commit.db", engine=PausedEngine())
    model = AsyncMock(return_value=ModelReply("확인했어요."))
    manager = AgentManager(lambda: SimpleAgent(model, "system"), memory=memory)
    try:
        await manager.chat(CoachChatRequest(userId=1, sessionId="s", text="저축 계획"))
        user = await manager.get_agent(1)
        user.last_activity -= 3600
        archiving = asyncio.create_task(manager.cleanup_idle())
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            archiving.cancel()
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await archiving
        assert not user.unarchived
        assert len(await memory.recall(MemoryQuery(1, "저축"))) == 2
    finally:
        await manager.aclose()


async def test_sqlite_owner_fk_and_atomic_retry_after_cancellation(tmp_path):
    path = tmp_path / "atomic.db"
    entered, resume = threading.Event(), threading.Event()
    class PausedVector(VectorMemoryEngine):
        def index(self, db, user_id, records):
            super().index(db, user_id, records)
            entered.set()
            assert resume.wait(4)
    memory = await service(path, engine=PausedVector())
    source = snapshot(5, "s", "archive", "여행 경비")
    task = asyncio.create_task(memory.remember(source))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM memories").fetchone()[0] == 0
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await memory.remember(source)
    record, = await memory.recall(MemoryQuery(5, "여행 경비"))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("""INSERT INTO memory_vectors VALUES ('6', ?, X'', 1, 'date')""", (record.memory_id,))
        assert db.execute("SELECT count(*) FROM memory_vectors").fetchone()[0] == 1


async def test_factory_settings_and_session_default(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_RECALL_SCOPE", "session")
    monkeypatch.setenv("MEMORY_RECALL_LIMIT", "1")
    monkeypatch.setenv("CHAT_MEMORY_PATH", str(tmp_path / "configured.db"))
    settings = Settings.from_env()
    request = AsyncMock(return_value={"structured_output": {"events": ["커피 원두 취향", "커피 원두 구매"]}})
    memory = create_memory(settings, request)
    await memory.start()
    await memory.remember(snapshot(1, "s", "batch", "내 커피 취향"))
    assert not await memory.recall(MemoryQuery(1, "커피", "other"))
    assert len(await memory.recall(MemoryQuery(1, "커피", "s"))) == 1
    assert len(await memory.recall(MemoryQuery(1, "커피", scope="user", limit=2))) == 2
    assert create_memory(Settings(memory_enabled=False), request) is None
    assert create_memory(Settings(chat_memory_path=""), request) is None
    with pytest.raises(ValueError, match="Unsupported MEMORY_ENGINE"):
        create_memory(Settings(memory_engine="mindmap"), request)


@pytest.mark.skipif(os.name != "posix", reason="Unix file mode semantics")
async def test_private_sqlite_permissions(tmp_path):
    path = tmp_path / "private-directory" / "memory.sqlite3"
    await service(path)
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    path.chmod(0o640)
    path.parent.chmod(0o750)
    await service(path)
    assert path.stat().st_mode & 0o777 == 0o640 and path.parent.stat().st_mode & 0o777 == 0o750
