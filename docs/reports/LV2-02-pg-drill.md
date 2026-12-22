# LV2-02 · PostgreSQL 化评估、双跑与回滚演练记录

> 日期：2026-12-22
> 结果：SQLite 单机默认保持不变；方言/连接抽象、PG 迁移执行器、双跑/影子读/回滚工具、PG `SKIP LOCKED` 租约分支、PG `LISTEN/NOTIFY` 唤醒模块与 Testcontainers 集成测试已落地。本机无 Docker daemon 且未安装 `psycopg`/`testcontainers`，真实 PG 集成测试在本机按环境条件 **skipped**（不是通过）；SQLite 双跑/影子读/同步/回滚与 50 turn/200 SSE 压测已实际执行并留档。下方给出在有 PG 环境的一键复验命令。

## 1. 环境检查（本机）

- `docker info`：`failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`（Docker Desktop daemon 未运行）。
- `psycopg` / `asyncpg` / `testcontainers`：未安装（`importlib.util.find_spec` 均为 `None`）。
- `psql` / `postgres` / `pg_ctl`：不在 PATH。
- 因此 `tests/integration/test_pg_integration.py` 在本机输出 `ss`（skip），不伪造 PG 通过结论。

## 2. 已落地能力

1. **数据库方言/连接抽象层（默认 SQLite 不变）**
   - `platform/db/dialect.py`：`sqlite`/`postgresql` 方言识别、参数占位符转换、DB 时钟表达式、`json_extract`/日期分桶表达式、`INSERT OR IGNORE` 与运行时 SQL 翻译（`translate_sql`）、脚本语句切分。
   - `platform/db/connection.py`：`open_connection` 打开 SQLite（默认，读写/只读）或 PostgreSQL 适配器（psycopg3/psycopg2 可用时；缺失时明确 `PG_DRIVER_MISSING` 并提示安装 `psycopg[binary]`）。
   - `config.py`：新增 `POLY_DB_DRIVER`（sqlite|postgresql）与 `POLY_DATABASE_URL`；`database` 配置归一化支持 SQLite/PostgreSQL 两种 driver；`Settings.resolved_database_target()` 返回脱敏目标描述。
2. **PG 迁移执行与迁移单源**
   - `migrator.discover(..., dialect="postgresql")` 读取 103 个 `.pg.sql` twin；`migrator.apply/pending/applied` 自动按连接方言分支，PG 分支逐语句执行并维护 `schema_migrations` 校验和；SQLite 迁移仍是唯一作者源，twin 由 `tools/generate_pg_migrations.py` 生成。
   - 修复 PG twin 的 `json_extract` 翻译：`->> '$.key'` → `->> 'key'`（影响 0046/0060/0067/0070/0076/0084 等 6 个 PG twin），重新生成并 `--check` 通过。
3. **事务/租约/SSE 跨进程唤醒**
   - `platform/db/tx.py`：SQLite 保留进程内 RLock + `BEGIN IMMEDIATE`；PostgreSQL 使用普通事务（不占用进程全局锁）。
   - `platform/queue/lease.py`、`platform/db/worker_lease.py`、`platform/jobs/runtime.py`：数据库时钟按方言选择 SQL；`JobRuntime.claim` 在 PG 上追加 `FOR UPDATE SKIP LOCKED`，SQLite 保持事务 CAS。
   - `platform/events/pg_notify.py`：`EventStore.append` 在 PG 连接上 `pg_notify('polyopus_thread_events', '{"threadId": ...}')`；`PgNotifyListener` 为后台 `LISTEN` 桥接，命中后调用进程内 EventBus 唤醒 SSE；事件表仍是事实源，NOTIFY 丢失由 SSE 轮询兜底。
4. **双跑/影子读/回滚工具**
   - `platform/db/dual_run.py`：`compare_databases`（按表行集/主键比较 missing/extra/changed/sha256）、`shadow_read`（同一查询双跑对比）、`sync_to_target`（按主键幂等 upsert，支持 `--dry-run`）、`verify_sqlite_rollback`（`PRAGMA integrity_check` + 迁移版本/待应用检查）、`rollback_config_to_sqlite`（把 config.json 切回 SQLite）。
   - CLI：`poly db compare|shadow|sync|verify|rollback|migrate-pg`；独立脚本 `tools/pg_dual_run.py`（同样的子命令，输出 JSON 与返回码）。
