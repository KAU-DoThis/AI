"""Migrate only the AI memory schema using the service connection policy."""
import os

from alembic import context

from app.core.settings import Settings
from app.modules.memory.engines.mindmap.schema_v1 import metadata as mindmap
from app.modules.memory.general.repository.database import create_memory_engine, prepare_sqlite
from app.modules.memory.general.repository.schema_v1 import metadata


def _include(name, type_, parent_names):
    return type_ != "table" or name in metadata.tables or name in mindmap.tables


def run():
    options = dict(target_metadata=[metadata, mindmap], version_table="memory_schema_version", include_name=_include)
    settings = context.config.attributes.get("settings")
    if settings is None:
        settings = Settings(**{k: os.environ[k.upper()] for k in Settings.model_fields
                               if k.startswith("memory_db_") and k.upper() in os.environ})
    if context.is_offline_mode():
        context.configure(dialect_name=settings.memory_db_type, literal_binds=True, **options)
        with context.begin_transaction():
            context.run_migrations()
        return

    if settings.memory_db_type == "sqlite":
        prepare_sqlite(settings.memory_db_path)
    engine = create_memory_engine(settings)
    try:
        with engine.begin() as connection:
            context.configure(connection=connection, **options)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run()
