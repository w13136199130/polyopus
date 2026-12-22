# LV3-04 DR、数据治理与运维 Runbook 报告

日期：2026-12-22
范围：P3-08 / P3-10 / P3-14
关联文档：`docs/57-运维Runbook与DR.md`、`docs/58-数据治理与合规矩阵.md`

## 1. 交付摘要

- **审计 append-only / hash chain / 保留期**：`migrations/0104_audit_hash_chain.sql`（+ PG twin）为 `audit_log` 增加 `prev_hash`/`entry_hash` 并新增 `audit_chain_heads` 链头锚；`domains/audit/chain.py` 实现每租户哈希链、链头锚、合法匿名化/保留期重建链及 `verify_chain` 校验（`hash_mismatch`/`broken_link`/`broken_genesis`/`head_mismatch`/`tail_deleted`）；新增 `poly audit verify [--tenant]` CLI。
- **PII 识别脱敏**：新增 `platform/security/pii.py`（邮箱/手机号/18 位身份证/银行卡识别与掩码、字段键检测、递归脱敏与摘要）；接入审计 detail 脱敏和导出/租户清理证据脱敏；导出 manifest 写入 `piiRedacted`/`piiSummary`。
- **导出/删除审计闭环**：`data.export.queued/completed`、`data.purge.queued/completed` 写审计；租户删除保持二次确认（精确 confirmName + reason）、先导出证据、清理文件/行、审计匿名化并重建哈希链；个人导出与租户清理证据均脱敏凭据/PII。
- **备份加密/异地/对象存储**：保留 AES-256-GCM 加密快照与 checksum；新增 `replicate_backup` 支持异地目录与 S3 兼容对象存储复制（逐文件 sha256 校验，写 `replication.json`，上传带 sha256 metadata）；`restore_backup`/API/CLI 支持本地丢失时从 offsite 目录回退恢复；Settings 新增 `backup_offsite_dir` 与 `backup_s3_*`；自动备份/API/CLI 已接入。
- **升级与恢复演练脚本**：新增 `scripts/upgrade_drill.py`（历史 schema→最新：integrity_check、foreign_key_check、全表行数比对、关键样本比对、耗时）；增强 `scripts/restore_drill.py`（offsite 复制后删本地再恢复、RTO/RPO 字段、审计 `dr.restore.drill`、JSON 报告输出）。
- **运维 Runbook 与合规矩阵**：新增 `docs/57-运维Runbook与DR.md`（部署/升级/回滚/备份恢复/密钥轮换/事件响应/发布门禁/值班）与 `docs/58-数据治理与合规矩阵.md`（数据分类、控制映射、自动化测试证据、已知边界）。
- 发布门禁：`scripts/check.py` 与 CI matrix 增加 `upgrade_drill.py`、`restore_drill.py --offsite`。

## 2. 本地演练结果（Windows 本机）

| 演练 | 命令 | 结果 |
|---|---|---|
| 升级演练 | `python scripts/upgrade_drill.py --report docs/reports/lv3-04-upgrade-drill.json` | PASS：0089 → 0104，integrity_check=ok，外键违规 0，行数/样本保持，apply 0.026s，RTO 0.215s，RPO 0s |
| 恢复演练（临时异地） | `python scripts/restore_drill.py --offsite --report docs/reports/lv3-04-restore-drill.json` | PASS：备份 AES-GCM 加密→复制异地→删本地备份→删库→异地恢复；事件 seq [1,2,3]、ticket/report/workspace 恢复，RTO 0.094s ≤ 1800s，RPO 0s，写入 `dr.restore.drill` 审计 |
| 审计链与 PII | `pytest tests/integration/test_dr_governance.py` | 9 passed（篡改/删尾/合法重建/legacy 兼容、PII 脱敏、导出审计、offsite 目录/假 S3 复制、升级/恢复演练） |
| 数据治理回归 | `pytest tests/integration/test_audit.py tests/integration/test_audit_export.py tests/integration/test_backup_restore.py` | 通过（含原有导出/删除/备份加密/回滚测试） |

演练 JSON 证据：`docs/reports/lv3-04-upgrade-drill.json`、`docs/reports/lv3-04-restore-drill.json`。
