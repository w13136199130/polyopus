# 60 · PostgreSQL 迁移、多实例与可回滚切换方案

> 状态：**已落地并持续回填（2026-12-29 更新）**。单机 SQLite ↔ PostgreSQL（含文件 Local ↔ S3/MinIO）的正向完整热迁移、写屏障/outbox 追平、引用校验、回滚（R2）、进度 UI、真实 PG/MinIO 验收与合并前门禁均已实现；多实例规模化部署（主从、生产压测、实例注册/共享配置）仍按 §12.8 分阶段推进。实现细节与剩余边界见 §14，不得把本文规划项当作全部已实现。
>
> 适用范围：PolyOpus 从 SQLite 单机迁移到 PostgreSQL（单实例 / 主从高可用 / 多实例），以及迁移失败或上线后回滚到 SQLite + 默认本地文件目录。

---

## 0. 结论与需求对照

### 0.1 核心结论

1. **PostgreSQL 支持两种形态**：单实例（小团队、开发、无 HA 要求）和主从高可用（生产推荐；主库承接写入，从库用于容灾/只读扩展）。多实例应用必须使用共享 PostgreSQL、共享对象存储和共享协调机制。
2. **迁移默认不做应用层双写**：采用“后台快照/增量同步 + 秒级写屏障 + 最终校验 + 原子提交 + 蓝绿切流量”。需要绝对零写暂停或任意时刻秒切时，才引入持续 CDC/outbox/双写，作为独立阶段评估。
3. **文件不进 PostgreSQL**：workspace、上传附件、artifact、知识库原文、导出文件、插件资产进入 S3/MinIO；数据库只保存稳定对象 key、大小、校验和和元数据。单机阶段可以暂时保留本地文件目录，但不能据此宣称支持多实例。
4. **回滚分三级**：提交前直接中止；提交后未产生新写入时直接切回；已产生新写入时必须执行反向迁移（PG → SQLite、S3 → 本地默认目录），并接受反向同步屏障期间的写暂停。禁止在 PG 已有新写入后静默切回旧 SQLite。
5. **流量切换**：数据库引擎迁移采用蓝绿切换，在 L7/Service 层一次性切后端，不依赖 DNS TTL；后续普通版本更新采用滚动/蓝绿发布 + expand-contract schema 兼容，不把读写流量跨 SQLite/PG 双库拆分。
6. **“切完所有功能正常”必须有门禁**：读影子对比、全模块 smoke/E2E、worker 与 SSE、文件引用校验、管理端与备份恢复、性能与浸泡测试全部通过，才允许切生产。

### 0.2 需求对照

| 需求 | 设计章节 | 验收标准 |
|---|---|---|
| 1. PostgreSQL 数据可用；支持单实例或主从多实例 | §2、§4.2、§8 | 单实例/主从均通过迁移演练；主从切换、连接重试、备份恢复验证通过 |
| 2. 文件、会话、知识库等数据不丢失 | §2.2、§3、§5、§9 | 已确认写入不丢；DB/文件/派生索引校验通过；会话在相同密钥下保持可用 |
| 3. 一致性、业务正常 | §3、§6、§9 | 行数/哈希/FK/sequence/文件引用一致；切换后全模块 smoke 与核心 E2E 通过 |
| 4. 切换和后续版本更新的流量划分 | §4 | 迁移切换 L7 蓝绿；后续版本滚动/蓝绿；长连接 drain；无跨库写分流 |
| 5. 切换后所有功能项正常 | §6、§9 | 功能矩阵全部通过；无阻断级缺陷；性能和错误率满足阈值 |
| 6. 输出技术文档和实现步骤 | 本文档 §1–§10 | 设计、状态机、提交协议、进度 UI、实施阶段、测试矩阵齐全 |
| 7. 可回滚到 SQLite + 默认文件位置，回滚后业务可用 | §5 | R0/R1/R2 三级回滚演练通过；反向迁移后数据、文件、会话、全功能 smoke 通过 |

---

## 1. 现状与差距

### 1.1 已具备基础

- `platform/db/connection.py`：SQLite/PostgreSQL 连接抽象与运行时目标解析。
- `platform/db/dialect.py`：SQLite-authored SQL 到 PostgreSQL 的常用方言翻译。
- `migrator`：SQLite `.sql` 作者源 + 生成式 PostgreSQL twin 迁移。
- `platform/db/tx.py`：SQLite 进程内写串行化 + `BEGIN IMMEDIATE`；PostgreSQL 使用普通事务。
- `platform/db/dual_run.py` / `tools/pg_dual_run.py`：`migrate-pg`、`sync`、`compare`、`shadow`、`verify`、`rollback` 等离线/双跑工具。
- `platform/db/worker_lease.py`、`platform/queue/lease.py`、`platform/jobs/runtime.py`：SQLite 事务 CAS / PostgreSQL `FOR UPDATE SKIP LOCKED` 租约基础。
- 备份、恢复演练、离线加密备份和对象存储备份已有基础。

### 1.2 当前明确限制

| 缺口 | 现状 | 影响 |
|---|---|---|
| 运行时热切换 | `docs/21` 明确不做热切换；`dual_run` 是离线/半离线工具 | 不能在线切生产 |
| 增量捕获与删除传播 | `sync_to_target` 只做 upsert，不传播 delete | 不能用于持续同步 |
| 写屏障与 fencing | 无统一维护 gate、无 SQLite 排他冻结、无 worker pause | 可能出现双写/漏写 |
| 文件存储抽象 | 业务仍可能直接使用本地路径/目录 | 多实例无法共享；回滚路径映射困难 |
| 多实例运行前提 | 默认单进程；EventBus 进程内；SSE 不能跨实例扇出；worker 需租约与幂等 | 直接扩副本会重复执行/丢事件 |
| PG 运行时完整验证 | PG 集成测试在部分环境 skipped；完整运行时切流尚未交付 | 不能给出“PG 抗 X 并发”的实测承诺 |
| 反向迁移 | 无 PG → SQLite 数据/文件反向同步工具 | 切后产生新写入时无法无损回滚 |
| 进度与用户提示 | 无持久化迁移 job/step/table 进度与全局维护提示 | 用户不知道切换状态；管理员无法审计 |
| schema/版本兼容约束 | 迁移期间未形式化冻结规则 | 切后旧版本回滚可能读不了新 schema |

### 1.3 迁移能力必须遵守的架构前提

**推荐把“切换能力”做成一个同时支持两种驱动和两种存储的兼容版本**，而不是在旧版本上临时打补丁：

- 同一应用版本可通过配置选择 `sqlite | postgresql`；
- 同一应用版本可通过配置选择 `local | s3` 文件存储适配器；
- 所有 schema 变更继续以 SQLite 为作者源并生成 PG twin；
- 文件引用统一使用**存储 key**，本地适配器解析为默认目录路径，S3 适配器解析为对象 key；
- 这样“回滚”可以回到 **SQLite + 本地目录 + 当前应用版本**，而不是强行降级应用二进制。

---

## 2. 目标架构

### 2.1 部署模式

| 模式 | 形态 | 适用 | HA / 扩展 |
|---|---|---|---|
| M0 | 单机 `poly serve` + SQLite + 本地文件 | 开发、个人、当前回滚目标 | 单点；T0 容量 |
| M1 | 单机应用 + PostgreSQL 单实例（可 + 本地或 S3） | 小团队、先验证 PG 运行时 | DB 单点；可加备份 |
| M2 | 单机应用 + PostgreSQL 主从（+ 备份） | 单机应用但要求 DB 高可用 | DB 可故障切换；应用仍单点 |
| M3 | API×N + worker×N + scheduler leader + PostgreSQL 主从（可选只读副本）+ PgBouncer + S3/MinIO + Redis | 多实例生产、T2 | 应用和 DB 可扩展；需要租约/幂等/共享存储 |

