"""重编号工具：60 期合同、幂等、软删除期次与部分唯一索引。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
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


def test_partial_unique_index_blocks_duplicate_live_number(db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=2_000_000)
        make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        with pytest.raises(IntegrityError):
            make_plan(session, contract, installment_no=1, due_date=date(2026, 2, 5), amount_due_fen=1_000_000)
        session.rollback()
