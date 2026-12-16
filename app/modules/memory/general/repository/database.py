"""Connection configuration shared by the service and explicit Alembic runs."""
import os
from pathlib import Path

from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.pool import QueuePool


def prepare_sqlite(path: str) -> None:
    if path == ":memory:":
        return
    target = Path(path).expanduser()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return
    os.close(fd)


def create_memory_engine(settings) -> Engine:
    pool = dict(pool_size=settings.memory_db_pool_size, max_overflow=settings.memory_db_max_overflow,
                pool_timeout=settings.memory_db_pool_timeout, pool_pre_ping=True, hide_parameters=True)
    if settings.memory_db_type == "mysql":
        host = settings.memory_db_host
        if not host or not settings.memory_db_user or not settings.memory_db_name:
            raise ValueError("Missing memory database configuration")
        connect = dict(connect_timeout=settings.memory_db_connect_timeout,
                       read_timeout=settings.memory_db_read_timeout,
                       write_timeout=settings.memory_db_write_timeout,
                       init_command="SET time_zone = '+00:00'")
        if settings.memory_db_ssl_ca:
            connect.update(ssl_ca=settings.memory_db_ssl_ca, ssl_verify_cert=True, ssl_verify_identity=True)
        elif host not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("MEMORY_DB_SSL_CA is required outside loopback")
        url = URL.create("mysql+pymysql", settings.memory_db_user,
                         settings.memory_db_password.get_secret_value(), host, settings.memory_db_port,
                         settings.memory_db_name, query={"charset": "utf8mb4"})
        return create_engine(url, **pool, connect_args=connect, pool_recycle=900,
                             isolation_level="REPEATABLE READ")

    path = settings.memory_db_path
    if settings.memory_db_type != "sqlite" or not path.strip():
        raise ValueError("Invalid memory database configuration")
    if path == ":memory:":
        pool.update(pool_size=1, max_overflow=0)
    url = URL.create("sqlite+pysqlite", database=str(Path(path).expanduser()))
    engine = create_engine(url, **pool, poolclass=QueuePool,
                           connect_args=dict(timeout=settings.memory_db_connect_timeout,
                                             check_same_thread=False, isolation_level=None))

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi, _):
        dbapi.execute("PRAGMA foreign_keys = ON")

    @event.listens_for(engine, "begin")
    def begin(connection):
        # sqlite3's legacy implicit transactions don't include SELECT or DDL.
        write = connection.get_execution_options().get("memory_write")
        connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")

    return engine