```text
用户 / API 客户端 / Webhook
            │
            ▼
   L7 Load Balancer / Ingress
   ├──────────────┬──────────────┐
   ▼              ▼              ▼
 API-1          API-2          API-N          （无状态）
   │              │              │
   ├──────────────┼──────────────┼─────► PgBouncer ─► PostgreSQL Primary
   │              │              │                      │ streaming replication
   │              │              │                      ▼
   │              │              │                 PostgreSQL Standby
   │              │              │                 （只读副本可选）
   │              │              │
   ├──────────────┼──────────────┼─────► S3 / MinIO（文件唯一事实来源）
   │              │              │
   └──────────────┴──────────────┴─────► Redis（SSE 扇出 / 缓存 / 限流 / 锁，可选）
            │
            ▼
 Worker-1..N ── 通过 PostgreSQL 租约/任务队列领取任务
 Scheduler ──── leader lease，单实例调度
```

**单实例与主从的边界：**

- 单实例 PG：无自动 failover，必须依赖定期备份和恢复演练；适合开发/低风险小团队。
- 主从 PG：生产推荐；主库承接所有写入，从库异步/同步复制；应用通过 VIP/托管端点连接主库；failover 由 Patroni/云托管/编排系统负责。
- 只读副本：只有经过审计的只读查询才允许路由到副本；写后立即读、会话校验、权限实时变更等路径仍走主库，避免复制延迟导致业务错乱。
- 迁移写入目标永远是**主库**；切流量前确认从库已追平并处于健康状态。

### 2.2 数据归属

| 数据 | 目标位置 | 说明 |
|---|---|---|
| 用户、会话、权限、消息、事件、任务、用量、审计 | PostgreSQL | 事务数据，多实例共享 |
| 专家、模型配置、通道、连接器、知识库元数据 | PostgreSQL | 多实例共享 |
| 知识库切片/embedding/向量 | PostgreSQL/pgvector 或共享向量服务 | 若当前为本地文件型索引，必须重建/迁移，不能留本地 |
| workspace 文件、上传附件、artifact、导出 | S3/MinIO | DB 只存 key、size、sha256、content_type |
| 知识库原文、PDF、图片 | S3/MinIO | 与 DB 文档元数据分离 |
| 插件包、插件 UI 资产 | S3/MinIO 或镜像内置 | 多实例版本一致；插件不能直写本地持久目录 |
| 会话草稿、前端本地状态 | 浏览器本地或按需同步 | 不依赖单实例内存 |
| JWT secret、master key、DSN、凭证 | Secret 管理/共享配置 | 新旧栈与所有副本一致；不可明文入库/入对象存储 |
| 临时文件、缩略图缓存 | 实例本地临时目录 | 可重建、可清理 |
| 日志、指标、trace | 集中日志/监控 | 本地日志仅补充 |
| 备份 | PG 备份系统 + 独立备份桶 | SQLite 旧备份不能恢复成 PG 备份 |

### 2.3 多实例前置能力

在启动多个 API/worker 副本前必须完成：

1. **连接池**：PostgreSQL 连接池（应用池或 PgBouncer）；按副本数 × worker 并发 × 后台循环计算连接上限，预留运维连接。
2. **Worker 租约**：任务/定时/通道/连接器/知识任务通过数据库租约或队列领取；同一任务不能多副本同时执行；租约使用数据库时间。
3. **幂等**：写接口和任务处理使用幂等键/唯一约束；租约只能提供 at-least-once。
4. **共享事件扇出**：SSE/WebSocket 跨实例事件用 Redis pub/sub 或共享事件存储；断线重连按 `after_seq` 回放。
5. **共享密钥**：JWT secret、字段加密 master key 所有实例一致；否则旧会话失效、加密字段不可读。
6. **存储抽象**：所有持久文件经过 storage adapter；禁止业务/插件直接拼本地绝对路径。
7. **配置共享**：配置、权限、插件、策略变更版本化并通知各实例失效缓存；禁止只在本地 `config.json` 修改后依赖重启。
8. **缓存/限流一致性**：需要全局语义的缓存、限流、配额、锁走 Redis/DB；实例本地缓存必须带版本失效。
9. **可观测性**：实例 ID、请求 ID、队列 lag、PG 连接/WAL/复制延迟、S3 错误、迁移 job 状态。

---

## 3. 一致性与不丢失模型

### 3.1 不变量

| 编号 | 不变量 |
|---|---|
| I1 | 任何已向客户端返回成功的写入，切换后必须在目标库中存在；被拒绝/未确认的写入不能伪装成功 |
| I2 | 同一时刻只有一个数据库权威源；旧 SQLite 与新 PG 不允许同时接受业务写入 |
| I3 | 切换提交后，PostgreSQL 是数据库唯一事实来源，对象存储是文件唯一事实来源；禁止静默回退 |
| I4 | 切换提交前失败可安全回到旧栈；提交后回滚必须执行反向迁移并再次屏障 |
| I5 | 文件 key 在迁移前后保持稳定；DB 只存 key 和元数据，不存绝对本地路径 |
| I6 | schema 版本在切换期间冻结；所有迁移必须有 SQLite 作者源与 PG twin |
| I7 | 重试/租约失败不能造成重复副作用；非幂等操作不能盲目自动重试 |
| I8 | 外部渠道/webhook/长任务必须有明确失败与重试语义，不能静默丢弃 |

### 3.2 正向迁移状态机

```text
PREFLIGHT
  → SCHEMA_ALIGN
  → PREPARE_CHANGELOG
  → SNAPSHOT
  → BASELINE_COPY
  → CATCHUP（持续）
  → PRE_VERIFY
  → PREPARE_FILES（可并行）
  → BARRIER
  → FINAL_CATCHUP + FINAL_FILE_DELTA
  → FINAL_VERIFY
  → COMMIT_MARKER（PG）
  → CONFIG_COMMIT（原子）
  → TRAFFIC_SWITCH（L7）
  → POST_CHECK
  → COMPLETED
```

任一阶段失败：

- `COMMIT_MARKER` 之前：中止，清理 PG 半成品/对象，移除 SQLite 触发器，业务仍在旧栈，零数据丢失。
- `COMMIT_MARKER` 之后：按回滚 runbook 处理，不允许静默切回。

### 3.3 数据库在线同步

1. **Preflight**：目标 PG 可达、驱动可用、schema twin 同步、磁盘空间、无其他迁移任务、版本冻结、SQLite 备份完成。
2. **Schema 对齐**：在目标 PG 执行到与源相同的迁移版本；不修改业务 SQLite schema（迁移期间冻结）。
3. **变更捕获**：
   - 在 SQLite 安装临时触发器 + `_db_switch_changelog` 表，记录 `seq / table / op / pk / 时间`；
   - 覆盖 insert/update/delete、upsert、级联删除、复合主键；无主键/`WITHOUT ROWID` 表必须在 preflight 支持或拒绝；
   - 迁移结束/中止删除触发器和 changelog；迁移期间监控 WAL/磁盘。
4. **一致性快照**：使用 SQLite online backup / `VACUUM INTO`，不长期持有 live 库读事务。
5. **基线拷贝**：从快照按主键 keyset 分批读取；PostgreSQL 批量 `COPY`/批量 upsert；必要时先加载再建索引/外键；校正 sequence；记录表级进度。
6. **增量追平**：按 seq 顺序回放，update 用 upsert，delete 真正删除；持续记录 `lag`；已应用 changelog 定期清理；支持断点续传。
7. **校验**：表行数、按主键规范化的分块哈希、外键、sequence、关键抽样查询；大表采用分块校验，屏障内只复核尾差和 dirty 块。
8. **反压门禁**：如果写入速率长期高于回放速率、WAL/磁盘超阈值、校验失败或 lag 不下降，禁止进入切换。

### 3.4 文件迁移

