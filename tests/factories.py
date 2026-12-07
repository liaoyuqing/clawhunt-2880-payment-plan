"""虚构测试数据工厂：机构、场地、合同、期次、到账流水。"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from app.models import CrmContract, CrmPaymentPlan, CrmPaymentReceipt

ORG_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
SITE_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")
ACTOR_ID = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000003")

RECEIPT_SEQ = [0]


def auth_headers(permissions: str = "crm.payment.write") -> dict[str, str]:
    return {"X-Actor-Id": str(ACTOR_ID), "X-Actor-Permissions": permissions}


def make_contract(
    session: Session,
    *,
    amount_fen: int,
    contract_no: str = "HT-2026-0001",
    title: str = "示例会员空间年度服务合同",
) -> CrmContract:
    contract = CrmContract(
        org_id=ORG_ID,
        site_id=SITE_ID,
        contract_no=contract_no,
        title=title,
        amount_fen=amount_fen,
        payment_status="unpaid",
        created_by=ACTOR_ID,
    )
    session.add(contract)
    session.flush()
    return contract


def make_plan(
    session: Session,
    contract: CrmContract,
    *,
    installment_no: int,
    due_date: date,
    amount_due_fen: int,
    amount_paid_fen: int = 0,
    invoice_status: str = "not_invoiced",
) -> CrmPaymentPlan:
    plan = CrmPaymentPlan(
        org_id=contract.org_id,
        site_id=contract.site_id,
        contract_id=contract.id,
        installment_no=installment_no,
        due_date=due_date,
        amount_due_fen=amount_due_fen,
        amount_paid_fen=amount_paid_fen,
        invoice_status=invoice_status,
        payment_status="unpaid",
        created_by=contract.created_by,
    )
    session.add(plan)
    session.flush()
    return plan


def make_receipt(session: Session, plan: CrmPaymentPlan, *, amount_fen: int) -> CrmPaymentReceipt:
    RECEIPT_SEQ[0] += 1
    receipt = CrmPaymentReceipt(
        org_id=plan.org_id,
        site_id=plan.site_id,
        plan_id=plan.id,
        amount_fen=amount_fen,
        received_at=datetime(2026, 3, 1, 9, 0, tzinfo=UTC),
        method="bank_transfer",
        voucher_no=f"SK-2026-{RECEIPT_SEQ[0]:04d}",
        created_by=ACTOR_ID,
    )
    session.add(receipt)
    session.flush()
    return receipt
