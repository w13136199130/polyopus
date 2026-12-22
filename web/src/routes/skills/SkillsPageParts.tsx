import type { Dispatch, SetStateAction } from "react";
import {
  Button,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  StatusTag,
  Tabs,
  type ToastTone,
} from "@/components/ui";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import type {
  ExpertMarketEntry,
  Skill,
  SkillMarketEntry,
  SkillPack,
} from "@/lib/api/wire";
import { SkillIcon } from "@/features/skills/SkillIcon";
import { MarketSkillCard } from "@/features/skills/MarketSkillCard";
import { SkillDetailMeta } from "@/features/skills/SkillDetailMeta";
import {
  SKILL_EMOJIS,
  type AiButtonRenderer,
  type DisplayLocale,
  type SkillForm,
} from "./skillsPageHelpers";
import styles from "./SkillsPage.module.css";

interface PackRailProps {
  loading: boolean;
  packs: SkillPack[];
  activePackId: string | null;
  userId: string;
  canWrite: boolean;
  packMenu: string | null;
  setPackMenu: (value: string | null) => void;
  onSelectPack: (packId: string) => void;
  onCreatePack: () => void;
  onEditPack: (pack: SkillPack) => void;
  onDeletePack: () => void;
}

export function PackRail({
  loading,
  packs,
  activePackId,
  userId,
  canWrite,
  packMenu,
  setPackMenu,
  onSelectPack,
  onCreatePack,
  onEditPack,
  onDeletePack,
}: PackRailProps) {
  return (
    <aside className={styles.rail} aria-label="技能包列表">
      <Button
        data-testid="pack-new"
        disabled={!canWrite}
        onClick={onCreatePack}
      >
        ＋ 创建技能包
      </Button>
      <div className={styles.packList}>
        {loading ? <Loading label="载入技能包…" /> : null}
        {packs.map((pack: SkillPack) => (
          <div
            key={pack.packId}
            className={`${styles.packCard} ${
              pack.packId === activePackId ? styles.packActive : ""
            }`}
            data-testid="pack-card"
            onClick={() => onSelectPack(pack.packId)}
          >
            <span className={styles.packGlyph}>▤</span>
            <span className={styles.packMeta}>
              <span className={styles.packTop}>
                <b>{pack.name}</b>
                {pack.shared ? (
                  <span className={styles.sharedBadge}>已共享</span>
                ) : null}
                {pack.ownerId !== userId ? (
                  <span className={styles.sharedBadge}>只读</span>
                ) : null}
                <span className={styles.packMenuWrap}>
                  <button
                    type="button"
                    className={styles.packMenuBtn}
                    aria-label="技能包操作"
                    title={pack.ownerId === userId ? "技能包操作" : "共享技能包只读"}
                    disabled={pack.ownerId !== userId}
                    onClick={(event) => {
                      event.stopPropagation();
                      setPackMenu(packMenu === pack.packId ? null : pack.packId);
                    }}
                  >
                    ⋯
                  </button>
                  {packMenu === pack.packId ? (
                    <div className={styles.packMenu}>
                      <button
                        type="button"
                        onClick={(event) => {
                          event.stopPropagation();
                          onEditPack(pack);
                        }}
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        className={styles.danger}
                        data-testid="pack-delete"
                        disabled={!canWrite || pack.ownerId !== userId}
                        onClick={(event) => {
                          event.stopPropagation();
                          onDeletePack();
                        }}
                      >
                        删除
                      </button>
                    </div>
                  ) : null}
                </span>
              </span>
              <small className={styles.packId}>
                {pack.packId.replace(/^kp_/, "").slice(0, 6).toUpperCase()}
              </small>
              <small className={styles.packDesc}>
                {pack.description || "—"}
              </small>
              <span className={styles.packFoot}>
                <small>创建者：{pack.ownerName || "—"}</small>
                <span>{pack.skillCount} 个技能</span>
              </span>
            </span>
          </div>
        ))}
        {!loading && packs.length === 0 ? (
          <Empty title="还没有技能包" hint="创建第一个技能包，再添加技能。" />
        ) : null}
      </div>
    </aside>
  );
}