1. **存储抽象**：`StorageBackend` 接口（`put/get/delete/list/stat/presign`）；`LocalFSBackend` 映射 `root + key`；`S3Backend` 映射 `bucket + prefix + key`。
2. **统一 key**：`workspace/...`、`uploads/...`、`artifacts/...`、`knowledge/...`、`plugins/...`；DB 存相对 key，旧绝对路径通过确定性映射或一次元数据修正处理。
3. **清单与后台同步**：生成源文件 manifest（key、size、sha256）；后台全量复制到 S3/MinIO；支持断点续传、分片、限速。
4. **变更与删除**：迁移期间存储层记录变更 outbox；目标端使用不可变 key/版本；删除用 tombstone，最终屏障后再处理；避免原地覆盖造成半写对象。
5. **最终增量**：屏障期间停止旧栈文件写入，消费最后一批 outbox/清单差异；不依赖全盘重扫（文件很多时必须提前建立变更记录）。
6. **校验**：源/目标数量与总字节、逐文件 checksum、DB 中所有引用 key 在目标存在且可读、大文件分片完整性、权限/路径规范化。
7. **一致性**：DB 与 S3 无共同事务，业务正常运行时采用 outbox/saga：
   - 上传：临时 key → DB 元数据 → 标记 ready；失败由 GC 清理；
   - 删除：DB 标记删除 → 异步删除对象；失败重试；
   - 定期对账：孤儿对象、悬空 DB 引用。

#### 3.4.1 当前已落地（单机文件迁移闭环）

- 同步引擎：`platform/storage_sync.py` 提供 manifest（key/size/sha256）、增量计划、复制/跳过/删除/墓碑、逐文件校验和进度回调；`verify_sync` 对比两侧 manifest。
- 类别迁移：`domains/storage/migrate.py` 覆盖 `attachments`、`exports`、`plugins`、`workspace` 四类，支持 `local_to_s3` 与 `s3_to_local` 双向迁移、`delete` 删除传播、`dryRun` 预演和校验结果汇总；迁移缓存写入独立 `storage-cache/<backend_id>/<category>`，避免 S3 读取缓存污染反向目标目录。
- 管理入口：`POST /api/v1/admin/storage/migrations` 通过统一 `jobs` 队列（`storage.migrate`）异步执行，`GET /api/v1/admin/storage/migrations[/{job_id}]` 查询进度与结果，`POST .../cancel` 取消；任务 `result_json` 持久化阶段、当前类别/文件进度和最终校验汇总，管理端「存储」页提供方向、类别、删除传播、预演、进度条和结果展示。
- CLI：`tools/storage_migrate.py --direction local-to-s3|s3-to-local [--categories ...] [--delete] [--dry-run] --json-out ...`，用于脚本化演练和回滚。
- 已验证：真实 MinIO 上完成 local→S3→local 四类别往返迁移与 SHA256 校验。
- 变更 outbox（migration 0116）：`storage_file_outbox` 记录附件 CAS、导出文件、插件包和工作区文件的 upsert/delete 事件；附件上传、导出写入、插件发布/卸载、工作区 API 写入/删除/重命名、工具 `fs.write`/`fs.edit` 均写入 outbox。
- 最终写屏障（两阶段）：`migration_barriers` 支持 `pausing` → `open` 两阶段。`pausing` 阶段停止 worker 领取新任务并阻塞 HTTP 写请求，等待账内 `runs/turns/jobs/tool_calls` 排空；排空后 `open` 阶段阻断领域层 attachment/export/plugin/workspace 写入；屏障释放后恢复。`worker_loop`、`jobs_loop`、`loop_jobs` 均检查屏障并暂停新 claim。
- 删除回收区：`storage_trash` 保存被迁移删除传播或 outbox 删除移出的对象（S3 写入桶根 `_storage-trash`，本地写入 `<data_dir>/storage-trash`），管理端 API 支持列表、恢复和永久清理；`storage_sync` 删除路径不再直接物理删除。
- DB 文件引用校验：`domains/storage/references.py` 校验 attachments / data_jobs 导出 / plugins 清单与 UI 入口 / workspace file artifacts 在目标存储中均存在。
- 前向迁移协调器：`domains/storage/coordinator.py` 通过统一 `jobs` 队列（`migration.coordinator`）顺序执行 preflight → 目标库结构 → DB 初始同步 → 文件初始同步 → 开启 pausing 屏障并排空 worker → 激活 open 屏障 → DB 最终增量+对比 → 文件 outbox 追平 → 文件与引用校验 → 写入 commit marker 并原子切换 config.json → 解除屏障；运行记录写入 `migration_runs`，每一步写入 `migration_steps`，管理端「存储」页统一展示步骤进度、消息、取消与回收区操作。
- 两阶段提交与崩溃恢复（migration 0117）：`migration_commit_markers` 记录 `switch_id/epoch/schema_version/source_snapshot/committed_at`；切配置前同时写入源库与目标库 marker。应用/独立 worker 启动时执行 `coordinator.recover_migration_state`：有效 lease 的 barrier 不动（保护多实例）；过期 barrier 无 marker 则判定旧库仍为权威、失败 run 并释放屏障；有 marker 则把 `config.json` 修复到目标库并保持目标权威；过期 jobs 标记 dead。
- 已验证：协调器自动化测试覆盖两阶段屏障、worker 暂停、outbox 追平、引用校验、marker 写入/恢复、config 原子切换与屏障释放；新增真实 PostgreSQL 集成测试（`tests/integration/test_pg_coordinator.py`）使用隔离 PG 数据库完成完整协调器流程并校验目标库 marker；新增双实例集成测试（`tests/integration/test_pg_multi_instance.py`）验证两个 app 实例共享 PostgreSQL 会话/数据、共享对象存储附件与工作区读写，以及两实例均启动 PostgreSQL LISTEN/NOTIFY SSE 桥接；真实 MinIO 往返迁移通过。
- 尚未落地（进入生产级热迁移前仍需补齐）：跨进程文件变更 outbox/双写（当前通过写入路径同步记录 outbox）、分片/限速/断点续传、大文件与权限边界、屏障期间对 SQLite 排他写锁/外部任意进程写入的强制隔离（当前覆盖 HTTP API 与内置 worker 循环，外部脚本直接写 SQLite 不在控制内）、更高并发下的切换压测与主从故障转移演练。

### 3.5 原子提交与崩溃恢复

提交协议必须让“PG 是否已成为权威源”可判定：

| 状态 | PG 提交标记 | `config.json` / 配置 | 启动时动作 |
|---|---|---|---|
| 迁移前/中止 | 无 | SQLite | 使用 SQLite；清理 PG 半成品 |
| 屏障中崩溃 | 无 | SQLite | 回到 SQLite（旧写已冻结）；清理/续跑 |
| 提交后崩溃（配置未落盘） | 有 `switch_id` | SQLite（旧） | 不得回写 SQLite；恢复为 PG 并修复配置，或进入管理员确认 |
| 提交完成 | 有 `switch_id` | PG | 只用 PG；PG 不可用则明确失败，不得回退 SQLite |

约束：

- 提交标记包含 `switch_id`、`epoch`、`schema_version`、`source_snapshot`、`committed_at`。
- `config.json` 用临时文件 + fsync + rename 原子写入；共享部署通过 ConfigMap/Secret/配置中心版本化更新，不能在多个实例间写不一致的本地副本。
- 旧 SQLite 在切换后设为只读/归档；旧 API/worker 必须停止或处于 read-only fencing，不能仅依赖负载均衡摘除。
- 屏障阶段在 SQLite 上获取排他写锁，确认没有其他本地写入者；所有 worker loop 必须支持 pause/drain。

### 3.6 并发与性能约束

- 后台同步任务与切换任务分离；同步任务可运行数小时、可暂停/恢复；切换任务只处理尾差。
- 拷贝/校验在独立线程或进程运行，不阻塞 API event loop；批量大小和速率可配，监控 API p95。
- 进度每批/每 500ms 刷新，不逐行提交；大表总行数允许估算，完成时回填精确值。
- 屏障有超时上限；长流式生成、大文件上传、耗时工具必须有取消/重试策略，不能无限等待。
- 落库前先压测：PostgreSQL 连接数、事件写入、索引、WAL、autovacuum、备份对 IO 的影响。
- 多实例下遵循 `docs/17` 的扩容顺序：worker → API → PG 只读副本/分区归档/向量库，不要先盲目升 DB。

---

## 4. 流量划分与切换

### 4.1 数据库迁移切换（一次性）

采用蓝绿：

