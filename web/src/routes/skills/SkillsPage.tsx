/** 技能包：tenant-wide reusable packs; experts assemble skills later. */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  StatusTag,
  Tabs,
  Toast,
  ViewToggle,
  type ToastTone,
} from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { GroupGrantPicker } from "@/features/grants/GroupGrantPicker";
import { useDebouncedValue } from "@/lib/useDebouncedValue";
import type { Skill, SkillMarketEntry, SkillPack } from "@/lib/api/wire";
import { skillPackExportUrl } from "@/lib/api/endpoints";
import { SkillIcon } from "@/features/skills/SkillIcon";
import {
  skillDisplayDescription, skillDisplayName,
} from "@/features/skills/display";
import {
  useCreatePack,
  useCreateSkill,
  useDeletePack,
  useDeleteSkill,
  useImportExpertMarket,
  useImportPack,
  useInstallMarketEntry,
  useExpertMarket,
  usePackSkill,
  usePackSkills,
  usePolishSkill,
  useSkillMarket,
  useSkillPacks,
  useUpdatePack,
  useUpdateSkill,
} from "@/features/skills/api";
import styles from "./SkillsPage.module.css";

interface SkillForm {
  name: string;
  description: string;
  emoji: string;
  content: string;
  displayNameZh: string;
  displayDescriptionZh: string;
  displayNameEn: string;
  displayDescriptionEn: string;
  metadata: Array<{ key: string; value: string }>;
}

const EMPTY_SKILL: SkillForm = {
  name: "", description: "", emoji: "", content: "",
  displayNameZh: "", displayDescriptionZh: "",
  displayNameEn: "", displayDescriptionEn: "",
  metadata: [],
};

const SKILL_EMOJIS = [
  "🧠", "🔧", "📊", "📝", "🔍", "🚀", "🛡️", "🌐", "⚙️", "📦", "💡", "🤖",
  "🧩", "🛠️", "📚", "📈", "📉", "🗂️", "🗒️", "🧾", "🧮", "🧪", "🧬", "🧭",
  "🗺️", "📡", "🛰️", "💻", "🖥️", "📱", "🔐", "🔑", "🧹", "🧯", "🚨", "✅",
  "⏱️", "📅", "📌", "🎯", "🧵", "🪄", "🎨", "🎬", "🎧", "🗣️", "🌍", "☁️",
  "🗄️", "🧱", "🔗", "🦾", "🔬", "🧰", "📎", "🏷️", "📋", "🔔", "🧿",
];

