"""Both engines run the same contract. MySQL targets a loopback test database only."""
import hashlib
import os
import socket
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.pool import QueuePool

from app.core.settings import Settings
from app.modules.memory.general.contracts import ConflictError, Embedding, Record, Snapshot
from app.modules.memory.general.repository import Repository
from app.modules.memory.general.repository.schema_v1 import metadata, records, revisions
from app.modules.memory.general.actions import MemorySearch
from app.modules.memory.general.embeddings import HashingEncoder
from app.modules.memory.general.service import GeneralMemoryService, evidence


def _config(settings):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["settings"] = settings
    return config


def _mysql(port):
    return Settings(memory_db_type="mysql", memory_db_host="127.0.0.1", memory_db_port=port,
                    memory_db_user="gm_test", memory_db_name="fintris_ai_test",
                    memory_db_password=os.getenv("GENERAL_MEMORY_TEST_MYSQL_PASSWORD", ""),
                    memory_db_connect_timeout=1, memory_db_auto_create=False)


@pytest.fixture(scope="module", params=("sqlite", "mysql"))
def repo(request, tmp_path_factory):
    if request.param == "mysql":
        port = os.getenv("GENERAL_MEMORY_TEST_MYSQL_PORT")
        if not port:
            pytest.skip("Set GENERAL_MEMORY_TEST_MYSQL_PORT for a disposable local MySQL server")
        settings = _mysql(int(port))
    else:
        settings = Settings(memory_db_path=str(tmp_path_factory.mktemp("general") / "test.sqlite3"),
                            memory_db_auto_create=False)
    cfg = _config(settings)
    command.upgrade(cfg, "head")
    command.upgrade(cfg, "head")
    instance = Repository(settings)
    try:
        instance.initialize()
        assert set(metadata.tables) <= set(sa.inspect(instance.engine).get_table_names())
        with instance.engine.connect() as db:
            assert db.exec_driver_sql("SELECT version_num FROM memory_schema_version").scalar_one() == "mm_0002"
            assert {"mindmap_batches", "mindmap_events", "mindmap_nodes"} <= set(sa.inspect(db).get_table_names())
        yield instance
    finally:
        instance.close()


def _key():
    return hashlib.sha256(uuid4().bytes).hexdigest()


async def test_service_conversation_round_trip_both_dialects(repo):
    user = uuid4().int
    service = GeneralMemoryService(repo, HashingEncoder())
    try:
        source = evidence(" room ", "first", "내 이름은 지아야. 수영 강습을 받고 있어.")
        actions = [{"kind": "profile", "key": "profile.name", "value": "지아"},
                   {"topic": "수영", "content": "수영 강습을 받는다."}]
        assert (await service.save(user, " room ", [source], actions)).accepted
        assert await service.profile(user) == {"profile.name": "지아"}
        found, = await service.search(user, MemorySearch(query="수영", kind="fact"))
        assert len(repo.load(user).embeddings) == 2
        close = dict(kind="fact", action="end", targetId=found["id"], targetVersion=found["version"])
        assert (await service.save(user, "B", [evidence("B", "next", "수영 강습은 그만뒀어.")], [close])).accepted
        assert not await service.search(user, MemorySearch(query="수영"))
        assert (await service.search(user, MemorySearch(status="ENDED", kind="fact")))[0]["version"] == 2
        await service.delete_user(user)
        assert not repo.load(user).records and not repo.load(user).embeddings
        assert (await service.save(user, " room ", [source], actions)).replay
    finally:
        await service.close()


def _row(kind, content, session=" Room한글😸 ", **fields):
    now = datetime.now(timezone(timedelta(hours=9)))
    return Record(uuid4().hex, kind, content, "ACTIVE", session, _key(), now, now, **fields)


def _add(before, *items):
    after = deepcopy(before)
    after.records.update({item.id: item for item in items})
    return after


def _revisions(repo, record):
    with repo.engine.connect() as db:
        return db.scalars(sa.select(revisions.c.previous).where(revisions.c.id == record.id)).all()