1. 旧栈（SQLite + 本地文件）继续服务。
2. 新栈（PG + S3/MinIO + 多实例）以**待命/只读自检**方式部署：
   - 不接用户流量；
   - worker 不开始正式消费；
   - 不执行 seed/清理/通知等副作用；
   - 只做只读连接、文件读取、抽样校验。
3. 切换前可做**读流量影子对比**（不是写分流）：把部分只读请求复制到新栈对照响应，或运行离线对比，提前暴露 PG SQL/排序/权限差异。
4. 写屏障开始：旧栈拒绝写、暂停全部 worker、drain 在途请求；新栈仍不接写。
5. 最终 DB 增量 + 文件增量 + 校验通过 → 提交标记 → 配置原子更新。
6. **在 L7/Service/Ingress 层把后端从旧栈切到新栈**，不使用 DNS 作为切换手段；保留旧栈连接直到 drain 完成。
7. 新栈开放写入/worker；旧栈只读或下线，端口/网络隔离，防止绕过负载均衡直连写入。
8. 长连接（WebSocket/SSE）由前端检测维护状态并重连；HTTP 客户端收到 503/`Retry-After` 后重试；前端根据 `epoch` 重新拉取数据。

**不把写流量按百分比跨 SQLite/PG 拆分**：两套库无法共享事务，按百分比分流会造成双主数据分叉。读流量可在屏障前做影子/只读对照，但权威切换必须一次性完成。

**用户侧提示：**

- 普通用户：顶部横幅 + 禁用写按钮 + 保留草稿/表单输入 + 完成后 Toast；不使用全屏阻塞弹框（除非服务异常/需要重连）。
- 管理员：进度抽屉/页面展示 job、步骤、表、文件进度、校验结果、错误与耗时。
- API 客户端：写接口统一返回 `503` + `Retry-After` + 稳定错误码（如 `db_switch_in_progress`）；幂等请求才允许自动重试。

### 4.2 切换后的多实例流量

- **API**：L7 LB 分发到无状态 API 副本；健康检查包含 DB/Redis/S3 可用性；实例不保存必须跨请求恢复的会话状态。
- **Worker**：不在每个 API 上盲目启动重复调度；通过 PG 队列/租约领取；scheduler 单 leader；channels/connectors 每个连接单实例持有（lease/fencing）。
- **PostgreSQL**：应用写流量统一走主库（可经 PgBouncer）；只读副本仅承接明确允许延迟的查询；写后读、权限/会话校验走主库。
- **主从 failover**：由 Patroni/云托管/编排执行；应用使用稳定接入点并实现连接重试；切流量前确认从库追平；failover 后检查复制与迁移/备份状态。
- **SSE/WebSocket**：Redis pub/sub 或共享事件存储进行跨实例扇出；连接断开从 `after_seq` 回放。
- **文件**：上传/下载走 API 代理或预签名 URL；多实例共享同一 bucket；临时文件不跨请求依赖本地盘。
- **Webhook/渠道**：LB 可任意路由入口；worker 侧按幂等键去重并单实例持有外部连接。

### 4.3 后续版本更新时的流量

数据库迁移完成后，常规版本发布使用另一套策略，不要混淆：

1. **滚动/蓝绿发布**：按副本逐个替换；`maxUnavailable=0` + `maxSurge=1`（或蓝绿一次性切）；设置 readiness/liveness；长连接 drain 后再摘除旧实例。
2. **Schema expand-contract**：
   - 先加新列/新表（向后兼容），旧版本继续可用；
   - 再发布双写/双读或迁移代码；
   - 完成数据回填后切换读取；
   - 最后在确认旧版本全部下线后收紧约束/删除旧列。
   - 禁止在同一发布窗口对旧版本不可读的破坏性 schema 变更。
3. **金丝雀/权重**：按租户/用户/百分比逐步放量；关键功能用 feature flag 控制；监控错误率、p95、队列 lag、DB 锁等待。
4. **Worker 版本**：新 worker 先停止领取/旧 worker drain；任务格式保持新旧兼容；租约和幂等保证重复消费安全。
5. **SSE/WS**：发布前停止接收新流、等待/取消长流、客户端自动重连；发布期间不出现大面积断流。
6. **迁移引擎切换窗口冻结**：数据库引擎迁移进行期间禁止应用版本升级和 schema 变更，避免新栈/旧栈/迁移器版本错位。

---

## 5. 可回滚方案（SQLite + 默认文件目录）

### 5.1 回滚分级

| 级别 | 时点 | 数据动作 | 停机/风险 |
|---|---|---|---|
| R0 | 提交标记前 | 直接中止；旧 SQLite/本地文件未动；清理 PG/对象 | 低；零数据丢失 |
| R1 | 提交后、尚无新业务写入（或仅维护读） | 停止新栈；切回旧栈 SQLite + 本地文件 | 低；需确认无新写入 |
| R2 | 提交后已产生新写入/文件 | 执行反向迁移：PG→SQLite，S3→本地；反向屏障；校验后切回 | 中高；停机时间与数据/文件量成正比 |

### 5.2 回滚必须满足的架构条件

1. 同一应用版本支持 SQLite/PG 和 Local/S3 配置；回滚使用当前应用版本，不依赖降级二进制。
2. 所有 DB schema 变更同时维护 SQLite 迁移和 PG twin，schema 版本可对齐。
3. 所有文件引用使用稳定 key；`LocalFSBackend(root)` 与 `S3Backend(bucket,prefix)` 解析同一 key。
4. JWT secret、master key、配置密钥在切换前后保持不变；否则会话/加密字段需额外迁移。
5. 旧 SQLite 文件与旧本地文件目录在切换后保留为只读快照，直到回滚窗口结束。
6. 本地磁盘容量足够容纳回滚后的 DB/文件；不足则在回滚 preflight 直接拒绝，不得半切。
7. 迁移期间冻结破坏性 schema 变更；常规版本更新遵守 expand-contract，保证回滚版本可读。

### 5.3 R2 反向迁移步骤

**DB 反向：PG → SQLite**

1. 公告并进入反向写屏障：停止新栈写入、暂停全部 worker、drain 在途请求；写请求返回 503/Retry-After。
2. 获取 PG 一致性快照；按表导出当前全部业务表（含迁移期间新增数据）。
3. 在全新 SQLite 文件上按 schema 迁移建立结构（不覆盖旧快照），按依赖顺序批量导入；重建索引、FTS/向量相关表、sequence/autoincrement 状态。
4. 校验：逐表行数、分块哈希、外键、唯一约束、sequence、关键查询；失败则保持 PG 服务，不切回。
5. 保留旧 SQLite 快照与新 SQLite 文件双份，直到验证完成。

**文件反向：S3 → 默认本地目录**

1. 根据 cutover 时 manifest + 运行期文件 outbox/对象清单，确定当前应存在/已删除的对象集合。
2. 将新增/修改对象下载到默认 root 对应 key 路径；校验 size/sha256；保留旧本地快照，不直接销毁。
3. 对切后已删除的对象，移入本地回收区/trash 或按清单处理，避免旧快照残留“复活”已删除文件。
4. 校验 DB 中所有文件引用在本地默认目录存在且可读；磁盘/权限检查。

**切换回 SQLite**

1. 新栈停止写入/进入只读；负载均衡摘除新栈；旧单机栈（当前版本，配置 SQLite + local storage）启动。
2. 确认 Redis/租约/后台任务不会在新栈继续运行；新栈 worker 停止。
3. 更新配置/路由到旧栈；前端通过 epoch 刷新并重连；普通用户看到维护/恢复提示。
4. 运行全功能 smoke（登录/会话、聊天流、知识库、技能、任务、文件、管理端、后台 worker）。
5. 验证通过后保留 PG 快照和 S3 只读副本用于重新前进；验证失败则恢复新栈，禁止半切换。

#### 5.3.1 当前已落地（R2 回滚闭环）

