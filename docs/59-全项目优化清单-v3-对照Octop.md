# 59 · 全项目优化清单 v3（对照 Octop 修正）

> 版本：v3.0（2026-12-23）
> 基线：`docs/55` 对应实现 + 对 `src/polyopus` 的深度审计 + `Octop 1.0.3b4` 源码复核。
> 定位：本清单聚焦“**已宣称但半接线 / 执行器韧性与并发 / 子智能体与团队协同 / 工具与异步 / 能力诚实化**”，是 `docs/55` 的后续方向清单。
> 原则：**学 Octop 的机制与协议，不学它的进程内状态与上帝类**；PolyOpus 保留事件溯源 + DB 持久化队列的底座，把“无围栏、无心跳、无恢复、无背压、半接线”的地方逐项补齐。
> 用法：每完成一卡，勾选并同步迁移 / PG twin / 契约 / OpenAPI / 前端类型 / 文档与测试。

---

## 0. 方向：向 Octop 借什么、不借什么

### 0.1 值得借鉴（已核对源码）

| Octop 做法 | 证据 | 对应 PolyOpus 问题 |
|---|---|---|
| **DB 行级租约 + token 围栏 + 独立续租任务**：90s 租期 / 30s 续租 / 25s 回收；结果写回前校验 token | `Octop/src/octop/infra/db/lease.py:9-11`、`infra/cron/manager.py:350-432`、`infra/cron/job.py:153-175` | PolyOpus 所有 worker 都叫 `owner="worker"`，等于没有围栏；长操作无心跳 |
| **后台索引作业**：`Semaphore(1)` + `run_in_executor` + `resume_pending_*` 启动恢复 | `infra/knowledge/jobs.py:23-32,69-88,98-102`、`infra/server.py:685-698` | PolyOpus 异步工具只在启动恢复、孤儿进程不可杀 |
| **模型失败分类与 failover**：先重试、仅 AUTO + 安全失败类切换、切换前检查上下文容量 | `infra/agents/middleware/model_failover.py:1-120`、`infra/agents/providers/health.py:1-80` | PolyOpus 已有 health 状态机，可按“失败分类 + 容量适配”补齐 |
| **WS 帧契约 + turn busy/steer 路由 + 断线不取消 turn** | `api/routers/chat/ws.py:60-330` | PolyOpus 只有 SSE，部分文档却宣称 WS 限流已闭环 |
| **团队协同**：dispatch briefing 在 model-call 时注入（不写进历史）、成员资源按回合下发、成员流实时转发到房间、host 做后续综合、HITL 转交房间 | `infra/agents/teams/team_manager.py:172-240,378-600,729-768,796-1034,1523-1638`、`middleware/team_dispatch.py:9-14` | PolyOpus 团队只有粗粒度事件、无结果传递、无综合、无资源注入 |
| **工具循环护栏**：相同工具 + 参数连续重复即终止 | `infra/agents/middleware/consecutive_tool_call.py:1-60` | PolyOpus 只能靠 `max_tool_rounds`，防不住同参死循环 |
| **多进程 worker**：`--workers N` + DB 租约仲裁 | `cli/commands/run.py:144` | PolyOpus 默认单 turn 线程，“并行 fan-out”实际串行 |

### 0.2 明确不照搬

- `infra/agents/teams/jobs.py` 的 `TeamJobTracker`、`gateway/steer/coordinator.py` 的进程内 steer/HITL 队列（重启即丢）。PolyOpus 已有持久化 steer，**不要退回去**。
- 不引入 LangChain/LangGraph 中间件框架重写执行器；只借其中的“护栏语义”与“协议”。
- 不把团队/子智能体状态放回内存 `dict`；全部落 DB 表/事件。
- 不照搬 Octop 的上帝类与手写双份 SQL 迁移。

### 0.3 三条总原则

1. **先围栏与恢复，再加并发**：没有 fencing/heartbeat，加并发只会放大双写和重复执行。
2. **单一执行基底**：turn + run + event + tool_calls 是所有入口（聊天、团队、子智能体、异步工具）的唯一承载；不要为某类任务再造一条旁路。
3. **能力诚实**：每个承诺功能必须有 `effective/capability` 标志，UI 与文档不能把“只存配置”写成“可用”。

---

## 1. P0 清单：正确性、持久性、可信度（先做，1–2 周）

### [x] O-01 执行器租约归因与围栏（根因，最先修）

- **现状问题**：`workers/worker_loop.py:67` 传 `owner="worker"`；`platform/queue/lease.py:41-49` 的 `claim()` 允许 `lease_owner = ?`（同 owner 可重复抢）；多进程/多线程下租约形同虚设，旧 worker 也能 heartbeat；`heartbeat` 只按 owner 校验，所有 worker owner 相同。
- **Octop 思路**：租约带 `lease_token`，renew 与记录结果都 `WHERE token=?`，丢失 token 即中止（`cron/manager.py:374-432`、`cron/job.py:153-175`）。
- **优化思路 / 落点**：
  1. 启动生成唯一 `executor_id`（host + pid + 随机）替代 `"worker"`；`runs` 增 `lease_token`（或复用 `run_id + attempt` 组合做 fencing key），同步 migration + PG twin + `docs/31`。
  2. `lease.claim/heartbeat/release` 全部带 owner + token；`claim()` 去掉“同 owner 可无条件抢占”，只有过期才能抢。
  3. checkpoint / 事件 / `_finish` / 消息更新前校验“当前仍持有该 run 的 lease”，失败即停止写入并按 `LeaseLost` 退出。
- **验收**：两个 worker 进程 + 同一 turn 双写注入测试；旧 owner 被替换后所有写被拒；owner 隔离单测。

### [x] O-02 全生命周期心跳（不是只在模型流中）

- **现状问题**：心跳只在 `stream_runner.py:148-170` 与 checkpoint；工具批次、子智能体流、审批恢复轮、记忆抽取都可能 >60s 不续租；`lease.claim` 失败在 `approval.py:131-144` 未检查。
- **Octop 思路**：独立 renew task 与 run 并行，`asyncio.wait(FIRST_COMPLETED)`，租约丢失时取消 run（`cron/manager.py:389-432`）。
- **优化思路 / 落点**：
  - 在 `run_turn` 外层起 `asyncio` 心跳任务（15–30s），覆盖整个 turn；长同步段用 `to_thread` 包裹时也要续租。
  - 阈值统一为 90/30/25（可配置）；审批恢复 `approval.py:409-414` 补 `owner`。
  - 心跳失败立即停止领取新工作，发出 `run.lease_lost` 事件 / metric。
- **验收**：注入 120s 阻塞工具 / 子智能体流，租约仍有效；另一 worker 不会恢复该 turn。

### [x] O-03 恢复原子化 + 周期 sweep + 启动 resume

- **现状问题**：`recovery.py:104-178` 分两次事务；`worker_loop.py:117-124` 只在启动恢复一次；`claim_next` 置 running 后、插 runs 前崩溃永久卡死；`batch_in_flight` 恢复直接失败。
- **Octop 思路**：启动 `resume_pending_index_jobs / resume_pending_graph_jobs`（`server.py:685-698`）+ 周期 idle reclaim sweep（`manager.py:1868-1940`）。
- **优化思路 / 落点**：
  1. `recover_expired` 的 run CAS + turn 回队 + 事件写入放同一事务；增加“turn=running 但无 runs 且超过 TTL”的孤儿扫描。
  2. turn worker 增加周期 sweep（与 ticket sweep 同节奏），不要把 `recovered` 一次置真永久跳过。
  3. 对 `batch_in_flight=True` 不再“直接失败”，配合 O-13 的工具幂等账本做可恢复策略。
- **验收**：kill -9 三个崩溃点（claim 后、run 插入前、run 失败后 turn 回队前）都能恢复；故障注入测试。

### [x] O-04 同 thread 串行 + turn worker 并发模型

- **现状问题**：`claim_next` 只按 `status='queued'`，两个 worker 可同时跑同一 `thread_id` 的两个 turn；默认 embed/standalone 只有 1 个 turn worker，“并行 fan-out”实际串行。
- **Octop 思路**：WS 层 `blocks_other_sender` / busy 帧阻止同会话并发（`ws.py:226-310`、`steer/coordinator.py:191-210`）；用多进程 `--workers` 水平扩展。
- **优化思路 / 落点**：
  1. 增加会话级互斥：`threads.active_turn_id` 或 `UNIQUE` 部分索引 / CAS，领取时保证同 thread 仅一个 running。
  2. 并发扩展走“多 worker 进程 + DB 租约”，`poly worker --concurrency N` 或文档明确多进程部署。
  3. 同 thread 新消息排队或返回 `THREAD_TURN_ACTIVE`，复用现有 steer/队列语义。