interface PackCreateDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  packName: string;
  packDescription: string;
  onPackNameChange: (value: string) => void;
  onPackDescriptionChange: (value: string) => void;
  pending: boolean;
  onSubmit: () => void;
}

export function PackCreateDrawer({
  open,
  onOpenChange,
  packName,
  packDescription,
  onPackNameChange,
  onPackDescriptionChange,
  pending,
  onSubmit,
}: PackCreateDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title="创建技能包"
      description="技能包可复用；创建后在专家抽屉中装配。"
      width={460}
      footer={(
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>取消</Button>
          <Button
            data-testid="pack-save"
            loading={pending}
            disabled={!packName.trim()}
            onClick={onSubmit}
          >
            创建
          </Button>
        </>
      )}
    >
      <div className={styles.form}>
        <div className={styles.packPreview}>
          <span className={styles.packPreviewIcon}>▤</span>
          <div>
            <b>{packName || "技能包名称"}</b>
            <span>{packDescription || "可选描述"}</span>
          </div>
        </div>
        <label className={styles.field}>
          名称
          <input
            data-testid="pack-name"
            value={packName}
            placeholder="运维技能包"
            onChange={(event) => onPackNameChange(event.target.value)}
          />
        </label>
        <label className={styles.field}>
          描述
          <input
            data-testid="pack-description"
            value={packDescription}
            onChange={(event) => onPackDescriptionChange(event.target.value)}
          />
        </label>
      </div>
    </Drawer>
  );
}

interface PackEditDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  packName: string;
  packDescription: string;
  onPackNameChange: (value: string) => void;
  onPackDescriptionChange: (value: string) => void;
  pending: boolean;
  selectedPackId: string | null;
  canManageSelected: boolean;
  onGrantNotice: (message: string, tone: ToastTone) => void;
  onSubmit: () => void;
}

export function PackEditDrawer({
  open,
  onOpenChange,
  packName,
  packDescription,
  onPackNameChange,
  onPackDescriptionChange,
  pending,
  selectedPackId,
  canManageSelected,
  onGrantNotice,
  onSubmit,
}: PackEditDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title="编辑技能包"
      description="修改名称、描述或共享范围。"
      width={460}
      footer={(
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>取消</Button>
          <Button
            data-testid="pack-edit-save"
            loading={pending}
            disabled={!packName.trim()}
            onClick={onSubmit}
          >
            保存
          </Button>
        </>
      )}
    >
      <div className={styles.form}>
        <div className={styles.packPreview}>
          <span className={styles.packPreviewIcon}>▤</span>
          <div>
            <b>{packName || "技能包名称"}</b>
            <span>{packDescription || "可选描述"}</span>
          </div>
        </div>
        <label className={styles.field}>
          名称
          <input
            value={packName}
            onChange={(event) => onPackNameChange(event.target.value)}
          />
        </label>
        <label className={styles.field}>
          描述
          <input
            value={packDescription}
            onChange={(event) => onPackDescriptionChange(event.target.value)}
          />
        </label>
        <GroupGrantPicker
          resourceType="skill_pack"
          resourceKey={selectedPackId}
          canEdit={canManageSelected}
          onNotice={(message) => onGrantNotice(message, "success")}
          onError={(message) => onGrantNotice(message, "error")}
        />
      </div>
    </Drawer>
  );
}

interface DeletePackDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  selected: SkillPack | null;
  pending: boolean;
  onConfirm: () => void;
}

export function DeletePackDialog({
  open,
  onOpenChange,
  selected,
  pending,
  onConfirm,
}: DeletePackDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="删除技能包？"
      width={400}
      align="top"
      footer={(
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>取消</Button>
          <Button
            variant="danger"
            data-testid="pack-delete-confirm"
            loading={pending}
            onClick={onConfirm}
          >
            删除
          </Button>
        </>
      )}
    >
      <p className={styles.dialogText}>
        删除「{selected?.name}」及其中的技能；已装配的专家会失去这些技能。
      </p>
    </Dialog>
  );
}

