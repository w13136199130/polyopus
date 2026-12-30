# 57 · 运维 Runbook 与灾备（DR）手册

> 对应 P3-08 / P3-10 / P3-14（LV3-04）。目标：部署、升级、回滚、备份恢复、密钥轮换、事件响应都有可执行命令与留档要求。
> 告警定义见 `docs/observability/alerts.yml` 与 `docs/observability/slo.json`；数据治理矩阵见 `docs/58-数据治理与合规矩阵.md`。

## 1. 角色与值班

| 角色 | 职责 |
|---|---|
| 值班工程师（primary） | 15 分钟内响应 `severity=page` 告警，执行本手册演练步骤，必要时升级 |
| 备份负责人（secondary） | 复核备份/恢复演练留档、密钥轮换、发布前检查 |
| 安全负责人 | 处理数据泄露/密钥泄露/越权事件，审批数据导出与租户删除 |
| 发布经理 | 确认发布门禁全绿，保存发布证据与回滚方案 |

告警等级：`severity=page` 立即电话/IM 呼叫值班并升级 secondary；`severity=warn` 工作时间内处理，超过 30 分钟未恢复升级。值班交接记录需包含告警名称、时间线、影响租户、已执行命令与未闭环项。

## 2. 部署与巡检

```bash
# 依赖与构建
uv sync --frozen
pnpm --dir web install --frozen-lockfile

# 迁移前检查（有 pending 会返回非 0）
uv run poly migrate --check
uv run poly migrate

# 环境自检（Python/部署指纹与密钥指纹/数据库连接与迁移/默认存储/SQLite/模型）
uv run poly doctor

# 启动（嵌入式 worker）
POLY_ENV=prod POLY_SECRET_KEY=<strong-secret> uv run poly serve --host 0.0.0.0 --port 8000
# 或独立 worker 模式（POLY_EMBEDDED_WORKER=false 时）
uv run poly serve --no-worker
uv run poly worker

# 健康与真实启动冒烟
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
uv run python scripts/smoke_startup.py
```

- 生产环境必须设置强 `POLY_SECRET_KEY`，禁止 `POLY_ALLOW_FAKE_MODEL=1`；`validate_runtime_settings` 会 fail-fast。
- 单机默认 SQLite（WAL）；需要横向扩展时先在「存储 → 迁移与回滚」执行完整热迁移，再按 `docs/60` 配置共享 PostgreSQL/MinIO 与独立 worker。
- 多实例要求所有实例使用相同的 `POLY_SECRET_KEY`/keyring、数据库目标、默认存储与部署指纹；用 `poly doctor` 和「设置 → 系统（只读）」核对部署指纹与密钥指纹，必须一致。
- `config.json` 中的 PostgreSQL 连接串以 `url_enc` 加密保存，界面与接口仅显示脱敏地址；丢失或更换 `POLY_SECRET_KEY` 会导致密文无法解密，变更密钥前先按 §5 配置 keyring。
- 文件迁移/回滚范围仅包含附件、导出、插件、工作区；`data/backups`、`storage-cache`、`storage-trash` 不在迁移范围内，备份目录请使用独立备份流程。
- 上传限制由 `max_upload_mb`（1–1024 MiB）控制；聊天附件与工作区上传使用流式 multipart 和临时文件，不把大文件整体读入内存。知识库文档解析上限固定为 10 MB。生产反向代理需同步放宽 `client_max_body_size` 与读写超时（建议不小于 `max_upload_mb` 并预留余量）。
- 每次发布后确认 `/metrics` 中的 `poly_slo_*`、`poly_backup_rto_seconds` 与告警规则正常。

## 3. 升级与回滚

### 3.1 发布前升级演练（必须）

```bash
# 历史 schema（默认 0089）→ 最新，校验 integrity_check / foreign_key_check / 行数 / 抽样 / RTO
uv run python scripts/upgrade_drill.py \
  --from-version 89 --report docs/reports/lv3-04-upgrade-drill.json
```

验收：`ok=true`、`integrityAfter=ok`、`foreignKeyViolations=0`、`countsPreserved/samplesPreserved=true`，最新证据入库 `docs/reports/`。

### 3.2 正式升级步骤

1. 创建并验证备份（含异地复制，见 §4）。
2. 运行 `uv run python scripts/check.py` 或 CI 对应门禁（静态、契约、mutation、changed-line coverage、启动冒烟、DR 演练）。
3. 执行 `uv run poly migrate --check` 确认待执行迁移清单；执行 `uv run poly migrate`。
4. 重启服务并验证 `/healthz`、`/readyz`、`uv run python scripts/smoke_startup.py`、`uv run poly audit verify`。
5. 记录发布版本、迁移列表、备份 ID 与演练报告路径。