- **验收**：并发领取测试同 thread 永不双跑；多进程下吞吐随 worker 数近似线性（FakeModel + 固定 sleep）。

### [x] O-05 内联子智能体循环修复

- **现状问题**（`workers/delegation.py`）：`<=` 导致 3 轮而非 2 轮（`:242`）；耗尽轮次假完成（`:311-314`）；无超时/预算/心跳/每轮持久化；失败丢 usage；`subagent_runs.status='failed'` 从不写；恢复不校验 `capabilities_hash`；暂停丢同批剩余调用；子工具只来自内置 `GATEWAY_SPECS`；子上下文仅 `parent_user[:2000] + task`。
- **优化思路 / 落点**：
  1. 循环改 `<`；明确 `max_rounds/max_tokens/max_seconds` 三重预算；耗尽时返回 `truncated=true` 或 `failed`，不要假装完成。
  2. 每轮持久化 `subagent_runs`（messages/pending/usage/rounds）；取消/失败也结算 usage 并写 `failed/cancelled`。
  3. 子流期间父租约心跳；取消检查提高到每 delta 或每 2 个；子 HTTP 流取消时显式 close。
  4. 恢复时校验 `capabilities_hash`；暂停前把剩余 calls 持久化并恢复执行；`steps` 状态按 `ok` 记。
  5. 子智能体上下文加入父任务压缩摘要与可用 artifact 引用。
- **验收**：超时/取消/崩溃/审批恢复/轮次耗尽测试；失败路径 token 有账。

### [x] O-06 团队 DAG 结果传递 + lead 综合 + 状态语义

- **现状问题**：`dependsOn` 只排序不传结果（`orchestration/runs.py:282-302,364-392`）；汇总为模板 SQL 直写绕过事件（`service.py:811-862`）；标题取首个 task；无自动重试/租约回收；`maxTotalSeconds` 未用；stop 后下游误放行；`observe_running` 只扫全局前 20 条；`claim_pending` 全局扫描。
- **Octop 思路**：成员输出实时 relay 到 room；host 综合流回房间；`_peer_result_messages` 汇总成员结果；`fan_in_peer_turn` 处理收尾（`team_manager.py:378-600,729-768,1661-1694`）。
- **优化思路 / 落点**：
  1. 每个 delegation 产出结构化结果 `{summary, facts, artifacts[], citations[], openIssues, status}` 落表 / artifact。
  2. `start_claimed` 生成下游任务时注入上游汇总与 artifact 引用（只注入显式依赖，防上下文爆炸）。
  3. 所有任务终态后：若配置 lead 且预算允许，跑一次有界 lead 综合轮；失败降级确定性汇总；汇总必须走 `EventStore` / projection。
  4. 状态机补 `partial/degraded`；停止的上游标记 `cancelled` 而非 `ended`，依赖方应 `dependency_cancelled`；`maxTotalSeconds` 到点取消；running 超时可回收；`claim_pending/observe_running` 加租户过滤与分页游标。
  5. 修复汇总标题使用 `team_runs.task`；重试复用子会话时明确清空 / 快照上下文。
- **验收**：依赖任务能读到上游结果；停止上游下游不执行；汇总事件被 SSE 观测；>20 个 running 的公平性测试。

### [x] O-07 子智能体 / 团队资源注入（briefing + 能力）

- **现状问题**：subagent profile 的 `skills/knowledge/memoryScope` 解析后从未消费（`domains/capabilities/subagents.py:23-71`）；子智能体没有父历史/知识/记忆；团队派发未注入成员资源。
- **Octop 思路**：dispatch briefing 在 model-call 时追加到 system prompt，不落历史（`middleware/team_dispatch.py`）；`_stamp_member_knowledge/_stamp_member_connectors/_stamp_member_model` 按回合下发成员资源（`team_manager.py:796-1034`）。
- **优化思路 / 落点**：
  1. 子智能体/成员在 turn 构建上下文时按快照注入：prompt briefing + 显式声明的 KB/skills/memory scope；仍遵守 `child ⊆ parent` 与最小权限。
  2. briefing 只拼到本次 model request 的 system prompt，不写 messages 历史，避免 provider 拒绝和检查点污染。
  3. 未授权资源解析为“显式拒绝/空”，不要静默全放或全不放。
- **验收**：成员/子智能体可见自己声明的 KB/skill，不可见父未授权的；历史消息不含 briefing system 消息。

### [x] O-08 异步工具体系“真起来或收口”（核心韧性修复；剩余统一队列见 O-08b）

- **现状问题**：只有 `demo.sleep` 是 async（`kernel/tools/demo_sleep.py:21-36`）；结果不回 turn；跨进程取消失效；子进程孤儿；仅 SQLite；artifact 只有元数据；`_finalize` 非原子；stale `running` 行占配额直到重启。
- **Octop 思路**：I/O 重活 `run_in_executor` + 有界 semaphore + 启动恢复（`infra/knowledge/jobs.py:23-32,69-88`）。
- **优化思路 / 落点**：
  1. 把 async 工具统一建模成 `jobs` 的 `tool.call` 队列（复用 JobRuntime 租约/重试/死信/重放），而不是独立线程池 + 子进程超管。
  2. 结果回流二选一：A）工具返回 `accepted` 后工具调用挂起，作业完成后恢复 turn（推荐）；B）提供 `tool.async_status/wait` 内置工具轮询，并限制轮询次数。
  3. 跨进程取消：作业循环轮询 DB 状态/取消标志；子进程记 PID 与进程组，恢复/关闭时强杀。
  4. `_finalize` 行更新与事件在同一事务；artifact 先写内容再提交，或在 CAS 成功后写。
  5. PG：要么适配（不依赖 PRAGMA，用方言路径），要么启动时明确报 `ASYNC_TOOL_UNSUPPORTED`。
  6. 先接入 1–2 个真实长任务（`web.fetch` / MCP 调用 / 知识 ingest）验证；`demo.sleep` 移入测试/演示工具开关。
- **验收**：跨进程取消 1s 内杀子进程；重启恢复不重复副作用；大输出走 artifact 可 `artifact.read` 取回；PG 明确可用或明确拒绝。

### [x] O-08b 异步工具统一到 JobRuntime 队列 + 接入真实长任务

- **剩余项**：当前异步工具仍由进程内 supervisor 线程池 + 子进程执行，尚未统一建模为 `jobs` 的 `tool.call` 队列（JobRuntime 租约/重试/死信/重放）；生产默认仍主要验证 `demo.sleep`。
- **后续方向**：将 `start_async_call` 入队 `tool.call`、由统一 worker 驱动子进程并回写 `tool_calls`/事件；保留并发配额与取消语义；接入 1–2 个真实长任务（如 `web.fetch`/MCP 调用/知识 ingest）作为回归；`demo.sleep` 移入测试/演示开关。

### [x] O-09 Ticket / Outbox / Intake 竞态修复

- **现状问题**：
  - ticket `assignments.heartbeat_at` 只写一次（`tickets/runner.py:112-116`），watchdog 120s 后可重排正在跑的 ticket（`tickets/watchdog.py:20-100`）。
  - outbox 终态更新无 owner/attempt CAS（`platform/queue/outbox.py:124-159`），默认 `hash(body)` event id 跨进程不稳定（`:47`）。
  - intake 异常 trigger 无限制重试、无死信（`intake_loop.py:48-77`），全局 lease 120s 不续。
- **优化思路 / 落点**：
  - ticket：`run_assignment` 期间续写 heartbeat；watchdog 先检查最新 turn 状态（queued/running/waiting 不回收），只回收真正失去心跳且无活动 turn 的 assignment。
  - outbox：加 `lease_token/attempt`，终态 `WHERE lease_token=? AND attempts=?`；`_notify` 异常按 item 隔离；event id 用确定性 sha256。
  - intake：trigger 增加 `attempts/next_retry_at/terminal_state`，指数退避 + 死信可人工重放；批量改小或单条 claim；leader lease 续租。
- **验收**：慢 ticket 不被重排；并发双 worker outbox 不互相覆盖；毒 trigger 进入 dead 且不饿死后续。

### [x] O-10 统一 JobRuntime 真正落地（运行时硬化 + 去重 handler；剩余 loop 迁移见 O-10b）

- **现状问题**：只有 `data_jobs`/`knowledge.embed` 真正入队；`memory.extract`/`outbox.reply` handler 重复包装专用循环；8+ loop 仍各自实现租约/轮询；PG 心跳被禁用；enqueue 幂等复用旧终态任务；lease 过期重排无退避；claim 只扫前 200 条。
- **Octop 思路**：DB 当队列 + 单一 claim/lease 语义；后台任务有明确 `Semaphore` 并发上限与启动 resume。
- **优化思路 / 落点**：
  1. 定义“队列协议”（claim/lease/heartbeat/complete/fail/dead/cancel/replay），让所有 loop 逐步迁移到 `JobRuntime`；未迁移的列白名单，禁止新增。
  2. 删除重复 handler（`memory.extract`/`outbox.reply`），避免双执行。
  3. 修 PG 心跳（不依赖 `_db_file`）；backoff 加 jitter；租约过期重排也退避；`enqueue` 区分 active 去重与显式 requeue；claim 按队列分页 / 索引匹配（`ORDER BY` 与索引对齐）。
  4. legacy/unified 双状态（knowledge job）收敛成单一真相源。
