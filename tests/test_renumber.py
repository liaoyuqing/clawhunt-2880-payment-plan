"""重编号工具：60 期乱序合同、幂等、软删除期次、唯一约束与回滚原子性。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import CrmPaymentPlan
from app.services.payment_plan.renumber import (
    current_numbers,
    ordered_numbers,
    renumber_installments,
)
from tests.factories import make_contract, make_plan


def test_renumber_orders_60_installments_by_due_date(db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=6_000_000)
        for number in range(1, 61):
            make_plan(
                session,
                contract,
                installment_no=number,
                due_date=date(2026, 1, 1) + timedelta(days=61 - number),
                amount_due_fen=100_000,
            )

        assignments = renumber_installments(session, contract.id)
        assert len(assignments) == 60
        ordered = ordered_numbers(session, contract.id)
        assert [number for _due, number in ordered] == list(range(1, 61))
        due_dates = [due for due, _number in ordered]
        assert due_dates == sorted(due_dates)

        first_mapping = current_numbers(session, contract.id)
        renumber_installments(session, contract.id)
        assert current_numbers(session, contract.id) == first_mapping


def test_renumber_leaves_soft_deleted_installment_untouched(db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=3_000_000)
        first = make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        removed = make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=1_000_000)
        third = make_plan(session, contract, installment_no=3, due_date=date(2026, 3, 5), amount_due_fen=1_000_000)
        removed.deleted_at = datetime(2026, 4, 1, tzinfo=UTC)
        session.flush()

        renumber_installments(session, contract.id)
        numbers = current_numbers(session, contract.id)
        assert numbers == {str(first.id): 1, str(third.id): 2}
        assert session.get(CrmPaymentPlan, removed.id).installment_no == 2


def test_renumber_handles_numbers_straddling_1000_without_unique_violation(db):
    """合同同时有 1/2 与 1005/1006：先移高位再移低位，+1000 过程中不撞部分唯一索引。"""
    with db.session() as session:
        contract = make_contract(session, amount_fen=4_000_000)
        plan_1005 = make_plan(
            session, contract, installment_no=1005, due_date=date(2026, 1, 5), amount_due_fen=1_000_000
        )
        plan_1 = make_plan(
            session, contract, installment_no=1, due_date=date(2026, 2, 5), amount_due_fen=1_000_000
        )
        plan_1006 = make_plan(
            session, contract, installment_no=1006, due_date=date(2026, 3, 5), amount_due_fen=1_000_000
        )
        plan_2 = make_plan(
            session, contract, installment_no=2, due_date=date(2026, 4, 5), amount_due_fen=1_000_000
        )

        # 跨越 1000 的号位：HIGH 先腾空 1001..2000，LOW 再落进去，全程不应抛 IntegrityError。
        assignments = renumber_installments(session, contract.id)

        assert [number for _plan_id, number in assignments] == [1, 2, 3, 4]
        assert current_numbers(session, contract.id) == {
            str(plan_1005.id): 1,
            str(plan_1.id): 2,
            str(plan_1006.id): 3,
            str(plan_2.id): 4,
        }


def test_partial_unique_index_blocks_duplicate_live_number(db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=2_000_000)
        make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        with pytest.raises(IntegrityError):
            make_plan(session, contract, installment_no=1, due_date=date(2026, 2, 5), amount_due_fen=1_000_000)
        session.rollback()


def test_renumber_is_atomic_and_rolls_back_without_temporary_numbers(db):
    """事务内重编号后故意失败：回滚应回到原号，绝不出现 +1000 的中间号。"""
    session = db.factory()
    contract_id = None
    original: dict[str, int] = {}
    try:
        contract = make_contract(session, amount_fen=3_000_000)
        contract_id = contract.id
        make_plan(session, contract, installment_no=4, due_date=date(2026, 3, 5), amount_due_fen=1_000_000)
        make_plan(session, contract, installment_no=5, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        make_plan(session, contract, installment_no=6, due_date=date(2026, 2, 5), amount_due_fen=1_000_000)
        session.commit()

        original = current_numbers(session, contract_id)
        assert sorted(original.values()) == [4, 5, 6]

        assignments = renumber_installments(session, contract_id)
        assert [number for _plan_id, number in assignments] == [1, 2, 3]
        inside = current_numbers(session, contract_id)
        assert sorted(inside.values()) == [1, 2, 3]
        assert max(inside.values()) <= 3

        raise RuntimeError("模拟提交前崩溃")
    except RuntimeError:
        session.rollback()
    finally:
        session.close()

    with db.session() as fresh:
        after = current_numbers(fresh, contract_id)
        assert after == original, "回滚后应保持原期次号"
        assert max(after.values()) < 1000, "不应残留临时号"


def test_renumber_commit_leaves_only_final_numbers(db):
    """正常提交后号集合恰为 1..n，1000+ 的临时号不落库。"""
    with db.session() as session:
        contract = make_contract(session, amount_fen=3_000_000)
        contract_id = contract.id
        make_plan(session, contract, installment_no=4, due_date=date(2026, 3, 5), amount_due_fen=1_000_000)
        make_plan(session, contract, installment_no=5, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        make_plan(session, contract, installment_no=6, due_date=date(2026, 2, 5), amount_due_fen=1_000_000)
        renumber_installments(session, contract_id)

    with db.session() as fresh:
        numbers = sorted(
            fresh.scalars(
                select(CrmPaymentPlan.installment_no).where(
                    CrmPaymentPlan.contract_id == contract_id,
                    CrmPaymentPlan.deleted_at.is_(None),
                )
            ).all()
        )
        assert numbers == [1, 2, 3]
        assert max(numbers) < 1000
