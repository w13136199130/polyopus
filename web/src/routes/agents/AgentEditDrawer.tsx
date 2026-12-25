/** Expert edit drawer: one scrollable form plus advanced file/version/test panels. */

import { useEffect, useState } from "react";
import { Button, Dialog, Drawer } from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { agents as agentsApi } from "@/lib/api/endpoints";
import type { AgentRow } from "@/lib/api/wire";
import type { AgentBudgetLimit } from "@/lib/api/openapi.gen";
import {
  useAgentBudget,
  useAgentFiles,
  useAgentVersion,
  useAgentVersions,
  useDeleteAgentFile,
  useRollbackAgent,
  useSaveAgentBudget,
  useSaveAgentFile,
  useTestAgent,
  useUpdateAgent,
} from "@/features/agents/api";
import { useStorageOptions } from "@/features/admin/api";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import { expertText, useExpertT } from "@/lib/expertI18n";
import styles from "./AgentsPage.module.css";

const AVATARS = ["🤖", "🧑‍💻", "🧠", "🛠️", "📣", "🔎", "📚", "🎨", "📊", "🧩"];
const COLORS = ["#e11d48", "#7c3aed", "#2563eb", "#0891b2", "#059669", "#d97706", "#475569", "#db2777"];

interface Props {
  agent: AgentRow | null;
  open: boolean;
  initialSection?: "basic" | "test";
  onOpenChange: (open: boolean) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}

