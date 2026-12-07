"""并发重编号：同一合同由事务级 advisory lock 串行，最终号 1..n 无重复。"""

from __future__ import annotations

import threading
import time
from datetime import date

from sqlalchemy import select, text

from app.models import CrmPaymentPlan
from app.services.payment_plan.renumber import renumber_installments
from tests.factories import make_contract, make_plan


def _live_numbers(session, contract_id) -> list[int]:
    return sorted(
        session.scalars(
            select(CrmPaymentPlan.installment_no).where(
                CrmPaymentPlan.contract_id == contract_id,
                CrmPaymentPlan.deleted_at.is_(None),
            )
        ).all()
    )


def test_concurrent_renumber_serializes_by_contract(db):
    """A 持锁重编号未提交时，B 必须等 A 结束；两人都提交后号恰为 1..n。"""
    with db.session() as setup:
        contract = make_contract(setup, amount_fen=3_000_000)
        contract_id = contract.id
        for number, month in ((3, 3), (1, 1), (2, 2)):
            make_plan(
                setup,
                contract,
                installment_no=number,
                due_date=date(2026, month, 5),
                amount_due_fen=1_000_000,
            )

    first = db.factory()
    second = db.factory()
    ready = threading.Event()
    done = threading.Event()
    errors: list[BaseException] = []
    state: dict[str, float | int] = {}

    def contender() -> None:
        try:
            second.begin()
            state["pid2"] = second.execute(text("SELECT pg_backend_pid()")).scalar_one()
            ready.set()
            renumber_installments(second, contract_id)
            state["done_at"] = time.monotonic()
            second.commit()
        except BaseException as exc:  # noqa: BLE001 - 线程内异常要带回主线程
            errors.append(exc)
            second.rollback()
        finally:
            done.set()
            second.close()

    try:
        first.begin()
        pid1 = first.execute(text("SELECT pg_backend_pid()")).scalar_one()
        renumber_installments(first, contract_id)

        thread = threading.Thread(target=contender, name="renumber-b")
        thread.start()
        assert ready.wait(5), "第二个事务未在 5 秒内进入重编号"

        waited_for_lock = False
        for _ in range(100):
            wait_event = first.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": state["pid2"]},
            ).scalar_one_or_none()
            if wait_event == "Lock":
                waited_for_lock = True
                break
            time.sleep(0.02)
        assert waited_for_lock, "第二个事务没有等待 advisory lock"

        held = first.execute(
            text(
                "SELECT count(*) FROM pg_locks"
                " WHERE locktype = 'advisory' AND pid = :pid AND granted"
            ),
            {"pid": pid1},
        ).scalar_one()
        assert held >= 1

        time.sleep(0.2)
        assert not done.is_set(), "第一个事务提交前，第二个不应完成"
        commit_at = time.monotonic()
        first.commit()
        assert done.wait(10), "第一个事务提交后，第二个仍未完成"
        assert not errors, errors
        # Windows 的 monotonic 粒度可能让两次读数相同；串行性已由「提交前 done 未置位」证明。
        assert state["done_at"] >= commit_at

        thread.join(5)
        assert not thread.is_alive()
    finally:
        first.close()

    with db.session() as fresh:
        numbers = _live_numbers(fresh, contract_id)
        assert numbers == [1, 2, 3]
        assert len(set(numbers)) == 3
        assert max(numbers) < 1000
