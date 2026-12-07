#!/usr/bin/env python
"""离线确定性自测：不连数据库，直接验证合并/拆分/检查/重编号的纯规则。

用法：python scripts/verify-ac-offline.py
退出码 0 表示全部断言通过；任一失败打印 FAIL 并返回 1。
"""

from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models import (  # noqa: E402
    INVOICE_STATUS_APPLIED,
    INVOICE_STATUS_INVOICED,
    INVOICE_STATUS_NOT_INVOICED,
)
from app.services.payment_plan.checker import (  # noqa: E402
    detect_duplicate,
    detect_gap,
    detect_order,
    detect_sum_mismatch,
)
from app.services.payment_plan.errors import PaymentPlanError  # noqa: E402
from app.services.payment_plan.rules import (  # noqa: E402
    SplitPart,
    apply_merge_state,
    decide_merge,
    decide_split,
    numbered_order,
    numbers_are_dense,
)

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=UTC)
CONTRACT_FEN = 3_000_000


@dataclass
class Plan:
    installment_no: int
    due_date: date
    amount_due_fen: int
    amount_paid_fen: int = 0
    invoice_status: str = INVOICE_STATUS_NOT_INVOICED
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    merged_into_id: uuid.UUID | None = None
    deleted_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass
class Receipt:
    plan_id: uuid.UUID
    amount_fen: int
    id: uuid.UUID = field(default_factory=uuid.uuid4)


PASSED: list[str] = []
FAILED: list[str] = []


def expect(condition: bool, label: str) -> None:
    if condition:
        PASSED.append(label)
        print(f"  PASS {label}")
    else:
        FAILED.append(label)
        print(f"  FAIL {label}")


def expect_error(code: str, status: int, call, label: str) -> None:
    try:
        call()
    except PaymentPlanError as exc:
        expect(
            exc.code == code and exc.status_code == status,
            f"{label} -> {exc.status_code} {exc.code}",
        )
    else:
        expect(False, f"{label} 未抛出 PaymentPlanError")


def base_plans() -> list[Plan]:
    return [
        Plan(1, date(2026, 1, 15), 1_000_000),
        Plan(2, date(2026, 3, 15), 1_000_000),
        Plan(3, date(2026, 2, 15), 1_000_000),
    ]


def case_ac1() -> None:
    print("AC1 check 四类异常（纯检测函数）")
    plans = base_plans()
    duplicate = detect_duplicate(
        [Plan(1, date(2026, 3, 1), 1_000_000), Plan(2, date(2026, 3, 1), 1_000_000)]
    )
    expect(
        [issue.type for issue in duplicate] == ["duplicate"]
        and len(duplicate[0].installment_ids) == 2,
        "duplicate：同日同额两期被识别，installment_ids 为 2 期",
    )

    gap = detect_gap([Plan(1, date(2026, 1, 1), 1), Plan(2, date(2026, 2, 1), 1), Plan(4, date(2026, 3, 1), 1)])
    expect(
        [issue.type for issue in gap] == ["gap"] and len(gap[0].installment_ids) == 2,
        "gap：缺第 3 期时只报 gap，并带前后相邻期次",
    )

    short = [Plan(1, date(2026, 1, 15), 1_000_000), Plan(2, date(2026, 2, 15), 1_700_000)]
    mismatch = detect_sum_mismatch(short, CONTRACT_FEN)
    expect(
        [issue.type for issue in mismatch] == ["sum_mismatch"]
        and mismatch[0].diff_fen == -300_000,
        "sum_mismatch：合计 2,700,000 对合同 3,000,000，diff_fen=-300000",
    )

    order = detect_order(plans)
    expect(
        [issue.type for issue in order] == ["order"] and len(order[0].installment_ids) == 2,
        "order：第 2 期到期日晚于第 3 期，只报 1 条 order",
    )

    clean = [Plan(index, date(2026, index, 1), 1_000_000) for index in (1, 2, 3)]
    expect(
        not detect_duplicate(clean)
        and not detect_gap(clean)
        and not detect_sum_mismatch(clean, CONTRACT_FEN)
        and not detect_order(clean),
        "干净合同四类均为空",
    )


