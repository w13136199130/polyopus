/**
 * 知识库 (docs/52 §9): 左库卡片列 + 右文档面板；文档默认卡片视图，
 * 设置与编辑都改成右侧抽屉，检索测试保留为 PolyOpus 自有 Tab。
 */
import { apiErrorMessage } from "@/lib/api/client";

import { useDeferredValue, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Empty, Tabs, useToastFeedback } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { useKnowledgeT } from "@/lib/knowledgeI18n";
import { useCan } from "@/lib/auth/permissions";
import { useSession } from "@/lib/auth/session";
import { knowledge } from "@/lib/api/endpoints";
import type { SearchBody } from "@/lib/api/openapi.gen";
import type { KnowledgeBaseRow, KnowledgeSearchResult } from "@/lib/api/wire";
import {
  useCreateKb,
  useDeleteDoc,
  useDeleteKb,
  useKnowledgeBases,
  useKnowledgeDocs,
  useReindexDoc,
  useReindexKb,
  useSearchKb,
  useUpdateKb,
  useUploadDoc,
} from "@/features/knowledge/api";
import { KbLibrary } from "./KbLibrary";
import type { DocView } from "./DocViews";
import { KnowledgeDocs } from "./KnowledgeDocs";
import { KnowledgePanelHeader } from "./KnowledgePanelHeader";
import { KnowledgeEvalPanel } from "./KnowledgeEvalPanel";
import { KnowledgeOverlays } from "./KnowledgeOverlays";
import { RetrievalPanel } from "./RetrievalPanel";
import { ReportReviewDrawer } from "@/features/reports/ReportReviewDrawer";
import styles from "./KnowledgePage.module.css";