interface SkillFormDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  editingSkill: Skill | null;
  form: SkillForm;
  setForm: Dispatch<SetStateAction<SkillForm>>;
  displayLocale: DisplayLocale;
  setDisplayLocale: (locale: DisplayLocale) => void;
  polishError: string | null;
  pending: boolean;
  onSave: () => void;
  renderAiButton: AiButtonRenderer;
}

export function SkillFormDrawer({
  open,
  onOpenChange,
  editingSkill,
  form,
  setForm,
  displayLocale,
  setDisplayLocale,
  polishError,
  pending,
  onSave,
  renderAiButton,
}: SkillFormDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title={editingSkill ? "编辑技能" : "创建技能"}
      description="技能内容保存为 SKILL.md；专家装配后才进入提示词。"
      width={620}
      footer={(
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>取消</Button>
          <Button
            data-testid="skill-save"
            loading={pending}
            disabled={!form.name.trim() || !form.content.trim()}
            onClick={onSave}
          >
            {editingSkill ? "保存" : "创建"}
          </Button>
        </>
      )}
    >
      <div className={styles.skillForm}>
        <label className={styles.field}>
          <span><b className={styles.required}>*</b> 名称</span>
          <input
            data-testid="skill-name"
            value={form.name}
            placeholder="例如：查询天气 / weather-query"
            onChange={(event) => setForm({ ...form, name: event.target.value })}
          />
        </label>
        <label className={styles.field}>
          <span className={styles.labelRow}>
            <span><b className={styles.required}>*</b> 描述</span>
            {renderAiButton(
              "description-zh", "description", "zh", form.description,
              (value) => setForm((current) => ({
                ...current, description: value,
              })),
            )}
          </span>
          <textarea
            data-testid="skill-description"
            rows={3}
            value={form.description}
            placeholder="简要描述这个技能在什么场景下被使用"
            onChange={(event) =>
              setForm({ ...form, description: event.target.value })}
          />
        </label>

        <section className={styles.formSection}>
          <div className={styles.sectionHeadRow}>
            <div className={styles.sectionHead}>
              <b>界面展示</b>
              <span>按界面语言填写；未填时回退到技能名称与描述。</span>
            </div>
            <Tabs
              ariaLabel="展示语言"
              variant="segmented"
              value={displayLocale}
              onChange={(next) => setDisplayLocale(next as DisplayLocale)}
              items={[
                { key: "zh", label: "中文" },
                { key: "en", label: "English" },
              ]}
            />
          </div>
          <label className={styles.field}>
            <span className={styles.labelRow}>
              <span>展示名称</span>
              {renderAiButton(
                `displayName-${displayLocale}`, "displayName", displayLocale,
                displayLocale === "zh" ? form.displayNameZh : form.displayNameEn,
                (value) => setForm((current) => ({
                  ...current,
                  [displayLocale === "zh" ? "displayNameZh" : "displayNameEn"]: value,
                })),
              )}
            </span>
            <input
              data-testid={`display-name-${displayLocale}`}
              value={displayLocale === "zh" ? form.displayNameZh : form.displayNameEn}
              placeholder="界面中展示的名称"
              onChange={(event) => setForm((current) => ({
                ...current,
                [displayLocale === "zh" ? "displayNameZh" : "displayNameEn"]:
                  event.target.value,
              }))}
            />
          </label>
          <label className={styles.field}>
            <span className={styles.labelRow}>
              <span>简短描述</span>
              {renderAiButton(
                `displayDesc-${displayLocale}`, "displayDescription", displayLocale,
                displayLocale === "zh"
                  ? form.displayDescriptionZh : form.displayDescriptionEn,
                (value) => setForm((current) => ({
                  ...current,
                  [displayLocale === "zh"
                    ? "displayDescriptionZh" : "displayDescriptionEn"]: value,
                })),
              )}
            </span>
            <input
              data-testid={`display-description-${displayLocale}`}
              value={displayLocale === "zh"
                ? form.displayDescriptionZh : form.displayDescriptionEn}
              placeholder="技能卡片中的简短描述"
              onChange={(event) => setForm((current) => ({
                ...current,
                [displayLocale === "zh"
                  ? "displayDescriptionZh" : "displayDescriptionEn"]:
                  event.target.value,
              }))}
            />
          </label>
        </section>

        <section className={styles.formSection}>
          <div className={styles.sectionHead}>
            <b>图标</b>
            <span>选择 Emoji，或留空使用自动彩色首字图标。</span>
          </div>
          <div className={styles.iconRow}>
            <SkillIcon name={form.name || "技能"} emoji={form.emoji} size={48} />
            <div className={styles.iconPicker}>
              <div className={styles.emojiPicker}>
                <button
                  type="button"
                  className={`${styles.emojiChoice} ${
                    form.emoji ? "" : styles.emojiChoiceOn
                  }`}
                  onClick={() => setForm({ ...form, emoji: "" })}
                >
                  自动
                </button>
                {SKILL_EMOJIS.map((emoji) => (
                  <button
                    key={emoji}
                    type="button"
                    className={`${styles.emojiChoice} ${
                      form.emoji === emoji ? styles.emojiChoiceOn : ""
                    }`}
                    onClick={() => setForm({ ...form, emoji })}
                  >
                    {emoji}
                  </button>
                ))}
              </div>
              <input
                data-testid="skill-emoji"
                value={form.emoji}
                placeholder="或输入自定义 emoji"
                onChange={(event) =>
                  setForm({ ...form, emoji: event.target.value })}
              />
            </div>
          </div>
        </section>

        <section className={styles.formSection}>
          <div className={styles.sectionHead}>
            <b>版本与依赖</b>
            <span>
              依赖支持技能（skill:sk_xxx 或裸技能 ID）与工具（tool:web.search）；
              依赖缺失或被禁用时不可启用或装配。
            </span>
          </div>
          <label className={styles.field}>
            版本
            <input
              data-testid="skill-version"
              value={form.version}
              placeholder="1.0.0"
              onChange={(event) => setForm({ ...form, version: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            依赖
            <textarea
              data-testid="skill-dependencies"
              rows={3}
              className={styles.mono}
              value={form.dependencies}
              placeholder="skill:sk_xxx\ntool:web.search"
              onChange={(event) => setForm({
                ...form, dependencies: event.target.value,
              })}
            />
          </label>
        </section>

        <section className={styles.formSection}>
          <div className={styles.sectionHeadRow}>
            <b>Metadata</b>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setForm((current) => ({
                ...current,
                metadata: [...current.metadata, { key: "", value: "" }],
              }))}
            >
              ＋ 添加字段
            </Button>
          </div>
          {form.metadata.length === 0 ? (
            <span className={styles.sectionHint}>暂无自定义字段。</span>
          ) : form.metadata.map((row, index) => (
            <div key={index} className={styles.metadataRow}>
              <input
                placeholder="key"
                value={row.key}
                onChange={(event) => setForm((current) => ({
                  ...current,
                  metadata: current.metadata.map((item, position) => (
                    position === index ? { ...item, key: event.target.value } : item
                  )),
                }))}
              />
              <input
                placeholder="value"
                value={row.value}
                onChange={(event) => setForm((current) => ({
                  ...current,
                  metadata: current.metadata.map((item, position) => (
                    position === index ? { ...item, value: event.target.value } : item
                  )),
                }))}
              />
              <button
                type="button"
                className={styles.metaRemove}
                aria-label="删除字段"
                onClick={() => setForm((current) => ({
                  ...current,
                  metadata: current.metadata.filter(
                    (_item, position) => position !== index,
                  ),
                }))}
              >
                ×
              </button>
            </div>
          ))}
        </section>

        {polishError ? <p className={styles.polishError}>{polishError}</p> : null}

        <label className={styles.field}>
          <span className={styles.labelRow}>
            <span><b className={styles.required}>*</b> 技能实现内容</span>
            {renderAiButton(
              "content-zh", "content", "zh", form.content,
              (value) => setForm((current) => ({ ...current, content: value })),
            )}
          </span>
          <textarea
            data-testid="skill-content"
            rows={16}
            className={styles.mono}
            value={form.content}
            placeholder={`# 查询天气\n\n## 步骤\n\n1. …`}
            onChange={(event) => setForm({ ...form, content: event.target.value })}
          />
          <span className={styles.sectionHint}>
            AI 润色只改措辞；标题层级、列表、代码块或表格结构变化会被拒绝。
          </span>
        </label>
      </div>
    </Drawer>
  );
}

interface SkillViewDrawerProps {
  open: boolean;
  onClose: () => void;
  viewingDetail: Skill | null;
  viewTab: "preview" | "source";
  onViewTabChange: (tab: "preview" | "source") => void;
  canManageSelected: boolean;
  onEdit: (skill: Skill) => void;
}

export function SkillViewDrawer({
  open,
  onClose,
  viewingDetail,
  viewTab,
  onViewTabChange,
  canManageSelected,
  onEdit,
}: SkillViewDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={(next) => { if (!next) onClose(); }}
      title="查看技能"
      description={viewingDetail?.path}
      width={620}
    >
      {viewingDetail ? (
        <div className={styles.form}>
          <label className={styles.field}>
            名称
            <input value={viewingDetail.name} readOnly />
          </label>
          <label className={styles.field}>
            描述
            <input value={viewingDetail.description} readOnly />
          </label>
          <div className={styles.metaRow}>
            <span>{viewingDetail.emoji || "✦"}</span>
            <span>来源：{viewingDetail.packName}</span>
            <StatusTag tone="neutral">可在专家页装配</StatusTag>
          </div>
          <SkillDetailMeta skill={viewingDetail} />
          <div className={styles.viewHead}>
            <b>技能实现内容</b>
            <span className={styles.spacer} />
            <Tabs
              ariaLabel="技能内容"
              variant="segmented"
              value={viewTab}
              onChange={onViewTabChange}
              items={[
                { key: "preview", label: "预览", testId: "skill-preview-tab" },
                { key: "source", label: "源码", testId: "skill-source-tab" },
              ]}
            />
          </div>
          {viewTab === "preview" ? (
            <div className={styles.preview}>
              <MarkdownView content={viewingDetail.content ?? ""} compact />
            </div>
          ) : (
            <pre className={styles.source}>{viewingDetail.content ?? ""}</pre>
          )}
          <div className={styles.actions}>
            <Button variant="secondary" onClick={onClose}>关闭</Button>
            <Button
              data-testid="skill-edit"
              disabled={!canManageSelected}
              onClick={() => onEdit(viewingDetail)}
            >
              编辑技能
            </Button>
          </div>
        </div>
      ) : <Loading label="读取技能…" />}
    </Drawer>
  );
}

