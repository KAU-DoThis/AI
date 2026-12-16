"""Add owner-scoped idle events and D8 feature nodes beside GeneralMemory."""
from alembic import context, op

from app.modules.memory.engines.mindmap.schema_v1 import metadata

revision = "mm_0002"
down_revision = "gm_0001"


def upgrade():
    db = op.get_bind()
    metadata.create_all(db, checkfirst=db.dialect.name == "sqlite" and not context.is_offline_mode())


def downgrade():
    if context.get_x_argument(as_dictionary=True).get("drop_general_memory") != "yes":
        raise RuntimeError("Restore a backup instead of removing memory data")
    metadata.drop_all(op.get_bind(), checkfirst=False)