5. **Testcontainers PG 集成测试**
   - `tests/integration/test_pg_integration.py`：需要 `psycopg` + `testcontainers.postgres` + Docker daemon，覆盖 103 个 PG twin 全量迁移、`information_schema`/`schema_migrations`、自增 identity、JSON/时间表达式、事务回滚、8 线程并发 `JobRuntime.claim`（`SKIP LOCKED`）40 job 无重复领取与完成。不可用时 `pytest.skip` 并说明原因。

## 3. 本机演练结果

### 3.1 SQLite 双跑/影子读/同步/回滚演练（实际执行）

证据文件：`docs/reports/lv2-02-dual-run-drill.json`

| 步骤 | 结果 |
|---|---|
| 双跑前 compare（源库插入 `tenants`/`users` 各 1 行，影子库空） | `ok=false`，`tenants.missing=1`、`users.missing=1` |
| dry-run sync | 计划插入 tenants=1/users=1，影子库无写入 |
| sync | inserted tenants=1/users=1 |
| sync 后 compare | `ok=true`（0 missing / 0 extra / 0 changed） |
| shadow_read 同一查询 | `ok=true` |
| `verify --sqlite` 回滚前校验 | `ready=true`，`integrityCheck=ok`，applied/expected version=103 |
| 配置回滚（config.json） | `database.driver=sqlite`、`url=""`（保留 sqlite_path） |

### 3.2 50 并发 turn / 200 SSE 压测（SQLite 基线，实际执行）

证据文件：`docs/reports/lv2-02-load-drill.json`（`python tools/load_drill.py --turns 50 --sse 200`）

- 并发 turn：50 个请求，50 完成，0 失败，8 并发 worker，耗时 2.697s（18.54 turns/s），事件写入 350 条。
- SSE 扇出：200 个 EventBus follower，`allWoke=True`，广播唤醒耗时 0.0039s。
- 说明：本机无 PG 环境，以上是 SQLite 单机基线；PG 版本需在具备 PG 的环境运行同一脚本/真实 HTTP SSE 客户端后回填本报告。

## 4. 有 PG 环境时的复验与切换/回滚步骤

```bash
# 1. 安装驱动并准备 PG（或使用 Testcontainers）
uv add 'psycopg[binary]'
pytest -q tests/integration/test_pg_integration.py

# 2. 对 PG 应用 103 个 twin 迁移
python tools/pg_dual_run.py migrate-pg --url postgresql://user:pass@host:5432/polyopus
python tools/pg_dual_run.py migrate-pg --url postgresql://... --check

# 3. 双跑/影子读（SQLite 只读打开，PG 为影子）
python tools/pg_dual_run.py sync --source data/polyopus.db --target postgresql://...
python tools/pg_dual_run.py compare --source data/polyopus.db --target postgresql://...
python tools/pg_dual_run.py shadow --source data/polyopus.db --target postgresql://...   --query "SELECT status, count(*) c FROM threads GROUP BY status"

# 4. 切换配置（应用运行时当前仍默认 SQLite；切换前确认 PG 双跑 compare/shadow 全绿）
# config.json: database.driver=postgresql, database.url=postgresql://...（或 POLY_DATABASE_URL）

# 5. 回滚到 SQLite（PG 写停止后）
python tools/pg_dual_run.py rollback --sqlite data/polyopus.db --config config.json
pytest -q tests/integration/test_pg_readiness.py
```

## 5. 局限与残余风险（诚实登记）

- 本机未实际执行真实 PostgreSQL 连接（无驱动/无 Docker daemon），PG 集成测试为条件跳过；需在 CI/有 Docker 机器跑通 `test_pg_integration.py` 后，才能把「PG 跑通关键集成」判为完全通过。
- 当前应用运行时（API/workers/backup/vector 等）仍直接使用 SQLite 连接；LV2-02 交付的是评估/双跑/回滚工具与新连接抽象，完整 PG 运行时切流仍需在后续按接口逐个替换（遗留 SQLite 运行时 SQL 通过 `translate_sql` 覆盖常用子集，但未宣称全量兼容）。
- 双跑采用「SQLite 源 → PG 影子」单向同步用于演练与影子读；正式双写需明确冲突策略与写入主从后再开放。
- `migrations/0103_model_governance` 等新增列依赖 0103 迁移；旧 PG twin 需按顺序升级。

复验命令：`uv run --no-sync pytest -q`、`ruff check src tests`、`mypy src`、`lint-imports`、`contracts.check`/`coverage_check --strict`、`tools/generate_pg_migrations.py --check`、`python tools/load_drill.py --turns 50 --sse 200`。