def test_round_trip_epoch_revisions_restart_and_replay(repo):
    user = uuid4().int + 2 ** 100
    before = repo.load(user)
    assert before == Snapshot(user)
    topic = _row("topic", "chess ♟", title="체스", keywords=("체스", "Check"))
    fact = _row("fact", "금요일에 연습한다.", session="room한글😸", topic_id=topic.id, valid_from=date(2026, 2, 1))
    plan = _row("plan", "대회 🎉", session="Room한글😸", topic_id=topic.id, scheduled_at=date(2026, 5, 1))
    profile = _row("profile", "준영", key="profile.name")
    added = _add(before, fact, plan, topic, profile)
    added.embeddings[fact.id] = Embedding("test", "1", 2, b"\x00\xf1")
    keys = [evidence(item.session_id, "same request", item.content).operation for item in (topic, fact, plan)]
    assert len(set(keys)) == 3
    assert repo.commit(before, added, keys)
    assert added.version == 1
    repo.close()  # SQLAlchemy disposes the pool. The next checkout opens a fresh connection.
    assert user in repo.users()
    assert repo.load(user) == added
    assert repo.load_profile(user) == Snapshot(user, version=1, records={profile.id: profile})
    assert repo.load(user).records[fact.id].updated_at.tzinfo == timezone.utc
    assert repo.processed(user, keys) == set(keys)
    assert not repo.commit(before, added, keys)
    with pytest.raises(ConflictError):
        repo.commit(before, added, [keys[0], _key()])
    with pytest.raises(ConflictError):
        repo.commit(before, added, [_key()])

    updated = deepcopy(added)
    for item in (topic, fact):
        updated.records[item.id].version += 1
        updated.records[item.id].content = "주말에 연습한다."
    updated.embeddings[fact.id] = Embedding("test", "2", 4, b"\x01\x02")
    assert repo.commit(added, updated, [_key()])
    assert _revisions(repo, fact)[0]["content"] == fact.content
    assert repo.prior_contents(user, [fact.id]) == [fact.content]
    assert repo.prior_contents(user + 1, [fact.id]) == []
    assert _revisions(repo, topic)[0]["keywords"] == list(topic.keywords)
    assert repo.load(user) == updated

    deleted = deepcopy(updated)
    del deleted.records[fact.id]
    del deleted.embeddings[fact.id]
    deleted.records[topic.id].version += 1
    deleted.records[topic.id].content = plan.content
    with pytest.raises(ConflictError):
        repo.commit(updated, deleted, [_key()])
    deleted.epoch += 1
    assert repo.commit(updated, deleted, [_key()])
    assert not _revisions(repo, fact)
    assert not _revisions(repo, topic)
    assert repo.load(user) == deleted
    cleared = Snapshot(user, deleted.version, deleted.epoch + 1)
    assert repo.commit(deleted, cleared, [_key()])
    assert not repo.commit(before, added, keys)
    assert repo.load(user) == cleared


def test_foreign_keys_user_isolation_and_rollback(repo):
    first, second = uuid4().int, uuid4().int
    key = _key()
    original = repo.load(first)
    topic = _row("topic", "주제 A")
    assert repo.commit(original, _add(original, topic), [key])
    assert not repo.processed(second, [key])
    other = repo.load(second)
    invalid = _row("fact", "타인 주제", topic_id=topic.id)
    with pytest.raises(ValueError):
        repo.commit(other, _add(other, invalid), [key])
    name = _row("profile", "다람", key="profile.name")
    duplicate = _row("profile", "별", key="profile.name")
    with pytest.raises(sa.exc.IntegrityError):
        repo.commit(other, _add(other, name, duplicate), [key])
    assert repo.load(second) == other
    assert not repo.processed(second, [key])
    assert repo.commit(other, _add(other, name), [key])
    assert repo.load(first).records == {topic.id: topic}
    assert repo.load(second).records == {name.id: name}
    with pytest.raises(ConflictError):
        repo.commit(repo.load(first), repo.load(second), [_key()])
    with pytest.raises(sa.exc.IntegrityError), repo.engine.begin() as db:
        db.execute(records.update().where(records.c.id == name.id).values(
            kind="fact", key=None, topic_id=topic.id))
    assert repo.load(second).records == {name.id: name}


