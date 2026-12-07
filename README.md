# S2-CRM-040 · 回款期次异常检查与期次合并、拆分及重新编号

会员空间平台 CRM 模块的回款期次工具集：异常检查、期次合并、期次拆分，以及合并 / 拆分后的全合同重编号。
接口实现基于 FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16，金额一律以分（整数）存储。

## 交付内容

| 能力 | 入口 |
| --- | --- |
| 期次异常检查 | `GET /api/crm/contracts/{contract_id}/payment-plans/check` |
| 期次合并 | `POST /api/crm/payment-plans/merge` |
| 期次拆分 | `POST /api/crm/payment-plans/{plan_id}/split` |
| 重编号工具 | `app/services/payment_plan/renumber.py` |

业务代码在 `app/`，迁移在 `alembic/`，测试在 `tests/`，取证脚本在 `scripts/`，
取证产物在 `docs/checks/` 与 `docs/evidence/`。

## 目录结构

```text
app/
  api/crm_payment_plans.py        三个 HTTP 接口
  services/payment_plan/
    checker.py                    四类异常规则
    merger.py                     合并：校验、流水改挂、软删除、重编号
    splitter.py                   拆分：校验、拆行、重编号
    renumber.py                   两段式重编号 + 不变量断言
    status.py                     回款状态派生（本地实现）
    errors.py                     领域错误 -> {code, detail, context}
  crm/permissions.py              权限依赖桩（对接 S2-IAM）
  crm/record_change.py            变更记录桩（对接 S2-CRM-010）
  models/crm.py                   合同 / 期次 / 到账流水
alembic/versions/                 建表、约束、部分唯一索引
tests/                            30 个用例，真实 PostgreSQL 跑迁移
scripts/run_ac_evidence.py        逐条 AC 调用接口并生成 HTML 证据
```

## 运行环境与依赖

- Python 3.11+（实测 3.11.9）
- PostgreSQL 16（实测 16.16，含 pgvector 0.8.7；本单未使用向量列）
- 依赖版本固化在 `requirements.txt`：fastapi 0.115.6、uvicorn 0.34.0、SQLAlchemy 2.0.36、
  alembic 1.14.0、psycopg 3.2.3、pydantic 2.10.4、pytest 8.4.2、httpx 0.28.1；
  静态检查工具在 `requirements-dev.txt`：ruff 0.17.6、mypy 1.11.2。

安装：

```bash
python -m venv .venv
python -m pip install -r requirements.txt        # 运行与测试
python -m pip install -r requirements-dev.txt    # 追加 ruff / mypy 静态检查
```

## 配置

连接串只从环境变量读取，仓库与配置文件中不保存任何口令：

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` | 是 | 运行期 PostgreSQL 16 连接串，psycopg 驱动，字段为用户、口令、主机、端口、库名 |
| `DB_SCHEMA` | 否 | 迁移与运行落到的 schema；不填走连接的默认 schema |
| `DB_URL` | 否 | Alembic 迁移专用连接串，优先于 `alembic.ini` 中的空值 |
| `CRMPAY_TEST_DATABASE_URL` | 测试时必填 | 测试用空库连接串，每个用例在其中建临时 schema |

## 迁移

```bash
python -m alembic upgrade head
```

迁移创建 `crm_contract`、`crm_payment_plan`、`crm_payment_receipt` 三张表，统一带
`id / org_id / site_id / created_at / created_by / updated_at / deleted_at` 列，并建立：

- `uq_crm_payment_plan_contract_no`：`(contract_id, installment_no)` 的部分唯一索引，
  只约束 `deleted_at IS NULL` 的行，被合并期次软删除后不再占用期次号；
- `ck_crm_payment_plan_paid_not_above_due`：实收不得超过应收；
- `ix_crm_payment_plan_contract_due`：按合同的到期日索引，供检查与重编号扫描。

## 启动

```bash
python -m uvicorn app.main:app --port 8000
```

健康检查：`GET /healthz` -> `{"status": "ok"}`。

## 接口

三个接口都要求请求头 `X-Actor-Id`（UUID）与 `X-Actor-Permissions`（逗号分隔权限码），
并校验权限码 `crm.payment.write`。鉴权失败返回 401 / 403 与 `{"detail": {"code": ...}}`。

### 1. 异常检查

```http
GET /api/crm/contracts/11111111-1111-4111-8111-111111111111/payment-plans/check
```

```json
{
  "contract_id": "11111111-1111-4111-8111-111111111111",
  "contract_amount_fen": 3000000,
  "plan_total_fen": 2700000,
  "issues": [
    {
      "type": "sum_mismatch",
      "installment_ids": ["...期次1", "...期次2", "...期次3"],
      "detail": "期次应收合计 2700000 分与合同金额 3000000 分不相等，差额 -300000 分",
      "diff_fen": -300000
    }
  ]
}
```

四类 `type` 的含义与 `installment_ids` 口径：

| type | 判定 | installment_ids |
| --- | --- | --- |
| `duplicate` | 到期日与应收金额同时相同的一组期次 | 该组全部期次，按期次号排序 |
| `gap` | 期次号在 1..最大号之间缺号 | 缺号段前后相邻的两期（边界可能只有一侧） |
| `sum_mismatch` | 期次应收合计 ≠ 合同金额，附 `diff_fen = 合计 - 合同金额` | 全部未删除期次 |
| `order` | 相邻期次号之间到期日逆序 | 全部逆序对涉及的期次，按期次号去重排序 |

返回顺序固定为 `duplicate`、`gap`、`sum_mismatch`、`order`，同类内按扫描顺序；无问题返回空数组。
软删除期次不参与任何规则。

### 2. 合并

```http
POST /api/crm/payment-plans/merge
Content-Type: application/json

