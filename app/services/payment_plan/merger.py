"""期次合并：连续期次并为一期，流水改挂 + 软删除被合并期次 + 重编号。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.crm.record_change import record_change
from app.models import (
    INVOICED_STATUSES,
    CrmContract,
    CrmPaymentPlan,
    CrmPaymentReceipt,
    utcnow,
)
from app.services.payment_plan.errors import PaymentPlanError
from app.services.payment_plan.renumber import renumber_installments
from app.services.payment_plan.status import derive_payment_status


@dataclass(frozen=True)
class MergeOutcome:
    contract_id: uuid.UUID
    retained_plan_id: uuid.UUID
    merged_plan_ids: list[uuid.UUID]
    amount_due_fen: int
    amount_paid_fen: int


def merge_installments(
    session: Session,
    *,
    contract_id: uuid.UUID,
    installment_ids: list[uuid.UUID],
    due_date: date | None = None,
    confirm: bool = False,
    actor_id: uuid.UUID | None = None,
) -> MergeOutcome:
    """合并入参校验通过后在调用方事务内完成全部写操作。"""
    if confirm is not True:
        raise PaymentPlanError(
            422, "CRM_MERGE_UNCONFIRMED", "合并必须显式传 confirm=true"
        )
    unique_ids = list(dict.fromkeys(installment_ids))
    if len(unique_ids) != len(installment_ids):
        raise PaymentPlanError(
            422,
            "CRM_MERGE_DUPLICATE_INPUT",
            "installment_ids 不允许重复",
            {"installment_ids": [str(item) for item in installment_ids]},
        )
    if len(unique_ids) < 2:
        raise PaymentPlanError(
            422, "CRM_MERGE_TOO_FEW", "至少需要 2 个期次才能合并"
        )

    contract = session.scalar(
        select(CrmContract).where(
            CrmContract.id == contract_id, CrmContract.deleted_at.is_(None)
        )
    )
    if contract is None:
        raise PaymentPlanError(
            404, "CRM_CONTRACT_NOT_FOUND", f"合同 {contract_id} 不存在或已删除"
        )

    plans = list(
        session.scalars(
            select(CrmPaymentPlan)
            .where(CrmPaymentPlan.id.in_(unique_ids))
            .with_for_update()
        ).all()
    )
    found = {plan.id: plan for plan in plans}
    missing = [str(item) for item in unique_ids if item not in found]
    if missing:
        raise PaymentPlanError(
            404,
            "CRM_PAYMENT_PLAN_NOT_FOUND",
            "期次不存在",
            {"missing_plan_ids": missing},
        )
    merged_already = [plan for plan in plans if plan.deleted_at is not None or plan.merged_into_id]
    if merged_already:
        raise PaymentPlanError(
            409,
            "CRM_MERGE_PLAN_ALREADY_MERGED",
            "所选期次中包含已合并的期次",
            {"plan_ids": [str(plan.id) for plan in merged_already]},
        )
    foreign = [plan for plan in plans if plan.contract_id != contract_id]
    if foreign:
        raise PaymentPlanError(
            422,
            "CRM_MERGE_FOREIGN_PLAN",
            "所选期次不属于该合同",
            {"plan_ids": [str(plan.id) for plan in foreign]},
        )

    plans.sort(key=lambda item: item.installment_no)
    numbers = [plan.installment_no for plan in plans]
    if any(right - left != 1 for left, right in pairwise(numbers)):
        raise PaymentPlanError(
            422,
            "CRM_MERGE_NOT_CONTIGUOUS",
            "期次号必须连续",
            {"installment_nos": numbers},
        )

    invoiced = [plan for plan in plans if plan.invoice_status in INVOICED_STATUSES]
    if invoiced:
        raise PaymentPlanError(
            409,
            "CRM_MERGE_INVOICED",
            "所选期次已申请开票或已开票，不能合并",
            {
                "installments": [
                    {"plan_id": str(plan.id), "installment_no": plan.installment_no,
                     "invoice_status": plan.invoice_status}
                    for plan in invoiced
                ]
            },
        )

    retained = plans[0]
    merged_away = plans[1:]
    merged_ids = [plan.id for plan in merged_away]
    due_total = sum(plan.amount_due_fen for plan in plans)
    paid_total = sum(plan.amount_paid_fen for plan in plans)
    receipt_total = int(
        session.scalar(
            select(func.coalesce(func.sum(CrmPaymentReceipt.amount_fen), 0)).where(
                CrmPaymentReceipt.plan_id.in_([plan.id for plan in plans]),
                CrmPaymentReceipt.deleted_at.is_(None),
            )
        )
        or 0
    )
    if receipt_total != paid_total:
        raise PaymentPlanError(
            500,
            "CRM_RECEIPT_MISMATCH",
            "到账流水合计与期次实收合计不一致，合并已回滚",
            {"amount_paid_fen": paid_total, "receipt_total_fen": receipt_total},
        )

    now = utcnow()
    session.execute(
        update(CrmPaymentReceipt)
        .where(
            CrmPaymentReceipt.plan_id.in_(merged_ids),
            CrmPaymentReceipt.deleted_at.is_(None),
        )
        .values(plan_id=retained.id, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    retained.due_date = due_date or min(plan.due_date for plan in plans)
    retained.amount_due_fen = due_total
    retained.amount_paid_fen = paid_total
    retained.updated_at = now
    for plan in merged_away:
        plan.merged_into_id = retained.id
        plan.deleted_at = now
        plan.updated_at = now
    session.flush()

    renumber_installments(session, contract_id)
    derive_payment_status(session, [retained.id])
    record_change(
        session=session,
        action="merge",
        entity_type="crm_payment_plan",
        entity_id=retained.id,
        actor_id=actor_id,
        payload={
            "contract_id": str(contract_id),
            "retained_plan_id": str(retained.id),
            "merged_plan_ids": [str(item) for item in merged_ids],
            "amount_due_fen": due_total,
            "amount_paid_fen": paid_total,
        },
    )
    session.flush()
    return MergeOutcome(
        contract_id=contract_id,
        retained_plan_id=retained.id,
        merged_plan_ids=merged_ids,
        amount_due_fen=due_total,
        amount_paid_fen=paid_total,
    )
