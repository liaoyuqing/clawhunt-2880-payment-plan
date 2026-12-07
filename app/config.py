"""运行期配置：连接串只从环境变量读取，不落任何配置文件。"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    db_schema: str | None


def load_settings() -> Settings:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL 未配置：按 README 从环境变量传入 PostgreSQL 16 连接串")
    return Settings(database_url=url, db_schema=(os.environ.get("DB_SCHEMA") or None))
