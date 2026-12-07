"""期次重编号：两段式写入绕开 (contract_id, installment_no) 部分唯一索引。"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import CrmPaymentPlan

RENUMBER_OFFSET = 1000


class RenumberInvariantError(RuntimeError):
    """重编号后号集合不是 1..n，属实现或数据异常，调用方应回滚事务。"""


def _live_where(contract_id: uuid.UUID) -> tuple:
    return (
        CrmPaymentPlan.contract_id == contract_id,
        CrmPaymentPlan.deleted_at.is_(None),
    )


def renumber_installments(
    session: Session, contract_id: uuid.UUID
) -> list[tuple[uuid.UUID, int]]:
    """把该合同全部未删除期次按 (due_date, id) 重新编号为 1..n。

    第一步整体加偏移量写成临时号，第二步再逐行写最终号；两步之间唯一索引
    上不存在重复值。返回 [(期次 id, 最终期次号)]。
    """
    where = _live_where(contract_id)
    session.execute(
        update(CrmPaymentPlan)
        .where(*where)
        .values(installment_no=CrmPaymentPlan.installment_no + RENUMBER_OFFSET)
        .execution_options(synchronize_session=False)
    )
    session.flush()
    rows = session.execute(
        select(CrmPaymentPlan.id, CrmPaymentPlan.due_date)
        .where(*where)
        .order_by(CrmPaymentPlan.due_date.asc(), CrmPaymentPlan.id.asc())
    ).all()
    assignments: list[tuple[uuid.UUID, int]] = []
    for position, (plan_id, _due_date) in enumerate(rows, start=1):
        session.execute(
            update(CrmPaymentPlan)
            .where(CrmPaymentPlan.id == plan_id)
            .values(installment_no=position)
            .execution_options(synchronize_session=False)
        )
        assignments.append((plan_id, position))
    session.flush()
    session.expire_all()
    numbers = list(session.scalars(select(CrmPaymentPlan.installment_no).where(*where)).all())
    if sorted(numbers) != list(range(1, len(numbers) + 1)):
        raise RenumberInvariantError(
            f"重编号后号集合不是 1..{len(numbers)}：{sorted(numbers)}"
        )
    return assignments


def current_numbers(session: Session, contract_id: uuid.UUID) -> dict[str, int]:
    """便于测试与调用方读取当前 (id -> 期次号) 映射。"""
    rows = session.execute(
        select(CrmPaymentPlan.id, CrmPaymentPlan.installment_no).where(
            *_live_where(contract_id)
        )
    ).all()
    return {str(plan_id): number for plan_id, number in rows}


def ordered_numbers(session: Session, contract_id: uuid.UUID) -> list[tuple[date, int]]:
    rows = session.execute(
        select(CrmPaymentPlan.due_date, CrmPaymentPlan.installment_no)
        .where(*_live_where(contract_id))
        .order_by(CrmPaymentPlan.installment_no.asc())
    ).all()
    return [(due_date, number) for due_date, number in rows]
