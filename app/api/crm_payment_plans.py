"""回款期次三个接口：异常检查、合并、拆分。"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crm.permissions import PERMISSION_PAYMENT_WRITE, Actor, require_permission
from app.db import get_session
from app.models import CrmContract, CrmPaymentPlan
from app.schemas.payment_plan import (
    CheckResponse,
    InstallmentOut,
    MergeRequest,
    MergeResponse,
    PaymentIssueOut,
    SplitRequest,
    SplitResponse,
)
from app.services.payment_plan.checker import check_contract, load_live_plans
from app.services.payment_plan.errors import PaymentPlanError
from app.services.payment_plan.merger import merge_installments
from app.services.payment_plan.splitter import SplitPartInput, split_installment

router = APIRouter(prefix="/api/crm", tags=["crm-payment-plan"])

SessionDep = Annotated[Session, Depends(get_session)]
ActorDep = Annotated[Actor, Depends(require_permission(PERMISSION_PAYMENT_WRITE))]


def _serialize(plan: CrmPaymentPlan) -> InstallmentOut:
    return InstallmentOut(
        id=plan.id,
        installment_no=plan.installment_no,
        due_date=plan.due_date,
        amount_due_fen=plan.amount_due_fen,
        amount_paid_fen=plan.amount_paid_fen,
        invoice_status=plan.invoice_status,
        payment_status=plan.payment_status,
        merged_into_id=plan.merged_into_id,
    )


def _require_contract(session: Session, contract_id: uuid.UUID) -> CrmContract:
    contract = session.scalar(
        select(CrmContract).where(
            CrmContract.id == contract_id, CrmContract.deleted_at.is_(None)
        )
    )
    if contract is None:
        raise PaymentPlanError(
            404, "CRM_CONTRACT_NOT_FOUND", f"合同 {contract_id} 不存在或已删除"
        )
    return contract


@router.get(
    "/contracts/{contract_id}/payment-plans/check", response_model=CheckResponse
)
def check_payment_plans(
    contract_id: uuid.UUID, session: SessionDep, actor: ActorDep
) -> CheckResponse:
    contract = _require_contract(session, contract_id)
    issues = check_contract(session, contract)
    plans = load_live_plans(session, contract_id)
    return CheckResponse(
        contract_id=contract.id,
        contract_amount_fen=contract.amount_fen,
        plan_total_fen=sum(plan.amount_due_fen for plan in plans),
        issues=[
            PaymentIssueOut(
                type=issue.type,
                installment_ids=issue.installment_ids,
                detail=issue.detail,
                diff_fen=issue.diff_fen,
            )
            for issue in issues
        ],
    )


@router.post("/payment-plans/merge", response_model=MergeResponse)
def merge_payment_plans(
    request: MergeRequest, session: SessionDep, actor: ActorDep
) -> MergeResponse:
    with session.begin():
        outcome = merge_installments(
            session,
            contract_id=request.contract_id,
            installment_ids=request.installment_ids,
            due_date=request.due_date,
            confirm=request.confirm,
            actor_id=actor.user_id,
        )
        plans = load_live_plans(session, outcome.contract_id)
        return MergeResponse(
            contract_id=outcome.contract_id,
            retained_plan_id=outcome.retained_plan_id,
            merged_plan_ids=outcome.merged_plan_ids,
            amount_due_fen=outcome.amount_due_fen,
            amount_paid_fen=outcome.amount_paid_fen,
            installments=[_serialize(plan) for plan in plans],
        )


@router.post("/payment-plans/{plan_id}/split", response_model=SplitResponse)
def split_payment_plan(
    plan_id: uuid.UUID, request: SplitRequest, session: SessionDep, actor: ActorDep
) -> SplitResponse:
    parts = [
        SplitPartInput(due_date=part.due_date, amount_due_fen=part.amount_due_fen)
        for part in request.parts
    ]
    with session.begin():
        outcome = split_installment(
            session,
            plan_id=plan_id,
            parts=parts,
            confirm=request.confirm,
            actor_id=actor.user_id,
        )
        plans = load_live_plans(session, outcome.contract_id)
        return SplitResponse(
            contract_id=outcome.contract_id,
            source_plan_id=outcome.source_plan_id,
            plan_ids=outcome.plan_ids,
            amount_due_fen=outcome.amount_due_fen,
            installments=[_serialize(plan) for plan in plans],
        )