interface DeleteSkillDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  deleting: Skill | null;
  pending: boolean;
  onConfirm: () => void;
}

export function DeleteSkillDialog({
  open,
  onOpenChange,
  deleting,
  pending,
  onConfirm,
}: DeleteSkillDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="删除技能？"
      width={400}
      align="top"
      footer={(
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>取消</Button>
          <Button
            variant="danger"
            data-testid="skill-delete-confirm"
            loading={pending}
            onClick={onConfirm}
          >
            删除
          </Button>
        </>
      )}
    >
      <p className={styles.dialogText}>
        删除「{deleting?.name}」；已装配的专家会失去该技能。
      </p>
    </Dialog>
  );
}

interface MarketDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  search: string;
  onSearchChange: (value: string) => void;
  error: string | null;
  loading: boolean;
  isError: boolean;
  onRetry: () => void;
  entries: SkillMarketEntry[];
  installingId: string | null;
  canWrite: boolean;
  onInstall: (entry: SkillMarketEntry) => void;
}

export function MarketDrawer({
  open,
  onOpenChange,
  search,
  onSearchChange,
  error,
  loading,
  isError,
  onRetry,
  entries,
  installingId,
  canWrite,
  onInstall,
}: MarketDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title="从技能市场导入"
      description="从 SkillHub 安装技能；仅导入 SKILL.md 主文件，脚本/附件不执行。"
      width={760}
    >
      <div className={styles.form}>
        <input
          className={styles.marketSearch}
          type="search"
          placeholder="搜索技能包、描述或标签"
          aria-label="搜索技能市场"
          data-testid="market-search"
          value={search}
          onChange={(event) => onSearchChange(event.target.value)}
        />
        {error ? <p className={styles.marketError}>{error}</p> : null}
        {loading ? (
          <Loading label="正在连接 SkillHub…" />
        ) : isError ? (
          <ErrorState
            message="SkillHub 技能市场加载失败"
            onRetry={onRetry}
          />
        ) : entries.length === 0 ? (
          <Empty
            title={search ? "没有匹配的技能" : "SkillHub 暂无可展示条目"}
            hint={search ? "换个关键词试试。" : "稍后重试或检查 SkillHub 连接。"}
          />
        ) : (
          <div className={styles.marketGrid} data-testid="market-grid">
            {entries.map((entry) => (
              <MarketSkillCard
                key={entry.entryId}
                entry={entry}
                testId="market-card"
                installTestId="market-install"
                installing={installingId === entry.entryId}
                disabled={!canWrite}
                compact
                onInstall={() => onInstall(entry)}
              />
            ))}
          </div>
        )}
      </div>
    </Drawer>
  );
}

