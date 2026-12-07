"""回款期次接口的请求与响应模型。"""

from __future__ import annotations

import uuid
from datetime import date

from pydantic import BaseModel, Field


class SplitPart(BaseModel):
    due_date: date
    amount_due_fen: int = Field(ge=0)


class SplitRequest(BaseModel):
    parts: list[SplitPart]
    confirm: bool = False


class MergeRequest(BaseModel):
    contract_id: uuid.UUID
    installment_ids: list[uuid.UUID]
    due_date: date | None = None
    confirm: bool = False


class PaymentIssueOut(BaseModel):
    type: str
    installment_ids: list[str]
    detail: str
    diff_fen: int | None = None


class CheckResponse(BaseModel):
    contract_id: uuid.UUID
    contract_amount_fen: int
    plan_total_fen: int
    issues: list[PaymentIssueOut]


class InstallmentOut(BaseModel):
    id: uuid.UUID
    installment_no: int
    due_date: date
    amount_due_fen: int
    amount_paid_fen: int
    invoice_status: str
    payment_status: str
    merged_into_id: uuid.UUID | None = None


class MergeResponse(BaseModel):
    contract_id: uuid.UUID
    retained_plan_id: uuid.UUID
    merged_plan_ids: list[uuid.UUID]
    amount_due_fen: int
    amount_paid_fen: int
    installments: list[InstallmentOut]


class SplitResponse(BaseModel):
    contract_id: uuid.UUID
    source_plan_id: uuid.UUID
    plan_ids: list[uuid.UUID]
    amount_due_fen: int
    installments: list[InstallmentOut]
