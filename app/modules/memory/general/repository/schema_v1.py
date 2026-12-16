"""Frozen schema used by Alembic revision gm_0001. Add changes in new revisions."""
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

metadata = sa.MetaData()
_OPTIONS = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin")
_TIME = sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")
_TEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql")
_KEY = sa.String(64)
_ID = sa.String(32)

# Only fixed-size keys are indexed. The decimal user ID and the opaque session
# string must round-trip even when longer than InnoDB's index key limit.
state = sa.Table(
    "memory_user_state", metadata,
    sa.Column("user_key", _KEY, primary_key=True),
    sa.Column("user_id", _TEXT, nullable=False),
    sa.Column("version", sa.BigInteger, nullable=False),
    sa.Column("epoch", sa.BigInteger, nullable=False),
    **_OPTIONS,
)

records = sa.Table(
    "memory_records", metadata,
    sa.Column("user_key", _KEY, sa.ForeignKey(state.c.user_key), primary_key=True),
    sa.Column("id", _ID, primary_key=True),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("content", _TEXT, nullable=False),
    sa.Column("status", _KEY, nullable=False),
    sa.Column("session_id", _TEXT, nullable=False),
    sa.Column("source_id", _TEXT, nullable=False),
    sa.Column("created_at", _TIME, nullable=False),
    sa.Column("updated_at", _TIME, nullable=False),
    sa.Column("version", sa.BigInteger, nullable=False),
    sa.Column("topic_id", _ID),
    sa.Column("title", _TEXT),
    sa.Column("key", _KEY),
    sa.Column("keywords", sa.JSON, nullable=False),
    sa.Column("valid_from", sa.Date),
    sa.Column("valid_to", sa.Date),
    sa.Column("scheduled_at", sa.Date),
    sa.Column("replaces", _ID),
    sa.UniqueConstraint("user_key", "key", name="uq_memory_profile"),
    sa.CheckConstraint("(kind='profile' AND `key` IS NOT NULL AND topic_id IS NULL) OR "
                       "(kind='topic' AND `key` IS NULL AND topic_id IS NULL) OR "
                       "(kind IN ('fact','plan') AND `key` IS NULL AND topic_id IS NOT NULL)",
                       name="ck_memory_kind"),
    sa.ForeignKeyConstraint(["user_key", "topic_id"], ["memory_records.user_key", "memory_records.id"],
                            name="fk_memory_topic"),
    sa.ForeignKeyConstraint(["user_key", "replaces"], ["memory_records.user_key", "memory_records.id"],
                            name="fk_memory_replaces"),
    sa.Index("ix_memory_recent", "user_key", "kind", "status", "updated_at"),
    sa.Index("ix_memory_topic", "user_key", "topic_id"),
    sa.Index("ix_memory_replaces", "user_key", "replaces"),
    sa.Index("ix_memory_schedule", "user_key", "scheduled_at"),
    **_OPTIONS,
)


def _record_link():
    return sa.ForeignKeyConstraint(["user_key", "id"], ["memory_records.user_key", "memory_records.id"],
                                   ondelete="CASCADE")


embeddings = sa.Table(
    "memory_embeddings", metadata,
    sa.Column("user_key", _KEY, primary_key=True),
    sa.Column("id", _ID, primary_key=True),
    sa.Column("encoder", sa.String(512), nullable=False),
    sa.Column("version", sa.String(512), nullable=False),
    sa.Column("dimension", sa.Integer, nullable=False),
    sa.Column("data", sa.LargeBinary().with_variant(mysql.MEDIUMBLOB(), "mysql"), nullable=False),
    _record_link(),
    **_OPTIONS,
)

revisions = sa.Table(
    "memory_revisions", metadata,
    sa.Column("user_key", _KEY, primary_key=True),
    sa.Column("id", _ID, primary_key=True),
    sa.Column("version", sa.BigInteger, primary_key=True),
    sa.Column("replaced_at", _TIME, nullable=False),
    sa.Column("previous", sa.JSON, nullable=False),
    _record_link(),
    **_OPTIONS,
)

operations = sa.Table(
    "memory_operations", metadata,
    sa.Column("user_key", _KEY, sa.ForeignKey(state.c.user_key), primary_key=True),
    sa.Column("operation_id", _KEY, primary_key=True),
    sa.Column("commit_token", _ID, nullable=False),
    sa.Column("applied_at", _TIME, nullable=False),
    **_OPTIONS,
)