export function SkillsPage() {
  const canWrite = useCan("agent:write");
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const packsQuery = useSkillPacks();
  const packs = (packsQuery.data?.items ?? []).filter(
    (pack) => pack.source !== "market" && pack.source !== "expert-install",
  );
  const [packId, setPackId] = useState<string | null>(null);
  const selected = packs.find((pack) => pack.packId === packId)
    ?? packs.find((pack) => pack.ownerId === userId)
    ?? packs[0]
    ?? null;
  const selectedOwned = selected !== null && selected.ownerId === userId;
  const canManageSelected = canWrite && selectedOwned;
  const activePackId = selected?.packId ?? null;
  const skillsQuery = usePackSkills(activePackId);
  const [view, setView] = useState<"card" | "table">("card");
  const [createPackOpen, setCreatePackOpen] = useState(false);
  const [editPackOpen, setEditPackOpen] = useState(false);
  const [deletePackOpen, setDeletePackOpen] = useState(false);
  const [packName, setPackName] = useState("");
  const [packDescription, setPackDescription] = useState("");
  const [packShared, setPackShared] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [editingSkill, setEditingSkill] = useState<Skill | null>(null);
  const [form, setForm] = useState<SkillForm>(EMPTY_SKILL);
  const [viewing, setViewing] = useState<Skill | null>(null);
  const [viewTab, setViewTab] = useState<"preview" | "source">("preview");
  const [displayLocale, setDisplayLocale] = useState<"zh" | "en">("zh");
  const [polishBusy, setPolishBusy] = useState<string | null>(null);
  const [polishError, setPolishError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Skill | null>(null);

  const detail = usePackSkill(activePackId, viewing?.skillId ?? null);
  const createPack = useCreatePack();
  const updatePack = useUpdatePack();
  const removePack = useDeletePack();
  const createSkill = useCreateSkill(activePackId ?? "");
  const updateSkill = useUpdateSkill(activePackId ?? "");
  const removeSkill = useDeleteSkill(activePackId ?? "");
  const polishSkill = usePolishSkill(activePackId ?? "");
  const importMutation = useImportPack();
  const installMarket = useInstallMarketEntry();
  const importInput = useRef<HTMLInputElement | null>(null);
  const [importNote, setImportNote] = useState<string | null>(null);
  const [marketSearch, setMarketSearch] = useState("");
  const [marketError, setMarketError] = useState<string | null>(null);
  const [installingId, setInstallingId] = useState<string | null>(null);
  const [marketOpen, setMarketOpen] = useState(false);
  const [expertOpen, setExpertOpen] = useState(false);
  const [expertSearch, setExpertSearch] = useState("");
  const [expertImporting, setExpertImporting] = useState<string | null>(null);
  const [notice, setNotice] = useState<{
    message: string;
    tone: ToastTone;
  } | null>(null);
  const [packMenu, setPackMenu] = useState<string | null>(null);
  const debouncedMarketSearch = useDebouncedValue(marketSearch, 300);
  const marketQuery = useSkillMarket(
    "recommended", debouncedMarketSearch, marketOpen,
  );
  const debouncedExpertSearch = useDebouncedValue(expertSearch, 300);
  const expertQuery = useExpertMarket(
    debouncedExpertSearch, "", expertOpen,
  );
  const importExpert = useImportExpertMarket();

  async function importExpertPackage(slug: string, name: string) {
    setExpertImporting(slug);
    try {
      const pack = await importExpert.mutateAsync(slug);
      setPackId(pack.packId);
      setExpertOpen(false);
      setNotice({
        message: `已导入专家包「${name}」（${pack.skillCount} 个技能）`,
        tone: "success",
      });
    } catch (cause) {
      setNotice({
        message: cause instanceof Error ? `导入失败：${cause.message}` : "导入失败",
        tone: "error",
      });
    } finally {
      setExpertImporting(null);
    }
  }

  async function installEntry(entry: SkillMarketEntry) {
    setInstallingId(entry.entryId);
    setMarketError(null);
    try {
      const pack = await installMarket.mutateAsync({
        entryId: entry.entryId,
        name: entry.name,
      });
      setMarketOpen(false);
      setNotice({
        message: `已安装「${pack.name}」（${pack.skillCount} 个技能），可在「个性化 / 技能 / 已安装技能」查看`,
        tone: "success",
      });
    } catch (cause) {
      setMarketError(
        cause instanceof Error ? `安装失败：${cause.message}` : "安装失败",
      );
    } finally {
      setInstallingId(null);
    }
  }

  async function importZip(file: File) {
    setImportNote(null);
    try {
      const contentBase64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => {
          const raw = String(reader.result ?? "");
          resolve(raw.includes(",") ? raw.slice(raw.indexOf(",") + 1) : raw);
        };
        reader.onerror = () => reject(new Error("读取文件失败"));
        reader.readAsDataURL(file);
      });
      const imported = await importMutation.mutateAsync({
        contentBase64, filename: file.name,
      });
      setPackId(imported.packId);
      setImportNote(
        `已导入「${imported.name}」（${imported.skillCount} 个技能）`,
      );
    } catch (cause) {
      setImportNote(
        cause instanceof Error ? `导入失败：${cause.message}` : "导入失败",
      );
    } finally {
      if (importInput.current) importInput.current.value = "";
    }
  }

  useEffect(() => {
    if (!selected) return;
    setPackName(selected.name);
    setPackDescription(selected.description);
    setPackShared(selected.shared);
  }, [selected]);

  const items = useMemo(() => skillsQuery.data?.items ?? [], [skillsQuery.data]);
  const marketEntries = useMemo(
    () => marketQuery.data?.items ?? [],
    [marketQuery.data],
  );
  const viewingDetail = detail.data && viewing
    && detail.data.skillId === viewing.skillId
    ? detail.data
    : viewing;

  function openCreateSkill() {
    if (!canManageSelected) return;
    setEditingSkill(null);
    setForm(EMPTY_SKILL);
    setDisplayLocale("zh");
    setPolishError(null);
    setFormOpen(true);
  }

  function openEditSkill(skill: Skill) {
    setViewing(null);
    setEditingSkill(skill);
    setForm({
      name: skill.name,
      description: skill.description,
      emoji: skill.emoji,
      content: skill.content ?? "",
      displayNameZh: skill.display?.zh?.name ?? "",
      displayDescriptionZh: skill.display?.zh?.description ?? "",
      displayNameEn: skill.display?.en?.name ?? "",
      displayDescriptionEn: skill.display?.en?.description ?? "",
      metadata: Object.entries(skill.metadata ?? {}).map(([key, value]) => ({
        key, value,
      })),
    });
    setDisplayLocale("zh");
    setPolishError(null);
    setFormOpen(true);
    if (!skill.content) void detail.refetch();
  }

  function saveSkill() {
    if (!activePackId || !form.name.trim() || !form.content.trim()) return;
    const displayBody = {
      zh: {
        name: form.displayNameZh.trim(),
        description: form.displayDescriptionZh.trim(),
      },
      en: {
        name: form.displayNameEn.trim(),
        description: form.displayDescriptionEn.trim(),
      },
    };
    const metadata = Object.fromEntries(
      form.metadata
        .map((row) => [row.key.trim(), row.value.trim()] as const)
        .filter(([key]) => key),
    );
    if (editingSkill) {
      updateSkill.mutate({
        skillId: editingSkill.skillId,
        name: form.name.trim(),
        description: form.description,
        emoji: form.emoji,
        content: form.content,
        display: displayBody,
        metadata,
      }, { onSuccess: () => setFormOpen(false) });
    } else {
      createSkill.mutate({
        name: form.name.trim(),
        description: form.description,
        emoji: form.emoji,
        content: form.content,
        display: displayBody,
        metadata,
      }, { onSuccess: () => setFormOpen(false) });
    }
  }

  async function polish(
    field: "description" | "displayName" | "displayDescription" | "content",
    locale: "zh" | "en",
    text: string,
    apply: (value: string) => void,
  ) {
    if (!activePackId || !text.trim()) return;
    setPolishBusy(`${field}-${locale}`);
    setPolishError(null);
    try {
      const result = await polishSkill.mutateAsync({ text, field, locale });
      apply(result.text);
    } catch (cause) {
      setPolishError(
        cause instanceof Error ? `AI 润色失败：${cause.message}` : "AI 润色失败",
      );
    } finally {
      setPolishBusy(null);
    }
  }

  function aiButton(
    key: string,
    field: "description" | "displayName" | "displayDescription" | "content",
    locale: "zh" | "en",
    text: string,
    apply: (value: string) => void,
  ) {
    return (
      <Button
        size="sm"
        variant="ghost"
        className={styles.aiBtn}
        data-testid={`skill-polish-${key}`}
        disabled={!text.trim() || !activePackId || !canManageSelected}
        loading={polishBusy === key}
        onClick={() => void polish(field, locale, text, apply)}
      >
        ✨ AI 润色
      </Button>
    );
  }

  return (
    <PageShell
      title="技能包"
      subtitle="创建和维护可复用的技能包；添加技能后在专家页装配。"
    >
      <div className={styles.layout}>
        <aside className={styles.rail} aria-label="技能包列表">
          <Button
            data-testid="pack-new"
            disabled={!canWrite}
            onClick={() => {
              setPackName("");
              setPackDescription("");
              setPackShared(false);
              setCreatePackOpen(true);
            }}
          >
            ＋ 创建技能包
          </Button>
          <div className={styles.packList}>
            {packsQuery.isLoading ? <Loading label="载入技能包…" /> : null}
            {packs.map((pack: SkillPack) => (
              <div
                key={pack.packId}
                className={`${styles.packCard} ${
                  pack.packId === activePackId ? styles.packActive : ""
                }`}
                data-testid="pack-card"
                onClick={() => setPackId(pack.packId)}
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
                              setPackMenu(null);
                              setPackName(pack.name);
                              setPackDescription(pack.description);
                              setPackShared(pack.shared);
                              setEditPackOpen(true);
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
                              setPackMenu(null);
                              setDeletePackOpen(true);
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
            {!packsQuery.isLoading && packs.length === 0 ? (
              <Empty title="还没有技能包" hint="创建第一个技能包，再添加技能。" />
            ) : null}
          </div>
        </aside>

        <section className={styles.main}>
          {packsQuery.isError ? (
            <ErrorState message="技能包加载失败" onRetry={() => void packsQuery.refetch()} />
          ) : !selected ? (
            <>
              <Empty
                title="先创建一个技能包"
                hint="技能包可复用；专家装配后才进入运行时提示。"
                action={{ label: "创建技能包", onClick: () => setCreatePackOpen(true) }}
              />
              <div className={styles.emptyActions}>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="market-open"
                  onClick={() => setMarketOpen(true)}
                >
                  技能市场
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="expert-market-open"
                  onClick={() => setExpertOpen(true)}
                >
                  专家市场
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="pack-import"
                  loading={importMutation.isPending}
                  disabled={!canWrite}
                  onClick={() => importInput.current?.click()}
                >
                  导入技能
                </Button>
                <input
                  ref={importInput}
                  type="file"
                  hidden
                  accept=".zip,application/zip"
                  data-testid="pack-import-input"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void importZip(file);
                  }}
                />
              </div>
            </>
          ) : (
            <>
              <div className={styles.toolbar}>
                <div className={styles.packTitle}>
                  <b data-testid="pack-title">{selected.name}</b>
                  <span>共 {items.length} 个技能</span>
                </div>
                <span className={styles.spacer} />
                <ViewToggle value={view} onChange={setView} testIdPrefix="skill-view" />
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    void packsQuery.refetch();
                    void skillsQuery.refetch();
                  }}
                >
                  刷新
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="pack-export"
                  onClick={() => {
                    window.location.href = skillPackExportUrl(selected.packId);
                  }}
                >
                  导出 ZIP
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="market-open"
                  onClick={() => setMarketOpen(true)}
                >
                  技能市场
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="expert-market-open"
                  onClick={() => setExpertOpen(true)}
                >
                  专家市场
                </Button>
                <input
                  ref={importInput}
                  type="file"
                  hidden
                  accept=".zip,application/zip"
                  data-testid="pack-import-input"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void importZip(file);
                  }}
                />
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="pack-import"
                  loading={importMutation.isPending}
                  disabled={!canWrite}
                  onClick={() => importInput.current?.click()}
                >
                  导入技能
                </Button>
                <Button
                  size="sm"
                  data-testid="skill-add"
                  disabled={!canManageSelected}
                  onClick={openCreateSkill}
                >
                  ＋ 添加技能
                </Button>
              </div>
              {importNote ? (
                <p className={styles.notice} data-testid="pack-import-note">
                  {importNote}
                </p>
              ) : null}
              {skillsQuery.isLoading ? <Loading label="载入技能…" /> : skillsQuery.isError ? (
                <ErrorState message="技能加载失败" onRetry={() => void skillsQuery.refetch()} />
              ) : items.length === 0 ? (
                <Empty
                  title="这个技能包还没有技能"
                  hint="添加一个 SKILL.md 描述的技能，再在专家页装配。"
                  action={canManageSelected
                    ? { label: "添加技能", onClick: openCreateSkill }
                    : undefined}
                />
              ) : view === "card" ? (
                <div className={styles.grid}>
                  {items.map((skill) => (
                    <article
                      key={skill.skillId}
                      className={styles.card}
                      data-testid="skill-card"
                    >
                      <SkillIcon
                        name={skillDisplayName(skill)}
                        emoji={skill.emoji}
                      />
                      <div className={styles.cardBody}>
                        <b>{skillDisplayName(skill)}</b>
                        <small>{skillDisplayDescription(skill) || "暂无描述"}</small>
                        <code>{skill.path}</code>
                      </div>
                      <div className={styles.cardActions}>
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="skill-view"
                          onClick={() => {
                            setViewing(skill);
                            setViewTab("preview");
                          }}
                        >
                          查看
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="skill-delete"
                          disabled={!canManageSelected}
                          onClick={() => setDeleting(skill)}
                        >
                          删除
                        </Button>
                      </div>
                    </article>
                  ))}
                </div>
              ) : (
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>技能</th>
                      <th>描述</th>
                      <th>路径</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {items.map((skill) => (
                      <tr key={skill.skillId}>
                        <td><b>{skill.emoji || "✦"} {skillDisplayName(skill)}</b></td>
                        <td>{skillDisplayDescription(skill) || "—"}</td>
                        <td><code>{skill.path}</code></td>
                        <td className={styles.rowActions}>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setViewing(skill);
                              setViewTab("preview");
                            }}
                          >
                            查看
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={!canManageSelected}
                            onClick={() => setDeleting(skill)}
                          >
                            删除
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </>
          )}
        </section>
      </div>

      <Drawer
        open={createPackOpen}
        onOpenChange={setCreatePackOpen}
        title="创建技能包"
        description="技能包可复用；创建后在专家抽屉中装配。"
        width={460}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setCreatePackOpen(false)}>取消</Button>
            <Button
              data-testid="pack-save"
              loading={createPack.isPending}
              disabled={!packName.trim()}
              onClick={() => createPack.mutate({
                name: packName.trim(), description: packDescription, shared: packShared,
              }, {
                onSuccess: (pack) => {
                  setCreatePackOpen(false);
                  setPackId(pack.packId);
                },
              })}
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
              onChange={(event) => setPackName(event.target.value)}
            />
          </label>
          <label className={styles.field}>
            描述
            <input
              data-testid="pack-description"
              value={packDescription}
              onChange={(event) => setPackDescription(event.target.value)}
            />
          </label>
          <label className={styles.check}>
            <input
              type="checkbox"
              checked={packShared}
              onChange={(event) => setPackShared(event.target.checked)}
            />
            共享给本租户（其他人可查看并装配）
          </label>
        </div>
      </Drawer>

      <Drawer
        open={editPackOpen}
        onOpenChange={setEditPackOpen}
        title="编辑技能包"
        description="修改名称、描述或共享范围。"
        width={460}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setEditPackOpen(false)}>取消</Button>
            <Button
              data-testid="pack-edit-save"
              loading={updatePack.isPending}
              disabled={!packName.trim()}
              onClick={() => {
                if (!selected) return;
                updatePack.mutate({
                  packId: selected.packId, name: packName.trim(),
                  description: packDescription, shared: packShared,
                }, { onSuccess: () => setEditPackOpen(false) });
              }}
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
            <input value={packName} onChange={(event) => setPackName(event.target.value)} />
          </label>
          <label className={styles.field}>
            描述
            <input
              value={packDescription}
              onChange={(event) => setPackDescription(event.target.value)}
            />
          </label>
          <label className={styles.check}>
            <input
              type="checkbox"
              checked={packShared}
              onChange={(event) => setPackShared(event.target.checked)}
            />
            共享给本租户（其他人可查看并装配）
          </label>
          <GroupGrantPicker
            resourceType="skill_pack"
            resourceKey={selected?.packId ?? null}
            canEdit={canManageSelected}
            onNotice={(message) => setNotice({ message, tone: "success" })}
            onError={(message) => setNotice({ message, tone: "error" })}
          />
        </div>
      </Drawer>

      <Dialog
        open={deletePackOpen}
        onOpenChange={setDeletePackOpen}
        title="删除技能包？"
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeletePackOpen(false)}>取消</Button>
            <Button
              variant="danger"
              data-testid="pack-delete-confirm"
              loading={removePack.isPending}
              onClick={() => {
                if (!selected) return;
                removePack.mutate(selected.packId, {
                  onSuccess: () => {
                    setDeletePackOpen(false);
                    setPackId(null);
                  },
                });
              }}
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

      <Drawer
        open={formOpen}
        onOpenChange={setFormOpen}
        title={editingSkill ? "编辑技能" : "创建技能"}
        description="技能内容保存为 SKILL.md；专家装配后才进入提示词。"
        width={620}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setFormOpen(false)}>取消</Button>
            <Button
              data-testid="skill-save"
              loading={createSkill.isPending || updateSkill.isPending}
              disabled={!form.name.trim() || !form.content.trim()}
              onClick={saveSkill}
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
              {aiButton(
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
                onChange={(next) => setDisplayLocale(next as "zh" | "en")}
                items={[
                  { key: "zh", label: "中文" },
                  { key: "en", label: "English" },
                ]}
              />
            </div>
            <label className={styles.field}>
              <span className={styles.labelRow}>
                <span>展示名称</span>
                {aiButton(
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
                {aiButton(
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
              {aiButton(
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

      <Drawer
        open={viewing !== null}
        onOpenChange={(open) => { if (!open) setViewing(null); }}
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
            <div className={styles.viewHead}>
              <b>技能实现内容</b>
              <span className={styles.spacer} />
              <Tabs
                ariaLabel="技能内容"
                variant="segmented"
                value={viewTab}
                onChange={setViewTab}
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
              <Button variant="secondary" onClick={() => setViewing(null)}>关闭</Button>
              <Button
                data-testid="skill-edit"
                disabled={!canManageSelected}
                onClick={() => openEditSkill(viewingDetail)}
              >
                编辑技能
              </Button>
            </div>
          </div>
        ) : <Loading label="读取技能…" />}
      </Drawer>

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title="删除技能？"
        width={400}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="skill-delete-confirm"
              loading={removeSkill.isPending}
              onClick={() => removeSkill.mutate(deleting?.skillId ?? "", {
                onSuccess: () => setDeleting(null),
              })}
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

      <Drawer
        open={marketOpen}
        onOpenChange={setMarketOpen}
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
            value={marketSearch}
            onChange={(event) => setMarketSearch(event.target.value)}
          />
          {marketError ? <p className={styles.marketError}>{marketError}</p> : null}
          {marketQuery.isLoading ? (
            <Loading label="正在连接 SkillHub…" />
          ) : marketQuery.isError ? (
            <ErrorState
              message="SkillHub 技能市场加载失败"
              onRetry={() => void marketQuery.refetch()}
            />
          ) : marketEntries.length === 0 ? (
            <Empty
              title={marketSearch ? "没有匹配的技能" : "SkillHub 暂无可展示条目"}
              hint={marketSearch ? "换个关键词试试。" : "稍后重试或检查 SkillHub 连接。"}
            />
          ) : (
            <div className={styles.marketGrid} data-testid="market-grid">
              {marketEntries.map((entry) => (
                <article
                  key={entry.entryId}
                  className={styles.marketCard}
                  data-testid="market-card"
                >
                  <div className={styles.marketHead}>
                    <SkillIcon name={entry.name} emoji={entry.emoji} size={38} />
                    <div className={styles.marketTitle}>
                      <b>{entry.name}</b>
                      <small>{entry.author} · v{entry.version}</small>
                    </div>
                    <StatusTag tone={entry.source === "hub" ? "blue" : "neutral"}>
                      {entry.source === "hub" ? "SkillHub" : "本地"}
                    </StatusTag>
                    <StatusTag tone="neutral">{entry.skillCount} 个技能</StatusTag>
                  </div>
                  <p>{entry.description || "暂无描述"}</p>
                  {entry.skills.length ? (
                    <div className={styles.marketSkills}>
                      包含：{entry.skills.join("、")}
                    </div>
                  ) : null}
                  <div className={styles.marketFoot}>
                    <span>安装后可在已安装技能中启停/卸载</span>
                    <Button
                      size="sm"
                      data-testid="market-install"
                      loading={installingId === entry.entryId}
                      disabled={!canWrite}
                      onClick={() => void installEntry(entry)}
                    >
                      安装
                    </Button>
                  </div>
                </article>
              ))}
            </div>
          )}
        </div>
      </Drawer>

      <Drawer
        open={expertOpen}
        onOpenChange={setExpertOpen}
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
            value={expertSearch}
            onChange={(event) => setExpertSearch(event.target.value)}
          />
          {expertQuery.isLoading ? (
            <Loading label="正在连接专家市场…" />
          ) : expertQuery.isError ? (
            <ErrorState
              message="专家市场加载失败"
              onRetry={() => void expertQuery.refetch()}
            />
          ) : (expertQuery.data?.items ?? []).length === 0 ? (
            <Empty
              title={expertSearch ? "没有匹配的专家包" : "专家市场暂无可导入条目"}
              hint={expertSearch ? "换个关键词试试。" : "稍后重试或检查专家市场连接。"}
            />
          ) : (
            <div className={styles.marketGrid} data-testid="expert-market-grid">
              {(expertQuery.data?.items ?? []).map((entry) => (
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
                      loading={expertImporting === entry.slug}
                      disabled={!canWrite}
                      onClick={() => void importExpertPackage(entry.slug, entry.name)}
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

      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone}
        onClose={() => setNotice(null)}
      />

    </PageShell>
  );
}