- 回滚协调器：`domains/storage/rollback.py` 复用统一 `jobs` 队列（`migration.coordinator`，`mode=rollback`）与 `migration_runs/migration_steps` 进度表，顺序执行：回滚前检查（容量/磁盘/源库版本）→ 开启回滚写屏障并排空 worker → 文件反向同步 S3→本地 → 反向 outbox 追平 → 文件与引用校验 → 获取 PG 快照 → 构建临时 SQLite → PG→SQLite 反向迁移并重建知识库派生索引 → 数据库一致性校验（源快照签名、integrity_check、foreign_key_check）→ 备份旧 SQLite、原子替换目标文件、写 rollback marker 并切回 `config.json` → 解除屏障。
- 回滚保护：旧 SQLite 文件通过 SQLite backup API 保存为 `*.pre-rollback-<run_id>.bak`；目标 SQLite 在临时候选文件完成校验后才替换；写入源 PG 和目标 SQLite 的 `migration_commit_markers` 记录 `state='rolled_back'`；切配置失败时保留屏障并由启动恢复修复配置；删除/墓碑文件进入本地回收区。
- 管理入口：`POST /api/v1/admin/storage/migration-runs/rollback` 创建回滚任务，复用 `GET /api/v1/admin/storage/migration-runs[/{run_id}]` 与 `POST .../cancel`；管理端「存储」页新增「回滚到 SQLite + 本地目录」面板，展示 11 个步骤进度、取消和目标路径。
- 已验证：`tests/integration/test_pg_rollback.py` 在真实 PostgreSQL + Fake S3 上完成 PG→SQLite、S3→本地、旧 SQLite 备份、rollback marker、config 切回及崩溃恢复修复；`test_storage_backends.py` 覆盖回滚 API 入队与源 DSN 脱敏；CI PG16/PG18 矩阵已纳入回滚测试。
- 说明：当前回滚为同步全量复制（屏障内停机窗口与数据量成正比）；后续可增加反向 changelog 持续复制以缩短停机，或分片/限速断点续传。

### 5.4 R2 的 RPO、停机与增强

- **RPO**：反向屏障开始后不再接受写请求；屏障前所有已确认写入都在 PG 中并被导出，理论上 RPO=0（相对反向快照）。
- **停机**：反向导出、文件回传、校验和切换期间写入暂停；数据/文件越大越久。必须提前演练并给出预计窗口。
- **低停机增强（可选）**：切后保留 PG 反向 changelog/outbox 并持续复制到 SQLite 热备，文件增量同步；回滚时只处理尾差。该增强复杂度和维护成本高，只有产品要求“随时快速回滚”时才启用。
- **容量回退**：回滚目标是 SQLite 单机 T0 容量；若多实例期间用户/数据已超过 SQLite 容量或本地磁盘不足，回滚可以保证数据完整但无法保证同等并发，必须提前 preflight 并在维护公告中说明。

### 5.5 回滚决策与禁止事项

- R0/R1 可由明确条件触发；R2 必须人工确认/runbook 执行，不能后台自动静默回滚。
- 禁止：PG 已有新写入时把配置改回 SQLite 而不做反向迁移；禁止 PG 故障时自动 fallback 到旧 SQLite；禁止只切 DB 不切文件/存储配置导致引用错位。
- 回滚后必须验证：会话是否有效（同 JWT secret）、加密字段能否解密（同 master key）、文件引用、后台 worker、定时任务不重复、SSE 重连、管理端与备份。

---

## 6. 功能项验证与放行门禁

### 6.1 验证层次

| 层次 | 内容 | 时点 |
|---|---|---|
| 读影子 | 旧栈/新栈对同一只读查询结果对比（排序、分页、权限、搜索、JSON/时间） | 切前 |
| 数据校验 | 表行数/哈希/FK/sequence/文件 manifest/引用完整性 | 切前 + 屏障内 |
| API 契约 | 错误码、鉴权、Cookie/Token、分页、导出、上传下载 | 切前 staging |
| 全模块 smoke/E2E | 浏览器真实流程 + worker 异步结果 | 切前 staging + 切后生产 |
| 性能/浸泡 | p95、错误率、队列 lag、DB 锁等待、WAL/复制延迟、内存 | 切前 + 切后观察 |
| 故障演练 | 实例崩溃、PG 主从切换、S3 超时、网络分区、迁移中断、回滚 | 切前 |

### 6.2 功能矩阵（必须逐项通过）

| 领域 | 关键验证 |
|---|---|
| 登录/会话/权限 | 登录、刷新、退出、API Key、RBAC、会话在切换后有效、越权 403 |
| 聊天/流式 | 新建会话、发送、SSE/WS 流式、取消、重试、幂等、长流重连 |
| 专家/Agent | 创建/编辑/发布、工具调用、委派、版本锁定、内存/预算 |
| 知识库 | 上传、解析、切片、检索、重排、删除、重建索引、原文下载 |
| 技能包/市场 | 安装/卸载/导入、技能执行、市场拉取失败回退 |
| 个性化 | 技能面板、记忆、MBTI、主动关怀、配置保存 |
| 任务/收件箱 | 创建任务、队列执行、状态流转、通知、标记已读 |
| 自动化/定时 | cron 单执行、暂停/恢复、错过补跑策略 |
| 通道/连接器/Webhook | 渠道收发、连接器同步、签名校验、去重、重试 |
| 文件/工作区 | 上传/下载/删除、大文件、并发读写、artifact、对象引用 |
| 管理端 | 用户、模型、存储、插件、安全、应用配置、备份、审计 |
| 备份/恢复 | PG 备份、S3 版本、恢复演练、旧 SQLite 快照保留 |
| 扩展/插件 | 插件安装、UI 资产、沙箱执行、权限 |
| 国际化/可访问性 | 中英文、错误提示、维护横幅、a11y 门禁 |
| 多实例 | 重复 worker 不重复执行、SSE 跨实例、轮询/租约、failover |

### 6.3 放行/回滚判据

- 阻断级错误：数据校验不一致、文件引用缺失、会话/加密不可用、核心流程失败、重复任务/重复扣费、持续 5xx 超阈值 → 禁止切换或立即回滚。
- 警告级：个别非核心接口错误、延迟升高但在阈值内 → 修复后再放行，禁止带病切生产。
- 切后至少完成一次观察窗口（如 24h）和完整 smoke；期间保留旧快照与回滚 runbook。

---

## 7. 进度条目与用户提示

### 7.1 统一迁移任务模型

任务状态字段：`job_id / switch_id / epoch / source / target / status / current_step / started_at / finished_at / error / summary`。

步骤条目至少包括：

- `preflight`
- `schema_align`
- `prepare_changelog`
- `snapshot`
- `baseline_copy`（表级子条目：rows_total/rows_done/bytes/rate/elapsed）
- `changelog_catchup`（lag）
- `file_inventory` / `file_sync`（文件数/字节/速率/校验）
- `pre_verify`
- `barrier`
- `final_catchup` / `final_file_delta`
- `final_verify`
- `commit`
- `traffic_switch`
- `post_check`
- 回滚任务：`rollback_preflight`、`pg_export`、`sqlite_load`、`file_reverse_sync`、`rollback_verify`、`rollback_switch`

持久化要求：

- 任务/步骤状态不依赖被迁移业务库；使用独立控制存储（本地持久状态 + PG 镜像），重启可恢复；
- 进度刷新节流，避免写进度成为瓶颈；
- 页面刷新、实例切换后仍可查询；旧栈和新栈都能看到任务历史；
- 管理员看到详细表/文件/错误；普通用户只看到维护/恢复状态。

### 7.2 API/UI

- 管理端：`Admin → App settings → Database` 提供 preflight、开始切换、进度、校验摘要、回滚入口、历史记录。
- 普通用户：全局横幅 + 写操作禁用/重试 + 草稿保留；完成后自动恢复并刷新 `epoch` 数据。
- 错误码：`db_switch_in_progress`、`db_switch_failed`、`db_rollback_in_progress`，返回标准信封 + `Retry-After`。
- 文案补齐中英文与无障碍属性；维护状态接口不能依赖业务数据库。

---

## 8. 实施步骤

> 原则：每一步可独立验收、可回退；不得跳到生产一次性串行完成全部变更。

### Phase 0 · 基线与约束（1 周内）

