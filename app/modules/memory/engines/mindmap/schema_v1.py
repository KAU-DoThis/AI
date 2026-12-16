"""Frozen schema of revision mm_0002. Sequence and features are sufficient to replay D8."""
import sqlalchemy as sa
from sqlalchemy.dialects import mysql

metadata = sa.MetaData()
_OPT = dict(mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_bin")
_KEY = sa.String(64)
_TIME = sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql")
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_TEXT = sa.Text().with_variant(mysql.MEDIUMTEXT(), "mysql")

batches = sa.Table(
    "mindmap_batches", metadata,
    sa.Column("user_key", _KEY, primary_key=True),
    sa.Column("batch_key", _KEY, primary_key=True),
    sa.Column("user_id", _TEXT, nullable=False),
    sa.Column("session_id", _TEXT, nullable=False),
    sa.Column("batch_id", _TEXT, nullable=False),
    sa.Column("epoch", sa.BigInteger(), nullable=False),
    sa.Column("created_at", _TIME, nullable=False),
    **_OPT,
)

events = sa.Table(
    "mindmap_events", metadata,
    sa.Column("memory_id", _ID, primary_key=True, autoincrement=True),
    sa.Column("user_key", _KEY, nullable=False),
    sa.Column("batch_key", _KEY, nullable=False),
    sa.Column("event_index", sa.Integer(), nullable=False),
    sa.Column("content", sa.Text(), nullable=False),
    sa.Column("updated_at", _TIME, nullable=False),
    sa.ForeignKeyConstraint(["user_key", "batch_key"], ["mindmap_batches.user_key", "mindmap_batches.batch_key"],
                            ondelete="CASCADE"),
    sa.UniqueConstraint("user_key", "memory_id", name="uq_mindmap_owner_id"),
    sa.UniqueConstraint("user_key", "batch_key", "event_index", name="uq_mindmap_sequence"),
    sqlite_autoincrement=True, **_OPT,
)

nodes = sa.Table(
    "mindmap_nodes", metadata,
    sa.Column("user_key", _KEY, primary_key=True),
    sa.Column("memory_id", _ID, primary_key=True, autoincrement=False),
    sa.Column("features", sa.LargeBinary(), nullable=False),
    sa.Column("encoder", _KEY, nullable=False),
    sa.ForeignKeyConstraint(["user_key", "memory_id"], ["mindmap_events.user_key", "mindmap_events.memory_id"],
                            ondelete="CASCADE"),
    **_OPT,
)
