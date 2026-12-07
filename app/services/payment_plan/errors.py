"""回款期次领域错误：统一携带 HTTP 状态码与机器可读错误码。"""

from __future__ import annotations

from typing import Any


class PaymentPlanError(Exception):
    """业务校验失败。路由层把它转成 {code, detail, context} 的 JSON 响应。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        detail: str,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.context = context or {}

    def to_payload(self) -> dict[str, Any]:
        return {"code": self.code, "detail": self.detail, "context": self.context}
