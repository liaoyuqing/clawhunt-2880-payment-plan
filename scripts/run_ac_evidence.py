"""逐条 AC 取证：真实 PostgreSQL 16 + 真实迁移 + ASGI 调用三个接口。

产物：docs/checks/ac-states.log（固定字段）与 docs/evidence/ac*.html（供截图）。
需要环境变量 CRMPAY_TEST_DATABASE_URL 指向一个可建 schema 的空库。
"""

from __future__ import annotations

import html
import json
import os
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateSchema, DropSchema

from app.models import CrmPaymentPlan, CrmPaymentReceipt
from tests.factories import auth_headers, make_contract, make_plan, make_receipt

ENV = "CRMPAY_TEST_DATABASE_URL"
EVIDENCE = ROOT / "docs" / "evidence"
CHECKS = ROOT / "docs" / "checks"


def _migrate(database_url: str, schema: str) -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    os.environ["DB_SCHEMA"] = schema
    command.upgrade(config, "head")


class Db:
    def __init__(self, engine: Engine, factory: sessionmaker[Session]) -> None:
        self.engine = engine
        self.factory = factory

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _page(title: str, subtitle: str, sections: list[dict[str, str]]) -> str:
    css = (
        "body{font-family:Segoe UI,Microsoft YaHei,sans-serif;margin:0;padding:24px 32px;"
        "background:#f6f7f9;color:#1c2430}"
        "h1{font-size:22px;margin:0 0 4px}.meta{color:#5b6676;font-size:13px;margin-bottom:18px}"
        "section{background:#fff;border:1px solid #d9dee6;border-radius:8px;padding:16px 18px;"
        "margin-bottom:16px}h2{font-size:15px;margin:0 0 10px;color:#243447}"
        ".badge{display:inline-block;padding:2px 8px;border-radius:4px;font-size:12px;"
        "color:#fff;background:#2f6feb;margin-left:8px;vertical-align:middle}"
        ".badge.err{background:#c0392b}.badge.ok{background:#1e8e4f}"
        "pre{background:#0f172a;color:#d7e2f1;padding:12px;border-radius:6px;overflow:auto;"
        "font-size:12px;line-height:1.45;max-height:340px}"
        "ul{margin:8px 0 0 18px;padding:0;font-size:13px;line-height:1.7}"
        "code{font-size:12px}td,th{border:1px solid #d9dee6;padding:6px 10px;font-size:13px}"
        "table{border-collapse:collapse;width:100%}th{background:#eef2f7;text-align:left}"
    )
    body = [
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
        f"<title>{html.escape(title)}</title><style>{css}</style></head><body>",
        f"<h1>{html.escape(title)}</h1>",
        f'<div class="meta">{html.escape(subtitle)}</div>',
    ]
    for section in sections:
        badge_class = section.get("badge_class", "ok")
        body.append("<section>")
        body.append(
            f"<h2>{html.escape(section['label'])}"
            f"<span class=\"badge {badge_class}\">{html.escape(section['badge'])}</span></h2>"
        )
        body.append(f"<pre>{html.escape(section['request'])}</pre>")
        body.append(f"<pre>{html.escape(section['response'])}</pre>")
        if section.get("facts"):
            body.append("<ul>")
            for fact in section["facts"].splitlines():
                body.append(f"<li>{html.escape(fact)}</li>")
            body.append("</ul>")
        body.append("</section>")
    body.append("</body></html>")
    return "\n".join(body)


def _write(name: str, content: str) -> str:
    path = EVIDENCE / name
    path.write_text(content, encoding="utf-8")
    return f"docs/evidence/{name}"


