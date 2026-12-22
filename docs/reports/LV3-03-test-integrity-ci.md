# LV3-03 测试可信度与跨平台 CI 报告

日期：2026-12-22
分支：`feat/p0-stabilization`
范围：P3-06 / P3-11 / P3-13 / P3-15

## 1. 交付内容

### 1.1 安全扫描（P3-06 / P3-13）
- 新增 `.semgrep.yml`（仓库自有 ERROR 级规则：shell=True/os.system、eval/exec、TLS verify=False、硬编码密钥、pickle、unsafe yaml.load）。
- `pyproject.toml` 增加 `[tool.bandit]`（仅扫描生产源码；CI 以 HIGH severity + HIGH confidence 为失败门禁）。
- CI 新增 `security` job：
  - 内部门禁 `tools/security_gate.py`（高风险模式、配置完整性、lockfile、allowlist 不增长）；
  - Semgrep SAST；
  - Bandit SAST；
  - `pip-audit`（导出锁文件依赖审计，`--strict`）；
  - `pnpm --dir web audit --audit-level high`；
  - Trivy 文件系统 HIGH/CRITICAL 扫描（vuln/secret/misconfig）+ CycloneDX SBOM 上传 artifact；
  - gitleaks（`.gitleaks.toml` 扩展默认规则，仅豁免生成物/依赖/测试占位凭据）。
- 新增 `.github/dependabot.yml`（uv / npm / github-actions 每周更新）。
- `tools/security_report.py` 修复密钥正则缺少词边界导致的误报（`DEFAULT_INSECURE_SECRET` 不再被当作硬编码密钥，同时继续命中真正 `password = "..."` / `secret = "..."`）。

### 1.2 Mutation testing 与变更行覆盖（P3-11）
- 新增 `tools/mutation_gate.py` + `contracts/mutation_targets.json`：无需外部依赖的确定性 mutation gate，在临时 `src` 副本上应用 10 个精选用例变异（覆盖安全/并发/账务：token 验签与过期、SSRF 私网与回环策略、配额边界与 user_agent 零额度拒绝、usage 输入计费、worker lease 独占、事务提交、异步工具超时杀进程），逐一致性执行定向测试，只有 pytest exit 1（测试失败）才计为 killed。
- 新增 `contracts/changed_coverage_allowlist.json`（空 allowlist；`tools/changed_line_coverage.py` 拒绝任何非空 allowlist，禁止扩大）。
- 新增 `tools/changed_line_coverage.py`：解析 git unified diff 新增/修改行，读取 coverage.py JSON，按 `src/polyopus/`、`tools/`、`scripts/` 计算变更行覆盖率并执行阈值门禁（CI 默认 70%）。
- CI `quality` job：运行 mutation gate 并上传报告；以 `uv run --with coverage --with pytest-cov` 执行全量后端测试生成 `coverage.json`，再运行变更行覆盖门禁；同时作为 release gate 运行 runtime contract。
- 通过 mutation gate 发现并修复验证缺口：
  - 补充 `test_tampered_and_malformed_tokens_rejected`（token 验签/畸形）；
  - 加强 `test_loopback_only_allowed_in_dev`（用 HTTPS 回环地址区分“要求 TLS”与“IP 策略阻断”，原测试被 TLS 规则掩盖）；
  - 新增跨平台/门禁测试 `tests/platform/test_lv3_03_gates.py`（含临时 git 仓库的 changed-line CLI 端到端测试）。

### 1.3 跨平台 CI 与真启动冒烟（P3-15）
- `.github/workflows/ci.yml` 重构：
  - `linux-full`：完整 `scripts/check.py` + crash-recovery ×3；
  - `security`：SAST/依赖/secret/SBOM；
  - `cross-platform`：`ubuntu-latest` + `windows-latest` matrix，统一 bash，运行静态/契约门禁、eval gate、跨平台/安全/chaos/关键集成测试、runtime contract、真启动冒烟、前端 tsc/eslint/vitest/build 与浏览器 e2e smoke（`chat-sessions.spec.ts` + `workspace.spec.ts`）；
  - `quality`：mutation + 变更行覆盖 + runtime contract。