interface ExpertMarketDrawerProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  search: string;
  onSearchChange: (value: string) => void;
  loading: boolean;
  isError: boolean;
  onRetry: () => void;
  items: ExpertMarketEntry[];
  importingSlug: string | null;
  canWrite: boolean;
  onImport: (slug: string, name: string) => void;
}

export function ExpertMarketDrawer({
  open,
  onOpenChange,
  search,
  onSearchChange,
  loading,
  isError,
  onRetry,
  items,
  importingSlug,
  canWrite,
  onImport,
}: ExpertMarketDrawerProps) {
  return (
    <Drawer
      open={open}
      onOpenChange={onOpenChange}
      title="从专家市场导入"
      description="选择专家包，下载其技能并创建为技能包；不会直接创建专家。"
      width={760}
    >
      <div className={styles.form}>
        <input
          className={styles.marketSearch}
          type="search"
          placeholder="搜索专家包、描述或场景"
          aria-label="搜索专家市场"
          data-testid="expert-market-search"
          value={search}
          onChange={(event) => onSearchChange(event.target.value)}
        />
        {loading ? (
          <Loading label="正在连接专家市场…" />
        ) : isError ? (
          <ErrorState
            message="专家市场加载失败"
            onRetry={onRetry}
          />
        ) : items.length === 0 ? (
          <Empty
            title={search ? "没有匹配的专家包" : "专家市场暂无可导入条目"}
            hint={search ? "换个关键词试试。" : "稍后重试或检查专家市场连接。"}
          />
        ) : (
          <div className={styles.marketGrid} data-testid="expert-market-grid">
            {items.map((entry) => (
              <article
                key={entry.slug}
                className={styles.marketCard}
                data-testid="expert-market-card"
              >
                <div className={styles.marketHead}>
                  <SkillIcon name={entry.name} emoji={entry.emoji} size={38} />
                  <div className={styles.marketTitle}>
                    <b>{entry.name}</b>
                    <small>{entry.scene || "专家包"}</small>
                  </div>
                  <StatusTag tone="blue">专家包</StatusTag>
                  <StatusTag tone="neutral">{entry.skillCount} 个技能</StatusTag>
                </div>
                <p>{entry.description || "暂无描述"}</p>
                <div className={styles.marketFoot}>
                  <span>导入后可在技能包中编辑并装配到专家</span>
                  <Button
                    size="sm"
                    data-testid="expert-market-import"
                    loading={importingSlug === entry.slug}
                    disabled={!canWrite}
                    onClick={() => onImport(entry.slug, entry.name)}
                  >
                    导入为技能包
                  </Button>
                </div>
              </article>
            ))}
          </div>
        )}
      </div>
    </Drawer>
  );
}
