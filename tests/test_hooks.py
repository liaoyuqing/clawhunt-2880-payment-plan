"""横切调用：record_change 动作与回款状态派生。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from app.models import CrmPaymentPlan
from app.services.payment_plan import merger as merger_module
from app.services.payment_plan import splitter as splitter_module
from tests.factories import auth_headers, make_contract, make_plan, make_receipt


def test_merge_calls_record_change_and_marks_paid(client, db, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(merger_module, "record_change", lambda **kwargs: calls.append(kwargs))

    with db.session() as session:
        contract = make_contract(session, amount_fen=2_000_000)
        first = make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000, amount_paid_fen=1_000_000)
        second = make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=1_000_000, amount_paid_fen=1_000_000)
        make_receipt(session, first, amount_fen=1_000_000)
        make_receipt(session, second, amount_fen=1_000_000)
        contract_id, first_id, second_id = contract.id, first.id, second.id

    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={"contract_id": str(contract_id), "installment_ids": [str(first_id), str(second_id)], "confirm": True},
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    assert calls[0]["action"] == "merge"
    assert calls[0]["entity_id"] == first_id
    assert calls[0]["payload"]["merged_plan_ids"] == [str(second_id)]
    retained = next(
        item for item in response.json()["installments"] if item["id"] == str(first_id)
    )
    assert retained["payment_status"] == "paid"


def test_split_calls_record_change(client, db, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(splitter_module, "record_change", lambda **kwargs: calls.append(kwargs))

    with db.session() as session:
        contract = make_contract(session, amount_fen=90_000)
        plan = make_plan(session, contract, installment_no=1, due_date=date(2026, 5, 5), amount_due_fen=90_000)
        contract_id, plan_id = contract.id, plan.id

    response = client.post(
        f"/api/crm/payment-plans/{plan_id}/split",
        headers=auth_headers(),
        json={
            "parts": [
                {"due_date": "2026-06-05", "amount_due_fen": 30_000},
                {"due_date": "2026-07-05", "amount_due_fen": 60_000},
            ],
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    assert calls[0]["action"] == "split"
    assert calls[0]["entity_id"] == plan_id
    assert calls[0]["payload"]["amount_due_fen"] == 90_000

    with db.session() as session:
        statuses = {
            str(plan.id): plan.payment_status
            for plan in session.scalars(
                select(CrmPaymentPlan).where(CrmPaymentPlan.contract_id == contract_id)
            ).all()
        }
    assert len(statuses) == 2
    assert set(statuses.values()) == {"unpaid"}
