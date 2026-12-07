"""Alembic 环境：连接串只从环境变量读，可选 DB_SCHEMA 落到指定 schema。"""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import Connection

from app.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
DB_SCHEMA = os.environ.get("DB_SCHEMA") or None


def _database_url() -> str:
    url = os.environ.get("DB_URL") or config.get_main_option("sqlalchemy.url") or ""
    if not url:
        raise RuntimeError("未配置连接串：设置 DB_URL 环境变量或 alembic.ini 的 sqlalchemy.url")
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=DB_SCHEMA,
        include_schemas=False,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _configure(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table_schema=DB_SCHEMA,
        include_schemas=False,
        compare_type=True,
    )


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool, future=True)
    with engine.connect() as connection:
        if DB_SCHEMA:
            connection.exec_driver_sql(f'SET search_path TO "{DB_SCHEMA}"')
            connection.commit()
        _configure(connection)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
