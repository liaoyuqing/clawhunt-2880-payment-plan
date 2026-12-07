"""回款状态派生（本地最小实现，S2-CRM-041 合入后按 README 的对接点替换）。"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CrmPaymentPlan

STATUS_UNPAID = "unpaid"
STATUS_PARTIAL = "partial"
STATUS_PAID = "paid"


def derive_payment_status(
    session: Session, plan_ids: Iterable[uuid.UUID]
) -> dict[str, str]:
    """按实收与应收重算期次回款状态，返回 {期次 id: 状态}。"""
    ids = list(dict.fromkeys(plan_ids))
    if not ids:
        return {}
    plans = list(
        session.scalars(select(CrmPaymentPlan).where(CrmPaymentPlan.id.in_(ids))).all()
    )
    result: dict[str, str] = {}
    for plan in plans:
        if plan.deleted_at is not None:
            continue
        if plan.amount_paid_fen <= 0:
            state = STATUS_UNPAID
        elif plan.amount_paid_fen >= plan.amount_due_fen:
            state = STATUS_PAID
        else:
            state = STATUS_PARTIAL
        plan.payment_status = state
        result[str(plan.id)] = state
    return result
