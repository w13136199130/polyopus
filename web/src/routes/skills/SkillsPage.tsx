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
  ViewToggle,
} from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useCan } from "@/lib/auth/permissions";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import type { Skill, SkillMarketEntry, SkillPack } from "@/lib/api/wire";
import { skillPackExportUrl } from "@/lib/api/endpoints";
import {
  useCreatePack,
  useCreateSkill,
  useDeletePack,
  useDeleteSkill,
  useImportPack,
  useInstallMarketEntry,
  usePackSkill,
  usePackSkills,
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
}

const EMPTY_SKILL: SkillForm = { name: "", description: "", emoji: "", content: "" };

export function SkillsPage() {
  const canWrite = useCan("agent:write");
  const packsQuery = useSkillPacks();
  const packs = packsQuery.data?.items ?? [];
  const [packId, setPackId] = useState<string | null>(null);
  const selected = packs.find((pack) => pack.packId === packId) ?? packs[0] ?? null;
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
  const [deleting, setDeleting] = useState<Skill | null>(null);

  const detail = usePackSkill(activePackId, viewing?.skillId ?? null);
  const createPack = useCreatePack();
  const updatePack = useUpdatePack();
  const removePack = useDeletePack();
  const createSkill = useCreateSkill(activePackId ?? "");
  const updateSkill = useUpdateSkill(activePackId ?? "");
  const removeSkill = useDeleteSkill(activePackId ?? "");
  const importMutation = useImportPack();
  const marketQuery = useSkillMarket();
  const installMarket = useInstallMarketEntry();
  const importInput = useRef<HTMLInputElement | null>(null);
  const [importNote, setImportNote] = useState<string | null>(null);
  const [marketOpen, setMarketOpen] = useState(false);
  const [marketSearch, setMarketSearch] = useState("");
  const [marketError, setMarketError] = useState<string | null>(null);
  const [installingId, setInstallingId] = useState<string | null>(null);

  async function installEntry(entry: SkillMarketEntry) {
    setInstallingId(entry.entryId);
    setMarketError(null);
    try {
      const pack = await installMarket.mutateAsync(entry.entryId);
      setPackId(pack.packId);
      setImportNote(`已安装「${pack.name}」（${pack.skillCount} 个技能）`);
      setMarketOpen(false);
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
  const marketEntries = useMemo(() => {
    const needle = marketSearch.trim().toLowerCase();
    const entries = marketQuery.data?.items ?? [];
    if (!needle) return entries;
    return entries.filter((entry) => (
      `${entry.name} ${entry.description} ${entry.tags.join(" ")}`
        .toLowerCase().includes(needle)
    ));
  }, [marketQuery.data, marketSearch]);
  const viewingDetail = detail.data && viewing
    && detail.data.skillId === viewing.skillId
    ? detail.data
    : viewing;

  function openCreateSkill() {
    setEditingSkill(null);
    setForm(EMPTY_SKILL);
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
    });
    setFormOpen(true);
    if (!skill.content) void detail.refetch();
  }

  function saveSkill() {
    if (!activePackId || !form.name.trim() || !form.content.trim()) return;
    if (editingSkill) {
      updateSkill.mutate({
        skillId: editingSkill.skillId,
        name: form.name.trim(),
        description: form.description,
        emoji: form.emoji,
        content: form.content,
      }, { onSuccess: () => setFormOpen(false) });
    } else {
      createSkill.mutate({
        name: form.name.trim(),
        description: form.description,
        emoji: form.emoji,
        content: form.content,
      }, { onSuccess: () => setFormOpen(false) });
    }
  }

  return (
    <PageShell
      title="技能包"
      subtitle="创建和维护可复用的技能包；添加技能后在专家页装配。"
      actions={(
        <div className={styles.headerActions}>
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
            variant="outline"
            data-testid="market-open"
            onClick={() => {
              setMarketSearch("");
              setMarketError(null);
              setMarketOpen(true);
            }}
          >
            技能市场
          </Button>
        </div>
      )}
      filters={(
        <div className={styles.filters}>
          <span className={styles.count}>
            {packs.length} 个技能包 · {items.length} 个技能
          </span>
          <span className={styles.spacer} />
          <span className={styles.hint}>
            技能不绑定专家；装配在「专家 → 技能」完成
          </span>
        </div>
      )}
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
              <button
                key={pack.packId}
                type="button"
                className={`${styles.packCard} ${
                  pack.packId === activePackId ? styles.packActive : ""
                }`}
                data-testid="pack-card"
                onClick={() => setPackId(pack.packId)}
              >
                <span className={styles.packGlyph}>▤</span>
                <span className={styles.packMeta}>
                  <b>{pack.name}</b>
                  <small>
                    {pack.shared ? "已共享" : "私有"} · {pack.skillCount} 个技能
                  </small>
                </span>
              </button>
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
            <Empty
              title="先创建一个技能包"
              hint="技能包可复用；专家装配后才进入运行时提示。"
              action={{ label: "创建技能包", onClick: () => setCreatePackOpen(true) }}
            />
          ) : (
            <>
              <div className={styles.toolbar}>
                <div className={styles.packTitle}>
                  <b data-testid="pack-title">{selected.name}</b>
                  <span>{selected.description || "暂无描述"}</span>
                </div>
                <span className={styles.spacer} />
                <ViewToggle value={view} onChange={setView} testIdPrefix="skill-view" />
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
                  data-testid="skill-add"
                  disabled={!canWrite}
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
              <div className={styles.packActions}>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={!canWrite}
                  onClick={() => {
                    setPackName(selected.name);
                    setPackDescription(selected.description);
                    setPackShared(selected.shared);
                    setEditPackOpen(true);
                  }}
                >
                  编辑技能包
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  className={styles.danger}
                  disabled={!canWrite}
                  data-testid="pack-delete"
                  onClick={() => setDeletePackOpen(true)}
                >
                  删除技能包
                </Button>
              </div>

              {skillsQuery.isLoading ? <Loading label="载入技能…" /> : skillsQuery.isError ? (
                <ErrorState message="技能加载失败" onRetry={() => void skillsQuery.refetch()} />
              ) : items.length === 0 ? (
                <Empty
                  title="这个技能包还没有技能"
                  hint="添加一个 SKILL.md 描述的技能，再在专家页装配。"
                  action={{ label: "添加技能", onClick: openCreateSkill }}
                />
              ) : view === "card" ? (
                <div className={styles.grid}>
                  {items.map((skill) => (
                    <article
                      key={skill.skillId}
                      className={styles.card}
                      data-testid="skill-card"
                    >
                      <span className={styles.emoji}>{skill.emoji || "✦"}</span>
                      <div className={styles.cardBody}>
                        <b>{skill.name}</b>
                        <small>{skill.description || "暂无描述"}</small>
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
                          disabled={!canWrite}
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
                        <td><b>{skill.emoji || "✦"} {skill.name}</b></td>
                        <td>{skill.description || "—"}</td>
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
                            disabled={!canWrite}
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

      <Dialog
        open={createPackOpen}
        onOpenChange={setCreatePackOpen}
        title="创建技能包"
        width={420}
        align="top"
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
            共享给本租户
          </label>
        </div>
      </Dialog>

      <Dialog
        open={editPackOpen}
        onOpenChange={setEditPackOpen}
        title="编辑技能包"
        width={420}
        align="top"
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
            共享给本租户
          </label>
        </div>
      </Dialog>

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
        title={editingSkill ? "编辑技能" : "添加技能"}
        description="技能内容保存为 SKILL.md；专家装配后才进入提示词。"
        width={560}
      >
        <div className={styles.form}>
          <label className={styles.field}>
            名称
            <input
              data-testid="skill-name"
              value={form.name}
              placeholder="查询天气"
              onChange={(event) => setForm({ ...form, name: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            描述
            <input
              data-testid="skill-description"
              value={form.description}
              onChange={(event) =>
                setForm({ ...form, description: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            Emoji
            <input
              data-testid="skill-emoji"
              value={form.emoji}
              placeholder="🌤️"
              onChange={(event) => setForm({ ...form, emoji: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            技能实现内容（Markdown）
            <textarea
              data-testid="skill-content"
              rows={14}
              className={styles.mono}
              value={form.content}
              placeholder={"# 查询天气\n\n## 步骤\n\n1. …"}
              onChange={(event) => setForm({ ...form, content: event.target.value })}
            />
          </label>
          <div className={styles.actions}>
            <Button variant="secondary" onClick={() => setFormOpen(false)}>取消</Button>
            <Button
              data-testid="skill-save"
              loading={createSkill.isPending || updateSkill.isPending}
              disabled={!form.name.trim() || !form.content.trim()}
              onClick={saveSkill}
            >
              保存
            </Button>
          </div>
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
                disabled={!canWrite}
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
        title="技能市场"
        description="本地技能目录；安装会创建新的技能包，不覆盖现有内容。"
        width={560}
      >
        <div className={styles.form}>
          <input
            className={styles.marketSearch}
            type="search"
            placeholder="搜索技能包或标签"
            aria-label="搜索技能市场"
            value={marketSearch}
            onChange={(event) => setMarketSearch(event.target.value)}
          />
          {marketError ? <p className={styles.marketError}>{marketError}</p> : null}
          {marketQuery.isLoading ? (
            <Loading label="读取技能市场…" />
          ) : marketQuery.isError ? (
            <ErrorState
              message="技能市场加载失败"
              onRetry={() => void marketQuery.refetch()}
            />
          ) : marketEntries.length === 0 ? (
            <Empty
              title={marketSearch ? "没有匹配的技能包" : "还没有配置本地技能目录"}
              hint={marketSearch
                ? "换个关键词试试。"
                : "设置 POLY_SKILL_MARKET_DIR 指向包含 index.json 的目录。"}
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
                    <b>{entry.name}</b>
                    <StatusTag tone="neutral">v{entry.version}</StatusTag>
                  </div>
                  <p>{entry.description || "暂无描述"}</p>
                  {entry.tags.length ? (
                    <div className={styles.marketTags}>
                      {entry.tags.map((tag) => (
                        <span key={tag}>{tag}</span>
                      ))}
                    </div>
                  ) : null}
                  <div className={styles.marketFoot}>
                    <span>{entry.author} · {entry.skillCount} 个技能</span>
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
    </PageShell>
  );
}
