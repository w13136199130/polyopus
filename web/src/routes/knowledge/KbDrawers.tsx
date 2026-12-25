import { useEffect, useState } from "react";
import { Button, Drawer, Switch, useToast } from "@/components/ui";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import type { KnowledgeBaseRow } from "@/lib/api/wire";
import { getLocale } from "@/lib/i18n";
import { knowledgeText, useKnowledgeT } from "@/lib/knowledgeI18n";
import styles from "./KbDrawers.module.css";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : knowledgeText("操作失败");
}

export function CreateKbDrawer({
  open,
  onOpenChange,
  canWrite,
  pending,
  onCreate,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  canWrite: boolean;
  pending: boolean;
  onCreate: (body: { name: string; description?: string }) => Promise<void>;
}) {
  const ct = useKnowledgeT();
  const toast = useToast();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");

  useEffect(() => {
    if (!open) return;
    setName("");
    setDescription("");
  }, [open]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    try {
      await onCreate({ name: name.trim(), description: description.trim() || undefined });
      onOpenChange(false);
    } catch (err) {
      toast.error(messageOf(err));
    }
  }

  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title={ct("新建知识库")}
      description={ct("创建后上传 Markdown，对话里按标题切片检索并带引用。")}
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>{ct("取消")}</Button>
          <Button
            type="submit"
            form="kb-create-form"
            data-testid="kb-create"
            loading={pending}
            disabled={!canWrite || !name.trim()}
          >
            {ct("创建知识库")}
          </Button>
        </>
      }
    >
      <form id="kb-create-form" className={styles.form} onSubmit={(event) => void submit(event)}>
        <label className={styles.field}>
          <span>{ct("名称 *")}</span>
          <input
            data-testid="kb-name"
            required
            maxLength={120}
            autoFocus
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder={ct("例如：运维手册")}
          />
        </label>
        <label className={styles.field}>
          <span>{ct("描述")}</span>
          <textarea
            rows={3}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder={ct("这个知识库放什么、给谁用")}
          />
        </label>
      </form>
    </Drawer>
  );
}

export function EditKbDrawer({
  kb,
  onClose,
  canWrite,
  pending,
  onSave,
}: {
  kb: KnowledgeBaseRow | null;
  onClose: () => void;
  canWrite: boolean;
  pending: boolean;
  onSave: (input: { kbId: string; name: string; description?: string }) => Promise<void>;
}) {
  const ct = useKnowledgeT();
  const toast = useToast();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");

  useEffect(() => {
    if (!kb) return;
    setName(kb.name);
    setDescription(kb.description ?? "");
  }, [kb]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!kb) return;
    try {
      await onSave({
        kbId: kb.kbId,
        name: name.trim(),
        description: description.trim(),
      });
      onClose();
    } catch (err) {
      toast.error(messageOf(err));
    }
  }

  return (
    <Drawer
      open={kb !== null}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={ct("编辑知识库")}
      description={kb?.kbId}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>{ct("取消")}</Button>
          <Button
            type="submit"
            form="kb-edit-form"
            data-testid="kb-edit-save"
            loading={pending}
            disabled={!canWrite || !name.trim()}
          >
            {ct("保存")}
          </Button>
        </>
      }
    >
      <form id="kb-edit-form" className={styles.form} onSubmit={(event) => void submit(event)}>
        <div className={styles.iconRow} aria-hidden="true">
          <span className={`${styles.iconOption} ${styles.iconOn}`}>▤</span>
          <span className={styles.iconOption}>◫</span>
          <span className={styles.iconOption}>▦</span>
          <span className={styles.iconOption}>✎</span>
        </div>
        <p className={styles.hint}>{ct("图标选择随 v1.1 持久化；当前只保存名称与描述。")}</p>
        <label className={styles.field}>
          <span>{ct("名称 *")}</span>
          <input
            data-testid="kb-edit-name"
            required
            maxLength={120}
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label className={styles.field}>
          <span>{ct("描述")}</span>
          <textarea
            data-testid="kb-edit-desc"
            rows={3}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
          />
        </label>
        <label className={styles.field}>
          <span>{ct("文档数量上限")}</span>
          <input type="number" value={1000} disabled />
        </label>
        <div className={styles.inline}>
          <span>{ct("默认启用")}</span>
          <Switch checked={false} disabled label={ct("默认启用（v1.1）")} onChange={() => undefined} />
        </div>
        <label className={styles.field}>
          <span>{ct("谁可以使用")}</span>
          <select disabled>
            <option>{ct("全实例成员")}</option>
          </select>
        </label>
      </form>
    </Drawer>
  );
}