def main() -> int:
    database_url = (os.environ.get(ENV) or "").strip()
    if not database_url:
        print(f"未设置 {ENV}")
        return 2
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    CHECKS.mkdir(parents=True, exist_ok=True)

    schema = f"ev_crmpay_{uuid.uuid4().hex[:10]}"
    admin = create_engine(database_url, poolclass=NullPool)
    engine = None
    log_rows: list[tuple[str, str, str, str, str]] = []
    summary: list[str] = []
    try:
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        _migrate(database_url, schema)
        engine = create_engine(
            database_url,
            poolclass=NullPool,
            connect_args={"options": f"-csearch_path={schema}"},
        )
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        db = Db(engine, factory)

        from app.db import get_session
        from app.main import create_app

        application = create_app()

        def override_session():
            session = db.factory()
            try:
                yield session
            finally:
                session.close()

        application.dependency_overrides[get_session] = override_session
        client = TestClient(application)
        headers = auth_headers()

        # AC1: 四类异常各自的虚构合同
        cases = [
            ("duplicate", [
                (1, date(2026, 1, 5), 1_000_000),
                (2, date(2026, 2, 5), 1_000_000),
                (3, date(2026, 2, 5), 1_000_000),
            ], 2),
            ("gap", [
                (1, date(2026, 1, 5), 1_000_000),
                (2, date(2026, 2, 5), 1_000_000),
                (4, date(2026, 4, 5), 1_000_000),
            ], 2),
            ("sum_mismatch", [
                (1, date(2026, 1, 5), 900_000),
                (2, date(2026, 2, 5), 900_000),
                (3, date(2026, 3, 5), 900_000),
            ], 3),
            ("order", [
                (1, date(2026, 3, 10), 1_000_000),
                (2, date(2026, 1, 10), 1_000_000),
                (3, date(2026, 2, 10), 1_000_000),
            ], 2),
        ]
        sections = []
        for case, rows, expected_count in cases:
            with db.session() as session:
                contract = make_contract(session, amount_fen=3_000_000)
                for number, due, amount in rows:
                    make_plan(session, contract, installment_no=number, due_date=due, amount_due_fen=amount)
                contract_id = contract.id
            response = client.get(
                f"/api/crm/contracts/{contract_id}/payment-plans/check", headers=headers
            )
            payload = response.json()
            types = [issue["type"] for issue in payload["issues"]]
            matched = response.status_code == 200 and types == [case]
            issue = payload["issues"][0]
            if not matched:
                raise SystemExit(f"AC1 {case} 未按预期识别：{response.status_code} {payload}")
            if len(issue["installment_ids"]) != expected_count:
                raise SystemExit(f"AC1 {case} installment_ids 数量不符：{issue}")
            if case == "sum_mismatch" and issue["diff_fen"] != -300_000:
                raise SystemExit(f"AC1 差额不符：{issue}")
            sections.append({
                "label": f"{case} · 合同 {contract_id}",
                "badge": f"HTTP {response.status_code}",
                "request": f"GET /api/crm/contracts/{contract_id}/payment-plans/check",
                "response": _json(payload),
                "facts": (
                    f"识别结果 issues = {types}\n"
                    f"installment_ids 数量 = {len(issue['installment_ids'])}（预期 {expected_count}）\n"
                    f"detail = {issue['detail']}"
                ),
            })
            log_rows.append(("AC1", f"{case} 识别", f"issues 恰好 ['{case}'] 且 installment_ids 数量 {expected_count}", f"HTTP 200，issues={types}，ids={len(issue['installment_ids'])}", "docs/evidence/ac1-check.html"))
        _write("ac1-check.html", _page("AC1 四类回款期次异常检查", "虚构合同样例，GET check 接口真实响应", sections))
        summary.append("AC1 OK")

        # AC2: 合并第 2、3 期
        with db.session() as session:
            contract = make_contract(session, amount_fen=3_000_000)
            first = make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
            second = make_plan(session, contract, installment_no=2, due_date=date(2026, 2, 5), amount_due_fen=1_000_000, amount_paid_fen=200_000)
            third = make_plan(session, contract, installment_no=3, due_date=date(2026, 3, 5), amount_due_fen=1_000_000, amount_paid_fen=300_000)
            make_receipt(session, second, amount_fen=200_000)
            make_receipt(session, third, amount_fen=300_000)
            contract_id, second_id, third_id = contract.id, second.id, third.id
        merge_request = {
            "contract_id": str(contract_id),
            "installment_ids": [str(second_id), str(third_id)],
            "confirm": True,
        }
        response = client.post("/api/crm/payment-plans/merge", headers=headers, json=merge_request)
        payload = response.json()
        if response.status_code != 200:
            raise SystemExit(f"AC2 合并失败：{response.status_code} {payload}")
        numbers = [item["installment_no"] for item in payload["installments"]]
        amounts = [item["amount_due_fen"] for item in payload["installments"]]
        with db.session() as session:
            retained = session.get(CrmPaymentPlan, second_id)
            merged = session.get(CrmPaymentPlan, third_id)
            receipts = list(session.scalars(select(CrmPaymentReceipt)).all())
            merged_deleted = merged.deleted_at is not None
            merged_into = str(merged.merged_into_id)
            receipt_plan_ids = sorted({str(item.plan_id) for item in receipts})
            receipt_total = sum(item.amount_fen for item in receipts)
        facts = (
            f"重编号后 installment_no = {numbers}（预期 [1, 2]）\n"
            f"应收合计 = {sum(amounts)}（预期 3000000），实收合计 = {payload['amount_paid_fen']}（预期 500000）\n"
            f"被合并期次 deleted_at = {merged.deleted_at}，merged_into_id 指向保留期次 = {merged_into == str(second_id)}\n"
            f"到账流水 plan_id 集合 = {receipt_plan_ids}（只应含保留期次 {second_id}）\n"
            f"流水合计 = {receipt_total} 分，与保留期次实收 {retained.amount_paid_fen} 分一致"
        )
        expected_ok = (
            numbers == [1, 2]
            and sum(amounts) == 3_000_000
            and payload["amount_paid_fen"] == 500_000
            and merged_deleted
            and merged_into == str(second_id)
            and receipt_plan_ids == [str(second_id)]
            and receipt_total == retained.amount_paid_fen
        )
        if not expected_ok:
            raise SystemExit(f"AC2 断言不符：{payload}")
        ac2_sections = [{
            "label": "合并第 2、3 期",
            "badge": f"HTTP {response.status_code}",
            "request": "POST /api/crm/payment-plans/merge\n" + _json(merge_request),
            "response": _json(payload),
            "facts": facts,
        }]
        _write("ac2-merge.html", _page("AC2 期次合并与重编号", "合并第 2、3 期后的服务端返回与数据库核对", ac2_sections))
        log_rows.append(("AC2", "合并后重编号 / 金额合计 / 流水改挂", "期次号 [1, 2]；应收合计 3000000；流水 plan_id 全部指向保留期次", f"HTTP 200，numbers={numbers}，应收={sum(amounts)}，流水 plan_id={receipt_plan_ids}", "docs/evidence/ac2-merge.html"))
        summary.append("AC2 OK")

        # AC3: 拆分 90000 -> 30000+50000 = 422，30000+60000 = 200
        with db.session() as session:
            contract = make_contract(session, amount_fen=90_000)
            plan = make_plan(session, contract, installment_no=1, due_date=date(2026, 5, 5), amount_due_fen=90_000)
            contract_id, plan_id = contract.id, plan.id

        def split(parts):
            return client.post(
                f"/api/crm/payment-plans/{plan_id}/split",
                headers=headers,
                json={"parts": parts, "confirm": True},
            )

        wrong = split([
            {"due_date": "2026-06-05", "amount_due_fen": 30_000},
            {"due_date": "2026-07-05", "amount_due_fen": 50_000},
        ])
        wrong_body = wrong.json()
        if wrong.status_code != 422 or wrong_body["code"] != "CRM_SPLIT_SUM_MISMATCH":
            raise SystemExit(f"AC3 少金额未拒绝：{wrong.status_code} {wrong_body}")
        if wrong_body["context"]["diff_fen"] != -10_000:
            raise SystemExit(f"AC3 diff_fen 不符：{wrong_body}")
        right = split([
            {"due_date": "2026-06-05", "amount_due_fen": 30_000},
            {"due_date": "2026-07-05", "amount_due_fen": 60_000},
        ])
        right_body = right.json()
        if right.status_code != 200:
            raise SystemExit(f"AC3 正确拆分失败：{right.status_code} {right_body}")
        right_amounts = [item["amount_due_fen"] for item in right_body["installments"]]
        if sum(right_amounts) != 90_000 or len(right_amounts) != 2:
            raise SystemExit(f"AC3 拆分结果不符：{right_body}")
        ac3_sections = [
            {
                "label": "30000 + 50000（合计 80000，少于原应收 90000）",
                "badge": f"HTTP {wrong.status_code}",
                "badge_class": "err",
                "request": f"POST /api/crm/payment-plans/{plan_id}/split\n" + _json({"parts": [
                    {"due_date": "2026-06-05", "amount_due_fen": 30_000},
                    {"due_date": "2026-07-05", "amount_due_fen": 50_000},
                ], "confirm": True}),
                "response": _json(wrong_body),
                "facts": f"错误码 = {wrong_body['code']}；diff_fen = {wrong_body['context']['diff_fen']}（预期 -10000）",
            },
            {
                "label": "30000 + 60000（合计等于原应收 90000）",
                "badge": f"HTTP {right.status_code}",
                "badge_class": "ok",
                "request": f"POST /api/crm/payment-plans/{plan_id}/split\n" + _json({"parts": [
                    {"due_date": "2026-06-05", "amount_due_fen": 30_000},
                    {"due_date": "2026-07-05", "amount_due_fen": 60_000},
                ], "confirm": True}),
                "response": _json(right_body),
                "facts": f"拆成 {len(right_body['plan_ids'])} 期，金额 {right_amounts}，合计 {sum(right_amounts)} 分",
            },
        ]
        _write("ac3-split.html", _page("AC3 期次拆分金额校验", "同一期次先失败后成功的两次真实请求", ac3_sections))
        log_rows.append(("AC3", "拆分金额合计校验", "30000+50000 -> 422 CRM_SPLIT_SUM_MISMATCH diff_fen=-10000；30000+60000 -> 200", f"先 HTTP {wrong.status_code} {wrong_body['code']}，后 HTTP {right.status_code}，金额合计 {sum(right_amounts)}", "docs/evidence/ac3-split.html"))
        summary.append("AC3 OK")

        # AC4: 已开票期次合并 409
        ac4_sections = []
        for invoice_status in ("applied", "invoiced"):
            with db.session() as session:
                contract = make_contract(session, amount_fen=2_000_000)
                first = make_plan(session, contract, installment_no=1, due_date=date(2026, 1, 5), amount_due_fen=1_000_000)
                second = make_plan(
                    session, contract, installment_no=2, due_date=date(2026, 2, 5),
                    amount_due_fen=1_000_000, invoice_status=invoice_status,
                )
                contract_id, first_id, second_id = contract.id, first.id, second.id
            request_body = {
                "contract_id": str(contract_id),
                "installment_ids": [str(first_id), str(second_id)],
                "confirm": True,
            }
            response = client.post("/api/crm/payment-plans/merge", headers=headers, json=request_body)
            body = response.json()
            if response.status_code != 409 or body["code"] != "CRM_MERGE_INVOICED":
                raise SystemExit(f"AC4 {invoice_status} 未拦截：{response.status_code} {body}")
            ac4_sections.append({
                "label": f"invoice_status = {invoice_status}",
                "badge": f"HTTP {response.status_code}",
                "badge_class": "err",
                "request": "POST /api/crm/payment-plans/merge\n" + _json(request_body),
                "response": _json(body),
                "facts": f"错误码 = {body['code']}；context 中列出的已开票期次号 = {[item['installment_no'] for item in body['context']['installments']]}",
            })
            log_rows.append(("AC4", f"{invoice_status} 期次合并", "409 CRM_MERGE_INVOICED", f"HTTP {response.status_code} {body['code']}", "docs/evidence/ac4-invoiced.html"))
        _write("ac4-invoiced.html", _page("AC4 已开票期次禁止合并", "applied 与 invoiced 两种状态各一次真实请求", ac4_sections))
        summary.append("AC4 OK")

        client.close()
    finally:
        if engine is not None:
            engine.dispose()
        with admin.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        admin.dispose()

    header = "AC | 状态项 | 期望值 | 实测值 | 证据文件"
    lines = [header, "-" * 80]
    lines.extend(" | ".join(row) for row in log_rows)
    lines.append("")
    lines.append(f"生成时间：{datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    (CHECKS / "ac-states.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print("SUMMARY:", ", ".join(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
