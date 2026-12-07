"""期次合并：连续期次并为一期，流水改挂 + 软删除被合并期次 + 重编号。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.crm.record_change import record_change
from app.models import CrmContract, CrmPaymentPlan, CrmPaymentReceipt, utcnow
from app.services.payment_plan.errors import PaymentPlanError
from app.services.payment_plan.renumber import lock_contract, renumber_installments
from app.services.payment_plan.rules import (
    apply_merge_state,
    decide_merge,
    require_confirm,
    validate_merge_ids,
)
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
    require_confirm(confirm, "CRM_MERGE_UNCONFIRMED", "合并必须显式传 confirm=true")
    unique_ids = validate_merge_ids(installment_ids)

    contract = session.scalar(
        select(CrmContract).where(
            CrmContract.id == contract_id, CrmContract.deleted_at.is_(None)
        )
    )
    if contract is None:
        raise PaymentPlanError(
            404, "CRM_CONTRACT_NOT_FOUND", f"合同 {contract_id} 不存在或已删除"
        )

    lock_contract(session, contract_id)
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
    merged_already = [
        plan for plan in plans if plan.deleted_at is not None or plan.merged_into_id
    ]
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

    receipts = list(
        session.scalars(
            select(CrmPaymentReceipt).where(
                CrmPaymentReceipt.plan_id.in_(unique_ids),
                CrmPaymentReceipt.deleted_at.is_(None),
            )
        ).all()
    )
    decision = decide_merge(plans, receipts, due_date)
    now = utcnow()
    retained, merged = apply_merge_state(plans, decision, now)
    if decision.receipt_ids:
        session.execute(
            update(CrmPaymentReceipt)
            .where(CrmPaymentReceipt.id.in_(decision.receipt_ids))
            .values(plan_id=retained.id, updated_at=now)
            .execution_options(synchronize_session=False)
        )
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
            "merged_plan_ids": [str(item.id) for item in merged],
            "amount_due_fen": decision.due_total_fen,
            "amount_paid_fen": decision.paid_total_fen,
        },
    )
    session.flush()
    return MergeOutcome(
        contract_id=contract_id,
        retained_plan_id=retained.id,
        merged_plan_ids=[item.id for item in merged],
        amount_due_fen=decision.due_total_fen,
        amount_paid_fen=decision.paid_total_fen,
    )