### 3.3 回滚

- 迁移为 forward-only，不支持 down；回滚以**恢复到升级前备份**为准：
  1. 停止写入/服务或切换维护模式；
  2. 确认备份 ID 与 `manifest.json` 的 schema version/checksum；
  3. 执行 `uv run poly restore <backup_id>`（可用异地目录，见 §4）；
  4. 验证 `integrity_check`、核心表行数、`uv run poly audit verify` 与登录/会话冒烟；
  5. `poly db rollback --config` 仅用于把 PostgreSQL 配置回退到 SQLite（先 `poly db verify`）。
- 恢复失败时，服务内部已有 pre-restore 安全快照自动回滚机制；不要手动覆盖数据库文件。

## 4. 备份、异地复制与恢复演练

- 本地备份：SQLite 使用 backup API 一致性快照，PostgreSQL 使用本机 `pg_dump --format=custom`（`db.pgdump.enc`）；workspace tar.gz + artifacts JSONL，文件使用 AES-256-GCM 加密（`POLYBOX1` 信封，keyring 由 `POLY_SECRET_KEY` 派生），记录 checksum、schema version。
- PostgreSQL 恢复必须恢复到新数据库（`pg_restore`）；恢复演练会自动创建临时库校验 schema/表/完整性，页面上传与一键恢复仅适用于 SQLite 备份。
- 自动备份：`PUT /api/v1/admin/backup/auto` 或 CLI `poly backup --auto`；worker `backup_auto` 循环执行。
- 异地/对象存储：
  - 目录：`POLY_BACKUP_OFFSITE_DIR=/mnt/dr-backups` 或 `poly backup --offsite-dir <dir>`
  - S3/兼容对象存储：`POLY_BACKUP_S3_BUCKET` / `POLY_BACKUP_S3_PREFIX` / `POLY_BACKUP_S3_ENDPOINT` / `POLY_BACKUP_S3_REGION` / `POLY_BACKUP_S3_ACCESS_KEY` / `POLY_BACKUP_S3_SECRET_ACCESS_KEY`
  - 复制完成后生成 `replication.json`（逐文件 sha256），并在上传时携带 `sha256` metadata；`replicate_backup` 会逐文件校验，失败不宣称成功。
- 恢复演练（模拟本地备份丢失，从异地恢复）：

```bash
uv run python scripts/restore_drill.py --offsite \
  --report docs/reports/lv3-04-restore-drill.json
```

验收：`ok=true`、事件 seq 连续、ticket/report/workspace 恢复、`rtoSeconds <= 1800`、`rpoSeconds=0`（一致性快照点无已提交数据丢失），演练写入恢复库 `audit_log`（`dr.restore.drill`）。每季度至少执行一次并归档；生产变更前额外执行一次。

RTO/RPO 目标：单机恢复 RTO ≤ 30 分钟；本地已确认消息 RPO=0；异地复制的 RPO 目标 ≤ 300 秒量级（以备份/复制任务调度间隔为准）。

## 5. 密钥轮换

1. 生成新主密钥，保留旧密钥到 `POLY_SECRET_KEYRING`（兼容解密）并提升 `POLY_SECRET_KEY_VERSION`；更新 `POLY_SECRET_KEY`。
2. 校验存量密文可解密：`uv run poly secrets verify`。
3. 批量重加密：先 `uv run poly secrets rotate --dry-run` 检查范围，再 `uv run poly secrets rotate`；管理员 API：`POST /api/v1/admin/secrets/keyring/rotate`。
4. 校验备份可用性：用新 keyring 创建备份并执行 restore drill；旧备份仍可用旧 key 解密。
5. 观察期间确认无 `decrypt_failed` 日志后，再移除旧 key 配置并再次 `poly secrets verify` / `poly audit verify`。

## 6. 事件响应

