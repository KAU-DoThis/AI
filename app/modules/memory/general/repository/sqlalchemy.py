"""Detached snapshots, owner-level compare-and-swap and durable request receipts."""
import hashlib
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import mysql, sqlite

from ...contracts import owner_key
from ..contracts import ConflictError, Embedding, Record, Snapshot
from .database import create_memory_engine, prepare_sqlite
from .schema_v1 import embeddings, metadata, operations, records, revisions, state


def _owner(user_id):
    return hashlib.sha256(owner_key(user_id).encode()).hexdigest()


def _utc(stamp):
    if stamp.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


def _record(row):
    data = dict(row)
    del data["user_key"]
    data["keywords"] = tuple(data["keywords"])
    for key in ("created_at", "updated_at"):
        data[key] = data[key].replace(tzinfo=timezone.utc)
    return Record(**data)


def _retryable(exc):
    code = exc.orig.args[0] if exc.orig.args else None
    return (exc.connection_invalidated or code in (1205, 1213, 2002, 2003, 2006, 2013)
            or getattr(exc.orig, "sqlite_errorname", "") in {"SQLITE_BUSY", "SQLITE_LOCKED"})


def _receipts(db, owner, ids):
    query = sa.select(operations.c.operation_id, operations.c.commit_token).where(
        operations.c.user_key == owner, operations.c.operation_id.in_(ids))
    return dict(db.execute(query).all())


def _check_changes(before, after):
    old, new = before.records, after.records
    if (before.user_id != after.user_id or before.version != after.version or before.epoch > after.epoch
            or (old.keys() - new.keys() and before.epoch == after.epoch)):
        raise ConflictError("Invalid snapshot or deletion epoch")
    if after.embeddings.keys() - new.keys():
        raise ValueError("Index entry without record")
    for key, item in new.items():
        if key != item.id or not re.fullmatch("[0-9a-f]{32}", key):
            raise ValueError("Invalid record identifier")
        if item.topic_id and (item.topic_id not in new or new[item.topic_id].kind != "topic"):
            raise ValueError("Invalid topic reference")
        if item.replaces and (item.replaces not in new or item.replaces == key):
            raise ValueError("Invalid correction reference")
        if key in old and item != old[key]:
            if item.version <= old[key].version or item.kind != old[key].kind:
                raise ConflictError("Invalid record version")


def _apply_changes(db, owner, before, after, now):
    old, new = before.records, after.records
    removed = old.keys() - new.keys()
    changed = {key for key, item in new.items() if item != old.get(key)}
    owned = records.c.user_key == owner
    if removed:
        # Surviving items have already had any invalid links removed by the manager.
        db.execute(records.update().where(owned, records.c.replaces.in_(removed)).values(replaces=None))
        db.execute(records.delete().where(owned, records.c.id.in_(removed), records.c.kind != "topic"))
    if before.epoch != after.epoch:
        # Deleted rows cascade to their own vectors and revisions. Also discard
        # historical summaries and snapshots that would reveal erased children.
        affected = changed | {old[key].topic_id for key in removed if old[key].topic_id}
        if affected:
            db.execute(revisions.delete().where(revisions.c.user_key == owner, revisions.c.id.in_(affected)))

    # Insert parents before children. Defer replacement links to other new rows.
    links = {}
    for key in sorted(changed, key=lambda k: new[k].kind != "topic"):
        item = new[key]
        values = asdict(item)
        values.update(created_at=_utc(item.created_at), updated_at=_utc(item.updated_at))
        if item.replaces and item.replaces not in old:
            links[key] = item.replaces
            values["replaces"] = None
        if key not in old:
            db.execute(records.insert().values(user_key=owner, **values))
            continue
        if before.epoch == after.epoch:
            previous = {name: value.isoformat() if hasattr(value, "isoformat") else value
                        for name, value in asdict(old[key]).items()}
            db.execute(revisions.insert().values(user_key=owner, id=key, version=old[key].version,
                                                  replaced_at=now, previous=previous))
        result = db.execute(records.update().where(owned, records.c.id == key,
                                                    records.c.version == old[key].version).values(**values))
        if result.rowcount != 1:
            raise ConflictError("Record no longer current")
    for key, target in links.items():
        db.execute(records.update().where(owned, records.c.id == key).values(replaces=target))
    if removed:
        db.execute(records.delete().where(owned, records.c.id.in_(removed), records.c.kind == "topic"))

    index = after.embeddings
    new_vectors = {k for k in index if index[k] != before.embeddings.get(k)}
    stale = (before.embeddings.keys() - index.keys()) | new_vectors
    if stale:
        db.execute(embeddings.delete().where(embeddings.c.user_key == owner, embeddings.c.id.in_(stale)))
    if new_vectors:
        db.execute(embeddings.insert(), [dict(user_key=owner, id=k, **asdict(index[k])) for k in new_vectors])