- 完成数据/存储/密钥/schema 清单：所有本地路径、绝对路径、插件直接文件访问、向量索引、备份、配置项。
- 冻结迁移窗口内版本与 schema；确定单实例/主从/多实例目标档位（M1/M2/M3）。
- 明确 RPO/RTO、回滚窗口、维护窗口、用户提示策略。
- 输出 ADR：单实例 vs 主从；本地文件是否在单机阶段保留；是否引入 Redis；S3/MinIO 选型。

**出口**：清单、ADRs、风险登记表、回滚策略签字。

### Phase 1 · 存储抽象与文件双向同步

- 新增 `StorageBackend` 抽象（LocalFS/S3/MinIO）；把业务/插件文件访问统一收口。
- DB 文件引用规范化为稳定 key；历史绝对路径映射/修正。
- 实现文件 manifest、校验、全量/增量同步、tombstone、反向同步。
- 单机验证：S3 模式下上传/下载/知识库/artifact/删除/并发；再验证 S3→本地回滚。

**出口**：文件迁移与文件回滚测试通过；无直接本地持久路径遗漏。

### Phase 2 · PostgreSQL 运行时就绪

- PG 连接池/PgBouncer 配置；连接数预算。
- 全量 SQL 方言与事务/隔离/并发审计；修复 `LIKE`、rowid、PRAGMA、upsert、时间、布尔、JSON、FTS 等差异。
- Worker 租约、任务队列、幂等键、调度 leader、SSE Redis 扇出、共享密钥、配置版本化。
- PG 主从部署、failover、备份恢复、只读副本路由策略（如启用）。
- 真实 PG 集成测试 + 真实 HTTP/SSE/多 worker 压测。

**出口**：单机 PG 运行时全功能通过；多实例 staging 通过；无阻断级并发竞态。

### Phase 3 · 正向迁移引擎

- 变更日志触发器、快照、批量拷贝、增量回放（含 delete）、断点续传。
- 表级/分块校验、lag 监控、反压门禁。
- 屏障、SQLite 排他锁、worker pause/drain、长任务取消/重试。
- 提交标记、配置原子提交、启动恢复矩阵、旧栈 fencing。
- CLI/内部 API：`plan/start/status/cancel/verify`（具体命令名实现时确定）。

**出口**：模拟并发写入/删除/更新/崩溃/网络故障；校验一致；屏障时间达标；中止后旧栈零损失。

### Phase 4 · 切换协调、进度与流量

- 统一 cutover coordinator：DB + 文件联合屏障和校验。
- 管理端进度 API/UI、持久化任务、i18n、用户横幅/禁用写/草稿保留。
- L7 蓝绿切换、连接 drain、WS/SSE 重连、`epoch` 数据刷新、503/Retry-After。
- 读影子对比和切前 staging 全模块 E2E。

**出口**：staging 全流程切流演练通过；用户提示/进度/错误码验收。

### Phase 5 · 反向迁移与回滚

- PG 一致性导出 → 全新 SQLite 文件导入；索引/FTS/sequence 重建；校验。
- S3 manifest/outbox → 默认本地目录反向同步；删除/tombstone 处理；磁盘 preflight。
- 回滚切流、旧栈启动、全功能 smoke、同版本兼容验证。
- 演练 R0/R1/R2，包含切后新增消息、文件、删除、任务、管理员操作。
- 明确回滚窗口、人工确认、失败时保留 PG 服务策略。

**出口**：R2 反向迁移在演练环境数据/文件/业务全部通过；文档化预计停机时间。

### Phase 6 · 生产前演练与运行手册

- 生产规模数据/文件演练；性能基准与容量校准（API/worker/PG/Redis/S3）。
- 混沌/故障注入：实例崩溃、PG 主从切换、S3 超时、磁盘满、迁移进程崩溃、长流/大文件。
- 更新 `docs/57` 运维 Runbook：切换、回滚、监控指标、告警阈值、备份恢复。
- 更新 `docs/17`/`docs/21` 状态与证据；确认无文档与代码不一致。

**出口**：Go/No-Go 评审通过；所有阻断项关闭。

### Phase 7 · 生产切换与观察

- 按发布计划执行：预检 → 后台同步 → 就绪确认 → 维护公告 → 屏障 → 最终校验 → 切流量 → 新栈观察 → 旧栈只读保留。
- 观察窗口内监控：错误率、p95、队列 lag、PG 连接/锁/WAL/复制延迟、S3 错误、worker 重复、用户反馈。
- 观察期结束再决定清理旧 SQLite/本地文件快照；保留策略写入备份制度。

---

## 9. 测试矩阵与验收

| 类别 | 用例 |
|---|---|
| 数据迁移 | 全表/空表/大表/复合主键/无主键/upsert/delete/级联/特殊类型/Unicode/大文本/BLOB |
| 并发写入 | 迁移中持续发消息/改配置/删文件/跑任务；切换后逐条核对已确认写入 |
| 屏障与故障 | 屏障中杀 API/worker、断 PG、断 S3、磁盘满、进程崩溃、重启恢复 |
| 提交协议 | 提交标记后/配置落盘前崩溃；配置写一半；旧栈误写被阻止 |
| 文件 | 全量/增量/覆盖/删除/孤儿/大文件/多小文件/路径大小写/绝对路径映射 |
| 回滚 | R0/R1/R2；切后新增消息/文件/删除后回滚；加密字段/会话/权限/worker/SSE |
| 多实例 | 重复 worker 不重复执行；SSE 跨实例；调度 leader；实例漂移；failover |
| 功能 | §6.2 全模块；管理端、备份恢复、插件、通道、知识库、i18n |
| 性能 | 目标 ACT 下 p95/错误率/队列 lag/DB 锁等待/WAL/复制延迟；长流与上传 |
| 安全 | 权限、审计、密钥脱敏、S3 访问策略、跨租户隔离、回滚访问控制 |

**总验收底线：**

1. 已确认写入在目标库/对象存储存在，校验一致；无重复副作用。
2. 切换中无 SQLite/PG 双写；旧栈被 fencing；无静默 fallback。
3. 主从/多实例部署下故障切换后业务可恢复，备份可还原。
4. 用户侧有明确维护提示，草稿保留，完成后数据刷新；管理员有完整进度与审计。
5. R2 回滚演练通过：SQLite + 本地默认目录恢复后，会话、加密字段、文件、任务、全模块 smoke 正常。
6. 性能满足选定档位目标；否则缩小承诺或先扩容，不把容量模型当实测承诺。

---

## 10. 风险、取舍与待决策项

| 风险/取舍 | 说明 | 应对 |
|---|---|---|
| 零写暂停成本 | 绝对零中断需要双写/CDC；本方案为秒级到分钟级屏障 | 默认短屏障；仅在硬需求时做 CDC 二期 |
| 回滚停机 | R2 反向导出/文件回传与校验需要时间 | 提前演练；可选持续反向同步；明确维护窗口 |
| SQLite 回滚容量 | 多实例期间数据增长后回滚到 T0 可能性能不足 | 回滚 preflight 检查数据量/磁盘；公告容量降级 |
| schema 演化 | 切后版本升级可能使旧 SQLite 回滚不兼容 | 双 dialect 迁移 + expand-contract + 回滚窗口冻结 |
| 文件规模 | 大文件/海量小文件同步与校验耗时 | 增量 outbox、分片、校验分块、限速与可恢复 |
| SQL 方言隐藏差异 | `LIKE`、大小写、时间、JSON、FTS、事务隔离 | 读影子 + 全量 PG 运行时测试 + 真实压测 |
| 多实例重复执行 | 租约 at-least-once | 幂等键 + 唯一约束 + 单 leader/lease |
| PG 主从切换 | 复制延迟/脑裂/连接中断 | 托管 HA/Patroni、稳定接入点、重试、演练 |
| 外部渠道语义 | 切换窗口平台可能不重试 | 暂停连接/上游重试/幂等去重/明确失败提示 |
| 密钥遗漏 | master key/JWT secret 不一致导致数据不可读 | Phase 0 强制清单与校验；所有实例共享 |
| 性能未实测 | 当前 PG 压测不完整 | 切换前 production-like 压测校准；不承诺未验证数字 |
| 回滚窗口 | 时间越长反向数据越多 | 定义窗口和备份保留；超窗按灾难恢复流程 |

