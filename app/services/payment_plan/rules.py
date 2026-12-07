"""合并、拆分与重编号的纯规则层：只读写领域对象，不连数据库。

服务层先调用这里的函数做判定，再落 SQL；scripts/verify-ac-offline.py 不开数据库
连接即可验证同一批规则，保证离线自测与线上事务走的是同一份判断。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise
from typing import Any

from app.models import INVOICE_STATUS_NOT_INVOICED, INVOICED_STATUSES
from app.services.payment_plan.errors import PaymentPlanError

MIN_PARTS = 2
MAX_PARTS = 12


@dataclass(frozen=True)
class MergeDecision:
    """合并的纯判定结果；服务层据此更新期次与流水的落库目标。"""

    retained_index: int
    merged_indexes: tuple[int, ...]
    due_date: date
    due_total_fen: int
    paid_total_fen: int
    receipt_total_fen: int
    receipt_ids: tuple[uuid.UUID, ...]


@dataclass(frozen=True)
class SplitPart:
    due_date: date
    amount_due_fen: int


@dataclass(frozen=True)
class SplitRow:
    due_date: date
    amount_due_fen: int
    keeps_source_id: bool


def ordered_by_number(plans: list[Any]) -> list[Any]:
    """按 (期次号, id) 排序；合并的保留期次是排序后的第一项。"""
    return sorted(plans, key=lambda plan: (plan.installment_no, str(plan.id)))


def numbered_order(plans: list[Any]) -> list[tuple[Any, int]]:
    """按 (到期日, id) 给出 1..n 的目标期次号，与重编号 SQL 的窗口排序一致。"""
    ordered = sorted(plans, key=lambda plan: (plan.due_date, str(plan.id)))
    return [(plan.id, number) for number, plan in enumerate(ordered, start=1)]


def numbers_are_dense(numbers: list[int]) -> bool:
    return sorted(numbers) == list(range(1, len(numbers) + 1))


def require_confirm(confirm: bool, code: str, message: str) -> None:
    if confirm is not True:
        raise PaymentPlanError(422, code, message)


def validate_merge_ids(installment_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    unique_ids = list(dict.fromkeys(installment_ids))
    if len(unique_ids) != len(installment_ids):
        raise PaymentPlanError(
            422,
            "CRM_MERGE_DUPLICATE_INPUT",
            "installment_ids 不允许重复",
            {"installment_ids": [str(item) for item in installment_ids]},
        )
    if len(unique_ids) < 2:
        raise PaymentPlanError(422, "CRM_MERGE_TOO_FEW", "至少需要 2 个期次才能合并")
    return unique_ids


def decide_merge(
    plans: list[Any], receipts: list[Any], due_date: date | None = None
) -> MergeDecision:
    """校验连续性、开票状态与流水合计，返回合并决策；不修改任何对象。"""
    ordered = ordered_by_number(plans)
    numbers = [plan.installment_no for plan in ordered]
    if any(right - left != 1 for left, right in pairwise(numbers)):
        raise PaymentPlanError(
            422,
            "CRM_MERGE_NOT_CONTIGUOUS",
            "期次号必须连续",
            {"installment_nos": numbers},
        )
    invoiced = [plan for plan in ordered if plan.invoice_status in INVOICED_STATUSES]
    if invoiced:
        raise PaymentPlanError(
            409,
            "CRM_MERGE_INVOICED",
            "所选期次已申请开票或已开票，不能合并",
            {
                "installments": [
                    {
                        "plan_id": str(plan.id),
                        "installment_no": plan.installment_no,
                        "invoice_status": plan.invoice_status,
                    }
                    for plan in invoiced
                ]
            },
        )
    due_total = sum(plan.amount_due_fen for plan in ordered)
    paid_total = sum(plan.amount_paid_fen for plan in ordered)
    receipt_total = sum(int(receipt.amount_fen) for receipt in receipts)
    if receipt_total != paid_total:
        raise PaymentPlanError(
            409,
            "CRM_RECEIPT_MISMATCH",
            "到账流水合计与期次实收合计不一致，合并已回滚",
            {"amount_paid_fen": paid_total, "receipt_total_fen": receipt_total},
        )
    chosen_due = due_date if due_date is not None else min(plan.due_date for plan in ordered)
    return MergeDecision(
        retained_index=0,
        merged_indexes=tuple(range(1, len(ordered))),
        due_date=chosen_due,
        due_total_fen=due_total,
        paid_total_fen=paid_total,
        receipt_total_fen=receipt_total,
        receipt_ids=tuple(receipt.id for receipt in receipts),
    )


def apply_merge_state(
    plans: list[Any], decision: MergeDecision, now: datetime
) -> tuple[Any, list[Any]]:
    """把合并决策写回对象：保留期次收款汇总，被合并期次留痕并软删。"""
    ordered = ordered_by_number(plans)
    retained = ordered[decision.retained_index]
    retained.due_date = decision.due_date
    retained.amount_due_fen = decision.due_total_fen
    retained.amount_paid_fen = decision.paid_total_fen
    retained.updated_at = now
    merged = [ordered[index] for index in decision.merged_indexes]
    for plan in merged:
        plan.merged_into_id = retained.id
        plan.deleted_at = now
        plan.updated_at = now
    return retained, merged


def decide_split(plan: Any, parts: list[SplitPart]) -> tuple[SplitRow, ...]:
    """校验拆分入参并给出每一部分的金额与到期日；不分配期次号。"""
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
    return tuple(
        SplitRow(
            due_date=part.due_date,
            amount_due_fen=part.amount_due_fen,
            keeps_source_id=position == 0,
        )
        for position, part in enumerate(parts)
    )
