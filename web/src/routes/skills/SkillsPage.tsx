/** 技能包：tenant-wide reusable packs; experts assemble skills later. */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Empty,
  ErrorState,
  Loading,
  Toast,
  ViewToggle,
  type ToastTone,
} from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { useSkillsT } from "@/lib/skillsI18n";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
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
import {
  DeletePackDialog,
  DeleteSkillDialog,
  ExpertMarketDrawer,
  MarketDrawer,
  PackCreateDrawer,
  PackEditDrawer,
  PackRail,
  SkillFormDrawer,
  SkillViewDrawer,
} from "./SkillsPageParts";
import {
  EMPTY_SKILL,
  dependencyTokens,
  skillToForm,
  type DisplayLocale,
  type PolishField,
  type SkillForm,
} from "./skillsPageHelpers";
import styles from "./SkillsPage.module.css";

export function SkillsPage() {
  const tr = useT();
  const ct = useSkillsT();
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
  const [formOpen, setFormOpen] = useState(false);
  const [editingSkill, setEditingSkill] = useState<Skill | null>(null);
  const [form, setForm] = useState<SkillForm>(EMPTY_SKILL);
  const [viewing, setViewing] = useState<Skill | null>(null);
  const [viewTab, setViewTab] = useState<"preview" | "source">("preview");
  const [displayLocale, setDisplayLocale] = useState<DisplayLocale>("zh");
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
        message: ct("已导入专家包「{name}」（{n} 个技能）", {
          name, n: pack.skillCount,
        }),
        tone: "success",
      });
    } catch (cause) {
      setNotice({
        message: cause instanceof Error
          ? ct("导入失败：{error}", { error: cause.message })
          : ct("导入失败"),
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
        message: ct("已安装「{name}」（{n} 个技能），可在「个性化 / 技能 / 已安装技能」查看", {
          name: pack.name, n: pack.skillCount,
        }),
        tone: "success",
      });
    } catch (cause) {
      setMarketError(
        cause instanceof Error
          ? ct("安装失败：{error}", { error: cause.message })
          : ct("安装失败"),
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
        reader.onerror = () => reject(new Error(ct("读取文件失败")));
        reader.readAsDataURL(file);
      });
      const imported = await importMutation.mutateAsync({
        contentBase64, filename: file.name,
      });
      setPackId(imported.packId);
      setImportNote(
        ct("已导入「{name}」（{n} 个技能）", {
          name: imported.name, n: imported.skillCount,
        }),
      );
    } catch (cause) {
      setImportNote(
        cause instanceof Error
          ? ct("导入失败：{error}", { error: cause.message })
          : ct("导入失败"),
      );
    } finally {
      if (importInput.current) importInput.current.value = "";
    }
  }

  useEffect(() => {
    if (!selected) return;
    setPackName(selected.name);
    setPackDescription(selected.description);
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
    setForm(skillToForm(skill));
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
    const version = form.version.trim() || undefined;
    const dependencies = dependencyTokens(form.dependencies);
    if (editingSkill) {
      updateSkill.mutate({
        skillId: editingSkill.skillId,
        name: form.name.trim(),
        description: form.description,
        emoji: form.emoji,
        content: form.content,
        version: version ?? "",
        dependencies,
        display: displayBody,
        metadata,
      }, { onSuccess: () => setFormOpen(false) });
    } else {
      createSkill.mutate({
        name: form.name.trim(),
        description: form.description,
        emoji: form.emoji,
        content: form.content,
        version,
        dependencies,
        display: displayBody,
        metadata,
      }, { onSuccess: () => setFormOpen(false) });
    }
  }

  async function polish(
    field: PolishField,
    locale: DisplayLocale,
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
        cause instanceof Error
          ? ct("AI 润色失败：{error}", { error: cause.message })
          : ct("AI 润色失败"),
      );
    } finally {
      setPolishBusy(null);
    }
  }

  function renderAiButton(
    key: string,
    field: PolishField,
    locale: DisplayLocale,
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
        ✨ {ct("AI 润色")}
      </Button>
    );
  }

  function openCreatePack() {
    setPackName("");
    setPackDescription("");
    setCreatePackOpen(true);
  }

  function openEditPack(pack: SkillPack) {
    setPackMenu(null);
    setPackName(pack.name);
    setPackDescription(pack.description);
    setEditPackOpen(true);
  }

  function openDeletePack() {
    setPackMenu(null);
    setDeletePackOpen(true);
  }

  return (
    <PageShell
      title={tr("page.skills.title")}
      subtitle={tr("page.skills.subtitle")}
    >
      <div className={styles.layout}>
        <PackRail
          loading={packsQuery.isLoading}
          packs={packs}
          activePackId={activePackId}
          userId={userId}
          canWrite={canWrite}
          packMenu={packMenu}
          setPackMenu={setPackMenu}
          onSelectPack={setPackId}
          onCreatePack={openCreatePack}
          onEditPack={openEditPack}
          onDeletePack={openDeletePack}
        />

        <section className={styles.main}>
          {packsQuery.isError ? (
            <ErrorState message={tr("page.skills.loadError")} onRetry={() => void packsQuery.refetch()} />
          ) : !selected ? (
            <>
              <Empty
                title={tr("page.skills.emptyTitle")}
                hint={tr("page.skills.emptyHint")}
                action={{ label: tr("page.skills.create"), onClick: () => setCreatePackOpen(true) }}
              />
              <div className={styles.emptyActions}>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="market-open"
                  onClick={() => setMarketOpen(true)}
                >
                  {ct("技能市场")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="expert-market-open"
                  onClick={() => setExpertOpen(true)}
                >
                  {ct("专家市场")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="pack-import"
                  loading={importMutation.isPending}
                  disabled={!canWrite}
                  onClick={() => importInput.current?.click()}
                >
                  {ct("导入技能")}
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
                  <span>{ct("共 {n} 个技能", { n: items.length })}</span>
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
                  {ct("刷新")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="pack-export"
                  onClick={() => {
                    window.location.href = skillPackExportUrl(selected.packId);
                  }}
                >
                  {ct("导出 ZIP")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="market-open"
                  onClick={() => setMarketOpen(true)}
                >
                  {ct("技能市场")}
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="expert-market-open"
                  onClick={() => setExpertOpen(true)}
                >
                  {ct("专家市场")}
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
                  {ct("导入技能")}
                </Button>
                <Button
                  size="sm"
                  data-testid="skill-add"
                  disabled={!canManageSelected}
                  onClick={openCreateSkill}
                >
                  ＋ {ct("添加技能")}
                </Button>
              </div>
              {importNote ? (
                <p className={styles.notice} data-testid="pack-import-note">
                  {importNote}
                </p>
              ) : null}
              {skillsQuery.isLoading ? <Loading label={ct("载入技能…")} /> : skillsQuery.isError ? (
                <ErrorState message={ct("技能加载失败")} onRetry={() => void skillsQuery.refetch()} />
              ) : items.length === 0 ? (
                <Empty
                  title={ct("这个技能包还没有技能")}
                  hint={ct("添加一个 SKILL.md 描述的技能，再在专家页装配。")}
                  action={canManageSelected
                    ? { label: ct("添加技能"), onClick: openCreateSkill }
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
                        <small>{skillDisplayDescription(skill) || ct("暂无描述")}</small>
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
                          {ct("查看")}
                        </Button>
                        <Button
                          size="sm"
                          variant="ghost"
                          data-testid="skill-delete"
                          disabled={!canManageSelected}
                          onClick={() => setDeleting(skill)}
                        >
                          {ct("删除")}
                        </Button>
                      </div>
                    </article>
                  ))}
                </div>
              ) : (
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>{ct("技能")}</th>
                      <th>{ct("描述")}</th>
                      <th>{ct("路径")}</th>
                      <th>{ct("操作")}</th>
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
                            {ct("查看")}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={!canManageSelected}
                            onClick={() => setDeleting(skill)}
                          >
                            {ct("删除")}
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

      <PackCreateDrawer
        open={createPackOpen}
        onOpenChange={setCreatePackOpen}
        packName={packName}
        packDescription={packDescription}
        onPackNameChange={setPackName}
        onPackDescriptionChange={setPackDescription}
        pending={createPack.isPending}
        onSubmit={() => createPack.mutate({
          name: packName.trim(), description: packDescription, shared: false,
        }, {
          onSuccess: (pack) => {
            setCreatePackOpen(false);
            setPackId(pack.packId);
          },
        })}
      />

      <PackEditDrawer
        open={editPackOpen}
        onOpenChange={setEditPackOpen}
        packName={packName}
        packDescription={packDescription}
        onPackNameChange={setPackName}
        onPackDescriptionChange={setPackDescription}
        pending={updatePack.isPending}
        selectedPackId={selected?.packId ?? null}
        canManageSelected={canManageSelected}
        onGrantNotice={(message, tone) => setNotice({ message, tone })}
        onSubmit={() => {
          if (!selected) return;
          updatePack.mutate({
            packId: selected.packId, name: packName.trim(),
            description: packDescription,
          }, { onSuccess: () => setEditPackOpen(false) });
        }}
      />

      <DeletePackDialog
        open={deletePackOpen}
        onOpenChange={setDeletePackOpen}
        selected={selected}
        pending={removePack.isPending}
        onConfirm={() => {
          if (!selected) return;
          removePack.mutate(selected.packId, {
            onSuccess: () => {
              setDeletePackOpen(false);
              setPackId(null);
            },
          });
        }}
      />

      <SkillFormDrawer
        open={formOpen}
        onOpenChange={setFormOpen}
        editingSkill={editingSkill}
        form={form}
        setForm={setForm}
        displayLocale={displayLocale}
        setDisplayLocale={setDisplayLocale}
        polishError={polishError}
        pending={createSkill.isPending || updateSkill.isPending}
        onSave={saveSkill}
        renderAiButton={renderAiButton}
      />

      <SkillViewDrawer
        open={viewing !== null}
        onClose={() => setViewing(null)}
        viewingDetail={viewingDetail}
        viewTab={viewTab}
        onViewTabChange={setViewTab}
        canManageSelected={canManageSelected}
        onEdit={openEditSkill}
      />

      <DeleteSkillDialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        deleting={deleting}
        pending={removeSkill.isPending}
        onConfirm={() => removeSkill.mutate(deleting?.skillId ?? "", {
          onSuccess: () => setDeleting(null),
        })}
      />

      <MarketDrawer
        open={marketOpen}
        onOpenChange={setMarketOpen}
        search={marketSearch}
        onSearchChange={setMarketSearch}
        error={marketError}
        loading={marketQuery.isLoading}
        isError={marketQuery.isError}
        onRetry={() => void marketQuery.refetch()}
        entries={marketEntries}
        installingId={installingId}
        canWrite={canWrite}
        onInstall={(entry) => void installEntry(entry)}
      />

      <ExpertMarketDrawer
        open={expertOpen}
        onOpenChange={setExpertOpen}
        search={expertSearch}
        onSearchChange={setExpertSearch}
        loading={expertQuery.isLoading}
        isError={expertQuery.isError}
        onRetry={() => void expertQuery.refetch()}
        items={expertQuery.data?.items ?? []}
        importingSlug={expertImporting}
        canWrite={canWrite}
        onImport={(slug, name) => void importExpertPackage(slug, name)}
      />

      <Toast
        message={notice?.message ?? null}
        tone={notice?.tone}
        onClose={() => setNotice(null)}
      />

    </PageShell>
  );
}
