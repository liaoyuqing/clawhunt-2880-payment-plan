"""CRM 核心对象：合同、回款期次、到账流水。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, OrgScopedMixin, utcnow

INVOICE_STATUS_NOT_INVOICED = "not_invoiced"
INVOICE_STATUS_APPLIED = "applied"
INVOICE_STATUS_INVOICED = "invoiced"
INVOICED_STATUSES = frozenset({INVOICE_STATUS_APPLIED, INVOICE_STATUS_INVOICED})


class CrmContract(OrgScopedMixin, Base):
    __tablename__ = "crm_contract"

    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payment_status: Mapped[str] = mapped_column(String(16), nullable=False, default="unpaid")

    __table_args__ = (
        CheckConstraint("amount_fen >= 0", name="ck_crm_contract_amount_fen_non_negative"),
        Index("ix_crm_contract_org_no", "org_id", "contract_no"),
    )


class CrmPaymentPlan(OrgScopedMixin, Base):
    __tablename__ = "crm_payment_plan"

    contract_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("crm_contract.id"), nullable=False
    )
    installment_no: Mapped[int] = mapped_column(nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    amount_due_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    amount_paid_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    invoice_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=INVOICE_STATUS_NOT_INVOICED
    )
    payment_status: Mapped[str] = mapped_column(String(16), nullable=False, default="unpaid")
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("crm_payment_plan.id"), nullable=True
    )

    __table_args__ = (
        CheckConstraint("amount_due_fen >= 0", name="ck_crm_payment_plan_due_non_negative"),
        CheckConstraint("amount_paid_fen >= 0", name="ck_crm_payment_plan_paid_non_negative"),
        CheckConstraint(
            "amount_paid_fen <= amount_due_fen", name="ck_crm_payment_plan_paid_not_above_due"
        ),
        Index(
            "uq_crm_payment_plan_contract_no",
            "contract_id",
            "installment_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_crm_payment_plan_contract_due", "contract_id", "due_date"),
        Index("ix_crm_payment_plan_org_site", "org_id", "site_id"),
    )


class CrmPaymentReceipt(OrgScopedMixin, Base):
    __tablename__ = "crm_payment_receipt"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("crm_payment_plan.id"), nullable=False
    )
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    method: Mapped[str] = mapped_column(String(32), nullable=False, default="bank_transfer")
    voucher_no: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    __table_args__ = (
        CheckConstraint("amount_fen >= 0", name="ck_crm_payment_receipt_amount_non_negative"),
        Index("ix_crm_payment_receipt_plan", "plan_id"),
    )