- 新增 `scripts/smoke_startup.py`：实际启动 `python -m polyopus serve`（临时 DB/workspace、随机端口、隔离 env），校验 `/healthz`、`/readyz`、前端静态 index、登录、`/auth/me`、创建会话与 turn 后由 embedded worker 完成（FakeModel），最终清理进程与临时目录。
- 新增 `tests/platform/test_cross_platform.py`：
  - 路径分隔符（`/`、`\`）与 unicode/空格路径、禁止路径穿越；
  - 只读连接 + 事务文件锁、关闭句柄后文件可重命名（Windows 文件占用回归）；
  - `_kill_process` 杀死子进程及其孙进程（POSIX 进程组 / Windows taskkill `/T`）；
  - `America/New_York` 夏令时前后偏移、不存在时间（春季 02:30）与重复时间（秋季 01:30 fold=0）的确定性调度语义。
- `scripts/check.py` 新增 `security-gate`、`runtime-contract`、`runtime-models`、`mutation-gate`、`startup-smoke` 步骤。

### 1.4 Runtime contract 发布门禁
- 新增 `tools/runtime_contract_gate.py`：进程内真实启动 FastAPI，校验 live OpenAPI 与 `schemas/api/runtime_openapi.json` 全量一致，并调用 `/healthz`、`/readyz`、登录、`/auth/me`、threads、agents 等真实接口，使用无依赖 JSON Schema 子集校验响应体（`$ref`/anyOf/oneOf/allOf/required/properties/additionalProperties/items/enum）。
- 同步修复 runtime contract 暴露的问题：
  - `Thread.lastMessageAt` schema 改为可空（新建会话实际返回 `null`），并重新生成 runtime OpenAPI / TypeScript 生成物；
  - `contracts/runtime_check.py` 的硬编码事件数 48 改为与 `schemas/events/index.json` 对齐（当前 61），并自动加入 `generated/py` 路径。

## 2. 本地验证结果（Windows 本机）

| 项目 | 结果 |
|---|---|
| `python tools/security_gate.py` | PASS：security tests 199（min 70），high risk 0，全部策略检查通过 |
| `python tools/mutation_gate.py` | PASS：10/10 killed，score 100%，`docs/reports/mutation-report.json` |
| `python tools/runtime_contract_gate.py` | PASS：live OpenAPI snapshot + 7 个真实端点/响应 schema 校验 |
| `python scripts/smoke_startup.py` | PASS：healthz/readyz/frontend-index/login/auth-me/turn-queued/embedded-worker-turn |
| `python -m contracts.runtime_check` | PASS：事件模型 + Ticket/TicketList/Attention + 负向校验 |
| 后端全量 pytest（`scripts/check.py` test 步骤） | 通过 |
| `python -m pytest tests/platform -q` | 15 passed（跨平台专项 + 门禁工具 + 真启动冒烟） |
| `ruff / mypy / lint-imports / DDL / schema / PG twin / errors / implemented / OpenAPI TS / capabilities / contracts / coverage` | 全部通过 |
| 前端 `tsc --noEmit` / `eslint .` / `vitest run` / `pnpm build` | 通过（194 passed，1 skipped；dist 已重建） |
| Playwright matrix e2e smoke（`chat-sessions.spec.ts` + `workspace.spec.ts`） | 17 passed |

说明：当前开发机无外网，Semgrep/Bandit/pip-audit/pnpm audit/Trivy/gitleaks 与 coverage.py 无法在本机在线安装执行；这些扫描与 `pytest-cov` 变更行门禁已写入 `.github/workflows/ci.yml` 的 `security` / `quality` job，并由 `tests/platform/test_lv3_03_gates.py` 校验配置/流程存在且合法。GitHub Actions 的双平台矩阵会在推送/PR 后实际执行；本机已验证 Windows 侧跨平台专项与启动冒烟。
