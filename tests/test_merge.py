"""AC2 / AC4：合并期次、流水改挂、重编号与已开票拦截。"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.models import CrmPaymentPlan, CrmPaymentReceipt
from tests.factories import auth_headers, make_contract, make_plan, make_receipt


def _seed_three(db, *, paid=None, receipt_amounts=None, invoice_statuses=None):
    paid = paid or {}
    receipt_amounts = receipt_amounts or {}
    invoice_statuses = invoice_statuses or {}
    with db.session() as session:
        contract = make_contract(session, amount_fen=3_000_000)
        plans = []
        for number in (1, 2, 3):
            plan = make_plan(
                session,
                contract,
                installment_no=number,
                due_date=date(2026, number, 5),
                amount_due_fen=1_000_000,
                amount_paid_fen=paid.get(number, 0),
                invoice_status=invoice_statuses.get(number, "not_invoiced"),
            )
            plans.append(plan)
            if number in receipt_amounts:
                make_receipt(session, plan, amount_fen=receipt_amounts[number])
        return contract.id, [plan.id for plan in plans]


def test_merge_second_and_third_keeps_numbers_and_amounts(client, db):
    contract_id, ids = _seed_three(
        db, paid={2: 200_000, 3: 300_000}, receipt_amounts={2: 200_000, 3: 300_000}
    )
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={
            "contract_id": str(contract_id),
            "installment_ids": [str(ids[1]), str(ids[2])],
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["retained_plan_id"] == str(ids[1])
    assert body["merged_plan_ids"] == [str(ids[2])]
    assert body["amount_due_fen"] == 2_000_000
    assert body["amount_paid_fen"] == 500_000
    assert [item["installment_no"] for item in body["installments"]] == [1, 2]
    assert [item["id"] for item in body["installments"]] == [str(ids[0]), str(ids[1])]
    assert sum(item["amount_due_fen"] for item in body["installments"]) == 3_000_000

    with db.session() as session:
        retained = session.get(CrmPaymentPlan, ids[1])
        merged = session.get(CrmPaymentPlan, ids[2])
        receipts = list(
            session.scalars(
                select(CrmPaymentReceipt).where(CrmPaymentReceipt.plan_id == ids[1])
            ).all()
        )
        assert retained.amount_due_fen == 2_000_000
        assert retained.amount_paid_fen == 500_000
        assert retained.installment_no == 2
        assert merged.deleted_at is not None
        assert merged.merged_into_id == ids[1]
        assert sum(receipt.amount_fen for receipt in receipts) == 500_000
        assert {str(receipt.plan_id) for receipt in receipts} == {str(ids[1])}
        assert session.scalar(
            select(CrmPaymentReceipt).where(CrmPaymentReceipt.plan_id == ids[2])
        ) is None

    check = client.get(
        f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=auth_headers()
    )
    assert check.status_code == 200, check.text
    assert check.json()["issues"] == []


def test_merge_defaults_due_date_to_earliest_installment(client, db):
    contract_id, ids = _seed_three(db)
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={"contract_id": str(contract_id), "installment_ids": [str(ids[1]), str(ids[2])], "confirm": True},
    )
    assert response.status_code == 200, response.text
    retained = next(
        item for item in response.json()["installments"] if item["id"] == str(ids[1])
    )
    assert retained["due_date"] == "2026-02-05"


def test_merge_honours_explicit_due_date_and_renumbers_by_it(client, db):
    contract_id, ids = _seed_three(db)
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={
            "contract_id": str(contract_id),
            "installment_ids": [str(ids[0]), str(ids[1])],
            "due_date": "2026-12-31",
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    retained = next(item for item in body["installments"] if item["id"] == str(ids[0]))
    assert retained["due_date"] == "2026-12-31"
    assert retained["installment_no"] == 2
    assert [item["installment_no"] for item in body["installments"]] == [1, 2]


@pytest.mark.parametrize("invoice_status", ["applied", "invoiced"])
def test_merge_rejects_invoiced_installment(client, db, invoice_status):
    contract_id, ids = _seed_three(db, invoice_statuses={3: invoice_status})
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={"contract_id": str(contract_id), "installment_ids": [str(ids[1]), str(ids[2])], "confirm": True},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "CRM_MERGE_INVOICED"
    assert body["context"]["installments"][0]["installment_no"] == 3

    with db.session() as session:
        live = list(
            session.scalars(
                select(CrmPaymentPlan).where(
                    CrmPaymentPlan.contract_id == contract_id,
                    CrmPaymentPlan.deleted_at.is_(None),
                )
            ).all()
        )
        assert len(live) == 3
        assert all(plan.merged_into_id is None for plan in live)


def test_merge_requires_confirm_flag(client, db):
    contract_id, ids = _seed_three(db)
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={"contract_id": str(contract_id), "installment_ids": [str(ids[1]), str(ids[2])]},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_MERGE_UNCONFIRMED"


def test_merge_rejects_non_contiguous_numbers(client, db):
    contract_id, ids = _seed_three(db)
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={"contract_id": str(contract_id), "installment_ids": [str(ids[0]), str(ids[2])], "confirm": True},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "CRM_MERGE_NOT_CONTIGUOUS"
    assert body["context"]["installment_nos"] == [1, 3]


def test_merge_twice_rejects_already_merged_plan(client, db):
    contract_id, ids = _seed_three(db)
    payload = {"contract_id": str(contract_id), "installment_ids": [str(ids[1]), str(ids[2])], "confirm": True}
    first = client.post("/api/crm/payment-plans/merge", headers=auth_headers(), json=payload)
    assert first.status_code == 200, first.text
    second = client.post("/api/crm/payment-plans/merge", headers=auth_headers(), json=payload)
    assert second.status_code == 409
    assert second.json()["code"] == "CRM_MERGE_PLAN_ALREADY_MERGED"


def test_merge_rolls_back_on_receipt_mismatch(client, db):
    contract_id, ids = _seed_three(db, paid={2: 200_000}, receipt_amounts={2: 100_000})
    response = client.post(
        "/api/crm/payment-plans/merge",
        headers=auth_headers(),
        json={"contract_id": str(contract_id), "installment_ids": [str(ids[1]), str(ids[2])], "confirm": True},
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "CRM_RECEIPT_MISMATCH"
    assert body["context"]["amount_paid_fen"] == 200_000
    assert body["context"]["receipt_total_fen"] == 100_000
    with db.session() as session:
        retained = session.get(CrmPaymentPlan, ids[1])
        assert retained.amount_due_fen == 1_000_000
        assert retained.installment_no == 2
        live = session.scalars(
            select(CrmPaymentPlan).where(
                CrmPaymentPlan.contract_id == contract_id,
                CrmPaymentPlan.deleted_at.is_(None),
            )
        ).all()
        assert len(list(live)) == 3