def case_ac2() -> None:
    print("AC2 合并规则（判定 + 状态写回 + 流水改挂）")
    plans = base_plans()
    second, third = plans[1], plans[2]
    second.amount_paid_fen = 200_000
    third.amount_paid_fen = 300_000
    receipts = [Receipt(second.id, 200_000), Receipt(third.id, 300_000)]

    decision = decide_merge([second, third], receipts)
    expect(
        decision.due_total_fen == 2_000_000
        and decision.paid_total_fen == 500_000
        and decision.receipt_total_fen == 500_000,
        "金额：应收 2,000,000、实收 500,000、流水 500,000",
    )
    expect(
        decision.due_date == date(2026, 2, 15),
        "默认到期日取所选期次最早者 2026-02-15",
    )

    retained, merged = apply_merge_state([second, third], decision, NOW)
    expect(
        retained.amount_due_fen == 2_000_000
        and retained.amount_paid_fen == 500_000
        and retained.due_date == date(2026, 2, 15),
        "落库：保留期次获得合计数与最早到期日",
    )
    expect(
        [plan.id for plan in merged] == [third.id]
        and third.merged_into_id == second.id
        and third.deleted_at == NOW,
        "软删：被合并期次写 merged_into_id 并置 deleted_at",
    )
    after = [plans[0], retained]
    numbering = numbered_order(after)
    expect(
        [number for _plan_id, number in numbering] == [1, 2]
        and numbers_are_dense([number for _plan_id, number in numbering]),
        "重编号：剩余两期按到期日得到 1..2",
    )

    expect_error(
        "CRM_MERGE_NOT_CONTIGUOUS",
        422,
        lambda: decide_merge([plans[0], plans[2]], []),
        "非连续期次（1、3）",
    )
    applied = base_plans()
    applied[1].invoice_status = INVOICE_STATUS_APPLIED
    expect_error(
        "CRM_MERGE_INVOICED",
        409,
        lambda: decide_merge(applied[1:], []),
        "已申请开票的期次不可合并",
    )
    expect_error(
        "CRM_RECEIPT_MISMATCH",
        409,
        lambda: decide_merge(
            [second, third],
            [Receipt(second.id, 200_000), Receipt(third.id, 100_000)],
        ),
        "流水合计与实收不一致",
    )


def case_ac3() -> None:
    print("AC3 拆分规则（合计、准入、拆行、重编号）")
    plan = Plan(1, date(2026, 1, 10), 90_000)
    expect_error(
        "CRM_SPLIT_SUM_MISMATCH",
        422,
        lambda: decide_split(plan, [SplitPart(date(2026, 2, 10), 30_000), SplitPart(date(2026, 3, 10), 50_000)]),
        "30000+50000 不足 90000",
    )
    rows = decide_split(
        plan, [SplitPart(date(2026, 2, 10), 30_000), SplitPart(date(2026, 3, 10), 60_000)]
    )
    expect(
        [row.amount_due_fen for row in rows] == [30_000, 60_000]
        and sum(row.amount_due_fen for row in rows) == 90_000,
        "30000+60000 合计保持 90000",
    )
    expect(
        rows[0].keeps_source_id is True and rows[1].keeps_source_id is False,
        "第一部分复用原期次 id，其余新建",
    )

    paid_plan = Plan(1, date(2026, 1, 10), 200_000, amount_paid_fen=100_000)
    expect_error(
        "CRM_SPLIT_NOT_ALLOWED",
        409,
        lambda: decide_split(
            paid_plan,
            [SplitPart(date(2026, 2, 1), 50_000), SplitPart(date(2026, 2, 2), 150_000)],
        ),
        "有实收的期次不可拆分",
    )
    invoiced_plan = Plan(1, date(2026, 1, 10), 90_000, invoice_status=INVOICE_STATUS_INVOICED)
    expect_error(
        "CRM_SPLIT_NOT_ALLOWED",
        409,
        lambda: decide_split(
            invoiced_plan,
            [SplitPart(date(2026, 2, 1), 30_000), SplitPart(date(2026, 2, 2), 60_000)],
        ),
        "已开票的期次不可拆分",
    )

    siblings = [
        Plan(2, rows[1].due_date, rows[1].amount_due_fen, id=uuid.uuid4()),
        Plan(3, date(2026, 4, 10), 10_000),
    ]
    split_plan = Plan(1, rows[0].due_date, rows[0].amount_due_fen, id=plan.id)
    numbering = numbered_order([split_plan, *siblings])
    expect(
        [number for _plan_id, number in numbering] == [1, 2, 3],
        "拆后按期次到期日重编号为 1..3",
    )


def case_ac4() -> None:
    print("AC4 已开票/已核销拒绝合并")
    for status in (INVOICE_STATUS_APPLIED, INVOICE_STATUS_INVOICED):
        plans = [Plan(2, date(2026, 2, 1), 1_000_000), Plan(3, date(2026, 3, 1), 1_000_000)]
        plans[1].invoice_status = status
        expect_error(
            "CRM_MERGE_INVOICED",
            409,
            lambda plans=plans: decide_merge(plans, []),
            f"{status} 状态返回 409",
        )


def main() -> int:
    case_ac1()
    case_ac2()
    case_ac3()
    case_ac4()
    print()
    print(f"SUMMARY: {len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        print("FAIL: " + "; ".join(FAILED))
        return 1
    print("PASS: AC1-AC4 离线规则全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