- **验收**：kill worker 后任务在租约到期后由另一 worker 接管一次；PG 集成测试长任务租约有效；死信可重放且不误复用旧键。

### [x] O-10b 其余 worker loop 迁移到统一 JobRuntime + knowledge 单一路径

- **剩余项**：`ticket/delegation/intake/scheduler/channels/proactive/backup` 等 loop 仍保留各自轮询/租约实现；knowledge `_schedule_embedding_job` 仍有同步内联执行路径，统一队列与 legacy 表仍双写镜像。
- **后续方向**：逐个把 loop 迁移为 JobHandler（保留现有 lease/CAS 语义），删除 legacy 轮询代码；为 knowledge 索引建立唯一执行入口（统一 jobs 驱动，legacy 表只做只读镜像或合并）；补未迁移白名单门禁。

### [x] O-11 安全默认值与“文档 → 代码”一致性

- **现状问题**：默认 `POLY_ENV=dev`（`config.py:19-36`）静默开安全放宽；登录 423 缺 `Retry-After` 头（`api/routers/auth.py:129-136`）；文档已勾选但代码缺：N-03 附件缩放、N-05 labels、N-08 WS 限流；app env 对 MCP/per-agent `.env` 的承诺不成立。
- **优化思路 / 落点**：
  1. 未显式设置 `POLY_ENV` 时按生产校验（要求强 secret、禁 fake model）；`dev` 必须显式设置；补 `.env` 示例与测试。
  2. `LOGIN_LOCKED` 响应加 `Retry-After` 头（exception handler 支持 headers）。
  3. 二选一：真做（附件 Pillow 预缩、labels 端点、WS 或删相关文档声明）；或统一在 `capabilities.json` / `docs/44` 标 planned，加“文档勾选 vs 实现”的校验脚本。
  4. 应用环境变量：要么 MCP 也读 app env + 实现 per-agent `.env` 注入，要么改 UI/API 文案为“仅插件继承全局变量”。
- **验收**：默认启动拒绝弱密钥；423 带 header；契约/文档门禁拦住“声称已闭环但未实现”。

### [x] O-12 独立 worker 与 embedded 启动一致性

- **现状问题**：`cli/main.py:331-412` 缺 channels/memory/proactive/backup；文档推荐分离部署会静默少跑功能。
- **优化思路 / 落点**：抽出统一 `worker_loops` 注册表（名称、启动函数、依赖），embedded 与 `poly worker` 都从它启动；支持 `--only/--without`；启动日志列出已启用/禁用 loop；测试断言两个入口集合一致。
- **验收**：分离部署后 Feishu 出站、主动关怀、备份、延迟记忆抽取都运行；注册表测试。

---

## 2. P1 清单：吞吐、协同体验、可扩展（2–4 周）

### [x] O-13 工具执行：超时、非阻塞、并行只读

- **现状问题**：工具调用串行且在 async 协程里同步 `dispatch`，阻塞事件循环（`engine.py:654-842`、`tool_loop.py:151-375`）；无单工具超时；无重复调用护栏。
- **Octop 思路**：同步调用用 `asyncio.to_thread` 隔离（`agents/acp/mcp_tools.py:75`、`files_mcp.py:120`）；`ConsecutiveToolCallMiddleware` 拦截同参重复（`middleware/consecutive_tool_call.py:1-60`）。
- **优化思路 / 落点**：
  1. 所有内联工具放有界线程池 / `to_thread` 并加超时（按 `ToolSpec.timeout_seconds`），取消时放弃并记录 `tool.timeout`。
  2. 同一模型轮的多工具：统一策略/审批预检；只读且无冲突的用 `asyncio.gather` 并发，写/审批/有状态工具保持串行并按原顺序回填 tool 消息。
  3. 增加重复调用检测（同 tool + args 连续 N 次终止/降级回答）。
  4. 引入工具幂等账本（intent/result，供 O-03 `batch_in_flight` 恢复判断已产生副作用）。
  5. 大输出统一 offload（包括子智能体与异步工具），保持 `artifact.read` 恢复路径。
- **验收**：60s 慢工具期间 SSE/cancel 仍响应；只读并发总耗时下降；同参死循环被终止；工具批次崩溃可按账本恢复或安全失败。

### [x] O-14 团队/子智能体进度流与前端接线

- **现状问题**：子智能体/团队成员无进度流；团队房间只有三个粗事件；前端 `TeamPanel` 仍禁用 supervisor 文案/类型/测试（`web/src/features/teams/components/TeamPanel.tsx:107-108`、`wire.ts:1035-1036`）。
- **Octop 思路**：成员 chunk 实时 relay 到房间并带 speaker（`team_manager.py:378-600,1459-1523`）；`stream_host_followup_to_room` 把 host 综合流回去（`:677-728`）。
- **优化思路 / 落点**：
  1. 持久事件 `delegation.delta/tool/progress/summary`（关联 parent run/room/child thread），SSE 按房间/父 turn 订阅；量大时聚合/降采样。
  2. TeamPanel 接 `mode/plan/dependsOn/priority/budget`；展示 planner 类型、fallbackReason、任务 DAG、各任务状态/结果/产物；更新 `wire.ts` 类型与测试。
  3. 子智能体内联调用也发 `subagent.round/tool` 事件（不污染父 `message.delta`）。
- **验收**：E2E 团队页面能看到成员实时进度与依赖关系；前端能发起 supervisor 模式。

### [x] O-15 背压与公平调度

- **现状问题**：所有队列无深度上限、无准入/拒绝、无租户公平；`claim_pending` 全局扫描；长任务占满 worker。
- **Octop 思路**：队列靠 DB 租约；并发由多 worker 与显式 semaphore 控制；WS busy 明确拒绝并发。
- **优化思路 / 落点**：
  1. 配置 `max_pending_turns_per_tenant/global`，超限在 `post_turn` 返回 `429/QUEUE_FULL` + `Retry-After`；保留已有配额/预算检查。
  2. 租户级公平队列（按 tenant 轮询或每租户配额），避免单租户刷满 claim 批次。
  3. 团队/子智能体/async tool 都设 per-run/per-tenant 并发上限；超限明确拒绝而非无限排队。
  4. ticket 执行与 watchdog 分离（ticket turn 交由 turn 队列执行，ticket loop 只做状态机/扫描）。
- **验收**：1000 条排队时新请求快速得到明确 429；多租户压测无饥饿；慢任务不阻塞 watchdog。

### [x] O-16 事件存储与 DB 性能

- **现状问题**：每条事件 `SELECT MAX(seq)+1` 独立事务；流式高频写；PG 下并发 append 可能撞唯一键；SQLite 单写者 + 多轮询。
- **Octop 思路**：SQLite 单连接 RLock + `BEGIN IMMEDIATE`（`db/pool.py:44-84`）；PG 连接池（`:162-205`）。
- **优化思路 / 落点**：事件批量 append；delta 合并窗口可调；PG 用 advisory lock/序列表/重试处理 `UNIQUE(thread_id, seq)` 冲突；为 claim/observe 实际查询补索引；评估 WAL 参数；事件/tool_calls 保留与归档。
- **验收**：并发 50 turn 的 DB 写放大下降；PG 并发事件无唯一键失败。

### [x] O-17 热路径 N+1 与重复 bootstrap

- **现状问题**：每 turn 逐工具 `effective_enabled`；`list_tools` 每次 `ensure_builtin_tools` 全量 upsert/backfill；outbox 每 0.5s 全量 reconcile；delegation 列表 N+1 查 agent 名。
- **优化思路 / 落点**：每 turn 批量查一次工具设置；`ensure_builtin_tools` 只在迁移/启动执行；outbox reconcile 降频或由 report 事件驱动；列表批量取 agent 名。
- **验收**：工具数×项目数放大时 turn 启动查询数恒定；基准有对比数字。

### [x] O-18 优雅停机与资源回收

- **现状问题**：lifespan 只 set stop 不 join；异步工具 executor/子进程不关闭；turn 在工具批次中可被硬杀。
- **Octop 思路**：shutdown 等待 sweep/后台任务收尾（`manager.py:744-760`）。
- **优化思路 / 落点**：停服流程：停止 claim → 给 running 任务宽限期（可配置）→ 取消剩余并释放/保留 lease 给恢复；join 所有 loop 线程（有界超时）；关闭 executor、kill 跟踪中的子进程；记录停机原因事件。
- **验收**：SIGTERM 后 5–10s 内干净退出，无孤儿进程；重启恢复符合预期。

