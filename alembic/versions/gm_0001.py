"""Initialize GeneralMemory alongside any existing idle-memory tables."""
from alembic import context, op

from app.modules.memory.general.repository.schema_v1 import metadata

revision = "gm_0001"
down_revision = None


def upgrade():
    db = op.get_bind()
    # Local development may already have initialized these tables.
    local = db.dialect.name == "sqlite" and not context.is_offline_mode()
    metadata.create_all(db, checkfirst=local)


def downgrade():
    # A destructive downgrade must never be the default deployment rollback.
    if context.get_x_argument(as_dictionary=True).get("drop_general_memory") != "yes":
        raise RuntimeError("Restore from a backup or explicitly allow removal of GeneralMemory")
    metadata.drop_all(op.get_bind(), checkfirst=False)
