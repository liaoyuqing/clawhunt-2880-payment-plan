"""权限依赖：S2-IAM 未合入前的接口桩。

从请求头取操作者与权限码集合（X-Actor-Id / X-Actor-Permissions），
校验通过返回 Actor；合入 S2-IAM 后替换本文件的依赖实现即可。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header, HTTPException

PERMISSION_PAYMENT_WRITE = "crm.payment.write"


@dataclass(frozen=True)
class Actor:
    user_id: uuid.UUID
    permissions: frozenset[str]


def require_permission(permission: str):
    def dependency(
        x_actor_id: Annotated[str, Header(alias="X-Actor-Id")],
        x_actor_permissions: Annotated[str, Header(alias="X-Actor-Permissions")] = "",
    ) -> Actor:
        try:
            user_id = uuid.UUID(x_actor_id)
        except (ValueError, AttributeError, TypeError):
            raise HTTPException(
                status_code=401,
                detail={"code": "IAM_ACTOR_INVALID", "detail": "X-Actor-Id 不是合法 UUID"},
            ) from None
        permissions = frozenset(
            item.strip() for item in x_actor_permissions.split(",") if item.strip()
        )
        if permission not in permissions:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "IAM_PERMISSION_DENIED",
                    "detail": f"缺少权限码 {permission}",
                },
            )
        return Actor(user_id=user_id, permissions=permissions)

    return dependency