export function AgentEditDrawer({
  agent, open, initialSection, onOpenChange, onNotice, onError,
}: Props) {
  const ct = useExpertT();
  const canWriteBase = useCan("agent:write");
  const { user } = useSession();
  const canWrite = canWriteBase
    && (!agent || agent.createdBy === user?.userId);
  const update = useUpdateAgent();
  const test = useTestAgent();
  const filesQuery = useAgentFiles(agent?.agentId ?? null);
  const saveFile = useSaveAgentFile(agent?.agentId ?? "");
  const deleteFile = useDeleteAgentFile(agent?.agentId ?? "");
  const versionsQuery = useAgentVersions(agent?.agentId ?? null);
  const rollback = useRollbackAgent(agent?.agentId ?? "");
  const versionQuery = useAgentVersion(agent?.agentId ?? null, null);
  const storageOptions = useStorageOptions();
  const budgetQuery = useAgentBudget(agent?.agentId ?? null);
  const saveBudget = useSaveAgentBudget(agent?.agentId ?? "");

  const [name, setName] = useState("");
  const [avatar, setAvatar] = useState("");
  const [color, setColor] = useState("");
  const [tagline, setTagline] = useState("");
  const [storageBackendId, setStorageBackendId] = useState("");
  const [description, setDescription] = useState("");
  const [model, setModel] = useState("");
  const [prompt, setPrompt] = useState("");
  const [baseline, setBaseline] = useState("");
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [activeFile, setActiveFile] = useState<string | null>(null);
  const [fileDraft, setFileDraft] = useState("");
  const [fileBaseline, setFileBaseline] = useState("");
  const [newFile, setNewFile] = useState("");
  const [testMessage, setTestMessage] = useState(() => expertText("你好，介绍一下你自己"));
  const [pendingRollback, setPendingRollback] = useState<number | null>(null);
  const [budgetDraft, setBudgetDraft] = useState<AgentBudgetLimit[]>([]);
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const [filesOpen, setFilesOpen] = useState(false);
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [testOpen, setTestOpen] = useState(false);

  useEffect(() => {
    if (!agent) return;
    const next = {
      name: agent.name,
      avatar: agent.avatar ?? "",
      color: agent.color ?? "",
      tagline: agent.tagline ?? "",
      storageBackendId: agent.storageBackendId ?? "",
      description: agent.description ?? "",
      model: agent.draftModel || agent.model || "",
      prompt: agent.draftSystemPrompt ?? agent.systemPrompt,
    };
    setName(next.name);
    setAvatar(next.avatar);
    setColor(next.color);
    setTagline(next.tagline);
    setStorageBackendId(next.storageBackendId);
    setDescription(next.description);
    setModel(next.model);
    setPrompt(next.prompt);
    setBaseline(JSON.stringify(next));
  }, [agent]);

  useEffect(() => {
    if (!open) return;
    setActiveFile(null);
    setFileDraft("");
    setFileBaseline("");
    setPendingRollback(null);
    setMoreOpen(initialSection === "test");
    setTestOpen(initialSection === "test");
    setFilesOpen(false);
    setVersionsOpen(false);
  }, [open, initialSection, agent?.agentId]);

  useEffect(() => {
    setBudgetDraft([]);
    setBudgetError(null);
  }, [agent?.agentId]);

  useEffect(() => {
    if (!budgetQuery.data) return;
    setBudgetDraft(budgetQuery.data.limits.map((item) => ({
      metric: item.metric, window: item.window, limit: item.limit,
    })));
  }, [budgetQuery.data]);

  useEffect(() => {
    const items = filesQuery.data?.items ?? [];
    if (activeFile === null && items.length > 0) {
      setActiveFile(items[0].name);
      setFileDraft(items[0].content);
      setFileBaseline(items[0].content);
      return;
    }
    const current = items.find((item) => item.name === activeFile);
    if (current && fileDraft === fileBaseline && current.content !== fileBaseline) {
      setFileDraft(current.content);
      setFileBaseline(current.content);
    }
  }, [filesQuery.data, activeFile, fileDraft, fileBaseline]);

  const draft = JSON.stringify({
    name, avatar, color, tagline, storageBackendId,
    description, model, prompt,
  });
  const fileDirty = activeFile !== null && fileDraft !== fileBaseline;
  const dirty = (baseline !== "" && draft !== baseline) || fileDirty;

  if (!agent) return null;

  function handleOpenChange(next: boolean) {
    if (!next && dirty) {
      setConfirmDiscard(true);
      return;
    }
    onOpenChange(next);
  }

  function uploadAvatar(file: File) {
    if (file.size > 256 * 1024) {
      onError(ct("头像图片不能超过 256KB"));
      return;
    }
    if (!file.type.startsWith("image/")) {
      onError(ct("请选择图片文件"));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => setAvatar(String(reader.result ?? ""));
    reader.onerror = () => onError(ct("读取头像失败"));
    reader.readAsDataURL(file);
  }

  async function saveDraft() {
    if (!agent) return;
    try {
      await update.mutateAsync({
        agentId: agent.agentId,
        body: {
          name, avatar, color, tagline, storageBackendId,
          description, model, systemPrompt: prompt,
        },
      });
      setBaseline(draft);
      onNotice(ct("已保存 {name} 草稿", { name }));
    } catch (err) {
      onError(err instanceof Error ? err.message : ct("保存失败"));
    }
  }

  async function exportBundle() {
    if (!agent) return;
    try {
      const data = await agentsApi.exportPoly(agent.agentId);
      const blob = new Blob([JSON.stringify(data, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${agent.name || agent.agentId}.poly`;
      anchor.click();
      URL.revokeObjectURL(url);
      onNotice(ct("已导出专家配置 .poly（不含密钥/通道/记忆）"));
    } catch (err) {
      onError(err instanceof Error ? err.message : ct("导出失败"));
    }
  }

  async function saveBudgetNow() {
    try {
      await saveBudget.mutateAsync({ limits: budgetDraft });
      setBudgetError(null);
      onNotice(ct("已保存专家预算"));
    } catch (err) {
      const message = err instanceof Error ? err.message : ct("保存预算失败");
      setBudgetError(message);
      onError(message);
    }
  }

  async function saveFileNow() {
    if (!activeFile) return;
    try {
      const saved = await saveFile.mutateAsync({ name: activeFile, content: fileDraft });
      setFileBaseline(saved.content);
      setFileDraft(saved.content);
      onNotice(ct("已保存 {name}", { name: activeFile }));
    } catch (err) {
      onError(err instanceof Error ? err.message : ct("保存文件失败"));
    }
  }

  async function removeActiveFile() {
    if (!activeFile) return;
    try {
      await deleteFile.mutateAsync(activeFile);
      setActiveFile(null);
      setFileDraft("");
      setFileBaseline("");
      onNotice(ct("已删除 {name}", { name: activeFile }));
    } catch (err) {
      onError(err instanceof Error ? err.message : ct("删除文件失败"));
    }
  }

  async function confirmRollback() {
    if (pendingRollback === null) return;
    try {
      await rollback.mutateAsync(pendingRollback);
      onNotice(ct("已回滚到 v{version}（草稿），发布后生效", { version: pendingRollback }));
      setPendingRollback(null);
    } catch (err) {
      onError(err instanceof Error ? err.message : ct("回滚失败"));
    }
  }

  async function runTest() {
    if (!agent) return;
    try {
      const turn = await test.mutateAsync({
        agentId: agent.agentId, message: testMessage,
      });
      onNotice(ct("测试对话已创建：{id}…", { id: turn.threadId.slice(0, 14) }));
    } catch (err) {
      onError(err instanceof Error ? err.message : ct("测试失败"));
    }
  }

  const version = versionQuery.data;

  return (
    <>
      <Drawer
        open={open}
        onOpenChange={handleOpenChange}
        title={ct("编辑专家 · {name}", { name: agent.name })}
        description={ct("草稿可改；发布生成不可变新版本，旧会话继续锁定旧版本。")}
        width={620}
        footer={(
          <>
            <Button
              variant="ghost"
              data-testid="agent-export-bundle"
              onClick={() => void exportBundle()}
            >
              {ct("导出配置")}
            </Button>
            <Button variant="secondary" onClick={() => handleOpenChange(false)}>
              {ct("取消")}
            </Button>
            <Button
              data-testid="agent-save-draft"
              disabled={!canWrite}
              loading={update.isPending}
              onClick={() => void saveDraft()}
            >
              {ct("保存草稿")}
            </Button>
          </>
        )}
      >
        <div className={styles.editForm} data-testid="agent-section-basic">
          <div className={styles.editSummary}>
            <span className={styles.editAvatar}>
              {agent.name.slice(0, 1).toUpperCase()}
            </span>
            <div>
              <b>{agent.name}</b>
              <small>{agent.agentId}</small>
            </div>
            <span className={styles.spacer} />
            <span className={styles.model}>
              {agent.status === "published"
                ? ct("已发布 v{version}", { version: agent.version })
                : ct("草稿")}
            </span>
          </div>

          <div className={styles.field}>
            <span>{ct("头像")}</span>
            <div className={styles.avatarPicker}>
              {avatar.startsWith("data:image/") ? (
                <img className={styles.avatarPreview} src={avatar} alt={ct("头像预览")} />
              ) : null}
              <label className={styles.avatarUpload}>
                {ct("上传图片")}
                <input
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  data-testid="agent-avatar-upload"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) uploadAvatar(file);
                    event.target.value = "";
                  }}
                />
              </label>
              <button
                type="button"
                className={`${styles.avatarOption} ${avatar === "" ? styles.avatarOptionOn : ""}`}
                data-testid="agent-avatar-option"
                data-avatar="initial"
                onClick={() => setAvatar("")}
              >
                {name.slice(0, 1).toUpperCase() || "A"}
              </button>
              {AVATARS.map((item) => (
                <button
                  key={item}
                  type="button"
                  className={`${styles.avatarOption} ${avatar === item ? styles.avatarOptionOn : ""}`}
                  data-testid="agent-avatar-option"
                  data-avatar={item}
                  onClick={() => setAvatar(item)}
                >
                  {item}
                </button>
              ))}
              {avatar.startsWith("data:image/") ? (
                <button
                  type="button"
                  className={styles.avatarOption}
                  data-testid="agent-avatar-remove"
                  title={ct("移除图片")}
                  onClick={() => setAvatar("")}
                >
                  ×
                </button>
              ) : null}
            </div>
          </div>

          <div className={styles.field}>
            <span>{ct("卡片配色")}</span>
            <div className={styles.colorPicker}>
              <button
                type="button"
                className={`${styles.colorOption} ${color === "" ? styles.colorOptionOn : ""}`}
                data-testid="agent-color-option"
                data-color="default"
                title={ct("默认配色")}
                onClick={() => setColor("")}
              />
              {COLORS.map((item) => (
                <button
                  key={item}
                  type="button"
                  className={`${styles.colorOption} ${color === item ? styles.colorOptionOn : ""}`}
                  data-testid="agent-color-option"
                  data-color={item}
                  style={{ background: item }}
                  title={item}
                  onClick={() => setColor(item)}
                />
              ))}
            </div>
          </div>

          <label className={styles.field}>
            <span>{ct("标签语")}</span>
            <input
              data-testid="agent-drawer-tagline"
              value={tagline}
              disabled={!canWrite}
              maxLength={160}
              placeholder={ct("一句话说明这个专家擅长什么")}
              onChange={(event) => setTagline(event.target.value)}
            />
          </label>

          {dirty ? (
            <div className={styles.dirtyBar} data-testid="agent-dirty">
              {ct("未保存的修改 · 关闭前会确认")}
            </div>
          ) : null}

          <label className={styles.field}>
            <span>{ct("名称 *")}</span>
            <input
              data-testid="agent-drawer-name"
              value={name}
              disabled={!canWrite}
              maxLength={100}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("描述")}</span>
            <textarea
              data-testid="agent-drawer-desc"
              value={description}
              disabled={!canWrite}
              rows={3}
              onChange={(event) => setDescription(event.target.value)}
            />
            <small className={styles.fieldHint}>{ct("用于专家卡片和对话选择器。")}</small>
          </label>
          <label className={styles.field}>
            <span>{ct("默认模型")}</span>
            <input
              data-testid="agent-drawer-model"
              value={model}
              disabled={!canWrite}
              placeholder={ct("留空使用实例默认模型")}
              onChange={(event) => setModel(event.target.value)}
            />
          </label>
          <label className={styles.field} data-testid="agent-section-prompt">
            <span>{ct("系统提示词")}</span>
            <textarea
              data-testid="agent-drawer-prompt"
              value={prompt}
              disabled={!canWrite}
              rows={8}
              onChange={(event) => setPrompt(event.target.value)}
            />
          </label>
          <GroupGrantPicker
            resourceType="agent"
            resourceKey={agent?.agentId ?? null}
            canEdit={canWrite}
            onNotice={onNotice}
            onError={onError}
          />

          <div className={`${styles.storageGrid} ${styles.storageFields}`}>
            <label className={styles.field}>
              <span>{ct("存储后端")}</span>
              <select
                data-testid="agent-storage-backend"
                value={storageBackendId}
                disabled={!canWrite}
                onChange={(event) => setStorageBackendId(event.target.value)}
              >
                <option value="">{ct("跟随实例默认")}</option>
                {storageBackendId
                  && !(storageOptions.data?.items ?? []).some(
                    (item) => item.backendId === storageBackendId,
                  ) ? (
                    <option value={storageBackendId}>
                      {agent.storageBackend || storageBackendId}
                    </option>
                  ) : null}
                {(storageOptions.data?.items ?? []).map((item) => (
                  <option
                    key={item.backendId}
                    value={item.backendId}
                    disabled={item.status !== "active"}
                  >
                    {item.name} · {item.kind === "s3" ? ct("S3 兼容") : ct("本地目录")}
                    {item.status !== "active" ? ct("（不可用）") : ""}
                  </option>
                ))}
              </select>
            </label>
            <div className={styles.field}>
              <span>{ct("存储根目录")}</span>
              <div
                className={styles.readonlyField}
                data-testid="agent-storage-root"
                title={agent.storageRoot}
              >
                {agent.storageRoot || "—"}
              </div>
            </div>
            <div className={styles.field}>
              <span>{ct("工作区目录")}</span>
              <div
                className={styles.readonlyField}
                data-testid="agent-storage-workspace"
                title={agent.workspaceDir}
              >
                {agent.workspaceDir || "—"}
              </div>
            </div>
          </div>
          <small className={styles.fieldHint}>
            {ct("切换存储后端后，专家工作区会从新后端读取；原后端里的文件不会自动迁移，也不会出现在新后端。专家配置与发布快照始终保存在实例工作区。")}
          </small>

          <button
            type="button"
            className={styles.moreConfigToggle}
            data-testid="agent-more-config"
            onClick={() => setMoreOpen((open) => !open)}
          >
            {ct("更多配置")}
            <span>{moreOpen ? ct("收起") : ct("展开")}</span>
          </button>

          {moreOpen ? (
            <div className={styles.moreConfig}>
              <details data-testid="agent-section-budget">
                <summary>{ct("预算 · {n} 项", { n: budgetDraft.length })}</summary>
                <div className={styles.budgetPane}>
                  <p className={styles.fieldHint}>
                    {ct("按专家限制 tokens / 成本 / 请求数；0 表示不限，清空列表可清除预算。")}
                  </p>
                  {budgetQuery.isLoading ? (
                    <p className={styles.muted}>{ct("载入预算…")}</p>
                  ) : null}
                  {budgetDraft.map((row, index) => {
                    const used = budgetQuery.data?.limits[index];
                    return (
                      <div
                        key={`${index}-${row.metric}-${row.window}`}
                        className={styles.budgetRow}
                        data-testid="agent-budget-row"
                      >
                        <select
                          aria-label={ct("预算 {n} 指标", { n: index + 1 })}
                          value={row.metric}
                          disabled={!canWrite}
                          onChange={(event) => setBudgetDraft((current) =>
                            current.map((item, idx) => idx === index
                              ? {
                                ...item,
                                metric: event.target.value as AgentBudgetLimit["metric"],
                              }
                              : item))}
                        >
                          <option value="tokens">tokens</option>
                          <option value="cost">cost</option>
                          <option value="requests">requests</option>
                        </select>
                        <select
                          aria-label={ct("预算 {n} 窗口", { n: index + 1 })}
                          value={row.window}
                          disabled={!canWrite}
                          onChange={(event) => setBudgetDraft((current) =>
                            current.map((item, idx) => idx === index
                              ? {
                                ...item,
                                window: event.target.value as AgentBudgetLimit["window"],
                              }
                              : item))}
                        >
                          <option value="day">day</option>
                          <option value="month">month</option>
                          <option value="absolute">absolute</option>
                        </select>
                        <input
                          type="number"
                          min={0}
                          aria-label={ct("预算 {n} 上限", { n: index + 1 })}
                          value={row.limit}
                          disabled={!canWrite}
                          onChange={(event) => setBudgetDraft((current) =>
                            current.map((item, idx) => idx === index
                              ? { ...item, limit: Math.max(0, Number(event.target.value) || 0) }
                              : item))}
                        />
                        {used ? (
                          <small className={styles.budgetUsed}>
                            {ct("已用 {used}{remaining}", {
                              used: used.used,
                              remaining: used.remaining !== null && used.remaining !== undefined
                                ? ct(" / 剩余 {n}", { n: used.remaining }) : "",
                            })}
                          </small>
                        ) : null}
                        <button
                          type="button"
                          aria-label={ct("移除预算 {n}", { n: index + 1 })}
                          disabled={!canWrite}
                          onClick={() => setBudgetDraft((current) =>
                            current.filter((_, idx) => idx !== index))}
                        >
                          ×
                        </button>
                      </div>
                    );
                  })}
                  <div className={styles.budgetActions}>
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="agent-budget-add"
                      disabled={!canWrite || budgetDraft.length >= 50}
                      onClick={() => setBudgetDraft((current) => [
                        ...current,
                        { metric: "tokens", window: "day", limit: 0 },
                      ])}
                    >
                      {ct("添加预算")}
                    </Button>
                    <Button
                      size="sm"
                      data-testid="agent-budget-save"
                      disabled={!canWrite}
                      loading={saveBudget.isPending}
                      onClick={() => void saveBudgetNow()}
                    >
                      {ct("保存预算")}
                    </Button>
                  </div>
                  {budgetError ? (
                    <p className={styles.budgetError} role="alert">{budgetError}</p>
                  ) : null}
                </div>
              </details>

              <details
                open={filesOpen}
                onToggle={(event) => setFilesOpen(event.currentTarget.open)}
              >
                <summary data-testid="agent-section-files">{ct("配置文件 · {n}", { n: filesQuery.data?.items.length ?? 0 })}</summary>
                {filesQuery.isLoading ? (
                  <p className={styles.muted}>{ct("载入配置文件…")}</p>
                ) : (
                  <div className={styles.filePane}>
                    <div className={styles.fileList}>
                      {(filesQuery.data?.items ?? []).map((file) => (
                        <button
                          key={file.name}
                          type="button"
                          className={`${styles.fileItem} ${
                            activeFile === file.name ? styles.fileActive : ""
                          }`}
                          data-testid="agent-file-row"
                          onClick={() => {
                            setActiveFile(file.name);
                            setFileDraft(file.content);
                            setFileBaseline(file.content);
                          }}
                        >
                          {file.name}
                        </button>
                      ))}
                      <form
                        className={styles.fileNew}
                        onSubmit={(event) => {
                          event.preventDefault();
                          const next = newFile.trim();
                          if (!next) return;
                          setActiveFile(next);
                          setFileDraft("");
                          setNewFile("");
                        }}
                      >
                        <input
                          data-testid="agent-file-new-name"
                          value={newFile}
                          maxLength={100}
                          placeholder={ct("新文件名，如 USER.md")}
                          onChange={(event) => setNewFile(event.target.value)}
                        />
                        <Button
                          size="sm"
                          variant="ghost"
                          type="submit"
                          data-testid="agent-file-create"
                          disabled={!newFile.trim()}
                        >
                          {ct("新建")}
                        </Button>
                      </form>
                    </div>
                    <div className={styles.fileEditor}>
                      {activeFile ? (
                        <>
                          <div className={styles.fileHeader}>
                            <b>{activeFile}</b>
                            <span className={styles.spacer} />
                            <Button
                              size="sm"
                              variant="ghost"
                              className={styles.danger}
                              data-testid="agent-file-delete"
                              disabled={!canWrite}
                              onClick={() => void removeActiveFile()}
                            >
                              {ct("删除")}
                            </Button>
                          </div>
                          <textarea
                            className={styles.fileContent}
                            data-testid="agent-file-content"
                            value={fileDraft}
                            disabled={!canWrite}
                            onChange={(event) => setFileDraft(event.target.value)}
                          />
                          <div className={styles.fileFooter}>
                            <span className={fileDirty ? styles.dirty : styles.muted}>
                              {fileDirty ? ct("未保存") : ct("已保存")}
                            </span>
                            <Button
                              size="sm"
                              data-testid="agent-save-file"
                              disabled={!canWrite || !fileDirty}
                              loading={saveFile.isPending}
                              onClick={() => void saveFileNow()}
                            >
                              {ct("保存文件")}
                            </Button>
                          </div>
                        </>
                      ) : (
                        <p className={styles.muted}>{ct("选择左侧文件开始编辑。")}</p>
                      )}
                    </div>
                  </div>
                )}
              </details>

              <details
                open={versionsOpen}
                onToggle={(event) => setVersionsOpen(event.currentTarget.open)}
              >
                <summary data-testid="agent-section-versions">{ct("版本 · {n}", { n: agent.version })}</summary>
                <p className={styles.muted}>
                  {agent.status === "published"
                    ? ct("当前发布 v{version}", { version: agent.version })
                    : ct("尚未发布")}
                </p>
                {(versionsQuery.data?.items ?? []).map((item) => (
                  <div
                    key={item.version}
                    className={styles.versionRow}
                    data-testid="agent-version-row"
                  >
                    <b>v{item.version}</b>
                    <span>{item.isCurrent ? ct("当前") : ""}</span>
                    <span className={styles.spacer} />
                    <Button
                      size="sm"
                      variant="ghost"
                      data-testid="agent-rollback"
                      disabled={!canWrite || item.isCurrent}
                      onClick={() => setPendingRollback(item.version)}
                    >
                      {ct("回滚")}
                    </Button>
                  </div>
                ))}
                {version ? (
                  <pre className={styles.versionPreview}>{String(version.config?.systemPrompt ?? "")}</pre>
                ) : null}
              </details>

              <details
                open={testOpen}
                onToggle={(event) => setTestOpen(event.currentTarget.open)}
              >
                <summary data-testid="agent-section-test">{ct("测试对话")}</summary>
                <div className={styles.testRow}>
                  <input
                    data-testid="agent-drawer-test-message"
                    value={testMessage}
                    onChange={(event) => setTestMessage(event.target.value)}
                  />
                  <Button
                    data-testid="agent-drawer-test-run"
                    loading={test.isPending}
                    onClick={() => void runTest()}
                  >
                    {ct("发送测试")}
                  </Button>
                </div>
              </details>
            </div>
          ) : null}
        </div>
      </Drawer>

      <Dialog
        open={confirmDiscard}
        onOpenChange={setConfirmDiscard}
        title={ct("放弃未保存的修改？")}
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setConfirmDiscard(false)}>
              {ct("继续编辑")}
            </Button>
            <Button
              variant="danger"
              data-testid="agent-discard"
              onClick={() => {
                setConfirmDiscard(false);
                onOpenChange(false);
              }}
            >
              {ct("放弃修改")}
            </Button>
          </>
        )}
      >
        <p>{ct("关闭后，本次草稿修改不会保存。")}</p>
      </Dialog>

      <Dialog
        open={pendingRollback !== null}
        onOpenChange={(next) => { if (!next) setPendingRollback(null); }}
        title={ct("回滚版本")}
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setPendingRollback(null)}>
              {ct("取消")}
            </Button>
            <Button
              variant="danger"
              data-testid="agent-rollback-confirm"
              loading={rollback.isPending}
              onClick={() => void confirmRollback()}
            >
              {ct("确认回滚")}
            </Button>
          </>
        )}
      >
        <p>{ct("回滚会覆盖当前草稿；发布后生效，旧版本仍保留。")}</p>
      </Dialog>
    </>
  );
}
