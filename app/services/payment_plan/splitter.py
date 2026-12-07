"""期次拆分：一期拆成 2–12 期，原行保留 id 作为第一部分，随后重编号。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crm.record_change import record_change
from app.models import (
    INVOICE_STATUS_NOT_INVOICED,
    CrmContract,
    CrmPaymentPlan,
    utcnow,
)
from app.services.payment_plan.errors import PaymentPlanError
from app.services.payment_plan.renumber import renumber_installments
from app.services.payment_plan.status import derive_payment_status

MIN_PARTS = 2
MAX_PARTS = 12


@dataclass(frozen=True)
class SplitPartInput:
    due_date: date
    amount_due_fen: int


@dataclass(frozen=True)
class SplitOutcome:
    contract_id: uuid.UUID
    source_plan_id: uuid.UUID
    plan_ids: list[uuid.UUID]
    amount_due_fen: int


def split_installment(
    session: Session,
    *,
    plan_id: uuid.UUID,
    parts: list[SplitPartInput],
    confirm: bool = False,
    actor_id: uuid.UUID | None = None,
) -> SplitOutcome:
    if confirm is not True:
        raise PaymentPlanError(
            422, "CRM_SPLIT_UNCONFIRMED", "拆分必须显式传 confirm=true"
        )
    if not MIN_PARTS <= len(parts) <= MAX_PARTS:
        raise PaymentPlanError(
            422,
            "CRM_SPLIT_PART_COUNT",
            f"拆分部分数量必须在 {MIN_PARTS}–{MAX_PARTS} 之间",
            {"part_count": len(parts)},
        )
    if any(part.amount_due_fen <= 0 for part in parts):
        raise PaymentPlanError(
            422, "CRM_SPLIT_INVALID_AMOUNT", "每一部分的应收金额都必须大于 0"
        )

    plan = session.scalar(
        select(CrmPaymentPlan)
        .where(CrmPaymentPlan.id == plan_id)
        .with_for_update()
    )
    if plan is None or plan.deleted_at is not None:
        raise PaymentPlanError(
            404, "CRM_PAYMENT_PLAN_NOT_FOUND", f"期次 {plan_id} 不存在或已删除"
        )
    contract = session.scalar(
        select(CrmContract).where(
            CrmContract.id == plan.contract_id, CrmContract.deleted_at.is_(None)
        )
    )
    if contract is None:
        raise PaymentPlanError(
            404, "CRM_CONTRACT_NOT_FOUND", f"合同 {plan.contract_id} 不存在或已删除"
        )

    expected_fen = plan.amount_due_fen
    actual_fen = sum(part.amount_due_fen for part in parts)
    if actual_fen != expected_fen:
        raise PaymentPlanError(
            422,
            "CRM_SPLIT_SUM_MISMATCH",
            "各部分应收之和必须等于原期次应收",
            {
                "expected_fen": expected_fen,
                "actual_fen": actual_fen,
                "diff_fen": actual_fen - expected_fen,
            },
        )
    if plan.amount_paid_fen != 0 or plan.invoice_status != INVOICE_STATUS_NOT_INVOICED:
        raise PaymentPlanError(
            409,
            "CRM_SPLIT_NOT_ALLOWED",
            "只有实收为 0 且未开票的期次可以拆分",
            {
                "plan_id": str(plan.id),
                "amount_paid_fen": plan.amount_paid_fen,
                "invoice_status": plan.invoice_status,
            },
        )

    max_number = session.scalar(
        select(func.max(CrmPaymentPlan.installment_no)).where(
            CrmPaymentPlan.contract_id == plan.contract_id,
            CrmPaymentPlan.deleted_at.is_(None),
        )
    ) or 0
    now = utcnow()
    plan.due_date = parts[0].due_date
    plan.amount_due_fen = parts[0].amount_due_fen
    plan.updated_at = now
    new_ids: list[uuid.UUID] = []
    for offset, part in enumerate(parts[1:], start=1):
        sibling = CrmPaymentPlan(
            org_id=plan.org_id,
            site_id=plan.site_id,
            contract_id=plan.contract_id,
            installment_no=max_number + offset,
            due_date=part.due_date,
            amount_due_fen=part.amount_due_fen,
            amount_paid_fen=0,
            invoice_status=INVOICE_STATUS_NOT_INVOICED,
            payment_status="unpaid",
            created_by=plan.created_by,
        )
        session.add(sibling)
        session.flush()
        new_ids.append(sibling.id)

    renumber_installments(session, plan.contract_id)
    derive_payment_status(session, [plan.id, *new_ids])
    record_change(
        session=session,
        action="split",
        entity_type="crm_payment_plan",
        entity_id=plan.id,
        actor_id=actor_id,
        payload={
            "contract_id": str(plan.contract_id),
            "source_plan_id": str(plan.id),
            "plan_ids": [str(plan.id), *[str(item) for item in new_ids]],
            "amount_due_fen": expected_fen,
        },
    )
    session.flush()
    return SplitOutcome(
        contract_id=plan.contract_id,
        source_plan_id=plan.id,
        plan_ids=[plan.id, *new_ids],
        amount_due_fen=expected_fen,
    )
