"""回款期次异常检查：duplicate / gap / sum_mismatch / order 四类规则。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CrmContract, CrmPaymentPlan

ISSUE_DUPLICATE = "duplicate"
ISSUE_GAP = "gap"
ISSUE_SUM_MISMATCH = "sum_mismatch"
ISSUE_ORDER = "order"

ISSUE_ORDER_SEQUENCE = (ISSUE_DUPLICATE, ISSUE_GAP, ISSUE_SUM_MISMATCH, ISSUE_ORDER)


@dataclass(frozen=True)
class PaymentIssue:
    type: str
    installment_ids: list[str]
    detail: str
    diff_fen: int | None = None

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "type": self.type,
            "installment_ids": self.installment_ids,
            "detail": self.detail,
        }
        if self.diff_fen is not None:
            payload["diff_fen"] = self.diff_fen
        return payload


def load_live_plans(
    session: Session, contract_id: uuid.UUID, *, for_update: bool = False
) -> list[CrmPaymentPlan]:
    """一次取全该合同未删除期次，按 (期次号, 到期日, id) 稳定排序。"""
    stmt = (
        select(CrmPaymentPlan)
        .where(
            CrmPaymentPlan.contract_id == contract_id,
            CrmPaymentPlan.deleted_at.is_(None),
        )
        .order_by(
            CrmPaymentPlan.installment_no.asc(),
            CrmPaymentPlan.due_date.asc(),
            CrmPaymentPlan.id.asc(),
        )
    )
    if for_update:
        stmt = stmt.with_for_update()
    return list(session.scalars(stmt).all())


def _installment_label(plan: CrmPaymentPlan) -> str:
    return f"第 {plan.installment_no} 期"


def detect_duplicate(plans: list[CrmPaymentPlan]) -> list[PaymentIssue]:
    buckets: dict[tuple[date, int], list[CrmPaymentPlan]] = {}
    for plan in sorted(plans, key=lambda item: (item.installment_no, str(item.id))):
        buckets.setdefault((plan.due_date, plan.amount_due_fen), []).append(plan)
    issues: list[PaymentIssue] = []
    for (due_date, amount_fen), group in buckets.items():
        if len(group) < 2:
            continue
        labels = "、".join(_installment_label(item) for item in group)
        detail = (
            f"到期日 {due_date.isoformat()} 与应收金额 {amount_fen} 分完全相同：{labels}，"
            f"共 {len(group)} 期"
        )
        issues.append(
            PaymentIssue(ISSUE_DUPLICATE, [str(item.id) for item in group], detail)
        )
    return issues


def detect_gap(plans: list[CrmPaymentPlan]) -> list[PaymentIssue]:
    if not plans:
        return []
    by_no = {plan.installment_no: plan for plan in plans}
    missing_runs: list[list[int]] = []
    for number in range(1, max(by_no) + 1):
        if number in by_no:
            continue
        if missing_runs and number == missing_runs[-1][-1] + 1:
            missing_runs[-1].append(number)
        else:
            missing_runs.append([number])
    issues: list[PaymentIssue] = []
    for run in missing_runs:
        before = max((no for no in by_no if no < run[0]), default=None)
        after = min((no for no in by_no if no > run[-1]), default=None)
        boundary = [by_no[no] for no in (before, after) if no is not None]
        labels = "、".join(f"第 {no} 期" for no in run)
        context = ""
        if before is not None and after is not None:
            context = f"，前一期为第 {before} 期、后一期为第 {after} 期"
        detail = f"期次号不连续：缺少{labels}{context}"
        issues.append(
            PaymentIssue(ISSUE_GAP, [str(item.id) for item in boundary], detail)
        )
    return issues


def detect_sum_mismatch(
    plans: list[CrmPaymentPlan], contract_amount_fen: int
) -> list[PaymentIssue]:
    total_fen = sum(plan.amount_due_fen for plan in plans)
    if total_fen == contract_amount_fen:
        return []
    diff_fen = total_fen - contract_amount_fen
    detail = (
        f"期次应收合计 {total_fen} 分与合同金额 {contract_amount_fen} 分不相等，"
        f"差额 {diff_fen:+d} 分"
    )
    return [
        PaymentIssue(
            ISSUE_SUM_MISMATCH,
            [str(plan.id) for plan in plans],
            detail,
            diff_fen=diff_fen,
        )
    ]


def detect_order(plans: list[CrmPaymentPlan]) -> list[PaymentIssue]:
    ordered = sorted(plans, key=lambda item: (item.installment_no, str(item.id)))
    inversions: list[tuple[CrmPaymentPlan, CrmPaymentPlan]] = []
    for previous, current in pairwise(ordered):
        if current.due_date < previous.due_date:
            inversions.append((previous, current))
    if not inversions:
        return []
    ids: list[str] = []
    for previous, current in inversions:
        for plan in (previous, current):
            key = str(plan.id)
            if key not in ids:
                ids.append(key)
    detail = "到期日未随期次号递增：" + "；".join(
        f"第 {previous.installment_no} 期 {previous.due_date.isoformat()} 晚于"
        f"第 {current.installment_no} 期 {current.due_date.isoformat()}"
        for previous, current in inversions
    )
    return [PaymentIssue(ISSUE_ORDER, ids, detail)]


def check_contract(session: Session, contract: CrmContract) -> list[PaymentIssue]:
    """按固定顺序返回四类问题，空合同返回空列表。"""
    plans = load_live_plans(session, contract.id)
    issues: dict[str, list[PaymentIssue]] = {
        ISSUE_DUPLICATE: detect_duplicate(plans),
        ISSUE_GAP: detect_gap(plans),
        ISSUE_SUM_MISMATCH: detect_sum_mismatch(plans, contract.amount_fen),
        ISSUE_ORDER: detect_order(plans),
    }
    ordered: list[PaymentIssue] = []
    for issue_type in ISSUE_ORDER_SEQUENCE:
        ordered.extend(issues[issue_type])
    return ordered
