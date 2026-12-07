"""CRM 回款期次基础表：合同、期次、到账流水。

Revision ID: 20261207_0001
Revises:
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261207_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_contract",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("contract_no", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("amount_fen", sa.BigInteger(), nullable=False),
        sa.Column("payment_status", sa.String(length=16), nullable=False),
        sa.CheckConstraint("amount_fen >= 0", name="ck_crm_contract_amount_fen_non_negative"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_crm_contract_org_no", "crm_contract", ["org_id", "contract_no"])

    op.create_table(
        "crm_payment_plan",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("installment_no", sa.Integer(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("amount_due_fen", sa.BigInteger(), nullable=False),
        sa.Column("amount_paid_fen", sa.BigInteger(), nullable=False),
        sa.Column("invoice_status", sa.String(length=16), nullable=False),
        sa.Column("payment_status", sa.String(length=16), nullable=False),
        sa.Column("merged_into_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("amount_due_fen >= 0", name="ck_crm_payment_plan_due_non_negative"),
        sa.CheckConstraint("amount_paid_fen >= 0", name="ck_crm_payment_plan_paid_non_negative"),
        sa.CheckConstraint(
            "amount_paid_fen <= amount_due_fen",
            name="ck_crm_payment_plan_paid_not_above_due",
        ),
        sa.ForeignKeyConstraint(["contract_id"], ["crm_contract.id"]),
        sa.ForeignKeyConstraint(["merged_into_id"], ["crm_payment_plan.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    # PostgreSQL 的唯一索引不能 DEFERRABLE，部分唯一约束也无法用 UNIQUE 约束表达；
    # 这里用 btree 等值排他约束达到同样的「未删除期次号唯一」语义，并允许事务内延迟检查。
    op.execute(
        "ALTER TABLE crm_payment_plan ADD CONSTRAINT uq_crm_payment_plan_contract_no "
        "EXCLUDE USING btree (contract_id WITH =, installment_no WITH =) "
        "WHERE (deleted_at IS NULL) DEFERRABLE INITIALLY IMMEDIATE"
    )
    op.create_index(
        "ix_crm_payment_plan_contract_due",
        "crm_payment_plan",
        ["contract_id", "due_date"],
    )
    op.create_index(
        "ix_crm_payment_plan_org_site", "crm_payment_plan", ["org_id", "site_id"]
    )

    op.create_table(
        "crm_payment_receipt",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("amount_fen", sa.BigInteger(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("voucher_no", sa.String(length=64), nullable=False),
        sa.CheckConstraint("amount_fen >= 0", name="ck_crm_payment_receipt_amount_non_negative"),
        sa.ForeignKeyConstraint(["plan_id"], ["crm_payment_plan.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_crm_payment_receipt_plan", "crm_payment_receipt", ["plan_id"])


def downgrade() -> None:
    op.drop_index("ix_crm_payment_receipt_plan", table_name="crm_payment_receipt")
    op.drop_table("crm_payment_receipt")
    op.drop_index("ix_crm_payment_plan_org_site", table_name="crm_payment_plan")
    op.drop_index("ix_crm_payment_plan_contract_due", table_name="crm_payment_plan")
    op.execute("ALTER TABLE crm_payment_plan DROP CONSTRAINT uq_crm_payment_plan_contract_no")
    op.drop_table("crm_payment_plan")
    op.drop_index("ix_crm_contract_org_no", table_name="crm_contract")
    op.drop_table("crm_contract")
