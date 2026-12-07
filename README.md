# S2-CRM-040 · 回款期次异常检查与期次合并、拆分及重新编号

会员空间平台 CRM 模块的回款期次工具集：异常检查、期次合并、期次拆分，以及合并 / 拆分后的全合同重编号。
接口实现基于 FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL 16，金额一律以分（整数）存储。

判定逻辑集中在纯函数层 `app/services/payment_plan/rules.py`，服务层只负责加锁、落 SQL 与事务边界；
因此同一套规则有两条验证路径：不开数据库的离线断言，和跑真实 PostgreSQL 16 的集成测试。

## 交付内容

| 能力 | 入口 |
| --- | --- |
| 期次异常检查 | `GET /api/crm/contracts/{contract_id}/payment-plans/check` |
| 期次合并 | `POST /api/crm/payment-plans/merge` |
| 期次拆分 | `POST /api/crm/payment-plans/{plan_id}/split` |
| 重编号工具 | `app/services/payment_plan/renumber.py` |

业务代码在 `app/`，迁移在 `alembic/`，测试在 `tests/`，脚本在 `scripts/`，
取证产物在 `docs/checks/` 与 `docs/evidence/`。

## 目录结构

```text
app/
  api/crm_payment_plans.py        三个 HTTP 接口
  services/payment_plan/
    checker.py                    四类异常规则
    rules.py                      合并 / 拆分 / 编号的纯规则（不连库）
    merger.py                     合并：校验、流水改挂、软删除、重编号
    splitter.py                   拆分：校验、拆行、重编号
    renumber.py                   advisory lock + +1000 两段式重编号 + 不变量断言
    status.py                     回款状态派生（本地实现）
    errors.py                     领域错误 -> {code, detail, context}
  crm/permissions.py              权限依赖桩（对接 S2-IAM）
  crm/record_change.py            变更记录桩（对接 S2-CRM-010）
  models/crm.py                   合同 / 期次 / 到账流水
alembic/versions/                 建表、可延迟排他约束、索引
tests/                            34 个用例，真实 PostgreSQL 跑迁移
scripts/run_ac_evidence.py        逐条 AC 调用接口并生成 HTML 证据
scripts/verify-ac-offline.py      不连库的确定性自测（AC1–AC4）
scripts/pg-test.ps1               一条命令起库 + 迁移 + pytest
docker-compose.yml                本地 postgres:16 测试库
```

## 运行环境与依赖

- Python 3.11+（实测 3.11.9）
- PostgreSQL 16（实测 16.16；也可用仓库内 `docker-compose.yml` 的官方镜像）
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
| `DATABASE_URL` | 是 | 运行期 PostgreSQL 16 连接串，psycopg 3 驱动 |
| `DB_SCHEMA` | 否 | 迁移与运行落到的 schema；不填走连接的默认 schema |
| `DB_URL` | 否 | Alembic 迁移专用连接串，优先于 `alembic.ini` 中的空值 |
| `CRMPAY_TEST_DATABASE_URL` | 测试时必填 | 测试用空库连接串，每个用例在其中建临时 schema |

SQLAlchemy 连接串必须写成 **psycopg 3** 方言 `postgresql+psycopg://`。
只写 `postgresql://` 时 SQLAlchemy 会去找 psycopg2，环境里没装就会在 import 阶段报
`ModuleNotFoundError: psycopg2`。

## 迁移

```bash
python -m alembic upgrade head
```

迁移创建 `crm_contract`、`crm_payment_plan`、`crm_payment_receipt` 三张表，统一带
`id / org_id / site_id / created_at / created_by / updated_at / deleted_at` 列，并建立：

- `uq_crm_payment_plan_contract_no`：`UNIQUE INDEX (contract_id, installment_no)
  WHERE deleted_at IS NULL`。部分唯一索引只约束未删除行，同一合同内未删除期次号唯一；
- `ck_crm_payment_plan_paid_not_above_due`：实收不得超过应收；
- `ix_crm_payment_plan_contract_due`：按合同的到期日索引，供检查与重编号扫描。

