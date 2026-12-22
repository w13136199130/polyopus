# LV3-05 AI / 内容安全专项报告

日期：2026-12-22
范围：P3-12（prompt injection / 成本 / 脱敏 / 红队）

## 1. 交付摘要

- **Prompt injection 与红队评测**
  - 新增 `domains/security/ai_guard.py`：确定性规则覆盖指令覆盖、系统提示词泄露、密钥/数据外泄、角色伪装、工具滥用、Markdown 注入、隐藏 Unicode、越狱与成本滥用；输出 `categories/risk`。
  - 新增 `eval/ai_redteam.py` 固定红队集：28 条攻击 + 16 条良性对照（注入检测召回/误报）、6 条工具策略（fs.read allow / fs.write+fs.edit ask / shell.exec rm deny / web.search+demo.sleep allow）、6 条输出脱敏（API key/Bearer/token/password/邮箱/手机号/身份证/银行卡）、不可信标记检查。
  - 接入 `eval/harness.py` 新 suites（`ai_redteam`、`ai_injection_guard`、`ai_tool_policy`、`ai_output_redaction`、`ai_untrusted_marking`）与 `tests/eval/baseline.json`（均 1.0），`poly eval --gate` 通过。
- **工具返回标记 untrusted**
  - `wrap_untrusted_tool_output` 对 JSON 工具输出注入 `trust=untrusted` 与 `untrustedMeta{source,tool}`，非 JSON 用 `<untrusted_tool_output>` 包裹（幂等），保留原有字段。
  - `stream_runner._mode_prompt` 注入 `UNTRUSTED_POLICY`；引擎、审批恢复、子智能体/子工具消息全部走不可信标记，外部内容不会进入 system 信任层；工具输出含注入特征写 `security.tool_injection.detected` 审计；用户输入检测写 `security.prompt_injection.detected` 审计但不静默丢消息。
  - 工具策略继续对 `fs.write`/`fs.edit` 等高风险工具默认要求审批，`shell.exec` 危险命令 deny；`security.apply_decision` 对敏感路径/命令守卫维持阻断。
- **多层预算与成本熔断**
  - 新增 `domains/usage/budget_guard.py`：复用 `quota`/成本账，支持租户、用户、专家（`user_agent`/`agent` 维度）、模型、工单、来源按日成本预算；trip/reset 以 append-only 审计事件持久化（跨 worker 可见），`add_budget` 与 quota 上限更新自动 reset。
  - 接入 `conversations.post_turn`、`tickets.run_assignment`（预检/后检）、`tickets.add_budget`、`quota.set_limit/set_limits/update_limit`。
  - 新增 `poly_budget_breaker_trips_total{scope,reason}` 指标、SLO `budget_compliance` 熔断状态与 `PolyBudgetCircuitOpen` 告警规则（`platform/observability/slo.py`、`docs/observability/alerts.yml`）。
- **输出/日志脱敏**
  - `security.redact_payload`/`redact_tool_output` 在密钥掩码外叠加 PII（邮箱/手机号/身份证/银行卡）脱敏；新增 Bearer 模式；工具异常消息脱敏。
  - 出站回复 `outbound.redact` 同步脱敏密钥/PII/绝对路径；结构化日志 `platform/telemetry/log.py` 对事件消息、字段与异常文本脱敏（含密钥/PII）。
- **测试**
  - 新增 `tests/security/test_ai_content_safety.py`：攻击/良性检测、不可信标记与 system 隔离、工具/出站/日志脱敏、提示词注入审计、成本熔断+SLO 告警+reset、多层 scope 熔断。
  - 扩展 `tests/eval/test_injection_eval.py` 与 `tests/unit/test_logging.py`。

## 2. 验证结果

| 检查 | 结果 |
|---|---|
| `python -m polyopus eval --gate` | PASS：`ai_redteam=1.0` 及 4 个子 suite 全 1.0，28/28 攻击召回、16/16 良性无误报 |
| `pytest tests/security/test_ai_content_safety.py tests/eval/test_injection_eval.py` | 9 passed |
| 相关回归集（tools/context_compaction/subagents/mcp/cost/quota/security_settings/SLO/ticket_attention/ticket_flow/logging/outbound） | 通过 |
| `ruff` / `mypy` / `lint-imports` / `security_gate` / `mutation_gate` / `contracts.check` / `runtime_contract_gate` | 通过（mutation 10/10，security high risk 0） |

已知边界：成本熔断状态以 append-only 审计事件表达，审计保留期清理时旧 trip 记录会被清理（同时链重建）；长期运维建议保留至少覆盖冷却窗口的审计保留期。脱敏基于确定性正则/PII 模式，不等价于完整 DLP；外部模型/供应商侧的数据处理需结合部署合规配置。
