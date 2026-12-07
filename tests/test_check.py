"""AC1：四类异常各自的虚构合同样例，check 接口全部识别。"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from tests.factories import auth_headers, make_contract, make_plan


def _seed_case(session, case: str):
    if case == "duplicate":
        contract = make_contract(session, amount_fen=3_000_000)
        plans = [
            make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000),
            make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=1_000_000),
            make_plan(session, contract, installment_no=3, due_date=date(2026, 2, 5), amount_due_fen=1_000_000),
        ]
        expected_indexes = [1, 2]
    elif case == "gap":
        contract = make_contract(session, amount_fen=3_000_000)
        plans = [
            make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000),
            make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=1_000_000),
            make_plan(session, contract, installment_no=4, due_date=date(2026, 4, 5), amount_due_fen=1_000_000),
        ]
        expected_indexes = [1, 2]
    elif case == "sum_mismatch":
        contract = make_contract(session, amount_fen=3_000_000)
        plans = [
            make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=900_000),
            make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=900_000),
            make_plan(session, contract, installment_no=3, due_date=date(2026, 3, 5), amount_due_fen=900_000),
        ]
        expected_indexes = [0, 1, 2]
    else:  # order
        contract = make_contract(session, amount_fen=3_000_000)
        plans = [
            make_plan(session, contract, installment_no=1, due_date=date(2026, 3, 10), amount_due_fen=1_000_000),
            make_plan(session, contract, installment_no=2, due_date=date(2026, 1, 10), amount_due_fen=1_000_000),
            make_plan(session, contract, installment_no=3, due_date=date(2026, 2, 10), amount_due_fen=1_000_000),
        ]
        expected_indexes = [0, 1]
    return contract, plans, expected_indexes


@pytest.mark.parametrize("case", ["duplicate", "gap", "sum_mismatch", "order"])
def test_check_detects_exactly_the_planted_issue(client, db, case):
    with db.session() as session:
        contract, plans, expected_indexes = _seed_case(session, case)
        contract_id = contract.id
        ids = [str(plan.id) for plan in plans]

    response = client.get(
        f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=auth_headers()
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [issue["type"] for issue in body["issues"]] == [case]
    assert body["issues"][0]["installment_ids"] == [ids[index] for index in expected_indexes]
    assert body["issues"][0]["detail"]
    if case == "sum_mismatch":
        assert body["issues"][0]["diff_fen"] == -300_000
        assert body["contract_amount_fen"] == 3_000_000
        assert body["plan_total_fen"] == 2_700_000


def test_check_returns_empty_list_for_clean_contract(client, db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=2_000_000)
        make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=1_000_000)
        contract_id = contract.id

    response = client.get(
        f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=auth_headers()
    )
    assert response.status_code == 200, response.text
    assert response.json()["issues"] == []


def test_check_ignores_soft_deleted_plans(client, db):
    with db.session() as session:
        contract = make_contract(session, amount_fen=1_000_000)
        live = make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        removed = make_plan(session, contract, installment_no=2, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
        removed.deleted_at = datetime(2026, 2, 1, tzinfo=UTC)
        session.flush()
        contract_id = contract.id
        live_id = str(live.id)

    response = client.get(
        f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=auth_headers()
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["issues"] == []
    assert body["plan_total_fen"] == 1_000_000
    assert live_id


def test_check_unknown_contract_returns_404(client):
    response = client.get(
        "/api/crm/contracts/00000000-0000-4000-8000-0000000000ff/payment-plans/check",
        headers=auth_headers(),
    )
    assert response.status_code == 404
    assert response.json()["code"] == "CRM_CONTRACT_NOT_FOUND"


def test_check_requires_permission_code(client, db):
    response = client.get(
        "/api/crm/contracts/00000000-0000-4000-8000-0000000000ff/payment-plans/check",
        headers=auth_headers(permissions="crm.contract.read"),
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "IAM_PERMISSION_DENIED"