> 为什么不能延迟校验：PostgreSQL 的部分唯一索引不支持 `DEFERRABLE`，重编号不能依赖
> 「提交前才检查唯一性」。实现按工单指定的算法，在事务内先把号整体 +1000 变成临时值，
> 再写最终值；+1000 这一段按「先移 >1000 的高位、再移 <=1000 的低位」执行，低位落进
> 已被高位腾空的 1001..2000，过程中不会撞上尚未移位的现有号。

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
响应含 `source_plan_id`、`plan_ids`（原期次在前）、`amount_due_fen`（原期次拆分前的应收合计）
与重编号后的 `installments`。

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
| 409 | `CRM_RECEIPT_MISMATCH` | 期次实收合计与到账流水合计不一致，整个事务回滚 |
| 422 | `CRM_MERGE_UNCONFIRMED` / `CRM_SPLIT_UNCONFIRMED` | 未传 `confirm=true` |
| 422 | `CRM_MERGE_TOO_FEW` / `CRM_MERGE_DUPLICATE_INPUT` | 少于两期 / 入参重复 |
| 422 | `CRM_MERGE_NOT_CONTIGUOUS` | 期次号不连续 |
| 422 | `CRM_MERGE_FOREIGN_PLAN` | 期次不属于该合同 |
| 422 | `CRM_SPLIT_PART_COUNT` / `CRM_SPLIT_INVALID_AMOUNT` | 部分数量越界 / 金额非正 |
| 422 | `CRM_SPLIT_SUM_MISMATCH` | 各部分合计不等于原应收，`context` 给 `expected_fen` / `actual_fen` / `diff_fen` |

错误响应统一为 `{"code": ..., "detail": ..., "context": {...}}`，`context` 始终存在。

## 重编号：+1000 临时号两段式，事务内原子落位

合并与拆分会在同一事务里改动多期到期日，因此重编号不能逐行改号：任何中间状态都可能撞上
「同合同未删除期次号唯一」，而部分唯一索引又不支持延迟校验。实现按工单算法分两段，
都在调用方 `with session.begin()` 的同一个事务里：

1. 先取事务级 advisory lock：`SELECT pg_advisory_xact_lock(hashtext(CAST(:contract_id AS text)))`。
   同一合同的合并 / 拆分 / 重编号在数据库侧串行，不同合同哈希到不同 key（偶发碰撞只会让
   无关合同串行，不影响正确性）、互不阻塞；锁随事务提交或回滚自动释放，不需要手动 unlock。
   合并 / 拆分在取行锁之前先取同一把锁，全链路统一为 advisory → 行锁，避免交叉等待；
2. 把全部未删除期次写成临时号，仍是「整体 +1000」，但拆成先高后低两条语句：
   - `UPDATE ... SET installment_no = installment_no + 1000 WHERE contract_id = :contract_id
     AND deleted_at IS NULL AND installment_no > 1000`：先把 1001..2000 这段腾空；
   - `UPDATE ... AND installment_no <= 1000`：低位 +1000 后正好落进刚腾空的 1001..2000。
   顺序不能反：低位先走时 `1 -> 1001` 会撞上库里尚未移位的 1001。先移高位消除了这个窗口，
   即使合同存在 1005、1006 这类已超过 1000 的号也不会触发唯一约束冲突；
3. 单条 `UPDATE ... FROM (SELECT id, row_number() OVER (ORDER BY due_date, id) ...)` 写最终 1..n；
4. `expire_all` 后重读号集合，断言恰为 `1..n`，否则抛 `RenumberInvariantError` 让整个事务回滚。

临时号 1000+ 只在事务内存在，提交前外部会话不可见；任一步失败或进程崩溃，事务整体回滚，
库内仍是原号，不会留下半套编号。提交后只可能是完整的 1..n。软删除期次不参与两段更新，
也不占用最终编号。回归用例覆盖三条路径：事务内重编号后故意抛错，回滚后原号不变且最大号
< 1000；正常提交后用新 session 断言号集合恰为 `1..n` 且无 1000+ 残留；合同含
1005/1006/1/2 这类跨越 1000 的号时重编号为 1..4，两段 +1000 全程不触发唯一约束冲突。

为什么加了串行锁仍保留 +1000 两段式：这是工单指定的算法，且部分唯一索引不支持延迟校验。
advisory lock 只负责让同一合同的写操作排队，解决并发窗口；+1000 负责让单事务内的逐行改号
不撞索引。两者职责不同，不能互相替代；部分唯一索引仍是最后一道保证，任何绕过本函数、
未取锁的改号路径仍会被它拦下。

## 外部依赖桩与对接点

按本单范围，以下三处按接口先落桩，合入后替换实现即可，调用点不变：

1. `app/crm/permissions.py`：S2-IAM 未合入时用请求头模拟身份与权限码。对接时替换 `require_permission`
   内部实现为 IAM 的鉴权调用，保留 `PERMISSION_PAYMENT_WRITE = "crm.payment.write"` 与 `Actor.user_id`。
2. `app/crm/record_change.py`：变更审计桩，只校验 `action` 属于 `merge` / `split`，不写表。对接 S2-CRM-010 后
   在函数体内写入变更日志即可。
3. `app/services/payment_plan/status.py`：回款状态派生本地实现。S2-CRM-041 合入后替换为统一派生逻辑，
   保持函数签名 `derive_payment_status(session, plan_ids) -> dict[str, str]`。

## 测试：两条路径

### 路径 A：离线确定性自测（不连数据库）

```bash
python scripts/verify-ac-offline.py
```