def test_concurrent_writes_compare_and_swap(repo):
    initial = repo.load(uuid4().int)

    def save(value):
        try:
            return repo.commit(initial, _add(initial, _row("profile", value, key="profile.name")), [_key()])
        except ConflictError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, ["한솔", "다솔"])) == [False, True]
    assert repo.load(initial.user_id).version == 1


def test_lost_commit_ack_and_deadlock_retry(repo, monkeypatch):
    initial = repo.load(uuid4().int)
    changed = _add(initial, _row("profile", "다솔", key="profile.name"))
    # Emulate a deadlock before the write and a disconnect just after a successful COMMIT.
    original = repo.engine.dialect.do_commit
    attempts = 0

    def unreliable(connection):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            connection.rollback()
            raise sa.exc.OperationalError(None, None, Exception(1213))
        original(connection)
        if attempts == 2:
            raise sa.exc.OperationalError(None, None, Exception(2013), connection_invalidated=True)

    monkeypatch.setattr(repo.engine.dialect, "do_commit", unreliable)
    assert repo.commit(initial, changed, [_key()])
    assert attempts == 3
    assert repo.load(initial.user_id) == changed


def test_sqlite_migration_preserves_legacy_and_pool_limits(tmp_path):
    settings = Settings(memory_db_path=str(tmp_path / "both.sqlite3"), memory_db_pool_size=1,
                        memory_db_max_overflow=0, memory_db_pool_timeout=1)
    repo = Repository(settings)
    try:
        with repo.engine.begin() as db:
            db.exec_driver_sql("CREATE TABLE memories (data TEXT)")
            db.exec_driver_sql("INSERT INTO memories VALUES ('기존')")
        repo.initialize()
        cfg = _config(settings)
        command.upgrade(cfg, "head")
        assert isinstance(repo.engine.pool, QueuePool)
        assert repo.engine.pool.size() == 1
        with repo.engine.connect(), pytest.raises(sa.exc.TimeoutError):
            repo.load(1)
        cfg.cmd_opts = Namespace(x=["drop_general_memory=yes"])
        command.downgrade(cfg, "base")
        assert set(metadata.tables).isdisjoint(sa.inspect(repo.engine).get_table_names())
        with repo.engine.connect() as db:
            assert db.exec_driver_sql("SELECT data FROM memories").scalar() == "기존"
    finally:
        repo.close()


def test_connection_refused_and_tls_required():
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        settings = _mysql(closed.getsockname()[1])
        repo = Repository(settings)
        try:
            with pytest.raises(sa.exc.OperationalError):
                repo.load(1)
        finally:
            repo.close()
    with pytest.raises(ValueError, match="MEMORY_DB_SSL_CA"):
        Repository(settings.model_copy(update={"memory_db_host": "db.invalid"}))


def test_remote_connection_verifies_identity_before_driver_connect():
    settings = _mysql(3306).model_copy(update={"memory_db_host": "db.invalid", "memory_db_ssl_ca": "test.pem"})
    repo = Repository(settings)

    @sa.event.listens_for(repo.engine, "do_connect")
    def inspect_options(_dialect, _record, _args, options):
        assert options["charset"] == "utf8mb4"
        assert options["ssl_ca"] == "test.pem"
        assert options["ssl_verify_cert"] and options["ssl_verify_identity"]
        assert options["connect_timeout"] == settings.memory_db_connect_timeout
        assert options["read_timeout"] == settings.memory_db_read_timeout
        assert options["write_timeout"] == settings.memory_db_write_timeout
        raise RuntimeError("Stopped before network I/O")

    try:
        with pytest.raises(RuntimeError, match="Stopped before network I/O"):
            repo.initialize()
    finally:
        repo.close()
