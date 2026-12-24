# 事实源收口报告（2026-12-24）

> 目的：把 `docs/38`、`docs/43`、`docs/44`、`docs/59` 中“已完善 / 部分 / 未落 / 延后”与当前代码、测试、契约证据对齐，消除虚假 backlog，
> 并把真正不足的项写清“是否需要调整、如何调整、落点在哪”。
> 机器门禁：`tools/check_doc_claims.py` 已新增 D-08/D-09/D-10/D-11/D-12/D-16/D-17/D-18/D-19/D-20/ME-1/CT-3/FE-2 探针。

---

## 1. 已经完善的优化（代码/测试/契约均有证据）

| 项 | 结论 | 主要证据 | 备注 |
|---|---|---|---|
| O-01..O-28（docs/59） | ✅ 全部勾选并有完成日志 | `docs/59` 完成日志、`tools/check_doc_claims.py::check_optimization_ledger` | 逐卡门禁保持 |
| N-01..N-07 / N-09 | ✅ 已闭环 | `docs/44` + `tools/check_doc_claims.py` N 系列探针 | N-08 为“仅 fetch SSE、无 WS 入站帧”架构不适用 |
| D-12 Agent 版本锁定到 Turn | ✅ 已闭环 | `threads/turns.agent_version_id`、`POST /threads/{id}/upgrade-agent-version`、`tests/integration/test_thread_upgrade_d12.py` | 发布/回滚只影响未来 Turn |
| D-17 页面级 a11y/i18n 验收 | ✅ 已闭环 | `web/src/lib/i18n.ts`、`web/e2e/a11y-i18n.spec.ts`、7 页 axe WCAG A/AA | 页面正文全量英文翻译仍单列在 `docs/30 §15` |
| FE-2 工具 UI renderer SDK | ✅ 已闭环 | `domains/tools/ui.py`、`web/src/features/tools/renderer.ts`、`ToolResultRenderer.tsx`、前后端测试 | 插件 UI 资产分发（manifest `ui.entry`）仍属 v1.1 |
| D-08 上下文预算按模型分档 + token 计量 | ✅ 已闭环 | `domains/conversations/token_budget.py`、`docs/13` 32k/128k/200k 表、`test_context_compaction.py` | provider usage EWMA 校准已接 |
| D-10 model_prices 与统一计费点 | ✅ 已闭环 | `migrations/0011_pricing.sql`、`domains/usage/service.py`、`/admin/model-prices` GET/PUT | chat/embedding/decision 统一计费 |
| D-11 安全闭环 | ✅ 已闭环 | `domains/security/ai_guard.py`、`platform/security/egress.py`、`secretbox.py`、`keyring_rotation.py`、`tests/security/` | prompt injection/SSRF/keyring/租户隔离回归 |
| D-13 数据导出/删除 | ✅ 已闭环 | `api/routers/me_api.py`、`admin_data_jobs.py`、`domains/data_jobs/service.py` | 导出/清理审计与脱敏已接 |
| D-14 Executor 契约 | ✅ 已定稿（契约） | `docs/32 §6`：`ExecutorEvent`、`resume(run_id)`、`cancel`、`ticket_id` 空值语义 | 外部 ACP executor 真实接入按 v1.1 |
| D-15 知识检索 ACL/降级 | ✅ 已定稿/已落 | `docs/03 §7`、`domains/knowledge/retrieval.py`、`vector_index.py`、`chunking.py` | SQL 先过滤 ACL、RRF/rerank fallback、char span |
| D-19 备份加密/校验和/异地/演练 | ✅ 已闭环（口径修正） | `domains/backup/service.py`（POLYBOX1/AES-GCM/cipherSha256/replicate_backup）、`scripts/restore_drill.py`、`docs/reports/*restore*drill*` | 应用内**没有**季度定时器；季度排期由 CI/运维 runbook 触发 |
| D-20 PostgreSQL 双跑/影子读/回滚 | ✅ 已闭环 | `platform/db/dual_run.py`（shadow_read/verify_sqlite_rollback/rollback_config_to_sqlite）、CLI/演练报告 | SQLite 仍默认；运行时切 PG 属 v1.1 |
| CT-3 手动压缩 + 摘要阶梯 | ✅ 已闭环 | `domains/conversations/compaction.py`（8k→4k→占位+probes）、`/threads/{id}/compact`、`ContextBudgetDialog.tsx` | slash `/compact` 命令注册归 FE-3；非阻断 |
| 基线修复：ticket 人工恢复 | ✅ 已修复 | `workers/worker_loop.py::claim_next` system 线程 waiting_approval 让位 human follow-up；`test_ticket_human_resume.py` 全绿 | 全量后端 pytest 通过 |

---

## 2. 不足的优化（需要调整 / 处理建议 / 位置）