直接构造领域对象，调用 `checker.py` 的四个检测函数与 `rules.py` 的 `decide_merge` /
`apply_merge_state` / `decide_split` / `numbered_order`，覆盖 AC1 四类异常、AC2 合并判定与状态写回、
AC3 拆分合计与准入、AC4 已开票 / 已核销拒绝。逐条打印 PASS/FAIL，末尾输出
`SUMMARY: N passed, M failed`，全过退出码 0，任一失败退出码 1。

重编号部分用内存 `FakeConn`（不导入数据库引擎）识别生产常量里的 `pg_advisory_xact_lock`、
`+ 1000 ... > 1000`、`+ 1000 ... <= 1000` 与 `row_number()` 四条 SQL，在行列表上做等价变换，
离线复算合并 3 期→2 期、拆分 1 期→2 期、脏号 4/5/6→1/2/3、跨越 1000 的 1005/1/1006/2→1..4
以及 HIGH→LOW 的执行顺序、事务内抛错后快照恢复仍是 4/5/6，并断言锁语句是执行序列的第一条。
实测：`SUMMARY: 32 passed, 0 failed`，退出码 0。

### 路径 B：PostgreSQL 16 集成测试

一条命令（Docker Desktop 已启动）：

```powershell
pwsh -File scripts/pg-test.ps1
```

脚本执行 `docker compose up -d db`（`postgres:16`，只监听 `127.0.0.1:15543`）、等待 `pg_isready`、
按 `postgresql+psycopg://postgres@127.0.0.1:15543/crmpay_test` 设置 `CRMPAY_TEST_DATABASE_URL`
（本地测试库用 trust 认证，连接串与仓库中都不含口令）、跑 `alembic upgrade head` 再跑 `pytest`。
也可以连自有实例：

```bash
export CRMPAY_TEST_DATABASE_URL=postgresql+psycopg://<user>:<password>@127.0.0.1:5432/<db>
python -m alembic upgrade head
python -m pytest -q
```

每个用例在空库中创建 `t_crmpay_*` 临时 schema，跑真实 Alembic 迁移，结束后 `DROP SCHEMA ... CASCADE`，
用例之间互不干扰，可重复执行。实测：`34 passed, 34 warnings in 6.50s`。覆盖：

- 四类异常各一份样例的识别结果与 `installment_ids` 口径；软删除期次不参与检查；
- 合并第 2、3 期：号连续、金额合计不变、流水改挂、被合并行软删除、默认 / 显式到期日；
- 已开票（`applied` 与 `invoiced`）合并 409 且数据不变；未确认、非连续、重复合并、流水不一致 409 回滚；
- 90000 分拆成 30000 + 50000 返回 422（`diff_fen = -10000`），拆成 30000 + 60000 成功；拆分准入、部分数量；
- 60 期合同重编号与幂等、软删除期次不占号、重复号被约束拦下；
- 重编号在事务内抛错回滚后仍是原号；正常提交后恰为 1..n，两条路径都不留 1000+ 临时号；
- 跨越 1000 的期次号（1005/1006/1/2）按到期日重编号为 1..4，两段 +1000 全程无唯一约束冲突；
- 两个 session 并发重编号同一合同：第二个事务在 `pg_stat_activity` 中等待 Lock，第一个提交后
  才继续，最终号恰为 1..n、无重复、无 1000+ 残留；
- 变更记录动作与状态派生；迁移产物：部分唯一索引定义、三表统一列、`alembic_version` 版本号。

静态检查（实测均退出码 0）：

```bash
python -m ruff check app tests     # All checks passed
python -m mypy app                 # Success: no issues found in 23 source files
```

## 取证

```bash
export CRMPAY_TEST_DATABASE_URL=postgresql+psycopg://<user>:<password>@127.0.0.1:5432/<db>
python scripts/run_ac_evidence.py
```

脚本在真实 PostgreSQL 上建独立 schema、跑迁移、造虚构数据，经 ASGI 调用三个接口，输出
`docs/checks/ac-states.log`（固定字段：AC、状态项、期望值、实测值、证据文件）与
`docs/evidence/ac1-check.html` … `ac4-invoiced.html`；PNG 截图与之一并提交。
所有 `docs/checks/*.log` 均为 UTF-8（无 BOM），在 GitHub 上可直接阅读。

## 已知边界

- 合并 / 拆分对同一合同加行级锁（`SELECT ... FOR UPDATE`），重编号另加事务级 advisory lock，
  同一合同的合并 / 拆分 / 重编号串行；并发第二次合并会看到已软删除的期次并返回 409；不做跨合同批量操作。
- 合同 `payment_status` 不在本单范围，未随期次重算；期次级状态由 `derive_payment_status` 刷新。
- 检查接口只读，不做修复；修复走合并 / 拆分。