class Repository:
    def __init__(self, settings):
        self.settings = settings
        self.engine = create_memory_engine(settings)

    def initialize(self):
        if self.engine.dialect.name == "sqlite" and self.settings.memory_db_auto_create:
            prepare_sqlite(self.settings.memory_db_path)
            with self.engine.execution_options(memory_write=True).begin() as db:
                metadata.create_all(db)
        else:
            with self.engine.connect() as db:
                for table in metadata.tables.values():
                    db.execute(sa.select(table).limit(0))

    def close(self):
        self.engine.dispose()

    def _transaction(self, work, *, write=False):
        for attempt in range(3):
            try:
                with self.engine.connect() as db:
                    db.execution_options(memory_write=write)
                    with db.begin():
                        return work(db)
            except sa.exc.DBAPIError as exc:
                if attempt == 2 or not _retryable(exc):
                    raise
                time.sleep(0.025 * 2 ** attempt)

    def users(self):
        return self._transaction(lambda db: [int(value) for value in db.scalars(sa.select(state.c.user_id))])

    def processed(self, user_id: int, operation_ids: list[str]) -> set[str]:
        owner = _owner(user_id)
        return self._transaction(lambda db: set(_receipts(db, owner, operation_ids))) if operation_ids else set()

    def load(self, user_id: int) -> Snapshot:
        return self._load(user_id, profile_only=False)

    def load_profile(self, user_id: int) -> Snapshot:
        """Read-only projection for greetings and exact keys. Never fetch vectors here."""
        return self._load(user_id, profile_only=True)

    def prior_contents(self, user_id: int, ids: list[str]) -> list[str]:
        """For erasure only. Include earlier values still present in pending or archived dialogue."""
        query = sa.select(revisions.c.previous).where(revisions.c.user_key == _owner(user_id),
                                                      revisions.c.id.in_(ids))
        return self._transaction(lambda db: [row["content"] for row in db.scalars(query)])

    def _load(self, user_id: int, *, profile_only: bool) -> Snapshot:
        owner = _owner(user_id)

        def read(db):
            row = db.execute(sa.select(state).where(state.c.user_key == owner)).first()
            if row is None:
                return Snapshot(user_id)
            if row.user_id != str(user_id):
                raise ConflictError("Invalid owner")
            snapshot = Snapshot(user_id, row.version, row.epoch)
            query = sa.select(records).where(records.c.user_key == owner)
            if profile_only:
                query = query.where(records.c.kind == "profile")
            for item in db.execute(query).mappings():
                snapshot.records[item["id"]] = _record(item)
            if profile_only:
                return snapshot
            for vector in db.execute(sa.select(embeddings).where(embeddings.c.user_key == owner)):
                snapshot.embeddings[vector.id] = Embedding(vector.encoder, vector.version,
                                                            vector.dimension, vector.data)
            return snapshot

        return self._transaction(read)

    def commit(self, before: Snapshot, after: Snapshot, operation_ids: list[str], *, entire=False) -> bool:
        """The same token survives a retry if the connection died during COMMIT."""
        owner = _owner(before.user_id)
        token = uuid4().hex
        ids = set(operation_ids)
        if not ids or any(not re.fullmatch("[0-9a-f]{64}", key) for key in ids):
            raise ValueError("Use one SHA-256 digest per source request")
        now = _utc(datetime.now(timezone.utc))

        def write(db):
            if before.version == 0:
                if db.dialect.name == "mysql":
                    insert = mysql.insert(state).on_duplicate_key_update(user_key=state.c.user_key)
                else:
                    insert = sqlite.insert(state).on_conflict_do_nothing()
                db.execute(insert.values(user_key=owner, user_id=str(before.user_id), version=0, epoch=0))
            key = state.c.user_key == owner
            row = db.execute(sa.select(state).where(key).with_for_update()).first()
            if row is None or row.user_id != str(before.user_id):
                raise ConflictError("Invalid owner")
            found = _receipts(db, owner, ids)
            if found.keys() == ids:
                return set(found.values()) == {token}
            if found or (row.version, row.epoch) != (before.version, before.epoch):
                raise ConflictError("Stale snapshot or partial replay")
            _check_changes(before, after)
            _apply_changes(db, owner, before, after, now)
            if entire and after.epoch != before.epoch and not after.records:
                # Full erasure must also work when the optional inference runtime is disabled.
                from ...engines.mindmap.schema_v1 import batches
                if sa.inspect(db).has_table(batches.name):
                    db.execute(batches.delete().where(batches.c.user_key == owner))
            db.execute(operations.insert(), [dict(user_key=owner, operation_id=i, commit_token=token,
                                                 applied_at=now) for i in ids])
            db.execute(state.update().where(key).values(version=before.version + 1, epoch=after.epoch))
            return True

        applied = self._transaction(write, write=True)
        if applied:
            after.version = before.version + 1
        return applied
