"""SQLAlchemy adapter for the existing idle MemoryService, using the GeneralMemory database."""
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.dialects import mysql, sqlite

from ...contracts import MemoryRecord, owner_key
from ...general.repository.database import create_memory_engine, prepare_sqlite
from ...general.repository.schema_v1 import state
from .schema_v1 import batches, events, metadata


def owner(uid):
    return hashlib.sha256(owner_key(uid).encode()).hexdigest()


def batch(snapshot):
    value = json.dumps([snapshot.session_id, snapshot.snapshot_id], ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def epoch(key):
    # GM deletions invalidate old summaries even if MindMap was disabled during deletion.
    return sa.func.coalesce(sa.select(state.c.epoch).where(state.c.user_key == key).scalar_subquery(), 0)


def visible(user_id):
    key = owner(user_id)
    return (sa.select(events, batches.c.user_id, batches.c.session_id, batches.c.batch_id, batches.c.created_at)
            .join_from(events, batches)
            .where(events.c.user_key == key, batches.c.user_id == str(user_id), batches.c.epoch == epoch(key)))


def _record(row):
    return MemoryRecord(row.memory_id, int(row.user_id), row.session_id, row.batch_id, row.event_index,
                        row.content, row.created_at.replace(tzinfo=timezone.utc),
                        row.updated_at.replace(tzinfo=timezone.utc))


class MindMapRepository:
    def __init__(self, settings):
        self.settings = settings
        self.engine = create_memory_engine(settings)

    def prepare(self):
        if self.settings.memory_db_type == "sqlite" and self.settings.memory_db_auto_create:
            prepare_sqlite(self.settings.memory_db_path)

    def transaction(self, *, write):
        return self.engine.execution_options(memory_write=write).begin()

    def initialize(self, db):
        if db.dialect.name == "sqlite" and self.settings.memory_db_auto_create:
            state.create(db, checkfirst=True)
            metadata.create_all(db)
        for table in [state, *metadata.tables.values()]:
            db.execute(sa.select(table).limit(0))

    def close(self):
        self.engine.dispose()

    def has_batch(self, db, snapshot):
        return db.scalar(sa.select(batches.c.batch_key).where(
            batches.c.user_key == owner(snapshot.user_id), batches.c.batch_key == batch(snapshot))) is not None

    def claim(self, db, snapshot):
        key = owner(snapshot.user_id)
        if self.has_batch(db, snapshot):
            return False
        values = dict(user_key=key, user_id=str(snapshot.user_id), batch_key=batch(snapshot),
                      session_id=snapshot.session_id, batch_id=snapshot.snapshot_id,
                      epoch=db.scalar(sa.select(epoch(key))), created_at=datetime.now(timezone.utc).replace(tzinfo=None))
        if db.dialect.name == "sqlite":
            return db.execute(sqlite.insert(batches).values(**values).on_conflict_do_nothing()).rowcount == 1
        # A concurrent duplicate raises only for this unique key. The retained snapshot retries via has_batch.
        db.execute(mysql.insert(batches).values(**values))
        return True

    def insert(self, db, snapshot, index, content):
        result = db.execute(events.insert().values(user_key=owner(snapshot.user_id), batch_key=batch(snapshot),
                          content=content, event_index=index, updated_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        return self.get(db, snapshot.user_id, result.inserted_primary_key[0])

    def get(self, db, user_id, memory_id):
        row = db.execute(visible(user_id).where(events.c.memory_id == memory_id)).first()
        return _record(row) if row else None

    def list_user(self, db, user_id):
        return [_record(row) for row in db.execute(visible(user_id).order_by(events.c.memory_id))]

    def update(self, db, user_id, memory_id, content):
        if not self.get(db, user_id, memory_id):
            return None
        db.execute(events.update().where(events.c.user_key == owner(user_id), events.c.memory_id == memory_id)
                   .values(content=content, updated_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        return self.get(db, user_id, memory_id)

    def remove(self, db, user_id, memory_ids):
        db.execute(events.delete().where(events.c.user_key == owner(user_id), events.c.memory_id.in_(memory_ids)))

    def forget_batches(self, db, user_id):
        db.execute(batches.delete().where(batches.c.user_key == owner(user_id)))

    def excess_for_user(self, db, user_id, maximum):
        return list(db.scalars(sa.select(events.c.memory_id).where(events.c.user_key == owner(user_id))
                               .order_by(events.c.memory_id.desc()).offset(maximum)))

    def global_excess(self, db, maximum):
        victims = defaultdict(list)
        query = (sa.select(batches.c.user_id, events.c.memory_id).join_from(events, batches)
                 .order_by(events.c.memory_id.desc()).offset(maximum))
        for uid, key in db.execute(query):
            victims[int(uid)].append(key)
        return victims
