"""AC3：拆分金额合计校验与成功路径，以及拆分准入条件。"""

from __future__ import annotations

from datetime import date

import pytest

from tests.factories import auth_headers, make_contract, make_plan


def _seed_single_plan(db, *, amount_fen=90_000, paid_fen=0, invoice_status="not_invoiced"):
    with db.session() as session:
        contract = make_contract(session, amount_fen=amount_fen)
        plan = make_plan(
            session,
            contract,
            installment_no=1,
            due_date=date(2026, 5, 5),
            amount_due_fen=amount_fen,
            amount_paid_fen=paid_fen,
            invoice_status=invoice_status,
        )
        return contract.id, plan.id


def test_split_sum_mismatch_then_success(client, db):
    contract_id, plan_id = _seed_single_plan(db)
    url = f"/api/crm/payment-plans/{plan_id}/split"

    rejected = client.post(
        url,
        headers=auth_headers(),
        json={
            "parts": [
                {"due_date": "2026-06-05", "amount_due_fen": 30_000},
                {"due_date": "2026-07-05", "amount_due_fen": 50_000},
            ],
            "confirm": True,
        },
    )
    assert rejected.status_code == 422
    body = rejected.json()
    assert body["code"] == "CRM_SPLIT_SUM_MISMATCH"
    assert body["context"] == {"expected_fen": 90_000, "actual_fen": 80_000, "diff_fen": -10_000}

    check_after_reject = client.get(
        f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=auth_headers()
    )
    assert check_after_reject.status_code == 200
    assert check_after_reject.json()["plan_total_fen"] == 90_000

    accepted = client.post(
        url,
        headers=auth_headers(),
        json={
            "parts": [
                {"due_date": "2026-06-05", "amount_due_fen": 30_000},
                {"due_date": "2026-07-05", "amount_due_fen": 60_000},
            ],
            "confirm": True,
        },
    )
    assert accepted.status_code == 200, accepted.text
    payload = accepted.json()
    assert len(payload["plan_ids"]) == 2
    assert payload["amount_due_fen"] == 90_000
    assert [item["installment_no"] for item in payload["installments"]] == [1, 2]
    assert [item["amount_due_fen"] for item in payload["installments"]] == [30_000, 60_000]
    assert [item["due_date"] for item in payload["installments"]] == ["2026-06-05", "2026-07-05"]
    assert sum(item["amount_due_fen"] for item in payload["installments"]) == 90_000


def test_split_renumbers_whole_contract_by_due_date(client, db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=200_000)
        first = make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 10), amount_due_fen=100_000)
        second = make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 10), amount_due_fen=100_000)
        contract_id, first_id, second_id = contract.id, first.id, second.id

    response = client.post(
        f"/api/crm/payment-plans/{first_id}/split",
        headers=auth_headers(),
        json={
            "parts": [
                {"due_date": "2026-01-20", "amount_due_fen": 40_000},
                {"due_date": "2026-01-15", "amount_due_fen": 60_000},
            ],
            "confirm": True,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    numbers = {item["id"]: item["installment_no"] for item in body["installments"]}
    new_part_id = next(item for item in body["plan_ids"] if str(item) != str(first_id))
    assert numbers[str(new_part_id)] == 1
    assert numbers[str(first_id)] == 2
    assert numbers[str(second_id)] == 3

    check = client.get(
        f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=auth_headers()
    )
    assert check.status_code == 200
    assert check.json()["issues"] == []


@pytest.mark.parametrize(
    "amount_fen, paid_fen, invoice_status, parts",
    [
        (200_000, 100_000, "not_invoiced", (50_000, 150_000)),
        (90_000, 0, "applied", (30_000, 60_000)),
    ],
)
def test_split_rejects_paid_or_invoiced_plan(client, db, amount_fen, paid_fen, invoice_status, parts):
    _contract_id, plan_id = _seed_single_plan(
        db, amount_fen=amount_fen, paid_fen=paid_fen, invoice_status=invoice_status
    )
    response = client.post(
        f"/api/crm/payment-plans/{plan_id}/split",
        headers=auth_headers(),
        json={
            "parts": [
                {"due_date": "2026-06-05", "amount_due_fen": parts[0]},
                {"due_date": "2026-07-05", "amount_due_fen": parts[1]},
            ],
            "confirm": True,
        },
    )
    assert response.status_code == 409
    assert response.json()["code"] == "CRM_SPLIT_NOT_ALLOWED"


def test_split_validates_part_count(client, db):
    _, plan_id = _seed_single_plan(db)
    too_few = client.post(
        f"/api/crm/payment-plans/{plan_id}/split",
        headers=auth_headers(),
        json={"parts": [{"due_date": "2026-06-05", "amount_due_fen": 90_000}], "confirm": True},
    )
    assert too_few.status_code == 422
    assert too_few.json()["code"] == "CRM_SPLIT_PART_COUNT"

    too_many = client.post(
        f"/api/crm/payment-plans/{plan_id}/split",
        headers=auth_headers(),
        json={
            "parts": [
                {"due_date": "2026-06-05", "amount_due_fen": 7_500} for _ in range(12)
            ]
            + [{"due_date": "2026-06-06", "amount_due_fen": 0}],
            "confirm": True,
        },
    )
    assert too_many.status_code == 422
    assert too_many.json()["code"] == "CRM_SPLIT_PART_COUNT"


def test_split_requires_confirm_flag(client, db):
    _, plan_id = _seed_single_plan(db)
    response = client.post(
        f"/api/crm/payment-plans/{plan_id}/split",
        headers=auth_headers(),
        json={"parts": [{"due_date": "2026-06-05", "amount_due_fen": 30_000}, {"due_date": "2026-07-05", "amount_due_fen": 60_000}]},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "CRM_SPLIT_UNCONFIRMED"