| 场景 | 首要动作 | 证据/恢复 |
|---|---|---|
| Turn/队列告警（`PolyTurnErrorBudgetBurn`/`PolyQueueBacklog`/`PolyQueueAgeHigh`/`PolyQueueAgeP95High`） | 检查 `/metrics` 中 `poly_queue_depth/oldest_age_seconds/age_p95_seconds{queue=...}`、`poly_recovery_total`、worker 日志与 `poly recover`；按 queue 标签定位具体 loop（`jobs:tool.call`/`outbox`/`turns`/`assignments`） | `tests/chaos/test_slo_chaos.py`、`tests/integration/test_observability_o21.py` 场景复现；必要时切换模型 provider 或重启 worker |
| 租约/任务/限流告警（`PolyLeaseLostDetected`/`PolyJobDeadGrowth`/`PolyRateLimitRatioHigh`） | 查看 `poly_lease_lost_total`/`renew_failures`、`poly_jobs_dead_total{queue=...}`、`poly_http_requests_total`/`poly_rate_limited_total` 与审计 `security.rate_limited`；检查 DB 锁、worker 心跳与队列积压；记忆抽取失败看 `poly_memory_extraction_failures_total{reason}`/`poly_memory_extraction_jobs{status}`/`poly_memory_extraction_oldest_failed_seconds` 并重试 `/memories/extraction-jobs/{id}/retry` | `tests/integration/test_observability_o21.py`、`tests/integration/test_slo_observability.py`、`tests/integration/test_retrieval_o27.py`；清理 dead job 需显式 replay |
| 模型超时/429（`PolyFirstTokenSlow`） | 检查 provider 健康与 fallback 链，确认 `poly_model_retries_total` | 参考 LV2-05 健康路由；避免直接关闭审计/鉴权 |
| 备份失败/RTO 告警（`PolyBackupRtoHigh`） | 检查磁盘/密钥/对象存储凭证，重新创建备份并验证 checksum | 用 `restore_drill.py` 复验；保留失败审计行与日志 |
| 疑似密钥泄露 | 立即轮换 `POLY_SECRET_KEY` / provider key / API key；吊销会话与 API key | 按 §5 轮换并存档审计；核查 `gitleaks`/`security_gate` 与外部披露 |
| 数据泄露/违规导出 | 冻结相关用户/令牌、启用维护模式；保全审计链证据 | 执行租户导出/删除（§7）并 `poly audit verify`；按合规矩阵与法务流程通知 |
| 审计异常（`audit verify` 失败） | 停止写入、保存数据库副本与日志，禁止直接修库 | 从最近可信备份恢复；分析 `head_mismatch`/`hash_mismatch`/`broken_link`/`tail_deleted` |
| 升级失败 | 停止迁移，按 §3.3 从升级前备份恢复 | 保留 `poly migrate --check` 输出与升级演练报告 |

## 7. 数据导出、删除与审计

- 用户导出：`POST /api/v1/me/export`（异步 `data_jobs`），worker 处理后在 `GET /api/v1/me/export/{jobId}/download` 下载；导出 manifest 标记 `piiRedacted` 与 `piiSummary`，敏感列与 PII 字段脱敏。
- 租户删除：`DELETE /api/v1/admin/tenants/{tenantId}`，必须同时提交精确 `confirmName` 与 `reason`（二次确认），生成异步 `delete` job；先导出证据文件，再清理 workspace/缓存/导出目录与数据库行，审计行匿名化保留并重建哈希链。
- 审计链：每个租户的 `audit_log` 行包含 `prev_hash`/`entry_hash`，尖端锚定 `audit_chain_heads`；`uv run poly audit verify [--tenant <id>]` 检查 `hash_mismatch`/`broken_link`/`genesis`/`head_mismatch`/`tail_deleted`。
- 保留期：`POLY_AUDIT_RETENTION_DAYS`（默认 365，0 永久）；每日 data-job worker 调用 `audit.purge_expired`，删除过期行后按租户重建链并更新链头。

## 8. 发布门禁清单

发布前必须全部通过（证据保存在 `docs/reports/` 或 CI artifact）：

- `uv run python scripts/check.py`（全量 pytest、eval、契约/DDL/PG twin、security/mutation/startup/DR 演练、前端 build/test）
- CI 安全扫描（Semgrep/Bandit/pip-audit/pnpm audit/Trivy+SBOM/gitleaks）
- `uv run python scripts/smoke_startup.py`（真实启动 + embedded worker）
- `uv run python tools/runtime_contract_gate.py`（runtime OpenAPI + 响应 schema）
- `uv run python tools/mutation_gate.py`（关键模块 mutation 100% killed）
- `uv run python scripts/upgrade_drill.py` 与 `scripts/restore_drill.py --offsite`（报告归档）
- 跨平台 CI matrix（Ubuntu + Windows）通过；crash-recovery `test_kill9.py` 连续 3 次通过

## 9. 持续改进

- 每版本更新 `docs/55`、`docs/54 §0.5` 与 `docs/reports/` 证据。
- 季度演练后复盘 RTO/RPO 实测、告警误报、恢复步骤耗时与自动化缺口；所有例外需登记责任人与关闭日期。