const SUPPORTED_EXT = /\.(md|markdown|txt|pdf|docx)$/i;
const BINARY_EXT = /\.(pdf|docx)$/i;
type Tab = "docs" | "retrieval";

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...Array.from(bytes.subarray(index, index + chunk)));
  }
  return btoa(binary);
}

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function downloadJson(name: string, value: unknown) {
  const blob = new Blob([JSON.stringify(value, null, 2)], {
    type: "application/json;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${name}.json`;
  anchor.click();
  URL.revokeObjectURL(url);
}

export function KnowledgePage() {
  const tr = useT();
  const ct = useKnowledgeT();
  const canWrite = useCan("knowledge:write");
  const { user } = useSession();
  const userId = user?.userId ?? "";
  const kbsQuery = useKnowledgeBases();
  const [activeKb, setActiveKb] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("docs");
  const [reviewOpen, setReviewOpen] = useState(false);

  const kbs = kbsQuery.data?.items ?? [];
  const retrieval = kbsQuery.data?.retrieval;
  const embeddingConfigured = retrieval?.embeddingConfigured ?? false;
  const embeddingStrategy = retrieval?.embeddingStrategy ?? null;
  const embeddingSemantic = retrieval?.embeddingSemantic ?? false;
  const featureEnabled = retrieval?.featureEnabled ?? embeddingConfigured;
  const prerequisitesOk = retrieval?.prerequisitesOk ?? embeddingConfigured;
  const retrievalChecks = retrieval?.checks ?? [];
  const vectorBackend = retrieval?.vectorBackend;
  const semanticReady = embeddingConfigured && prerequisitesOk;
  const kbId = activeKb
    ?? kbs.find((row) => row.ownerId === userId)?.kbId
    ?? kbs[0]?.kbId
    ?? null;
  const active = kbs.find((row) => row.kbId === kbId) ?? null;
  const canEditActive = canWrite && active !== null && active.ownerId === userId;

  const [docSearch, setDocSearch] = useState("");
  const deferredDocSearch = useDeferredValue(docSearch.trim());
  const [docView, setDocView] = useState<DocView>("card");
  const docsQuery = useKnowledgeDocs(kbId, deferredDocSearch);
  const docs = docsQuery.data?.items ?? [];

  const createKb = useCreateKb();
  const updateKb = useUpdateKb();
  const deleteKb = useDeleteKb();
  const upload = useUploadDoc(kbId ?? "");
  const deleteDoc = useDeleteDoc(kbId ?? "");
  const reindex = useReindexKb();
  const reindexDoc = useReindexDoc(kbId ?? "");
  const search = useSearchKb(kbId ?? "");

  const [createOpen, setCreateOpen] = useState(false);
  const [editTarget, setEditTarget] = useState<KnowledgeBaseRow | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [pasteOpen, setPasteOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<NonNullable<SearchBody["mode"]>>("lexical");
  const [lastLatencyMs, setLastLatencyMs] = useState<number | null>(null);
  const [result, setResult] = useState<KnowledgeSearchResult | null>(null);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [pendingKbDelete, setPendingKbDelete] = useState<KnowledgeBaseRow | null>(null);
  const { setNotice, setError } = useToastFeedback();

  const previewQuery = useQuery({
    queryKey: ["knowledge-preview", previewId],
    queryFn: () => knowledge.preview(previewId as string),
    enabled: previewId !== null,
  });

  const uploading = useMemo(() => upload.isPending, [upload.isPending]);

  function selectKb(next: string) {
    setActiveKb(next);
    setSelected(new Set());
    setResult(null);
  }

  async function uploadFiles(files: FileList | File[]) {
    if (!kbId) return;
    setError(null);
    let done = 0;
    for (const file of Array.from(files)) {
      if (!SUPPORTED_EXT.test(file.name)) {
        setError(ct("暂不支持 {name}（仅 .md/.markdown/.txt/.pdf/.docx）", { name: file.name }));
        continue;
      }
      try {
        if (BINARY_EXT.test(file.name)) {
          const bytes = new Uint8Array(await file.arrayBuffer());
          await upload.mutateAsync({
            filename: file.name,
            contentBase64: bytesToBase64(bytes),
          });
        } else {
          await upload.mutateAsync({
            filename: file.name,
            content: await file.text(),
          });
        }
        done += 1;
      } catch (err) {
        setError(messageOf(err));
      }
    }
    if (done) setNotice(ct("已上传 {n} 个文档", { n: done }));
  }

  async function batchDelete() {
    setError(null);
    let done = 0;
    for (const docId of selected) {
      try {
        await deleteDoc.mutateAsync(docId);
        done += 1;
      } catch (err) {
        setError(messageOf(err));
      }
    }
    setSelected(new Set());
    if (done) setNotice(ct("已删除 {n} 个文档", { n: done }));
  }

  async function batchReindex() {
    setError(null);
    let done = 0;
    for (const docId of selected) {
      try {
        await reindexDoc.mutateAsync(docId);
        done += 1;
      } catch (err) {
        setError(messageOf(err));
      }
    }
    setSelected(new Set());
    if (done) setNotice(ct("已重建 {n} 个文档的索引", { n: done }));
  }

  async function runSearch(event: React.FormEvent) {
    event.preventDefault();
    if (!kbId || !query.trim()) return;
    setError(null);
    const started = performance.now();
    const effectiveMode = semanticReady ? mode : "lexical";
    try {
      const found = await search.mutateAsync({
        query: query.trim(), mode: effectiveMode,
      });
      setResult(found);
      setLastLatencyMs(Math.max(1, Math.round(performance.now() - started)));
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function exportList(kb: KnowledgeBaseRow) {
    try {
      const payload = await knowledge.docs(kb.kbId);
      downloadJson(`knowledge-${kb.name}`, {
        kbId: kb.kbId,
        name: kb.name,
        documents: payload.items,
      });
    } catch (err) {
      setError(messageOf(err));
    }
  }

  async function confirmKbDelete() {
    if (!pendingKbDelete) return;
    setError(null);
    try {
      await deleteKb.mutateAsync(pendingKbDelete.kbId);
      setActiveKb(null);
      setTab("docs");
      setSettingsOpen(false);
      setNotice(ct("已删除 {name}", { name: pendingKbDelete.name }));
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setPendingKbDelete(null);
    }
  }

  return (
    <PageShell
      title={tr("page.knowledge.title")}
      subtitle={tr("page.knowledge.subtitle")}
      actions={
        <>
          <Button
            size="sm"
            variant="outline"
            data-testid="report-review-open"
            onClick={() => setReviewOpen(true)}
          >
            {ct("洪评复核")}
          </Button>
          <Button
            size="sm"
            variant="outline"
            data-testid="kb-settings-open"
            disabled={!active}
            onClick={() => setSettingsOpen(true)}
          >
            {tr("page.knowledge.settings")}
          </Button>
        </>
      }
    >
      <div className={styles.layout}>
        <KbLibrary
          kbs={kbs}
          loading={kbsQuery.isLoading}
          activeId={kbId}
          canWrite={canWrite}
          userId={userId}
          onSelect={selectKb}
          onCreate={() => setCreateOpen(true)}
          onEdit={setEditTarget}
          onDelete={setPendingKbDelete}
          onExport={(kb) => void exportList(kb)}
        />

        <section className={styles.panel}>
          {!active ? (
            <Empty
              title={tr("page.knowledge.selectTitle")}
              hint={tr("page.knowledge.selectHint")}
              action={canWrite ? { label: tr("page.knowledge.new"), onClick: () => setCreateOpen(true) } : undefined}
            />
          ) : (
            <>
              <KnowledgePanelHeader
                active={active}
                canWrite={canEditActive}
                uploading={uploading}
                pasteOpen={pasteOpen}
                onTogglePaste={() => setPasteOpen((open) => !open)}
                onFiles={(files) => void uploadFiles(files)}
              />

              <Tabs
                ariaLabel={ct("知识库视图")}
                value={tab}
                onChange={setTab}
                items={[
                  { key: "docs", label: ct("文档"), testId: "kb-tab-docs" },
                  { key: "retrieval", label: ct("检索测试"), testId: "kb-tab-retrieval" },
                ]}
              />

              {tab === "docs" ? (
                <KnowledgeDocs
                  docs={docs}
                  loading={docsQuery.isLoading}
                  error={docsQuery.isError}
                  onRetry={() => void docsQuery.refetch()}
                  canWrite={canEditActive}
                  uploading={uploading}
                  docSearch={docSearch}
                  onDocSearch={setDocSearch}
                  docView={docView}
                  onDocView={setDocView}
                  selected={selected}
                  onSelect={(docId, checked) => setSelected((current) => {
                    const next = new Set(current);
                    if (checked) next.add(docId);
                    else next.delete(docId);
                    return next;
                  })}
                  onSelectAll={(checked) =>
                    setSelected(checked ? new Set(docs.map((doc) => doc.docId)) : new Set())}
                  pasteOpen={pasteOpen}
                  onTogglePaste={() => setPasteOpen((open) => !open)}
                  onUploadFiles={(files) => void uploadFiles(files)}
                  onUploadText={async (name, text) => {
                    const doc = await upload.mutateAsync({ filename: name, content: text });
                    setNotice(ct("已上传 {name}（{n} 个切片）", {
                      name: doc.filename, n: doc.chunkCount,
                    }));
                  }}
                  onPreview={setPreviewId}
                  onReindex={(doc) => reindexDoc.mutate(doc.docId, {
                    onSuccess: () => setNotice(ct("已重建 {name} 的索引", { name: doc.filename })),
                    onError: (err) => setError(messageOf(err)),
                  })}
                  onDelete={(doc) => deleteDoc.mutate(doc.docId, {
                    onSuccess: () => setNotice(ct("已删除 {name}", { name: doc.filename })),
                    onError: (err) => setError(messageOf(err)),
                  })}
                  onBatchReindex={() => void batchReindex()}
                  onBatchDelete={() => void batchDelete()}
                  onClearSelection={() => setSelected(new Set())}
                />
              ) : (
                <>
                  <RetrievalPanel
                    active={active}
                    query={query}
                    onQuery={setQuery}
                    mode={semanticReady ? mode : "lexical"}
                    onMode={(value) => setMode(value as NonNullable<SearchBody["mode"]>)}
                    embeddingConfigured={embeddingConfigured}
                    embeddingStrategy={embeddingStrategy}
                    embeddingSemantic={embeddingSemantic}
                    featureEnabled={featureEnabled}
                    prerequisitesOk={prerequisitesOk}
                    checks={retrievalChecks}
                    vectorBackend={vectorBackend}
                    running={search.isPending}
                    onSearch={(event) => void runSearch(event)}
                    result={result}
                    latencyMs={lastLatencyMs}
                  />
                  <KnowledgeEvalPanel
                    kbId={kbId ?? ""}
                    mode={semanticReady ? mode : "lexical"}
                    disabled={!kbId || active.docCount === 0}
                  />
                </>
              )}
            </>
          )}
        </section>
      </div>

      <KnowledgeOverlays
        createOpen={createOpen}
        onCreateOpenChange={setCreateOpen}
        createPending={createKb.isPending}
        onCreate={async (body) => {
          const kb = await createKb.mutateAsync(body);
          selectKb(kb.kbId);
          setNotice(ct("已创建知识库 {name}", { name: kb.name }));
        }}
        editTarget={editTarget}
        onEditClose={() => setEditTarget(null)}
        updatePending={updateKb.isPending}
        onEditSave={async (input) => {
          const kb = await updateKb.mutateAsync(input);
          setNotice(ct("已保存 {name}", { name: kb.name }));
        }}
        settingsOpen={settingsOpen}
        active={active}
        onSettingsClose={() => setSettingsOpen(false)}
        reindexPending={reindex.isPending}
        deletePending={deleteKb.isPending}
        onReindex={() => {
          if (!active) return;
          reindex.mutate(active.kbId, {
            onSuccess: () => setNotice(ct("索引已重建")),
            onError: (err) => setError(messageOf(err)),
          });
        }}
        onRequestDelete={() => {
          if (active) setPendingKbDelete(active);
        }}
        deleteTarget={pendingKbDelete}
        onDeleteTarget={setPendingKbDelete}
        onConfirmDelete={() => void confirmKbDelete()}
        previewId={previewId}
        previewFile={previewQuery.data?.doc.filename}
        previewLoading={previewQuery.isLoading}
        previewChunks={previewQuery.data?.chunks ?? []}
        onPreviewClose={() => setPreviewId(null)}
        canWrite={canWrite}
        canEditActive={canEditActive}
      />
      <ReportReviewDrawer
        open={reviewOpen}
        onClose={() => setReviewOpen(false)}
        canWrite={canWrite}
      />

    </PageShell>
  );
}
