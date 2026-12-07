"""变更记录桩：S2-CRM-010（变更审计）未合入前的空实现。

合入后把函数体替换为对 crm_change_log 的写入即可，合并 / 拆分的调用点不变。
当前实现只做参数校验，不写任何表，也不吞异常。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session


def record_change(
    *,
    session: Session,
    action: str,
    entity_type: str,
    entity_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    payload: dict[str, Any] | None = None,
) -> None:
    if action not in {"merge", "split"}:
        raise ValueError(f"不支持的 action：{action}")
    if not entity_type:
        raise ValueError("entity_type 不能为空")