export function KbSettingsDrawer({
  kb,
  onClose,
  canWrite,
  reindexPending,
  deletePending,
  onReindex,
  onDelete,
}: {
  kb: KnowledgeBaseRow | null;
  onClose: () => void;
  canWrite: boolean;
  reindexPending: boolean;
  deletePending: boolean;
  onReindex: () => void;
  onDelete: () => void;
}) {
  const ct = useKnowledgeT();
  return (
    <Drawer
      open={kb !== null}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={ct("知识库设置")}
      description={kb?.name}
      width={520}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>{ct("关闭")}</Button>
          <Button
            size="sm"
            variant="secondary"
            data-testid="kb-reindex"
            disabled={!canWrite}
            loading={reindexPending}
            onClick={onReindex}
          >
            {ct("重建索引")}
          </Button>
        </>
      }
    >
      {kb ? (
        <div className={styles.sections}>
          <section className={styles.section}>
            <h4>{ct("概览")}</h4>
            <dl className={styles.stats}>
              <dt>{ct("文档数")}</dt><dd>{kb.docCount}</dd>
              <dt>{ct("切片数")}</dt><dd>{kb.chunkCount}</dd>
              <dt>{ct("创建时间")}</dt>
              <dd>{new Date(kb.createdAt * 1000).toLocaleString(
                getLocale() === "en-US" ? "en-US" : "zh-CN",
              )}</dd>
            </dl>
          </section>

          <section className={styles.section}>
            <h4>{ct("启用与模型")}</h4>
            <div className={styles.inline}>
              <span>{ct("启用知识库")}</span>
              <Switch checked disabled label={ct("启用知识库（v1.1）")} onChange={() => undefined} />
            </div>
            <div className={styles.inline}>
              <span>{ct("向量模型")}</span>
              <span className={styles.pill}>{ct("本地 ONNX · 随 v1.1")}</span>
            </div>
            <div className={styles.inline}>
              <span>OCR</span>
              <Switch checked={false} disabled label={ct("OCR（v1.1）")} onChange={() => undefined} />
            </div>
            <p className={styles.hint}>
              {ct("PDF 仅抽取文本层；扫描件/图片 OCR 随 v1.1 接入。")}
            </p>
          </section>

          <section className={styles.section}>
            <h4>{ct("切片与限制")}</h4>
            <div className={styles.grid2}>
              <label className={styles.field}><span>{ct("切片大小")}</span><input value={512} disabled /></label>
              <label className={styles.field}><span>{ct("重叠")}</span><input value={64} disabled /></label>
              <label className={styles.field}><span>{ct("文档上限")}</span><input value={1000} disabled /></label>
              <label className={styles.field}><span>{ct("单文件上限")}</span><input value="10 MB" disabled /></label>
            </div>
          </section>

          <section className={styles.section}>
            <h4>{ct("检索与共享")}</h4>
            <label className={styles.field}>
              <span>{ct("检索模式")}</span>
              <select disabled>
                <option>lexical（FTS5 · BM25）</option>
              </select>
            </label>
            <GroupGrantPicker
              resourceType="knowledge_base"
              resourceKey={kb.kbId}
              canEdit={canWrite}
            />
            <p className={styles.hint}>
              {ct("向量/混合检索随 v1.1 接入；分组共享只授予只读访问。")}
            </p>
          </section>

          <section className={`${styles.section} ${styles.dangerZone}`}>
            <h4>{ct("危险区")}</h4>
            <p>{ct("删除知识库会移除其全部文档与切片，不可撤销。")}</p>
            <Button
              size="sm"
              variant="danger"
              data-testid="kb-delete"
              disabled={!canWrite}
              loading={deletePending}
              onClick={onDelete}
            >
              {ct("删除知识库")}
            </Button>
          </section>
        </div>
      ) : null}
    </Drawer>
  );
}