| 项 | 当前不足 | 是否需要调整 | 如何调整 | 位置 |
|---|---|---|---|---|
| **D-09 记忆抽取幂等/候选生命周期** | ✅ 已闭环（2026-12-24）：`0113` 增加 `lease_until`/`lease_owner`/`checkpoint_json` 与 `expires_at`；原子 claim/renew 围栏/checkpoint/expired reclaim + 30 天候选 TTL + memory loop 清理 + `test_memory_d09.py` | 已完成 | 租约 TTL 默认 300s，后续可按规模调优；无阻塞缺口 | `domains/memory/extraction_jobs.py`、`atoms.py`、`workers/memory_loop.py` |
| **D-16 前端异步状态机** | `streamStore` 已有 idle/optimistic/streaming/waiting_approval/finished + 50ms coalesce + rollback；`useChatStream` 有 2s ack 回滚/SSE 重连/epoch 隔离；但缺 docs/33 §5.2.1 的显式 `TurnStatus=error/failed` 与失败重试动作（当前错误走 toast/connection 状态） | **需要（二选一）** | 方案 A：扩展 `TurnStatus` 为 error/failed + UI 重试并补状态图测试；方案 B：把 `docs/33 §5.2.1` 改写为 `status + connection` 双状态，明确 error 仅属于 connection/toast，不再声称单状态机 | `web/src/features/chat/streamStore.ts`、`useChatStream.ts`、`docs/33 §5.2.1` |
| **D-18 burn-rate 告警** | trace 采样四类例外 100%/默认 10% 已落；`slo.json` 有 burnRate 元数据；但 `docs/06 §6` 承诺的 4 组双窗口 5m/1h 14.4×/6× burn-rate 规则未进 `alerts.yml`（目前仅 `PolyTurnErrorBudgetBurn` 单条近似，缺 TTFT/队列/慢窗规则） | **需要** | 按 `docs/06 §6` 补 4 组双窗口告警规则（或修改 docs/06/38 把该承诺降级为设计口径并说明只保留单条近似）；补 `slo.py`/告警测试 | `docs/observability/alerts.yml`、`platform/observability/slo.py`、`docs/06 §6` |
| **ME-1 记忆抽取批参/触发口径** | 代码实际为单批 20 条/8000 字符/1200 output tokens/候选 20；触发 `turn_end/idle/interval`，迁移默认 idle 15m、interval 60m；与 docs/43 目标 `10k raw/2048 output/300s/6h` 不一致 | **需要（先定口径）** | 产品口径统一后再改：若采用 Octop 同款，将 `MAX_INPUT/MAX_OUTPUT_TOKENS` 与迁移默认值调整并补测试；若接受当前更保守值，更新 docs/43/13 的目标数字，避免两套事实 | `domains/memory/extractor.py`、`workers/memory_loop.py`、`migrations/0049_memory_settings.sql`、`docs/43 §2.3` |
| **D-19 季度演练排期** | 加密/校验和/异地/演练脚本与报告已落；但应用内无“每季度自动提醒/调度”，目前依赖 CI/运维 runbook 人工触发 | **可选（Ops）** | 若要求产品内自证：在 backup loop 增加 `next_drill_at`/季度提醒审计；否则在 docs/16/runbook 明确“CI/运维日历触发”，不改代码 | `domains/backup/service.py`、`workers/loop_jobs.py`、`docs/57` |
| **D-07 T2 多实例机制** | docs/17 已定稿“v1 单 API+多 Worker；v1.1 多实例（instances 心跳/leader 租约/配置失效/Redis）”；当前无 `instances` 表/跨实例失效实现 | **延后（v1.1）** | v1.1 按 docs/17 实现 instances 心跳、config 失效、scheduler leader、Redis 扇出；当前保持单实例边界并如实标注 | `docs/17 §T2`、`platform/queue`、`workers/loop_jobs.py` |
| **D-21 云主机 v1.1** | `cloud.*` 事件、成本核算、多厂商鉴权差异仍未实现；capabilities 保持 planned | **延后（v1.1）** | 按 docs/28 cloud 需求补事件/定价/鉴权适配后再取消 planned；不得提前暴露可用 UI | `docs/38 §3`、`contracts/capabilities.json` |
| **35 §4.2 残留（P2）** | slash 命令注册表、文本润色（skill polish 已有但非全站）、对话导出、工具缓存、CLI 命令表、PWA 离线壳未全量收口 | **按需（P2/v1.1）** | 拆成独立小卡做，避免塞进核心回归；FE-3 slash/润色优先级最高 | `web/src/features/chat/components/Composer.tsx`、`docs/35 §4.2` |
| **页面正文全量 i18n** | D-17 已落页面级 axe + 壳层/登录双语 + locale 基础设施；各页正文仍有大量中文硬编码 | **按需（P3-09）** | 按页面/域分批迁移到 `lib/i18n` key 树并启用 key 对等检查；不要在 D-17 门禁里直接宣称“全量 i18n 完成” | `web/src/lib/i18n.ts`、`docs/30 §15` |
| **外部 ACP/外部 executors** | D-14 契约已定稿；外部 executor 真正运行（流式事件/恢复点/报告幂等）未接 | **延后（v1.1）** | 按 `docs/32 §6` 接 runner 与 `ExecutorEvent`，补沙箱/超时/恢复测试；未接前 UI 不提供假入口 | `docs/32 §6`、`domains/` |

---

## 3. 调整结论

1. **立即建议处理**（按性价比）：D-18（补双窗口 burn-rate 规则或降级文档）→ D-16（补 error/failed 重试或对齐 docs/33）→ ME-1（统一批参口径）；D-09 已于 2026-12-24 收口。
2. **明确延后**：D-07（T2 多实例）、D-21（云主机）、外部 ACP executor、插件 UI 资产分发，统一归 v1.1；当前文档不得再将其写成“已完成”。
3. **事实源门禁已加**：`tools/check_doc_claims.py` 现在会在声称已闭环但代码证据缺失时报错，也会在代码证据存在但 `docs/44` 仍写“未落”时报错（D-08..FE-2 台账）。
4. **未虚标**：`docs/44 §2.1`、`docs/38` 中 D-16/D-18/ME-1 保持“⏳ 部分”，D-07/D-21/35 残留保持“延后/按需”；D-09 已补证据并收口。
