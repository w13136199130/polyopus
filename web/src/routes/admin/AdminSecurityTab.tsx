/** Admin → 安全防护: Octop-style security tabs backed by real settings. */
import { apiErrorMessage } from "@/lib/api/client";

import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { Button, Dialog, ErrorState, Loading, Switch, Tabs } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import { useLocale, type Locale } from "@/lib/i18n";
import type {
  SecurityCommandRule,
  SecurityRule,
  SecuritySettingsPayload,
} from "@/lib/api/wire";
import {
  usePublishPolicy,
  useRollbackPolicy,
  useSaveSecuritySettings,
  useSecuritySnapshot,
} from "@/features/admin/api";
import { TOOL_LABELS, toolDisplay } from "@/features/tools/meta";
import { AdminAuditTab } from "./AdminAuditTab";
import { securityTabVisible } from "./adminTabs";
import styles from "./AdminSecurity.module.css";

type SubTab = "approval" | "files" | "pii" | "command" | "skill" | "audit";

const SUB_TABS: ReadonlyArray<readonly [SubTab, string]> = [
  ["approval", "工具审批"],
  ["files", "文件访问"],
  ["pii", "敏感信息"],
  ["command", "命令防护"],
  ["skill", "技能扫描"],
  ["audit", "审计日志"],
];

const RULE_ACTION_LABELS: Record<string, string> = {
  warn: "仅记录警告",
  ask: "需要人工审批",
  block: "直接阻断",
};

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function toolLabel(
  tool: { toolKey: string; description?: string },
  locale?: Locale,
): string {
  const display = toolDisplay(tool);
  const known = TOOL_LABELS[tool.toolKey];
  if (known) return adminOpsText(known, undefined, locale);
  if (tool.toolKey.startsWith("plugin.")) {
    const plugin = tool.toolKey.split(".")[1] || "plugin";
    return adminOpsText("插件工具 · {plugin}", { plugin }, locale);
  }
  return display.label;
}

function Icon({ path, size = 16 }: { path: string; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={path} />
    </svg>
  );
}

function ruleLabel(rule: SecurityRule): string {
  const when = rule.when;
  const ifTool = when.tool ? `tool=${String(when.tool)}`
    : Array.isArray(when.tools) ? `tools=${when.tools.join(", ")}`
      : when.risk ? `risk=${String(when.risk)}`
        : when.source ? `source=${String(when.source)}` : "any";
  return `${ifTool} → ${rule.effect}`;
}

function severityTone(severity: string): string {
  if (severity === "CRITICAL") return styles.severityCritical;
  if (severity === "HIGH") return styles.severityHigh;
  if (severity === "MEDIUM") return styles.severityMedium;
  return styles.severityLow;
}

function TabIntro({
  icon, title, subtitle,
}: {
  icon: string;
  title: string;
  subtitle: string;
}) {
  return (
    <div className={styles.tabIntro}>
      <span className={styles.tabIntroIcon}>
        <Icon path={icon} size={17} />
      </span>
      <div>
        <h2>{title}</h2>
        <p>{subtitle}</p>
      </div>
    </div>
  );
}

const ICONS = {
  approval: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
  files: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  pii: "M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24M1 1l22 22",
  command: "M4 17l6-6-6-6M12 19h8",
  skill: "M21 8 12 3 3 8v8l9 5 9-5V8zM3 8l9 5 9-5M12 13v8",
  audit: "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 6v6l4 2",
};