**需要产品/运维确认的决策：**

1. 是否接受秒级（而非绝对零）写屏障；维护窗口可接受时长。
2. 生产 PostgreSQL 用单实例还是主从高可用；是否启用只读副本（及调用方改造范围）。
3. 是否要求切后随时可快速 R2 回滚（若是，评估持续反向同步的复杂度）。
4. 文件采用 S3 还是 MinIO/自建对象存储；备份桶/版本策略。
5. 回滚窗口期限及旧 SQLite/本地快照保留期限。

---

## 11. 相关文档

- `docs/17-容量与部署模型.md`：T0/T1/T2 容量估算与扩容顺序。
- `docs/21-数据存储与切换.md`：当前存储分层与离线切换基线（在本文实施前仍为现状依据）。
- `docs/31-全量数据模型与DDL.md`：schema 与表清单。
- `docs/44-深度审计清单.md`：D-20 状态与后续任务。
- `docs/54-全项目优化清单与路线图.md`、`docs/59-全项目优化清单-v3-对照Octop.md`：路线与优先级。
- `docs/57-运维Runbook与DR.md`：备份、恢复、故障 runbook。
- `docs/reports/LV2-02-pg-drill.md`：已有双跑/影子读/回滚演练与 SQLite 合成压测基线。

---

## 12. 施工前必须补强的评审结论

本方案方向成立，但按现路线直接实现前，以下问题必须作为硬约束纳入验收，否则“切完功能正常 / 不丢数据 / 可回滚”会出现缺口。

### 12.1 主从复制的 RPO 必须明确

- PostgreSQL 主从默认可能是异步复制；主库故障切换时可能丢失最后少量已确认事务。
- 如果要求“不丢数据”达到 RPO=0，需要使用同步复制/托管高可用同步模式，并接受写延迟增加；否则必须在产品上明确异步复制的 RPO 和切换窗口。
- 单实例 PG 没有自动 failover；生产高可用应至少主从 + 备份 + failover 演练。
- PG 主从是 HA/读扩展，不是多写实例；业务多实例指 API/worker 副本，写入仍在主库。

### 12.2 搜索与语义差异不能只当作“重建索引”

- 当前知识库若使用 SQLite FTS5，PostgreSQL 需要明确替代方案（`tsvector`、`pg_trgm`、中文分词扩展或独立搜索服务）。
- 中文分词、排序、高亮、前缀/模糊搜索、分页行为可能不同；必须做查询结果对比和功能测试，不能只校验行数。
- 向量检索如果当前为本地文件型索引，需要迁移到共享向量库/pgvector，或在回滚时能重建；不能留作实例本地文件。
- SQL 方言检查至少覆盖 `LIKE` 大小写、rowid、PRAGMA、upsert、时间/时区、布尔、JSON、聚合/排序、事务隔离；迁移期间冻结 schema。

### 12.3 回滚承诺与 PostgreSQL 专属能力冲突

- 若长期保证“随时可回滚 SQLite”，则 SQLite 必须持续作为一等 schema 作者源并保持双 dialect 迁移；不能引入 SQLite 无法表达或无法降级的 PG 专属语义。
- 若未来使用 pgvector/分区/JSONB 等 PG 专属能力，必须先定义回滚窗口；窗口结束后回滚改为灾难恢复（PG 备份恢复），不能再承诺 SQLite 全量回滚。
- 回滚使用同一应用版本时，字段加密仍需同一 master key 及其 key ring；如果切后轮换密钥，必须保留旧 key 以便解密反向数据。
- 回滚到 SQLite 受 T0 容量、SQLite 文件大小和本地磁盘容量限制；数据增长后可能“数据完整但性能/磁盘不满足”，必须在回滚 preflight 拒绝而非半切。

### 12.4 文件抽象的完整性与 fencing

- 必须审计所有直接本地路径访问：知识解析、artifact、导出、插件、模型产物、临时上传、静态插件 UI、缓存、日志；漏一处多实例就可能丢文件。
- 旧栈屏障时必须阻止所有文件写入（API + worker + 外部进程），不能只停 HTTP 写接口；本地文件目录需要只读/隔离措施。
- 本地文件系统与 S3 语义不同：rename/append/文件锁/目录语义/大小写/Unicode 归一化/权限/符号链接；业务不得依赖本地 POSIX 原子语义。
- 反向回滚需要本地磁盘容纳旧快照 + 新文件，preflight 必须检查至少约 2 倍余量；删除文件用回收区避免误删。
- 所有文件变更应可审计（manifest + outbox/tombstone），只有最终屏障时才允许清理源端。

### 12.5 幂等与长任务必须先于屏障

- 切换窗口的 503/重试要求所有写接口具备幂等键或唯一约束；非幂等操作不得自动重试。
- 外部渠道/webhook 的平台重试策略不可控；必须验证“暂停接收/上游重投/本地去重”策略，不能假设平台一定重试。
- 长流式生成、大文件上传、外部工具任务必须有 drain 超时、取消、重试和部分结果去重方案；否则屏障会被单个长任务无限拖延。

### 12.6 读影子对比必须在一致窗口进行

- 迁移过程中 PG 可能落后于 SQLite；直接对线上读请求做影子对比会因 lag 产生假差异。
- 读影子应在 lag≈0 且写入受控/冻结的窗口进行，或在 staging 快照上对比；生产影子只用于只读稳定查询并记录 lag。
- 对比结果需包含状态码、JSON 字段顺序/类型、分页、权限、错误码和中文搜索排序。

### 12.7 多实例与容量估算不是实测承诺

- `docs/17` 的 T1/T2 是容量模型；T2 假设了 Redis/只读副本/合理连接池等配套，若没有这些配套不能按 T2 承诺。
- 当前 PG 运行时完整压测尚未完成；上线前必须用真实 HTTP/SSE、多 worker、真实/模拟模型延迟和连接池校准。
- 多实例前必须完成 worker 租约/幂等、共享 JWT/master key、Redis 事件扇出、连接池上限估算；否则先扩副本会先产生重复任务和事件丢失。

### 12.8 建议落地节奏

1. 先 M1（单机 PG + 兼容版本 + 本地/S3 抽象）验证完整运行时与回滚。
2. 再 M2（PG 主从 + failover + 备份恢复）。
3. 最后 M3（多实例 + Redis + S3 + 租约），并在 staging 做生产规模演练后再切生产。
4. 任何阶段都不允许把“数据能迁过去”当成“功能可用”；以 §6、§9 的门禁为准。

---

## 13. Phase 0 初步代码盘点（2026-12-25）

本轮只做静态盘点，未改业务代码。以下发现应作为实施前必须消化的阻塞项：