### [x] O-19 模型预置诚实化与适配

- **现状问题**：决策服务 URL 契约不一致（`runtime.py:554-603` vs `:757-775`）、失败静默降级词面分；语音预置运行时报错且前端无实现；搜索预置统一 `/search` 无 provider 适配。
- **Octop 思路**：能力适配 + 失败分类驱动路由（`providers/health.py`、`model_failover.py`），不支持就明确错误而非伪装成功。
- **优化思路 / 落点**：抽统一模型服务客户端（OpenAI compat 与 `/decisions` 二选一写进 spec）；返回 `degraded=true` 并把原因写 trace/usage；未支持预置在目录标 `supported:false` 并从默认引导隐藏；语音/生成端点若保留则补前端或标 planned。
- **验收**：决策服务真实端点可用；失败时界面显示降级原因；预置无“配置能保存但调用必败”。

### [x] O-20 附件与媒体真实闭环

- **现状问题**：文档称 2048 预缩已闭环（`docs/44:28`），代码原样存储（`domains/conversations/attachments.py:177-240`、`Composer.tsx:255`）。
- **优化思路 / 落点**：服务端用 Pillow（可选依赖）在长边 >2048 时生成展示图 + 保留原图 hash/artifact；上传响应带 `width/height/resized`；vision 请求按模型限制选图；大小/类型/解压炸弹防护补测。
- **验收**：4K 图上传后消息只用缩略图，原图可下载；负向测试（超大像素/伪造 MIME）。

### [x] O-21 可观测性与 SLO 指标

- **优化思路 / 落点**：增加队列深度/最老任务年龄、lease 续租失败/丢失、重复 claim 计数、恢复次数、工具超时/取消、子智能体/团队 fallback 原因、planner 时长、outbox 重投/死信、intake 死信；告警阈值：lease 过期、队列 age p95、job dead 增长、429 比例。
- **验收**：`/metrics` 暴露 + 测试断言；SLO 报告能定位到具体 loop。

### [x] O-22 测试真实度提升

- **新增**：
  - 多进程真实 SQLite / 文件锁测试（claim/fencing/恢复原子性/同 thread 并发）。
  - 长工具 / 子智能体 > lease TTL 心跳测试。
  - 跨进程 async cancel / 孤儿进程回收测试。
  - ticket 慢任务 watchdog、outbox 双 worker、intake 毒 trigger。
  - PG 必须可跑（CI 带 Docker）或明确非发布门禁。
- **前端**：测试断言真实 payload/新状态，不再锁死过时文案（TeamPanel）。
- **验收**：新增回归均能在修复前失败、修复后通过。

---

## 3. P2 清单：产品收口与打磨（按需）

### [x] O-23 连接器能力补齐或诚实降级

- 对 `github/feishu/imap/webhook/mcp` 补真实工具执行与探测；目录仅展示已支持能力；凭证型条目用醒目 `credentialOnly` 标签并隐藏“已连接可用”表述。
- 参考 Octop 插件/渠道生命周期，但保持 manifest + 验签 + 沙箱模型。

### [x] O-24 主动关怀与本地市场真实化

- 主动关怀：保留模板兜底，可选模型生成 + 安全过滤 + 频率/情绪误判保护；记录生成来源。
- 本地技能市场：去掉静态 downloads/trending 或标“示例数据”；若有真实 hub 则只展示真实统计。

### [x] O-25 配置面收口

- Langfuse / captcha / WebAuthn / HTTPS / update / skillScan：要么提供可插拔实现（Langfuse OTLP exporter、captcha verifier 接口等），要么 API 返回 `supported:false` 并从前端入口隐藏；避免“保存成功但永远无效”的表单。

### [x] O-26 演示 / 遗留清理

- `turn_worker.py` fake runner 仅测试导入或删除；`demo.sleep` 从默认工具目录移入 dev/demo 开关；`/__kit` 仅 dev 可访问。

### [x] O-27 记忆 / 检索规模与质量

- 记忆向量召回接入 sqlite-vec/ANN 或按候选阈值切换；补齐查询 embedding 缓存、rerank 可选；记忆抽取批上限与 DLQ 指标；参考 Octop `knowledge/gate.py/embed.py/rerank.py`。
- 目标：10 万原子下 recall p95 有预算与回归测试。

### [x] O-28 文档 / 契约单一事实源

- 用 `contracts/capabilities.json` + 代码扫描自动校验“文档已闭环 = 端点/实现存在”；修正 `docs/44` 中 N-03/N-05/N-08 等错误勾选；`docs/29` 的 `Retry-After` 与实现对齐。
- 每个优化卡必须带：迁移（如有）+ PG twin + 契约/OpenAPI + 测试 + 文档勾选。

---

## 4. 推荐执行顺序与验收节奏

| 批次 | 包含 | 为什么先做 | 出口判据 |
|---|---|---|---|
| **Batch 1（根因）** | O-01 租约 token/owner、O-02 心跳、O-03 恢复原子化+周期 sweep、O-04 同 thread 互斥 | 不加围栏就加并发=放大双写；后续所有协同/后台任务都依赖它 | 双 worker 故障注入无重复；长任务不丢租约；崩溃点可恢复 |
| **Batch 2（多智能体闭环）** | O-05 子智能体修复、O-06 团队结果流/综合/状态、O-07 资源注入、O-14 进度流+UI | 团队现在是“能派发但不协同”，先把数据流与状态做对，再做界面 | 依赖任务读到上游结果；lead 综合可见；UI 可发起 supervisor |
| **Batch 3（异步与诚实）** | O-08 异步工具真化、O-09 队列竞态、O-10 JobRuntime 收敛、O-11 安全/文档、O-12 worker 一致性 | 消除“看起来有其实半接”的信任债，统一下一层底座 | 真实长工具可取消/恢复；分离部署功能完整；默认安全 |
| **Batch 4（性能与抗压）** | O-13 工具非阻塞/并行、O-15 背压公平、O-16 事件/DB、O-17 N+1、O-18 停机、O-21 指标、O-22 测试 | 在正确性之上才能安全提并发与吞吐 | 压测数据、SLO 可见、故障注入全绿 |
| **Batch 5（产品收口）** | O-19、O-20、O-23..O-28 | 低风险、高感知的诚实化与补齐 | 能力清单与 UI/文档一致，无“假功能” |

### 一句话路线

> **先把执行器的“租约围栏 / 心跳 / 恢复 / 会话互斥”做成不会重复执行的底座（O-01–O-04），再把子智能体与团队从“会派发”升级为“会传结果、会综合、会流式汇报”（O-05–O-07、O-14），然后把异步工具 / 队列 / 启动模式 / 安全默认这些“半接线”收口（O-08–O-12），最后在可靠底座上做并行工具、背压与性能（O-13、O-15–O-22）。**

---

## 5. 逐卡统一门禁

1. 迁移同步 `docs/31`、migration + PG twin、`contracts/schema_status.json`。
2. API 变化同步 `contracts/spec`、`schemas/`、`docs/29`、OpenAPI/TS 生成物。
3. 行为变化同步 `docs/28/30/32/44/55` 对应勾选与说明，禁止“文档已闭环但代码为 planned”。
4. 新增/修改测试必须包含正向 + 负向/故障注入；涉及并发/租约/恢复的卡必须包含多进程或真实 SQLite/PG 用例。
5. 完成后在本文勾选，并在本节追加记录：日期、卡片、变更摘要、迁移号、测试命令与结果。

## 6. 完成日志

