"""期次重编号：单条窗口更新一次落位，依赖可延迟的期次号约束。"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.models import CrmPaymentPlan
from app.services.payment_plan.rules import numbers_are_dense

CONSTRAINT_NAME = "uq_crm_payment_plan_contract_no"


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
    """把该合同全部未删除期次按 (due_date, id) 一次写成 1..n。

    期次号约束是 DEFERRABLE INITIALLY IMMEDIATE：本函数先在本事务内把它延迟到
    提交前检查，再用一条 UPDATE ... FROM (row_number() ...) 同时改完所有行，
    最后恢复 IMMEDIATE 让违反在事务内立刻暴露。全程没有 +1000 之类的中间号，
    事务回滚后库内仍是原值。
    """
    where = _live_where(contract_id)
    session.execute(text(f'SET CONSTRAINTS "{CONSTRAINT_NAME}" DEFERRED'))
    ranked = (
        select(
            CrmPaymentPlan.id.label("plan_id"),
            func.row_number()
            .over(
                order_by=(CrmPaymentPlan.due_date.asc(), CrmPaymentPlan.id.asc())
            )
            .label("new_no"),
        )
        .where(*where)
        .subquery()
    )
    rows = session.execute(
        update(CrmPaymentPlan)
        .where(CrmPaymentPlan.id == ranked.c.plan_id)
        .values(installment_no=ranked.c.new_no)
        .execution_options(synchronize_session=False)
        .returning(CrmPaymentPlan.id, CrmPaymentPlan.installment_no)
    ).all()
    session.execute(text(f'SET CONSTRAINTS "{CONSTRAINT_NAME}" IMMEDIATE'))
    session.flush()
    session.expire_all()
    numbers = list(session.scalars(select(CrmPaymentPlan.installment_no).where(*where)).all())
    if not numbers_are_dense(numbers):
        raise RenumberInvariantError(
            f"重编号后号集合不是 1..{len(numbers)}：{sorted(numbers)}"
        )
    return sorted(((plan_id, number) for plan_id, number in rows), key=lambda item: item[1])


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