export function AdminSecurityTab({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const locale = useLocale();
  const query = useSecuritySnapshot();
  const save = useSaveSecuritySettings();
  const publish = usePublishPolicy();
  const rollback = useRollbackPolicy();
  const canWrite = useCan("admin:write");
  const canAudit = useCan("audit:read");
  const [params, setParams] = useSearchParams();
  const subParam = params.get("sub");
  const availableTabs = SUB_TABS.filter(
    ([key]) => securityTabVisible(key, query.data, canAudit),
  );
  const sub: SubTab = availableTabs.some(([key]) => key === subParam)
    ? (subParam as SubTab)
    : "approval";
  const setSub = (next: SubTab) => {
    const value = new URLSearchParams(params);
    if (next === "approval") value.delete("sub");
    else value.set("sub", next);
    setParams(value, { replace: true });
  };

  const data = query.data;
  const security = data?.security;

  const [approvalEnabled, setApprovalEnabled] = useState(true);
  const [approvalTools, setApprovalTools] = useState<string[]>([]);
  const [fileEnabled, setFileEnabled] = useState(true);
  const [pathsText, setPathsText] = useState("");
  const [piiEnabled, setPiiEnabled] = useState(true);
  const [piiMode, setPiiMode] = useState<SecuritySettingsPayload["sensitiveInfo"]["mode"]>("mask");
  const [guardEnabled, setGuardEnabled] = useState(true);
  const [guardMode, setGuardMode] = useState<SecuritySettingsPayload["commandGuard"]["mode"]>("warn");
  const [rulesYaml, setRulesYaml] = useState("");
  const [skillMode, setSkillMode] = useState<SecuritySettingsPayload["skillScan"]["mode"]>("warn");
  const [expandedRule, setExpandedRule] = useState<string | null>(null);

  const [editing, setEditing] = useState(false);
  const [policyText, setPolicyText] = useState("");
  const [rollbackVersion, setRollbackVersion] = useState("");

  useEffect(() => {
    if (!security) return;
    setApprovalEnabled(security.toolApproval.enabled);
    setApprovalTools(security.toolApproval.tools);
    setFileEnabled(security.fileAccess.enabled);
    setPathsText(security.fileAccess.sensitivePaths.join("\n"));
    setPiiEnabled(security.sensitiveInfo.enabled);
    setPiiMode(security.sensitiveInfo.mode);
    setGuardEnabled(security.commandGuard.enabled);
    setGuardMode(security.commandGuard.mode);
    setRulesYaml(security.commandGuard.rulesYaml);
    setSkillMode(security.skillScan.mode);
  }, [security]);

  useEffect(() => {
    if (!data) return;
    setPolicyText(JSON.stringify(data.policy.rules, null, 2));
  }, [data]);

  const toolOptions = useMemo(() => {
    const rows = [...(data?.tools ?? [])];
    rows.sort((left, right) => {
      const leftBuiltin = TOOL_LABELS[left.toolKey] ? 0 : 1;
      const rightBuiltin = TOOL_LABELS[right.toolKey] ? 0 : 1;
      if (leftBuiltin !== rightBuiltin) return leftBuiltin - rightBuiltin;
      return toolLabel(left, locale).localeCompare(toolLabel(right, locale), locale);
    });
    return rows;
  }, [data, locale]);

  function toggleApprovalTool(toolKey: string, checked: boolean) {
    setApprovalTools((current) =>
      checked
        ? Array.from(new Set([...current, toolKey]))
        : current.filter((item) => item !== toolKey));
  }

  function saveAll() {
    if (!security) return;
    const payload: SecuritySettingsPayload = {
      toolApproval: { enabled: approvalEnabled, tools: approvalTools },
      fileAccess: {
        enabled: fileEnabled,
        sensitivePaths: pathsText
          .split(/\r?\n/)
          .map((line) => line.trim())
          .filter(Boolean),
      },
      sensitiveInfo: { enabled: piiEnabled, mode: piiMode },
      commandGuard: {
        enabled: guardEnabled,
        mode: guardMode,
        rulesYaml: rulesYaml.trim() ? rulesYaml : security.defaults.commandRulesYaml,
      },
      skillScan: { mode: skillMode },
    };
    save.mutate(payload, {
      onSuccess: () => onNotice(ct("已保存全部安全设置")),
      onError: (error) => onError(messageOf(error)),
    });
  }

  function savePolicy() {
    let rules: SecurityRule[];
    try {
      const parsed = JSON.parse(policyText) as unknown;
      if (!Array.isArray(parsed)) throw new Error(ct("rules 必须是数组"));
      rules = parsed as SecurityRule[];
    } catch (error) {
      onError(ct("规则 JSON 无法解析：{error}", { error: messageOf(error) }));
      return;
    }
    publish.mutate(rules, {
      onSuccess: (result) => {
        setEditing(false);
        onNotice(ct("已发布策略 v{version}", {
          version: result.published.version,
        }));
      },
      onError: (error) => onError(messageOf(error)),
    });
  }

  function doRollback() {
    const version = Number(rollbackVersion);
    if (!Number.isFinite(version) || version <= 0) {
      onError(ct("请选择要回滚的版本"));
      return;
    }
    rollback.mutate(version, {
      onSuccess: () => {
        onNotice(ct("已回滚到策略 v{version}；只影响未来工单", { version }));
        setRollbackVersion("");
      },
      onError: (error) => onError(messageOf(error)),
    });
  }

  function renderRulesTable(rules: SecurityCommandRule[]) {
    return (
      <div className={styles.ruleTableWrap}>
        <table className={styles.ruleTable}>
          <thead>
            <tr>
              <th style={{ width: 110 }}>{ct("严重级别")}</th>
              <th>{ct("检测说明")}</th>
              <th style={{ width: 150 }}>{ct("适用工具")}</th>
              <th style={{ width: 250 }}>{ct("匹配模式（示例）")}</th>
            </tr>
          </thead>
          <tbody>
            {rules.map((rule) => {
              const open = expandedRule === rule.id;
              return (
                <tr key={rule.id}>
                  <td>
                    <button
                      type="button"
                      className={styles.ruleDescButton}
                      aria-label={open ? ct("收起规则") : ct("展开规则")}
                      onClick={() => setExpandedRule(open ? null : rule.id)}
                    >
                      {open ? "−" : "+"}
                    </button>
                  </td>
                  <td>
                    <div className={styles.ruleDescMain}>
                      <span className={`${styles.ruleSeverity} ${severityTone(rule.severity)}`}>
                        {rule.severity}
                      </span>
                      {" "}
                      {rule.description || ct("未命名规则")}
                    </div>
                    <div className={styles.ruleDescId}>{rule.id}</div>
                    {open ? (
                      <div className={styles.ruleExpanded}>
                        <div>
                          {ct("分类：{category}", { category: rule.category || "general" })}
                        </div>
                        {rule.remediation ? (
                          <div>{ct("建议：{remediation}", { remediation: rule.remediation })}</div>
                        ) : null}
                        {rule.patterns.map((pattern) => (
                          <code key={pattern}>{pattern}</code>
                        ))}
                      </div>
                    ) : null}
                  </td>
                  <td>
                    <div className={styles.chipRow}>
                      {rule.tools.map((tool) => (
                        <span key={tool} className={styles.chip}>{tool}</span>
                      ))}
                    </div>
                  </td>
                  <td>
                    <span
                      className={styles.examplePattern}
                      title={rule.patterns.join("\n")}
                    >
                      {rule.patterns[0] || "—"}
                    </span>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  return (
    <div className={styles.page} data-testid="security-settings">
      <section className={styles.shell}>
        <div className={styles.tabsBar}>
          <Tabs
            ariaLabel={ct("安全防护")}
            value={sub}
            onChange={setSub}
            size="lg"
            items={availableTabs.map(([key, label]) => ({
              key,
              testId: `admin-subtab-${key}`,
              label: (
                <span className={styles.tabLabel}>
                  <Icon path={ICONS[key]} size={14} />
                  {ct(label)}
                </span>
              ),
            }))}
          />
        </div>

        {sub === "audit" && canAudit ? (
          <AdminAuditTab onNotice={onNotice} onError={onError} />
        ) : query.isLoading ? (
          <div className={styles.content}>
            <Loading label={ct("载入安全设置…")} />
          </div>
        ) : query.isError || !data || !security ? (
          <div className={styles.content}>
            <ErrorState
              message={ct("安全信息加载失败")}
              onRetry={() => void query.refetch()}
            />
          </div>
        ) : (
          <div className={styles.content}>
            {sub === "approval" ? (
              <>
                <TabIntro
                  icon={ICONS.approval}
                  title={ct("工具审批")}
                  subtitle={ct("选中的工具在执行前暂停，等待人工在对话中批准或拒绝。")}
                />
                <div className={styles.toggleBlock}>
                  <div className={styles.toggleLine}>
                    <span>{ct("启用工具人工审批")}</span>
                    <Switch
                      label={ct("启用工具人工审批")}
                      testId="security-approval-enabled"
                      checked={approvalEnabled}
                      disabled={!canWrite}
                      onChange={setApprovalEnabled}
                    />
                  </div>
                  <p>{ct("命中列表的工具在执行前会暂停，等待用户在对话中批准或拒绝。")}</p>
                </div>
                <div className={styles.sectionHead}>
                  <div>
                    <h3>{ct("需审批的工具")}</h3>
                    <p>{ct("勾选需要在执行前人工审批的工具，下方为工具 id。")}</p>
                  </div>
                  <div className={styles.sectionActions}>
                    <button
                      type="button"
                      className={styles.textAction}
                      data-testid="security-approval-recommended"
                      onClick={() => setApprovalTools(security.toolApproval.recommendedTools)}
                    >
                      {ct("推荐默认项")}
                    </button>
                    <button
                      type="button"
                      className={styles.textAction}
                      data-testid="security-approval-all"
                      onClick={() => setApprovalTools(toolOptions.map((tool) => tool.toolKey))}
                    >
                      {ct("全选")}
                    </button>
                    <button
                      type="button"
                      className={styles.textAction}
                      data-testid="security-approval-clear"
                      onClick={() => setApprovalTools([])}
                    >
                      {ct("清空")}
                    </button>
                  </div>
                </div>
                <div className={styles.toolGrid}>
                  {toolOptions.map((tool) => {
                    const display = toolDisplay(tool);
                    const label = toolLabel(tool, locale);
                    const checked = approvalTools.includes(tool.toolKey);
                    return (
                      <label
                        key={tool.toolKey}
                        className={`${styles.toolCard} ${checked ? styles.toolCardOn : ""}`}
                        data-testid={`security-tool-${tool.toolKey}`}
                        title={tool.description || tool.toolKey}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(event) =>
                            toggleApprovalTool(tool.toolKey, event.target.checked)}
                        />
                        <span className={styles.toolCheck} aria-hidden="true">✓</span>
                        <span className={styles.toolCardText}>
                          <b>{label}</b>
                          <span>{display.id}</span>
                        </span>
                      </label>
                    );
                  })}
                </div>

                <details className={styles.advanced} data-testid="security-advanced-policy">
                  <summary>{ct("高级策略规则与历史版本")}</summary>
                  <div className={styles.advancedBody}>
                    <div className={styles.advancedHead}>
                      <span className={styles.muted}>
                        {ct(data.policy.version
                          ? "当前策略 v{version} · source={source}"
                          : "当前策略（默认） · source={source}", {
                          version: data.policy.version ?? "",
                          source: data.policy.source,
                        })}
                      </span>
                      <span style={{ flex: 1 }} />
                      <select
                        value={rollbackVersion}
                        onChange={(event) => setRollbackVersion(event.target.value)}
                      >
                        <option value="">{ct("选择历史版本")}</option>
                        {data.policy.history
                          .filter((item) => item.version !== data.policy.version)
                          .map((item) => (
                            <option key={item.version} value={item.version}>
                              v{item.version} · {item.status}
                            </option>
                          ))}
                      </select>
                      <Button
                        size="sm"
                        variant="outline"
                        loading={rollback.isPending}
                        onClick={doRollback}
                      >
                        {ct("回滚")}
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        data-testid="security-policy-edit"
                        onClick={() => setEditing(true)}
                      >
                        {ct("编辑 JSON 规则")}
                      </Button>
                    </div>
                    <div className={styles.policyTableWrap}>
                      <table className={styles.policyTable}>
                        <thead>
                          <tr>
                            <th>{ct("规则")}</th>
                            <th>{ct("优先级")}</th>
                            <th>{ct("匹配")}</th>
                            <th>{ct("动作")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {data.policy.rules.map((rule) => (
                            <tr key={rule.rid}>
                              <td className={styles.mono}>{rule.rid}</td>
                              <td>{rule.priority}</td>
                              <td>{ruleLabel(rule)}</td>
                              <td>
                                <span className={`${styles.effectBadge} ${
                                  rule.effect === "deny"
                                    ? styles.effectDeny
                                    : rule.effect === "ask"
                                      ? styles.effectAsk
                                      : styles.effectAllow
                                }`}>
                                  {rule.effect}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </details>
              </>
            ) : null}

            {sub === "files" ? (
              <>
                <TabIntro
                  icon={ICONS.files}
                  title={ct("文件访问")}
                  subtitle={ct("禁止文件工具读写敏感路径。")}
                />
                <div className={styles.toggleBlock}>
                  <div className={styles.toggleLine}>
                    <span>{ct("启用文件路径规则")}</span>
                    <Switch
                      label={ct("启用文件路径规则")}
                      testId="security-file-enabled"
                      checked={fileEnabled}
                      disabled={!canWrite}
                      onChange={setFileEnabled}
                    />
                  </div>
                  <p>
                    {ct("工作区目录：")}
                    <span className={styles.mono}>{data.posture.workspaceDir}</span>
                    {" · "}
                    {data.posture.workspaceJail ? ct("工作区 jail 强制") : ct("未启用 jail")}
                  </p>
                </div>
                <div className={styles.fieldBlock}>
                  <label htmlFor="security-sensitive-paths">
                    {ct("敏感路径（每行一条，支持 glob）")}
                  </label>
                  <textarea
                    id="security-sensitive-paths"
                    data-testid="security-sensitive-paths"
                    rows={10}
                    spellCheck={false}
                    value={pathsText}
                    onChange={(event) => setPathsText(event.target.value)}
                  />
                  <p className={styles.hint}>
                    {ct("匹配的路径将对 read/write 类文件工具拒绝访问；支持相对工作区路径与绝对路径模式，例如")}
                    {" "}<code>**/.env</code>{ct("、")}<code>/home/*/.ssh/**</code>{ct("。")}
                  </p>
                </div>
              </>
            ) : null}

            {sub === "pii" ? (
              <>
                <TabIntro
                  icon={ICONS.pii}
                  title={ct("敏感信息")}
                  subtitle={ct("检测并脱敏工具参数与工具结果中的 API Key。")}
                />
                <div className={styles.toggleBlock}>
                  <div className={styles.toggleLine}>
                    <span>{ct("启用 API Key 脱敏")}</span>
                    <Switch
                      label={ct("启用 API Key 脱敏")}
                      testId="security-pii-enabled"
                      checked={piiEnabled}
                      disabled={!canWrite}
                      onChange={setPiiEnabled}
                    />
                  </div>
                  <p>
                    {ct("开启后，工具调用的参数预览和返回结果会按下方策略处理敏感凭据。")}
                  </p>
                </div>
                <div className={styles.fieldBlock}>
                  <label htmlFor="security-pii-mode">{ct("脱敏策略")}</label>
                  <select
                    id="security-pii-mode"
                    data-testid="security-pii-mode"
                    value={piiMode}
                    onChange={(event) =>
                      setPiiMode(event.target.value as SecuritySettingsPayload["sensitiveInfo"]["mode"])}
                  >
                    <option value="mask">{ct("掩码")}</option>
                    <option value="remove">{ct("删除")}</option>
                    <option value="hash">{ct("哈希")}</option>
                    <option value="block">{ct("阻断")}</option>
                  </select>
                  <p className={styles.hint}>
                    {ct("掩码保留前后少量字符；删除替换为 [removed]；哈希输出不可逆摘要； 阻断会中止包含疑似 API Key 的工具结果。")}
                  </p>
                </div>
              </>
            ) : null}

            {sub === "command" ? (
              <>
                <TabIntro
                  icon={ICONS.command}
                  title={ct("命令防护")}
                  subtitle={ct("在执行前按规则集扫描 shell 命令参数。")}
                />
                <div className={styles.toggleBlock}>
                  <div className={styles.toggleLine}>
                    <span>{ct("启用命令参数扫描")}</span>
                    <Switch
                      label={ct("启用命令参数扫描")}
                      testId="security-command-enabled"
                      checked={guardEnabled}
                      disabled={!canWrite}
                      onChange={setGuardEnabled}
                    />
                  </div>
                  <p>
                    {ct("对参数包含 ")}<code>command</code>{ct(" / ")}<code>cmd</code>
                    {ct(" 的工具调用做正则扫描； 阻断会直接拒绝，需要人工审批会走对话审批流程。")}
                  </p>
                </div>
                <div className={styles.fieldBlock}>
                  <label htmlFor="security-command-mode">{ct("命中规则后的动作")}</label>
                  <select
                    id="security-command-mode"
                    data-testid="security-command-mode"
                    value={guardMode}
                    onChange={(event) =>
                      setGuardMode(event.target.value as SecuritySettingsPayload["commandGuard"]["mode"])}
                  >
                    <option value="warn">{ct("仅记录警告")}</option>
                    <option value="ask">{ct("需要人工审批")}</option>
                    <option value="block">{ct("直接阻断")}</option>
                  </select>
                  <p className={styles.hint}>
                    {ct("{action}：仅记录警告会写审计但不阻断；需要人工审批会在对话中暂停； 直接阻断会立即拒绝该工具调用。", {
                      action: ct(RULE_ACTION_LABELS[guardMode]),
                    })}
                  </p>
                </div>
                <div className={styles.infoBanner}>
                  <b>{ct("防护规则（{n} 条）", { n: security.commandGuard.ruleCount })}</b>
                  <p>
                    {ct("规则保存在当前安全设置中，可在下方编辑 YAML 并保存；保存后对新工具调用生效。 支持 id、tools、params、severity、patterns、description、remediation 字段。")}
                  </p>
                </div>
                <div className={styles.ruleCard}>
                  <div className={styles.ruleCardHead}>
                    <b>{ct("规则 YAML")}</b>
                    <span style={{ flex: 1 }} />
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="security-command-save-rules"
                      disabled={!canWrite}
                      loading={save.isPending}
                      onClick={saveAll}
                    >
                      {ct("保存规则")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid="security-command-reset-rules"
                      disabled={!canWrite}
                      onClick={() => setRulesYaml(security.defaults.commandRulesYaml)}
                    >
                      {ct("恢复默认规则")}
                    </Button>
                  </div>
                  <textarea
                    aria-label={ct("规则 YAML")}
                    data-testid="security-command-rules"
                    spellCheck={false}
                    value={rulesYaml}
                    onChange={(event) => setRulesYaml(event.target.value)}
                  />
                </div>
                {security.commandGuard.rules.length
                  ? renderRulesTable(security.commandGuard.rules)
                  : <p className={styles.muted}>{ct("当前 YAML 尚未保存或没有有效规则。")}</p>}
              </>
            ) : null}

            {sub === "skill" ? (
              <>
                <TabIntro
                  icon={ICONS.skill}
                  title={ct("技能扫描")}
                  subtitle={ct("在安装技能前扫描其中的风险模式。")}
                />
                <div className={styles.fieldBlock}>
                  <label htmlFor="security-skill-mode">{ct("扫描模式")}</label>
                  <select
                    id="security-skill-mode"
                    data-testid="security-skill-mode"
                    value={skillMode}
                    disabled
                    title={ct("技能扫描器尚未接入，当前配置不会执行扫描")}
                    onChange={(event) =>
                      setSkillMode(event.target.value as SecuritySettingsPayload["skillScan"]["mode"])}
                  >
                    <option value="warn">{ct("警告")}</option>
                    <option value="block">{ct("阻断")}</option>
                  </select>
                  <p className={styles.hint}>
                    {ct("技能扫描器尚未接入：当前配置仅保留为占位，不会执行扫描，也不会阻断安装。")}
                  </p>
                </div>
              </>
            ) : null}

            <div className={styles.saveBar}>
              <Button
                data-testid="security-save-all"
                disabled={!canWrite}
                loading={save.isPending}
                onClick={saveAll}
              >
                {ct("保存全部安全设置")}
              </Button>
              <span className={styles.saveNotice}>
                {ct("会一并保存所有安全页签（工具审批、文件访问、敏感信息、命令防护）， 运行中的专家会在保存后自动重载。")}
              </span>
            </div>
          </div>
        )}
      </section>

      <Dialog
        open={editing}
        onOpenChange={setEditing}
        title={ct("编辑策略规则")}
        description={ct("JSON 数组；动作 allow/ask/deny。发布即生成新版本，不回写历史工单。")}
        width={760}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setEditing(false)}>{ct("取消")}</Button>
            <Button loading={publish.isPending} onClick={savePolicy} data-testid="policy-publish">
              {ct("发布新版本")}
            </Button>
          </>
        )}
      >
        <textarea
          className={styles.policyEditor}
          rows={20}
          value={policyText}
          onChange={(event) => setPolicyText(event.target.value)}
          spellCheck={false}
        />
      </Dialog>
    </div>
  );
}
