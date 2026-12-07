"""迁移产物：部分唯一索引、统一列与 alembic 版本表。"""

from __future__ import annotations

from sqlalchemy import text


def test_partial_unique_index_is_created(db):
    with db.engine.connect() as connection:
        indexdef = connection.execute(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_crm_payment_plan_contract_no'")
        ).scalar_one_or_none()
        assert indexdef is not None
        assert "UNIQUE" in indexdef
        assert "deleted_at IS NULL" in indexdef


def test_business_tables_share_audit_columns(db):
    with db.engine.connect() as connection:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        expected = {
            "id",
            "org_id",
            "site_id",
            "created_at",
            "created_by",
            "updated_at",
            "deleted_at",
        }
        for table in ("crm_contract", "crm_payment_plan", "crm_payment_receipt"):
            columns = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns"
                        " WHERE table_schema = :schema AND table_name = :table"
                    ),
                    {"schema": schema, "table": table},
                )
            }
            assert expected.issubset(columns), table
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "20261207_0001"
