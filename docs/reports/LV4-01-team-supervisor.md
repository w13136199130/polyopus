# LV4-01 团队 supervisor（D-08）报告

日期：2026-12-22
决策：**做**（保留 `parallel_fanout` 默认与回退，新增 opt-in `supervisor` 模式）
范围：任务/计划持久化、子任务依赖 DAG、lead 模型结构化规划、有界预算、确定性降级、高风险写审批门禁

## 1. 交付摘要

- **持久化**
  - `migrations/0105_team_supervisor.sql`（+ `.pg.sql` twin）新增 `team_runs`：`run_id/team_id/room_thread_id/task/mode/planner/state/plan_json/budget_json/usage_json/fallback_reason/created_by/timestamps/ended_at`，`schema_status` 登记为 runtime-extra 表（19）。
  - `delegations` 新增 `task_id`、`depends_on_json`、`priority`；`delegation` API 视图返回 `taskId/dependsOn/priority`，`create_delegation` 幂等键包含 `task_id`。
- **lead 模型规划与降级**
  - 新增 `domains/orchestration/supervisor.py`：`generate_plan` 请求 lead 模型输出 JSON `{summary,tasks:[{id,memberAgentId,task,dependsOn,priority}]}`。
  - `normalize_plan` 校验：只能使用团队成员、任务数不超过 `maxTasks`、task id 唯一且长度受限、任务文本非空/限长、`dependsOn` 引用存在且无环、priority 裁剪到 [-10,10]；CLI/API 手动 `plan` 同样走校验。
  - 预算：`maxTasks`、`maxPlanningRounds`、`maxPlannerTokens`、`planningTimeoutSeconds`、`maxTotalSeconds` 按 team routing 默认与 per-run budget 合并并夹紧；规划轮次有界，token 超限/超时/模型异常/非法计划/未配置 lead 均降级为确定性 fan-out（每成员一任务、无依赖），`planner="fallback"` 且给出 `fallbackReason`（`no_lead`/`planner_disabled`/`planner_timeout`/`planner_budget_exceeded`/`planner_invalid_plan`/`planner_unavailable`）。
  - 计划与规划 usage 写入 `team_runs`，房间写入 `team.plan` 事件，审计 `team.run` 记录 mode/planner/fallbackReason/budget/task 数。
- **依赖调度与生命周期**
  - `claim_pending` 按 `priority DESC, id ASC` 扫描 pending，仅当所有 `dependsOn` 任务 `state=ended` 才 CAS 启动；依赖 dead 或缺失时立即级联标记 `dependency_failed`（不阻塞队列）；子任务开始时 run 进入 `running`。
  - `observe_running`/汇总完成后 `team_runs` 终结：全部 ended 且 planner=fallback → `degraded`，全部 ended → `completed`，有失败 → `failed`；`stop(scope=room)` 标记 run `cancelled` 并保持终态不被覆盖。
  - `retry_delegation` 重置根因 dead 任务的依赖阻塞下游为 pending，并把失败/降级/完成的 run 重新打开为 `planned`；worker `process_once` 先恢复 stale `planning` run（重建确定性 fallback 子任务并置 `planned`）、再观察/收尾、再 claim/start。
  - 子任务仍创建普通 child thread/turn，由既有 turn worker 执行；`fs.write` 等高风险工具仍走原策略/审批门禁，审批未决时 turn 保持 `waiting_approval`，delegation 保持 `running`。
- **API / 契约**
  - `POST /teams`、`PATCH /teams/{id}` 支持 `mode`/`routing`；`POST /teams/{id}/runs` 支持 `mode`/`budget` 与 `plan` 的 `id/dependsOn/priority`；团队详情/列表返回执行元数据与 `latestRun`。
  - 重新生成 `schemas/api/runtime_openapi.json`、`schemas/api/implemented.json` 与 `web/src/lib/api/openapi.gen.ts`（契约检查同步）。
- **文档**
  - 同步 `docs/29`（团队 API）、`docs/31`（0105 迁移）、`docs/32`（supervisor 状态机/架构）、`docs/54`（§0.5 记录与 D-08 状态）、`docs/55`（LV4-01 勾选与交付）。

## 2. 验证结果

| 检查 | 结果 |
|---|---|
| `pytest tests/integration/test_team_supervisor.py tests/integration/test_teams.py tests/integration/test_delegations.py tests/integration/test_engine_context.py` | 22 passed（新增 9 条：单成员持久化完成、依赖 DAG 顺序、规划失败降级、任务上限/token 预算、依赖失败级联与重试、stale planning 恢复、API 模式/预算/校验、高风险写审批门禁、手动 plan 循环/未知依赖拒绝） |
| 全量后端 `pytest` | PASS（exit 0；拆分后执行，随后仅补充手动 plan 依赖校验并复跑相关 22 条） |
| `ruff check src tests` | PASS |
| `mypy src` | PASS |
| `lint-imports` | 3 kept / 0 broken |
| `tools/extract_ddl.py --check` / `tools/generate_pg_migrations.py --check` | PASS（105 PG twins in sync） |
| `python -m contracts.check` / `tools/export_implemented.py --check` / `tools/generate_openapi_ts.py --check` | PASS（354 ops，OpenAPI/TS in sync） |
| `python -m contracts.runtime_check` / `contracts/coverage_check.py` | PASS（HARD 0） |
| `pytest tests/integration/test_migrator.py tests/integration/test_schema_reconciliation.py tests/integration/test_pg_*.py tests/integration/test_migration_0061_0062.py` | PASS（28 passed, 2 skipped） |
| `tools/runtime_contract_gate.py` / `scripts/smoke_startup.py` | PASS |
| `tools/security_gate.py` / `tools/mutation_gate.py` / `poly eval --gate` | PASS（security high risk 0；mutation 10/10；eval baseline 全绿） |
| 前端 `pnpm typecheck` / `pnpm vitest run src/features/teams/components/TeamPanel.test.tsx` | PASS（1 passed） |

模块大小：`orchestration/service.py` 927 行、`runs.py` 567 行、`supervisor.py` 640 行，均低于 1000 行阈值。另修复 LV3-05 后 `tests/integration/test_engine_context.py::test_plain_thread_has_no_expert_prefix` 的旧断言（普通线程现在会带全局不可信内容安全 system prompt，测试改为断言不伪造专家前缀且用户消息保持）。

已知边界：lead 规划为同步执行（API 请求内完成，受 `planningTimeoutSeconds` 约束）；规划失败降级是确定性一人一任务 fan-out，不做自动重规划循环；`team_runs` 目前未暴露独立 run 列表端点（通过 team `latestRun` 与 `delegations`/事件查询）；本次未改动前端团队面板文案/交互（仍可显式选择 supervisor 模式时显示旧文案，后续如需要可跟进 UI 计划卡）。
