"""pytest 夹具：每个用例独立 schema + 真实 Alembic 迁移 + TestClient。

需要一个空的 PostgreSQL 16 测试库，连接串从环境变量 CRMPAY_TEST_DATABASE_URL 读取；
每个用例建 t_crmpay_* 临时 schema，结束后 DROP SCHEMA ... CASCADE。
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from alembic import command

ROOT = Path(__file__).resolve().parents[1]
TEST_DB_ENV = "CRMPAY_TEST_DATABASE_URL"


class Db:
    def __init__(self, engine: Engine, factory: sessionmaker[Session], schema: str) -> None:
        self.engine = engine
        self.factory = factory
        self.schema = schema

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _run_migrations(database_url: str, schema: str) -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    os.environ["DB_SCHEMA"] = schema
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def database_url() -> str:
    url = (os.environ.get(TEST_DB_ENV) or "").strip()
    if not url:
        pytest.exit(
            f"未设置 {TEST_DB_ENV}：请指向一个空的 PostgreSQL 16 测试库"
            "（示例见 README 的测试章节）",
            returncode=2,
        )
    return url


@pytest.fixture()
def db(database_url: str) -> Iterator[Db]:
    schema = f"t_crmpay_{uuid.uuid4().hex[:10]}"
    admin = create_engine(database_url, poolclass=NullPool)
    engine: Engine | None = None
    with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
    try:
        _run_migrations(database_url, schema)
        engine = create_engine(
            database_url,
            poolclass=NullPool,
            connect_args={"options": f"-csearch_path={schema}"},
        )
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        yield Db(engine, factory, schema)
    finally:
        if engine is not None:
            engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        admin.dispose()


@pytest.fixture()
def client(db: Db) -> Iterator[TestClient]:
    from app.db import get_session
    from app.main import create_app

    application = create_app()

    def override_session() -> Iterator[Session]:
        session = db.factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_session] = override_session
    with TestClient(application) as test_client:
        yield test_client
