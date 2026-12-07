"""期次重编号：工单指定的 +1000 两段式，全程在调用方事务内。"""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import CrmPaymentPlan
from app.services.payment_plan.rules import numbers_are_dense

# 第一段（先执行）：号 > 1000 的期次先整体 +1000，把 1001..2000 这段腾空。
SQL_SHIFT_TEMP_HIGH = (
    "UPDATE crm_payment_plan "
    "SET installment_no = installment_no + 1000 "
    "WHERE contract_id = :contract_id AND deleted_at IS NULL "
    "AND installment_no > 1000"
)

# 第一段（后执行）：号 <= 1000 的期次再整体 +1000，落进刚腾空的 1001..2000。
SQL_SHIFT_TEMP_LOW = (
    "UPDATE crm_payment_plan "
    "SET installment_no = installment_no + 1000 "
    "WHERE contract_id = :contract_id AND deleted_at IS NULL "
    "AND installment_no <= 1000"
)

# 事务级 advisory lock：同一合同的合并/拆分/重编号在库侧串行；
# 不同合同哈希到不同 key（偶尔碰撞只会让无关合同串行，不影响正确性），互不阻塞；
# 锁随事务提交/回滚自动释放，无需手动 unlock。
SQL_LOCK_CONTRACT = (
    "SELECT pg_advisory_xact_lock(hashtext(CAST(:contract_id AS text)))"
)

# 第二段：按 (due_date, id) 的窗口序号写最终 1..n，一条语句覆盖全部行。
SQL_ASSIGN_FINAL = (
    "UPDATE crm_payment_plan AS plan "
    "SET installment_no = ranked.new_no "
    "FROM ("
    "SELECT id, row_number() OVER (ORDER BY due_date, id) AS new_no "
    "FROM crm_payment_plan "
    "WHERE contract_id = :contract_id AND deleted_at IS NULL"
    ") AS ranked "
    "WHERE plan.id = ranked.id"
)


class RenumberInvariantError(RuntimeError):
    """重编号后号集合不是 1..n，属实现或数据异常，调用方应回滚事务。"""


def lock_contract(session: Session, contract_id: uuid.UUID) -> None:
    """取合同级事务锁；合并/拆分应在任何行锁之前调用，保证统一的加锁顺序。"""
    session.execute(text(SQL_LOCK_CONTRACT), {"contract_id": contract_id})


def _live_where(contract_id: uuid.UUID) -> tuple:
    return (
        CrmPaymentPlan.contract_id == contract_id,
        CrmPaymentPlan.deleted_at.is_(None),
    )


def renumber_installments(
    session: Session, contract_id: uuid.UUID
) -> list[tuple[uuid.UUID, int]]:
    """按工单算法把该合同全部未删除期次重编号为 1..n。

    进入两段更新前先取事务级 advisory lock，同一合同的并发合并/拆分/重编号
    在数据库侧串行执行，不同合同互不阻塞；锁随事务结束自动释放。
    部分唯一索引仍是最后一道保证：任何绕过本函数、未取锁的改号仍会被索引拦下。
    第一步把现有号整体 +1000 写成临时值：先移 > 1000 的高位，再移 <= 1000 的低位；
    第二步用 row_number() 写最终值。
    这些语句都在调用方的事务里执行：临时号只在本事务内存在，提交前外部不可见；
    任一步失败或进程崩溃，事务整体回滚，库内仍是调用前的原号。
    软删除期次不参与两段更新，也不占用最终编号。
    """
    params = {"contract_id": contract_id}
    lock_contract(session, contract_id)
    # 先 HIGH 后 LOW：低位 +1000 的目标是 1001..2000，这一步执行时该区间已被
    # 高位整体 +1000 清空，所以低位只会写进空号段，不会撞上尚未移位的现有号。
    session.execute(text(SQL_SHIFT_TEMP_HIGH), params)
    session.execute(text(SQL_SHIFT_TEMP_LOW), params)
    session.execute(text(SQL_ASSIGN_FINAL), params)
    session.flush()
    session.expire_all()

    rows = session.execute(
        select(CrmPaymentPlan.id, CrmPaymentPlan.installment_no)
        .where(*_live_where(contract_id))
        .order_by(CrmPaymentPlan.installment_no.asc())
    ).all()
    numbers = [number for _plan_id, number in rows]
    if not numbers_are_dense(numbers):
        raise RenumberInvariantError(
            f"重编号后号集合不是 1..{len(numbers)}：{sorted(numbers)}"
        )
    return [(plan_id, number) for plan_id, number in rows]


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