{
  "contract_id": "11111111-1111-4111-8111-111111111111",
  "installment_ids": ["...期次2", "...期次3"],
  "due_date": "2026-02-05",
  "confirm": true
}
```

`due_date` 省略时取所选期次中最早的到期日。响应：

```json
{
  "contract_id": "11111111-1111-4111-8111-111111111111",
  "retained_plan_id": "...期次2",
  "merged_plan_ids": ["...期次3"],
  "amount_due_fen": 2000000,
  "amount_paid_fen": 500000,
  "installments": ["重编号后的 1..n 期列表"]
}
```

保留期次为所选期次中期次号最小的一期；其应收、实收改为所选各期之和，到期日按入参；
其余期次写入 `merged_into_id` 并软删除；`crm_payment_receipt.plan_id` 批量改指向保留期次；
最后在同一事务内重编号并刷新保留期次的 `payment_status`。

### 3. 拆分

```http
POST /api/crm/payment-plans/22222222-2222-4222-8222-222222222222/split
Content-Type: application/json

{
  "parts": [
    {"due_date": "2026-06-05", "amount_due_fen": 30000},
    {"due_date": "2026-07-05", "amount_due_fen": 60000}
  ],
  "confirm": true
}
```

原期次保留 id 作为第一部分（到期日与金额取 `parts[0]`），其余部分新建期次，随后重编号。
响应含 `source_plan_id`、`plan_ids`（原期次在前）与重编号后的 `installments`。

## 校验顺序与错误码

合并：`confirm` -> 入参去重 / 至少两期 -> 合同存在 -> 期次存在 -> 未合并过 -> 同合同 -> 期次号连续 ->
是否已开票 -> 流水合计一致 -> 写库 -> 重编号 -> 状态派生 -> 变更记录。

拆分：`confirm` -> 部分数量 2–12 -> 每部分金额 > 0 -> 期次存在且未删除 -> 合同存在 ->
金额合计 -> 实收为 0 且未开票 -> 写库 -> 重编号 -> 状态派生 -> 变更记录。

| HTTP | code | 触发条件 |
| --- | --- | --- |
| 401 | `IAM_ACTOR_INVALID` | `X-Actor-Id` 不是 UUID |
| 403 | `IAM_PERMISSION_DENIED` | 缺少 `crm.payment.write` |
| 404 | `CRM_CONTRACT_NOT_FOUND` | 合同不存在或已删除 |
| 404 | `CRM_PAYMENT_PLAN_NOT_FOUND` | 期次不存在或已删除 |
| 409 | `CRM_MERGE_INVOICED` | 所选任一期次 `invoice_status` 为 `applied` / `invoiced` |
| 409 | `CRM_MERGE_PLAN_ALREADY_MERGED` | 所选期次已被合并（已软删除或 `merged_into_id` 非空） |
| 409 | `CRM_SPLIT_NOT_ALLOWED` | 实收不为 0 或已开票 |
| 422 | `CRM_MERGE_UNCONFIRMED` / `CRM_SPLIT_UNCONFIRMED` | 未传 `confirm=true` |
| 422 | `CRM_MERGE_TOO_FEW` / `CRM_MERGE_DUPLICATE_INPUT` | 少于两期 / 入参重复 |
| 422 | `CRM_MERGE_NOT_CONTIGUOUS` | 期次号不连续 |
| 422 | `CRM_MERGE_FOREIGN_PLAN` | 期次不属于该合同 |
| 422 | `CRM_SPLIT_PART_COUNT` / `CRM_SPLIT_INVALID_AMOUNT` | 部分数量越界 / 金额非正 |
| 422 | `CRM_SPLIT_SUM_MISMATCH` | 各部分合计不等于原应收，`context` 给 `expected_fen` / `actual_fen` / `diff_fen` |
| 500 | `CRM_RECEIPT_MISMATCH` | 期次实收合计与到账流水合计不一致，整个事务回滚 |

错误响应统一为 `{"code": ..., "detail": ..., "context": {...}}`，`context` 始终存在。

## 重编号为什么是两段式

`(contract_id, installment_no)` 是带 `deleted_at IS NULL` 条件的部分唯一索引，PostgreSQL 无法把它声明为
`DEFERRABLE`，因此同一事务内直接逐行改号会在中间状态撞唯一约束。`renumber_installments` 先对该合同
全部未删除期次执行 `installment_no = installment_no + 1000` 写临时号，再按 `(due_date, id)` 升序逐行写 1..n；
两步之间索引上不存在重复值。写完后 `expire_all` 重新读到号集合，断言其等于 `1..n`，否则抛
`RenumberInvariantError` 让调用方回滚。软删除期次不参与重编号，也不占用最终编号。

## 外部依赖桩与对接点

按本单范围，以下三处按接口先落桩，合入后替换实现即可，调用点不变：

1. `app/crm/permissions.py`：S2-IAM 未合入时用请求头模拟身份与权限码。对接时替换 `require_permission`
   内部实现为 IAM 的鉴权调用，保留 `PERMISSION_PAYMENT_WRITE = "crm.payment.write"` 与 `Actor.user_id`。
2. `app/crm/record_change.py`：变更审计桩，只校验 `action` 属于 `merge` / `split`，不写表。对接 S2-CRM-010 后
   在函数体内写入变更日志即可。
3. `app/services/payment_plan/status.py`：回款状态派生本地实现。S2-CRM-041 合入后替换为统一派生逻辑，
   保持函数签名 `derive_payment_status(session, plan_ids) -> dict[str, str]`。

## 测试

测试要求一个空的 PostgreSQL 16 库；每个用例在其中创建 `t_crmpay_*` 临时 schema，跑真实 Alembic 迁移，
结束后 `DROP SCHEMA ... CASCADE`，用例之间互不干扰，可重复执行。

```bash
export CRMPAY_TEST_DATABASE_URL=<测试库连接串>
python -m pytest -q
```

实测：`30 passed, 1 warning in 99.39s`。覆盖：

- 四类异常各一份样例的识别结果与 `installment_ids` 口径；软删除期次不参与检查；
- 合并第 2、3 期：号连续、金额合计不变、流水改挂、被合并行软删除、默认 / 显式到期日；
- 已开票（`applied` 与 `invoiced`）合并 409 且数据不变；未确认、非连续、重复合并、流水不一致回滚；
- 90000 分拆成 30000 + 50000 返回 422（`diff_fen = -10000`），拆成 30000 + 60000 成功；拆分准入、部分数量；
- 60 期合同重编号与幂等、软删除期次不占号、部分唯一索引拦重复号、变更记录动作与状态派生；
- 迁移产物：部分唯一索引定义、三表统一列、`alembic_version` 版本号。

静态检查（实测均退出码 0）：

```bash
python -m ruff check app tests     # All checks passed
python -m mypy app                 # Success: no issues found in 22 source files
```

## 取证

```bash
export CRMPAY_TEST_DATABASE_URL=<测试库连接串>
python scripts/run_ac_evidence.py
```

脚本在真实 PostgreSQL 上建独立 schema、跑迁移、造虚构数据，经 ASGI 调用三个接口，输出
`docs/checks/ac-states.log`（固定字段：AC、状态项、期望值、实测值、证据文件）与
`docs/evidence/ac1-check.html` … `ac4-invoiced.html`；对应的 PNG 截图与之一并提交。

## 已知边界

- 合并 / 拆分对同一合同加行级锁（`SELECT ... FOR UPDATE`），并发第二次合并会看到已软删除的期次并返回 409；
  不做跨合同批量操作。
- 合同 `payment_status` 不在本单范围，未随期次重算；期次级状态由 `derive_payment_status` 刷新。
- 检查接口只读，不做修复；修复走合并 / 拆分。