| 领域 | 现状证据 | 结论/下一步 |
|---|---|---|
| 知识库词法检索 | `domains/knowledge/chunking.py` 使用 FTS5 虚拟表 + `bm25()`；`domains/knowledge/retrieval.py` 直接写 `MATCH`/`bm25` | PG 下不可直接工作；需实现 PostgreSQL 全文检索适配（中文分词/排序/高亮/分页）或接外部搜索服务 |
| 向量检索 | `domains/knowledge/vector_index.py` 使用 sqlite-vec `vec0`/`MATCH`；`migrations/0009_memory.sql` 仅注释“PG 用 vector(1024)” | PG 运行前必须实现 pgvector/共享向量库适配，或明确能力降级/关闭；不能假定仅迁移数据即可 |
| 记忆检索 | `domains/memory/service.py` 使用 FTS5 trigram、`rowid` 关联与 `LIKE` 回退 | 同上；PG 需独立搜索/向量适配与结果对比 |
| 备份 | `domains/backup/service.py` 基于 SQLite backup API / `PRAGMA`；D-20 说明 PG 下备份循环跳过 | **PG 生产前必须实现 PG 备份/恢复（pg_dump/基础备份+WAL 或托管备份）与文件 manifest 备份，否则“不丢数据”不成立** |
| 文件访问 | `conversations/attachments.py` 已是 CAS + `storage_key`；但 `domains/agents/workspace.py`、`kernel/tools/fs_*`、`workers/async_tools.py`、`workers/engine_common.py`、`domains/data_jobs/service.py`、`workers/external_runner.py`、插件 UI 资产等直接操作本地路径 | 存储抽象不是只包一层 API，需统一 workspace/CAS/artifact/知识原文/导出/插件；所有本地路径点逐一收口并测试 |
| 备份/导出/数据任务 | `data_jobs/service.py` 直接写本地导出目录与 SQLite 表信息；`admin_backup` 依赖 SQLite 路径/备份服务 | 需要 PG 版本导出与备份恢复适配；回滚时反向文件同步也依赖此清单 |
| SQLite 方言残留 | `platform/security/keyring_rotation.py` 使用 `rowid`；`workers/engine_common.py`/`tool_loop.py`/`delegation.py` 使用 `INSERT OR REPLACE`；`platform/jobs/runtime.py`、`workers/async_tools.py`、`domains/channels/outbound.py` 等使用 `PRAGMA database_list`；`json_extract`/`strftime`/`LIKE` 有翻译但非全覆盖 | 建立 SQL 方言清单；`rowid` 轮换等必须改为显式主键；PG 下 fail-fast 的路径需有明确功能替代；全量跑 PG 集成测试 |
| 异步工具 | `workers/async_tools.py` 在 PG 下明确 fail-fast `ASYNC_TOOL_UNSUPPORTED` | 迁移前确认这是允许的功能降级还是必须补齐；若要求功能全正常，需要 PG 兼容实现 |
| 幂等 | `threads.py` 支持 `Idempotency-Key`/`clientMessageId`；jobs 有 `idempotency_key`；其他写接口覆盖未统一盘点 | 在切换前建立“所有 mutating API + worker handler”的幂等覆盖矩阵；不满足的接口不能依赖客户端自动重试 |
| 跨实例事件 | 已有 `platform/events/pg_notify.py`（PG LISTEN/NOTIFY 唤醒本地 EventBus，事件表为事实源） | PG 模式下 SSE 跨实例可优先用 LISTEN/NOTIFY，Redis 不是绝对必需；但需多实例断线/重连/polling 测试 |
| 限流/缓存/锁 | 限流 `MemorySlidingWindowStore` 进程内；工具缓存已有共享 DB 表（G-CAP-02） | 需要全局语义的限流/配额/锁改 DB/Redis；本地内存限流在多实例下会放大限额 |
| 加密与密钥 | `keyring_rotation` 依赖 rowid；master key/轮换存在本地文件/环境变量 | PG 前修复 rowid 路径，保留 key ring；回滚与多实例必须共享同一密钥集 |
| PG 实测 | 集成测试依赖 psycopg/Testcontainers，部分环境 skipped；SQLite 合成压测不代表 PG | 必须先建立可重复的真实 PG CI 环境与压测基线 |

**Phase 0 建议交付物：**

1. `Phase 0 盘点表`：逐项列出文件路径访问、SQLite 方言、FTS/向量、备份、幂等、SSE、密钥、worker 租约的代码位置与处置（保留/改/降级/删除）。
2. **硬阻塞清单**：知识库检索/向量、PG 备份恢复、密钥 rowid、异步工具 PG 兼容（或明确开关降级）。
3. **PG 测试环境**：Docker/Testcontainers 或专用 PG 实例，跑通全量迁移 + 运行时集成测试，记录基线。
4. **M1/M2/M3 选择与回滚窗口签字**，以及 S3/MinIO 选型。

**2026-12-28 进展补记：** 已修复真实 PG 迁移链的首批阻塞，包括 `0009` BLOB→BYTEA、`0022/0061` 的 `window` 保留字、`0054` `char()`→`chr()`、`0060` `json_valid`/`WHERE 0`、`0108` 空字符串默认值，以及 PG 迁移按事务包裹（避免失败后半迁移）。在全新库上，`tests/integration/test_pg_integration.py` 在 PostgreSQL 16.16 与 18.7 上均 4/4 通过；`generate_pg_migrations.py --check` 通过。剩余硬阻塞仍为 FTS5/sqlite-vec 的 PG 适配、PG 备份恢复、keyring `rowid`、async tool PG 兼容/降级，以及更完整的 PG 运行时与并发压测。

---

## 14. 实现回填（2026-12-29）

### 14.1 已落地能力

- **完整热迁移协调器**（`domains/storage/coordinator.py`）
  - 10 个持久化步骤：preflight / 目标库结构 / 数据库初始同步 / 文件初始同步 / 开启最终写屏障 / 数据库最终增量 / outbox 追平 / 文件与引用校验 / 原子切换配置 / 解除写屏障
  - SQLite 读事务快照保证同步与校验一致；跨库复制兼容 FTS 影子表排除、外键顺序、保留字引用、SQLite/float32 精度差异
  - 复制完成后同步 PostgreSQL identity/serial 序列，避免切流后新增数据主键冲突
  - 目标库迁移任务、写屏障、租约、迁移记录在切换后自动收尾，不会残留活动写屏障或“运行中”任务
- **R2 回滚协调器**（`domains/storage/rollback.py`）
  - 写屏障内 S3 → 本地反向同步、outbox 追平、文件/引用校验、PG 快照、临时 SQLite 构建、反向复制、行数/摘要校验、配置切换
  - 旧 SQLite 自动备份为 `polyopus.db.pre-rollback-<runId>.bak`
  - 回滚后保留 PostgreSQL 连接串配置（加密保存），并重建 SQLite 知识派生索引
- **文件存储抽象与安全**
  - 四类文件：`attachments`、`exports`、`plugins`、`workspace`（工作区含技能包，且已按 `tenant/user/agent` 区分）
  - S3/MinIO 兼容存储、内容寻址附件、插件包镜像、删除对象回收区与一键清理
  - 文件迁移方向按当前默认存储限制：当前本地只允许本地 → 对象存储；当前对象存储只允许对象存储 → 本地
  - 文件清单不再在 1000 条处截断
- **配置与密钥**
  - `config.json` 的 PostgreSQL 连接串使用 `secretbox`（purpose=`settings`）加密为 `url_enc`，配置文件只保留脱敏 `url`；启动/保存/迁移切换均可解密与回退
  - 迁移任务内部的目标/源 PG URL 使用 purpose=`migration` 加密保存，接口只返回脱敏值
  - S3/MinIO `secretAccessKey` 保持加密只写；endpoint/bucket/prefix/accessKeyId 作为非敏感路由元数据明文展示
  - 多实例需保持相同 `POLY_SECRET_KEY`/keyring、数据库目标与共享存储配置；`poly doctor` 与管理端系统设置展示部署指纹和密钥指纹
- **运行诊断与门禁**
  - `poly doctor` 按当前运行目标（SQLite/PostgreSQL）检查数据库、迁移、默认存储、部署指纹与模型
  - CI PG16/PG18 job 增加真实 PostgreSQL 运行时核心 API 冒烟（59 个接口 + 授权/分组/工作区写入）
  - 真实 PostgreSQL `pg_dump` 自定义格式备份、加密、隔离库 `pg_restore` 校验和自动备份演练通过
  - 真实 PG + MinIO 隔离环境完成 SQLite → PG + S3 → 模拟切后写入 → 回滚 SQLite + 本地的闭环验收

### 14.2 当前保留边界

- `data/backups/` 备份目录、`data/storage-cache/`、`data/storage-trash/` 不在文件迁移/回滚范围；备份目录请使用备份页或 `backup_s3_*` 异地备份配置处理
- PostgreSQL 备份依赖本机 `pg_dump/pg_restore`，恢复必须指向新数据库；页面一键恢复适用于 SQLite 备份
- 文件迁移/完整热迁移/回滚界面会明确提示以上范围边界
- 多实例生产仍需：共享 PostgreSQL + 共享 S3/MinIO + 一致密钥/部署指纹 + 明确 API/worker 分离拓扑；M2 主从与 M3 规模压测/实例注册仍按后续阶段推进