- 2026-12-23：清单建立（基于现状审计与 Octop 源码复核）。
- 2026-12-23：完成 `O-12`（worker 启动一致性）：新增 `workers/worker_loops.py` 统一注册表（名称/启动线程工厂/`depends_on`），`poly serve` 的 embedded lifespan 与 `poly worker` 都从 `start_loops` 启动；补齐 standalone 缺失的 `channels`/`memory`/`proactive`/`backup` loop，默认与 embedded 完全一致（12 个 loop）；`poly worker` 新增 `--only/--without`（逗号列表，未知/冲突报错，`delegations` 依赖 `turns`，`--only` 自动补依赖、`--without` 自动禁用依赖方并记录原因）；启动通过 `worker.loops_started` 日志与 CLI 输出列出 enabled/disabled loop 及原因；新增 `tests/integration/test_worker_loops.py`（注册表集合、依赖选择、两入口启动全部 loop、CLI 过滤参数、线程存活/停止）。
- 2026-12-23：完成 `O-15`：新增队列准入配置 `max_pending_turns_per_tenant=200`/`max_pending_turns_global=1000`/`queue_retry_after_seconds=5`，`post_turn` 在事务内按 queued turn 计数，超限返回 `429 QUEUE_FULL`（details scope/pending/limit/retryAfterSeconds，带 Retry-After）；turn `claim_next` 按租户活跃 turn 数 + 最近服务时间轮询，减少单租户占满；团队 `claim_pending` 增加每 run/租户并发上限（`team_max_concurrent_per_run=32`/`team_max_concurrent_per_tenant=64`）与租户公平排序，`start_team_run` 超过 `team_max_pending_per_tenant` 明确 `QUEUE_FULL`；内联子智能体按 parent_turn/租户并发上限拒绝 `SUBAGENT_CONCURRENCY_LIMIT`（async tool 既有配额保留）；ticket 循环改为只做状态机/扫描：`tickets.enqueue_assignment` 创建 assignment 并把 turn 交给 turn 队列，`observe_assignments` 观察终态写 Report，watchdog/过期审批与执行解耦；新增 `tests/integration/test_backpressure_o15.py`，更新 ticket race e2e 同时启动 turn worker。
- 2026-12-23：完成 `O-16`：事件存储新增 `EventDraft` + `EventStore.append_many` 批量追加，单事务一次分配线程内连续 seq 并合并每线程一次通知（短流多 delta 也用批量提交）；PostgreSQL 批量/单条追加按 `pg_advisory_xact_lock(hashtext(thread_id))` 串行化 seq 分配并对 `UNIQUE(thread_id, seq)` 冲突有限重试（失败批次回滚不留空洞）；`stream_runner` delta 合并窗口改为可配 `stream_delta_batch_deltas=4`/`stream_delta_flush_ms=80`；新增 `0110_event_perf_indexes.sql`（+PG twin）热路径索引 `idx_turns_thread_status`/`idx_turns_tenant_updated`/`idx_deleg_child_thread`/`idx_deleg_run_state`/`idx_toolcall_status_heartbeat`/`idx_events_ts`；SQLite 连接启用 `wal_autocheckpoint=1000`/`journal_size_limit=64MiB`；新增 `platform/events/retention.py`（默认 0 永久，opt-in 时先 gzip JSONL 归档再分批删除过期 events/终态 tool_calls，data-job worker 每日调度）；新增 `tests/integration/test_event_perf_o16.py`（批量连续 seq/单次通知/失败回滚与重试/外层事务回滚/50 turn 并发写放大对比/可配 delta 窗口/索引与 WAL/归档清理）及 PG 并发 append 集成用例。验证：`uv run python -m pytest tests/integration/test_event_perf_o16.py tests/integration/test_events.py tests/integration/test_migrator.py tests/integration/test_schema_reconciliation.py tests/integration/test_pg_migrations.py tests/integration/test_pg_readiness.py tests/integration/test_sse_backpressure.py tests/integration/test_backpressure_o15.py tests/integration/test_team_progress_o14.py -q` 全部通过（PG 容器用例无 Docker 时跳过）；`ruff check src tests`、`mypy src`、`tools/extract_ddl.py --check`、`tools/reconcile_schema.py --check`、`tools/generate_pg_migrations.py --check`、`tools/check_doc_claims.py`、`contracts.check`、`scripts/smoke_startup.py` 均通过。
- 2026-12-23：完成 `O-17`：新增 `ToolEnablement` 每 turn 一次批量查询 tools 全局开关与 agent `tool_settings`，`tool_runtime`/engine 工具预检/子智能体 gate 全部走内存快照（24 个内置工具场景逐工具 46 次查询降为 4 次，工具×设置行扩到 144 行仍为 4 次；热路径不再调用逐工具 `effective_enabled`）；`ensure_builtin_tools` 从 `list_tools`/`get_tool`/`agent_bindings`/`set_agent_bindings` 移除，改为 API lifespan 启动、`poly migrate` 与 `_migrate_and_seed` 执行（bundle 导入导出保留显式 bootstrap）；outbox 全量 `_reconcile_missing_replies` 增加可配节流 `outbox_reconcile_interval_seconds=30`（0=每 tick，直接调用 `dispatch_once` 保持原语义，worker tick 按间隔执行）；delegation 列表与团队 `latestDelegations` 批量查一次 agent 名（25 条 delegation 仅 1 次 agents 查询）。新增 `tests/integration/test_hot_path_o17.py`。验证：`uv run python -m pytest tests/integration/test_hot_path_o17.py tests/integration/test_tool_registry.py tests/integration/test_delegations.py tests/integration/test_outbox_reconcile.py tests/integration/test_tool_execution_o13.py ... -q` 通过；`ruff check src tests`、`mypy src` 通过。
- 2026-12-23：完成 `O-18`：新增 `workers/shutdown.py` 统一优雅停机（`shutdown_grace_seconds=4`/`shutdown_join_timeout_seconds=4` 可配）：先 `stop.set()` 停止 claim，宽限期内 join 正在执行的 turn/loop；超时后按本进程 `worker_loop.active_turn_ids()` 将活跃 turn 置 `cancel_requested`（带 `turn.cancel_requested` reason 事件）并取消其异步工具，再在有界 join 超时内收尾；随后关闭 `tool-inline` 与 `async-tool-supervisor` 线程池、按本进程 `executor_id` 强杀已跟踪的异步子进程（`async_control.kill_child_pid`），未完成调用的 lease 保留给重启恢复；`service.shutdown` 结构化日志 + 审计记录（reason/waited/joined/alive/cancelledTurns/killedChildren/executorsClosed）；API lifespan finally 与 `poly worker` 的 SIGINT/SIGTERM 均走统一停机流程，CLI 打印停机原因；新增 `tests/integration/test_shutdown_o18.py`（宽限期自然完成、超时取消并取消异步工具、关闭 executor/杀子进程与重启恢复、CLI SIGTERM 处理、卡住 turn 的有界等待）。验证：`uv run python -m pytest tests/integration/test_shutdown_o18.py tests/integration/test_worker_loops.py tests/integration/test_audit.py tests/integration/test_dr_governance.py tests/integration/test_backpressure_o15.py -q` 通过；`ruff check src tests`、`mypy src`、`scripts/smoke_startup.py` 通过。
- 2026-12-23：完成 `O-19`：抽统一决策客户端 `_decision_remote_scores`（Base URL 以 `/decisions` 结尾直接 POST `{model,query,items}` 并解析 `scores`/`results`/`decisions` 载荷，其余走 OpenAI 兼容 `/chat/completions`），`decision_scores`/`test_service` 不再两套契约；远端失败或无效响应降级本地词面分但显式返回 `degraded=true`/`degradedReason`（`/decision/score` 响应字段、trace span `model.decision` 属性与 `model.decision_degraded` 日志），`test_service` 探测返回 `ok=false` + 降级原因；目录项新增 `supported`/`unsupportedReason`：语音 `browser`/`edge`/`tencent_cloud`、搜索 `deepseek`/`moonshot`/`yuanbao`、生成 `alibaba_model_studio`/`minimax` 标 `supported=false`（状态 `unsupported`、强制 `enabled=false`、`resolve_service`/搜索/语音/生成运行时显式 `CLOUD_PROVIDER_UNSUPPORTED`，配置保存/设为默认拒绝 `service_unsupported`）；web_search 未配置降级带 `degradedReason`，搜索仅已适配 Tavily/Brave/Google 与自定义 searchPath；前端 `ServiceCard`/语音卡片显示「暂不支持」与原因、隐藏开关/配置/设为当前，生成路由选项过滤 unsupported，`wire.ts` 同步类型；新增 `tests/api/test_model_honesty_o19.py` 与 Vitest `AdminModelFamilyPanels.test.tsx`；更新 docs/04/28/29/30。验证：`uv run python -m pytest tests/api/test_model_honesty_o19.py tests/api/test_model_services.py tests/api/test_model_runtime.py tests/integration/test_model_routing_pricing.py -q` 通过；`ruff`/`mypy`/`pnpm --dir web typecheck`/Vitest 通过。
- 2026-12-23：完成 `O-20`：`0111_attachment_image_meta.sql` 为 `attachments` 增加 `width`/`height`/`resized`/`display_storage_key`/`display_mime`/`display_size`（+PG twin）；上传图片经 Pillow 校验真实格式与声明 MIME（伪造/不匹配 415 `ATTACHMENT_UNSUPPORTED_TYPE`）、像素上限 40M（超限 413 `ATTACHMENT_TOO_LARGE`），长边 >2048 生成 LANCZOS 展示图存入 CAS（原图 sha256/artifact 不变），上传/元数据/消息 blocks 返回 `width/height/resized/displayUrl/displayMime/displaySize`，`GET /attachments/{id}?display=1` 返回展示图、默认仍返回原图；新增 `vision_images`/`context.message_history(vision_max_images, vision_max_image_bytes)` 按模型 `supports_vision`、`max_images`、`max_image_bytes` 选展示图（超限/超字节给出文本说明），`ChatMessage` 增加 `VisionImage`、OpenAI 兼容 wire 输出 `text + image_url(data:...)` 多模态 content parts，checkpoint 持久化图片，token 估算计入图片；前端 `MessageList` 图片附件仅渲染 `displayUrl` 缩略图并链接原图下载，OpenAPI/TS/contracts 同步 Attachment 字段；新增 `tests/integration/test_attachment_o20.py`（4K 展示图/原图可下载、小图不变、伪造 MIME/解压炸弹、vision 限额选图与 OpenAI wire）与 Vitest `MessageList.attachments.test.tsx`；Pillow 加入依赖；docs/04/28/30/44 同步。验证：`uv run --no-sync python -m pytest tests/integration/test_attachment_o20.py tests/integration/test_conversation_interaction.py tests/integration/test_context_compaction.py tests/unit/test_gateway.py -q` 通过；`ruff`/`mypy`/contracts/Vitest/typecheck 通过。
- 2026-12-23：完成 `O-21`：补齐可观测指标与告警：新增 `poly_lease_lost_total{scope}`/`poly_lease_renew_failures_total{scope}`（lease 心跳/断言与 JobRuntime 心跳/过期回收）、`poly_duplicate_claim_total{scope}`（turn/job/delegation/intake）、`poly_recovery_total{scope}`（run/turn/async_tool/delegation/job/team_run）、`poly_tool_timeouts_total{tool}`/`poly_tool_cancellations_total{tool}`、`poly_team_fallback_total{reason}`/`poly_planner_duration_seconds{planner}`/`poly_subagent_runs_total{result}`、`poly_outbox_deliveries_total{result}`（sent/retried/dead/redelivered）、`poly_intake_events_total{result}`（processed/filtered/retried/dead）、`poly_jobs_dead_total{queue}`、`poly_http_requests_total{result}`/`poly_rate_limited_total{reason}`（API 中间件、QUEUE_FULL、登录锁定）；SLO 评估新增 per-queue `queues`（turns/outbox/assignments/`jobs:<queue>` 的 depth/oldest/age p95）、job health、lease stability、429 ratio 报告项与 Prometheus gauge（`poly_queue_depth`/`poly_queue_oldest_age_seconds`/`poly_queue_age_p95_seconds{queue}`），新增告警 `PolyLeaseLostDetected`/`PolyQueueAgeP95High`/`PolyJobDeadGrowth`/`PolyRateLimitRatioHigh` 并同步 `docs/observability/{alerts.yml,slo.json}` 与 docs/57 排查步骤；新增 `tests/integration/test_observability_o21.py`（/metrics 暴露、队列/SLO/告警与 runtime 钩子）；docs/59/54 更新。验证：`uv run --no-sync python -m pytest tests/integration/test_observability_o21.py tests/integration/test_observability.py tests/integration/test_slo_observability.py tests/chaos/test_slo_chaos.py -q` 通过；`ruff`/`mypy` 通过。
- 2026-12-23：完成 `O-22`：新增 `tests/integration/test_realism_o22.py`：真实多进程（独立 OS 子进程）SQLite 并发 claim 验证同 thread 严格串行且无重复领取；跨进程租约过期/接管 fencing（旧 token heartbeat/assert_owned 均失败，新进程持有）；双 outbox worker 进程并发 dispatch 12 条消息无重复投递（attempts 全为 1）；慢工具与慢内联子智能体超过 lease TTL 时后台心跳持续续租（heartbeat 全部成功、turn 完成且 lease 清空）；慢 ticket assignment 心跳避免 watchdog 误回收；既有 O-05/O-08/O-09 测试继续覆盖子智能体预算/取消、跨进程 async cancel/孤儿回收、intake 毒 trigger/outbox 租约 CAS；PG 集成测试支持 `POLY_TEST_PG_DSN` 并新增 CI `postgres` job（postgres:16-alpine service + psycopg，运行 `test_pg_integration.py`，成为发布门禁）；TeamPanel Vitest 断言真实 run payload（memberIds/budget）与提交后抽屉关闭的新状态；同步 docs/59/54。验证：`uv run --no-sync python -m pytest tests/integration/test_realism_o22.py tests/integration/test_pg_integration.py -q`（PG 无 Docker/DSN 时跳过）、`pnpm --dir web test`/`typecheck`、`ruff`/`mypy` 通过。
- 2026-12-23：完成 `O-23`：核对并收口连接器能力：GitHub（OAuth2+PKCE，`user.get/repo.get/issue.list`）、飞书（OAuth2+PKCE，`user.info/message.send`）、IMAP（`folders/fetch_latest`）、Webhook（`webhook.send` HMAC/SSRF）、自定义 MCP（`tools/list` + call）均有真实探测与工具执行（远端 `remote_probe` 失败不置 active；Webhook/MCP 本地校验 `remoteChecked=false`）；目录仅列出已支持类型且带 `executionSupported/executionReady/toolExecutionSupported/credentialOnly/executionReason/probeMode`；新增回归 `tests/integration/test_connector_o23.py` 验证内置目录全部可执行、注入缺适配器旧类型时标 `credentialOnly=true/executionSupported=false`、probe 只返回“仅保存凭证”不声称已连接、discover 显式 `execution_not_supported`；更新 docs/04/28/30/54 中过时的“仅凭证/OAuth 未接入”表述。验证：`uv run --no-sync python -m pytest tests/integration/test_connector_o23.py tests/e2e/test_connectors.py tests/e2e/test_connectors_oauth.py tests/integration/test_mcp_tools.py -q` 通过；`ruff`/`mypy`/`check_doc_claims` 通过。
- 2026-12-23：完成 `O-24`：主动关怀新增可选模型生成（设置 `modelEnabled`、消息生成上下文与 `generation_source`/`generation_model` 来源记录，迁移 `0112_proactive_generation.sql`+PG twin）；模型未配置/失败/输出未通过安全过滤（自伤、医疗诊断、提示注入、密钥探探、外链、HTML、长度/行数）时回退确定性模板；新增情绪误判保护（否定词不触发、负面日记后用户表示“没事/好多了”抑制关怀）与频率保护（发送间隔 + 24 小时最多 4 条）；本地技能市场移除静态 `downloads`/`trending` 并返回 `statsSource=none`，仅推荐/上新分类、卡片不显示伪下载数；真实 SkillHub 返回 `statsSource=hub` 与远端统计及飙升/下载分类；前端新增模型生成开关、来源标签与本地目录说明；新增 `tests/integration/test_proactive.py` 生成/过滤/误判/频率用例、本地与 Hub 市场统计回归及 `web/src/routes/personalization/MarketHonesty.test.tsx`。验证：pytest 定向套件、ruff、mypy、schema/contracts/doc-claims 检查与前端 tsc/vitest/build 通过。
- 2026-12-23：完成 `O-25`：配置面显式支持标记与收口：`/admin/app` 的 Langfuse、验证码、通行密钥、HTTPS 自动证书、在线更新均返回 `supported:false` + `effective:false` + `reason/note`；`PUT /admin/app/observability|captcha|passkeys` 改为返回 `VALIDATION_FAILED`（`details.supported=false/reason`）不再保存“永远不生效”配置；`POST /admin/app/https/check` 标注 `supported=false/localCheckSupported=true`；安全设置 `skillScan` 标注 `supported=false` 且无执行路径；前端按 `supported` 动态过滤应用设置/安全防护标签，隐藏未接入入口并保留环境变量/备份/应用配置与真实安全能力；新增 `web/src/routes/admin/AdminSupport.test.tsx`、更新 `tests/integration/test_app_settings.py`、`test_security_settings.py` 与 admin-config e2e/文档。验证：pytest 定向套件、ruff、mypy、contracts/schema 检查与前端 tsc/vitest 通过。
- 2026-12-23：完成 `O-26`：`workers/turn_worker.py` fake runner 从生产包删除并迁至 `tests/support/fake_turn_runner.py`（仅测试导入，生产恢复路径只用真实 engine）；`demo.sleep` 在非 dev/demo 环境下从 `list_tools/get_tool/agent_bindings/set_agent_bindings` 与同步执行入口全部拒绝/隐藏（显式 `POLY_ENABLE_DEMO_TOOLS=1` 或 dev/test 才可用）；`/__kit` 在服务端 `spa_fallback` 非 dev 返回 404，前端生产构建路由渲染 404，Playwright kit 用例改用独立 Vite dev server 并对 production preview 断言 404；新增 `tests/integration/test_o26_hygiene.py` 与 `/__kit` 门禁回归，更新 docs/02/33。验证：pytest 定向套件、ruff、mypy 与前端 tsc/vitest/build 通过。
- 2026-12-23：完成 `O-27`：记忆召回在大表（>500 候选）先用有界 `SELECT 1 LIMIT 501` 替代全量 `count(*)`，SQLite 上懒创建派生 `memory_atoms_fts`（FTS5 trigram + INSERT/UPDATE/DELETE 触发器同步，首次重建、后续查询 <ms），不可用时回退有界 LIKE；100k 原子 recall p95 实测约 5ms（预算 250ms，回归 `tests/integration/test_retrieval_o27.py`）；记忆检索新增可选远程 rerank（`/memories/search?rerank`，失败保留原顺序并返回 `rerank.applied=false/fallback`），能力信息暴露 rerank/预算；知识查询 embedding 增加 128 条 TTL 缓存（key 含维度/服务地址，避免模型切换串缓存）；记忆抽取失败/GUI 队列新增 Prometheus 计数 `poly_memory_extraction_failures_total{reason}`、 gauge `poly_memory_extraction_jobs{status}`/`poly_memory_extraction_oldest_failed_seconds` 并进入 SLO 报告；更新契约/OpenAPI 与 docs/29/57/54。验证：pytest 定向套件、ruff、mypy、contracts/schema 检查通过。
- 2026-12-23：完成 `O-28`：`tools/check_doc_claims.py` 扩展为 N-01..N-09 全量探针（端点/实现/前端/文档证据），新增 `check_retry_after_alignment` 校验 docs/29 与代码一致（login 423 / global rate-limit 429 / queue 429 才有 `Retry-After`，普通 409 无；不再宣称 `idempotency_keys` 表/通用幂等已落）；修正 docs/44 过时表头、验收勾选与 N-09 描述；另补齐 N-07（解析并发 BoundedSemaphore(2) + 内存预算 failed(RESOURCE)）与 N-05（tool/skill-labels LabelMap 端点 + 前端双语标签树统一）；docs/29 幂等/Retry-After 对齐实际实现；新增 docs/59 优化卡勾选↔完成日志一致性门禁；新增/更新 `tests/unit/test_doc_claims.py` 覆盖探针、对齐与日志门禁。验证：`tools/check_doc_claims.py`、`tests/unit/test_doc_claims.py`、contracts/check、ruff/mypy 通过。
- 2026-12-23：完成 `O-14`：新增事件契约 `team.plan`、`delegation.delta/tool/progress/summary`、`subagent.round/tool`（契约事件 61→68，重新生成 schema/Python/TS）；团队成员子线程的文本 delta 经 `domains/orchestration/bridge.py` 聚合 relay 到房间 `delegation.delta`，工具调用 relay 为 `delegation.tool`，派发/终态发 `delegation.progress`，结束时发 `delegation.summary`（含 status/result/artifacts），room SSE 按线程订阅可直接回放；内联子智能体新增 `subagent.round`/`subagent.tool` 事件且不写入父 `message.delta`。团队 API `GET /teams` 增加 `latestRun`（planner/fallbackReason/plan/budget）与 `latestDelegations`（任务状态/结果/产物）；前端 `TeamPanel` 接入 supervisor 模式与预算/任务数输入、展示 planner/fallbackReason/任务 DAG 依赖/状态/结果/产物，`wire.ts` 与 endpoints 类型同步；新增 `tests/integration/test_team_progress_o14.py` 并更新 TeamPanel Vitest。
- 2026-12-23：完成 `O-13`：拆分 `tool_loop` 为 prepare/invoke/record 三阶段，内联工具统一提交有界线程池（`MAX_TOOL_WORKERS=8`）按 `ToolSpec.timeout_seconds` 超时（取消/超时记录 `tool.failed code=tool.timeout` 与 ledger `timeout`，不再阻塞事件循环）；同一模型轮先统一策略/审批预检，连续纯只读工具（fs.read/list/glob/grep、time.now、web.fetch）用 `asyncio.gather` 并行执行并按原顺序回填 tool 消息，写/审批/状态型/MCP/插件保持串行；新增连续同参重复调用护栏（`max_duplicate_tool_calls` 默认 3，命中 `tool_duplicate_call` 并关闭本轮后续工具），`async.result` 豁免；新增 `migrations/0109_tool_ledger.sql`（+PG twin）`tool_ledger` intent/result 账本，`batch_in_flight` 恢复时全部终态则从账本重建 tool 消息且不重放副作用、存在 intent 则安全失败；子智能体内联工具也经有界池超时并统一大输出 offload。新增 `tests/integration/test_tool_execution_o13.py`（超时非阻塞、只读并行顺序、重复调用终止、账本恢复/安全失败、取消放弃）。
- 2026-12-23：完成 `O-08b`：`start_async_call` 不再直接提交 supervisor 线程，而是以 `tool_call_id` 为幂等键入队 `jobs(tool.call)`，由 `async_tools._run_tool_job`（`register_tool_handler`）在 JobRuntime 下驱动子进程并续租/取消/重试/死信/重放；保留 per-process/tenant/turn 配额、`async.result`、跨进程取消、孤儿 PID 强杀与原子 `_finalize`；`cancel_async` 同步取消 `tool.call` job，孤儿恢复将对应 job 置 dead 便于显式 replay。真实长任务接入 `web.fetch`、`fs.grep`（`execution=async` + 超时）；`demo.sleep` 改为 dev/test 或显式 `POLY_ENABLE_DEMO_TOOLS=1` 才可用（默认工具目录/执行入口均拒绝）。新增 `tests/integration/test_async_job_queue.py`（队列入队/幂等键、重试→死信→replay、真实长任务、demo 开关）。
- 2026-12-23：完成 `O-10b`：新增 `workers/loop_jobs.py`，把 tickets/delegations/intake/scheduler/outbox/channels/memory/proactive/backup 全部迁为 JobRuntime 周期 queue handler（`ticket.tick` 等），`run_*_loop` 仅保留通用 runner 调用，删除各模块手写轮询与 worker_lease 抢锁；`data_jobs_loop` 复用统一 `run_jobs_loop` 核心队列并保留每日审计保留 tick；knowledge `knowledge.embed` 以统一 JobRuntime 为唯一执行入口（`handle_embedding_job`，单并发/重试/死信走 JobRuntime），`knowledge_embedding_jobs` 改为镜像，移除 legacy `claim_next`/`process_pending`；新增 `contracts/worker_loop_whitelist.json` 与 `tools/check_worker_loops.py` 门禁（仅 turns/presence 白名单）并接入 `scripts/check.py`。新增 `tests/integration/test_loop_job_migration.py`、`tests/unit/test_worker_loop_whitelist.py`，更新 knowledge 队列测试。
- 2026-12-23：完成 `O-11`（安全默认值与文档一致性）：`POLY_ENV` 未显式设置时按生产校验（`is_dev_env()` 默认 false、`Settings.env` 默认 production、`validate_runtime_settings` 缺失默认 production），显式 `dev/test` 才允许弱密钥/FakeModel，补 `.env.example`、conftest 显式 `POLY_ENV=test` 与工具/演示脚本显式环境；`LOGIN_LOCKED` 设置 `AppError.retry_after`，`api/app.py` 异常处理输出 `Retry-After` 响应头并补测试；复核 `docs/44`/`docs/38`/`docs/04`/`docs/11`/`docs/28`，将未实现的 N-03 附件预缩、N-05 labels、N-08 WS 帧限流改为未落/planned 标注，新增 `tools/check_doc_claims.py`（+ `scripts/check.py` 的 doc-claims 门禁与单元测试）拦截“文档已闭环但代码缺失/能力仍 planned”；应用环境变量 UI 文案改为仅授权插件继承全局变量、不注入 MCP/工作区 `.env` 并重建前端 dist。
- 2026-12-23：完成 `O-10`（运行时硬化 + 去重 handler）：`JobRuntime.enqueue` 对 terminal（done/dead/cancelled）idempotency key 重新打开为 pending 新尝试而非返回旧终态；`fail` 退避加 jitter；`_reconcile_locked` 首次过期立即接管、重复崩溃按 attempts 指数退避+jitter；`claim` 改为按 due queue 分别选取最佳候选并跳过已饱和队列（消除 200 行窗口导致的跨队列饥饿）；`_start_heartbeat` 支持 PostgreSQL DSN（独立 `PostgresConnection`）并对瞬时 DB 错误重试而非静默停止；移除 `jobs_loop` 中重复包装的 `memory.extract`/`outbox.reply` handler；`knowledge.embed` handler 以统一 job lease 为唯一执行权威，允许恢复 stale legacy running 行并按统一 attempts 同步。新增 `tests/integration/test_jobs_runtime_o10.py`（终态 key 重开、重复租约过期退避、饱和队列公平、knowledge stale running 恢复）；更新 `test_jobs_runtime.py` handler 断言。剩余 loop 迁移与 knowledge 单一路径登记为 `O-10b`。
- 2026-12-23：完成 `O-09`：Ticket `run_assignment` 增加独立连接心跳线程（默认 15s，检测 assignment 已结束自动退出）并拆分 `_run_assignment_body`；`watchdog_scan` 回收前检查最新 turn 状态（queued/running/waiting_approval/cancel_requested 不回收）；Outbox 默认 event_id 改为确定性 sha256（跨进程稳定），`OutboxItem` 增加 `lease_until`，`mark_sent/mark_failed/mark_dead` 按 `status='pending' AND attempts AND next_retry_at` CAS，过期 worker 不可覆盖新租约；`_notify_safe` 按 item 隔离通知/审计异常；新增 `migrations/0108_intake_retry.sql`（+PG twin）为 triggers 增加 `attempts/next_retry_at/last_error`，intake 单触发 CAS 递增 attempts、失败指数退避、达 `MAX_ATTEMPTS` 进入 `disposition=dead`，提供 `replay_dead_triggers` 重放；批次每触发 `renew` leader lease，默认批次降为 10。新增 `tests/integration/test_queue_reliability.py`（心跳续期、活跃 turn 不回收、确定性 event id、outbox 租约 CAS、通知失败隔离、intake 毒 trigger 退避/死信/重放）。
- 2026-12-23：完成 `O-08`（核心韧性修复）：新增 `migrations/0107_async_tool_child_pid.sql`（+PG twin）记录异步工具子进程 PID；`_run_job` 轮询 DB 状态实现跨进程取消（远端取消后 0.25s 内杀进程组且不覆盖终态事件），记 `child_pid`；`async_control.recover_orphaned_async_calls` 同主机按 `child_pid` 强杀孤儿进程，并将行 CAS + `tool.failed` 事件放同一事务；`_finalize` 改为单事务 CAS + artifact + 事件（失败 CAS 不产生孤儿 artifact/事件），大输出写入 workspace `tool_outputs/<thread>/<artifactId>.txt` 且 `artifact.read` 可读；配额计数忽略心跳超过 300s 的 stale running 行；`_db_path` 对 PostgreSQL/内存库明确 fail-fast `SERVICE_UNAVAILABLE/ASYNC_TOOL_UNSUPPORTED`；新增内置只读工具 `async.result`（按 tool_call_id、同会话校验查询异步结果，运行中返回 pollAfterSeconds）并加入 baseline；`async_tool_child` 导入 domain 工具注册以支持无 DB 的 web.fetch 等真实工具。新增 `tests/integration/test_async_tool_reliability.py`（跨进程取消、失败 CAS 无残留、artifact 可读、孤儿 PID 强杀、stale 配额、async.result、PG fail-fast）。
- 2026-12-23：完成 `O-07`：`delegation._child_resource_briefing` 按“父快照 ∩ 子 profile”计算并注入子智能体请求级 system briefing（技能名称/描述/内容摘要、KB 检索依据、按 `memoryScope` 过滤的记忆；越权声明的技能/知识库显式标注“未授权…已忽略”）；briefing 仅拼到当次 `ModelRequest.messages` 首条 system（`_with_system_briefing`），不写入 `subagent_runs.messages_json` 与聊天消息；`delegation_child._child_profile` 统一解析冻结/实时 profile；团队 `start_claimed` 为成员子会话写入 `dispatchBriefing`（团队任务+子任务+角色），engine/approval 在模型请求时以 `_with_system_briefing` 合并（含审批恢复轮），不落聊天历史；成员仍使用各自发布版本的技能/KB/记忆快照。新增 `tests/integration/test_resource_injection.py`（技能/KB/记忆可见性与未授权显式拒绝、跨 owner 记忆隔离、briefing 不落盘、团队派发 briefing 请求级注入）。
- 2026-12-23：完成 `O-06`：delegation 持久化结构化结果 `result={summary,facts,artifacts,citations,openIssues,status}`（`_build_delegation_result`，含子会话 artifacts）；`start_claimed` 将显式依赖的上游结果摘要与 artifactId 注入下游子任务 `【上游任务结果】`；`_maybe_summarize` 改用 `team_runs.task` 标题、supervisor 模式按预算（`maxSynthesisTokens`/`synthesisTimeoutSeconds`）调用 lead 综合并保留确定性 bullet 兜底，终态总结经 `EventStore.append("message.completed") + projection.apply` 写入（SSE 可见）；终态语义：部分成功为 `degraded`、全失败 `failed`、planner fallback 全成功 `degraded`；停止上游以 `reason=stopped_*` 标记且下游级联 `dependency_cancelled`；`maxTotalSeconds` 由 `enforce_run_deadlines` 执行；`reclaim_expired_delegations` 回收租约过期的 running 委派；`claim_pending`/`observe_running` 支持 `tenant_id`/`after_id`，`observe_running` 改为 join 子 turn 仅取终态候选避免活跃行饿死；重试清理子会话/结果复用新上下文。新增 `tests/integration/test_team_collaboration.py`（上游结果/产物注入、停止级联、事件化总结+标题、超时、租约回收、观察公平性、租户过滤与游标）。
- 2026-12-23：完成 `O-05`：`delegation.py` 子智能体循环改 `while True` + `state.rounds < max_rounds`（严格上限）；新增 `subagent_max_tokens`/`subagent_timeout_seconds` 三重预算并在 usage delta 到达时累计（超限/超时抛 `SUBAGENT_BUDGET_EXCEEDED`/`SUBAGENT_TIMEOUT`）；耗尽轮次/空结果不再伪造占位完成，记录 `subagent_runs.status=failed` 并结算 usage（`_settle_child_failure`），取消记录 `cancelled`；每轮 model/tool 后持久化 `subagent_runs`；取消检查提升到每 2 个 delta；审批恢复前校验 `capabilities_hash`（变更则 fail-closed `SUBAGENT_CAPABILITIES_CHANGED`）；子上下文追加父任务压缩摘要与最多 5 个可用 artifact 引用；delegation steps 状态按 `ok` 记 completed/failed。新增 `tests/integration/test_subagent_reliability.py`（轮次上限与用量/消息持久化、token 预算、超时、取消状态与用量、恢复能力哈希校验）。
- 2026-12-23：完成 `O-04`：`worker_loop.claim_next` 改为会话级互斥（同 `thread_id` 存在 `running/cancel_requested/waiting_approval` 时其 queued turn 不被领取，其他会话仍可并发领取；SELECT+UPDATE 双重 NOT EXISTS CAS）；`run_worker_loop` 支持独立 `executor_id`；`start_embedded(concurrency=N)` 与 `poly worker --concurrency N` 支持 1–32 个 turn worker 线程（各自唯一 executor 身份），`Settings.turn_worker_concurrency`（`POLY_TURN_WORKER_CONCURRENCY`）与 `poly serve` 接线；`--once` 按并发数均分上限。新增 `tests/integration/test_thread_serialization.py`（同会话排队/跨会话并发、审批等待阻塞同会话、并发 claim 仅一个赢家、多 worker executor 身份唯一、CLI 参数）。
- 2026-12-23：完成 `O-03`：`recovery.recover_expired` 改为每个 expired run 一个事务（run CAS + turn 状态迁移 + 终态事件一次提交，故障注入可整体回滚重试）；新增 orphan turn 扫描（`claim_next` 后崩溃无 run、run 终态而 turn 仍活跃、有检查点可续跑），`fail_turn`/`_cleanup_streaming_messages`/`_clear_checkpoints` 支持 `commit=False` 复用外层事务；`worker_loop.run_worker_loop` 启动恢复后每 25s（可配 `sweep_seconds`）周期 sweep，连接重建时重置。新增 `tests/integration/test_orphan_recovery.py`（事务回滚原子性、无 run 孤儿失败、终态 run 对账、检查点孤儿回队、周期 sweep）。
- 2026-12-23：完成 `O-01` + `O-02`：新增 `migrations/0106_run_lease_token.sql`（+PG twin）为 `runs` 增加 `lease_token`；`platform/queue/lease.py` 增加唯一 `executor_id`、per-claim token、严格 `claim/heartbeat/release/assert_owned`（过期/他主租约不可续、不可写）与后台租约心跳监视线程（独立短连接，覆盖同步阻塞调用）；`worker_loop.process_one` 使用进程唯一 executor 身份并识别 `LeaseLost` 不误伤 turn；`engine`/`approval`/`stream_runner`/`turn_checkpoint`/`turn_finalize`/`delegation` 全链路透传 `lease_token` 并在 checkpoint/工具/流/结束写入前校验；审批恢复重新 claim+心跳+fencing；子智能体暂停释放带 token 并停止心跳；`recovery`/`fail_turn`/`_finish` 清理 `lease_token`。新增 `tests/integration/test_run_lease.py`（executor 身份、活租约不可抢占、token fencing、后台心跳跨阻塞工作、engine 阻塞轮超过 lease TTL 仍完成）。迁移/契约/相关集成与 e2e 测试见门禁记录。
