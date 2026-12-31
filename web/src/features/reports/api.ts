/** P1-09 report library, extraction recovery and review hooks. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { reports } from "@/lib/api/endpoints";

export type ReportReviewAction =
  | "accept" | "not_applicable" | "correct" | "resolve_conflict";

export interface ReportRunUsage {
  calls: number;
  tokens: number;
  costMicros: number;
}

export interface ReportRunSummary {
  runId: string;
  reportId: string;
  jobId?: string;
  status: string;
  stage: string;
  progress: number;
  templateId: string;
  model?: string;
  provider?: string;
  requestedModel?: string;
  cacheKey?: string;
  errorCode: string;
  errorText: string;
  groupStatuses?: Array<Record<string, unknown>>;
  coverage?: Record<string, unknown>;
  review?: Record<string, unknown>;
  params?: Record<string, unknown>;
  budget?: Record<string, unknown>;
  retryOf?: string | null;
  createdAt: number;
  updatedAt: number;
  finishedAt?: number | null;
  usage?: ReportRunUsage;
}

export interface ReportDocumentRow {
  reportId: string;
  filename: string;
  mime: string;
  size: number;
  parseStatus: string;
  parseError?: string;
  pageCount?: number;
  createdAt: number;
  latestRun?: ReportRunSummary | null;
}

export interface ReportFieldConflict {
  值?: unknown;
  依据页码?: number[];
  依据原文?: string;
}

export interface ReportReviewField {
  fieldKey: string;
  fieldName: string;
  group: string;
  categoryCode: string;
  objectIndex: number | null;
  value?: unknown;
  valueNormalized?: unknown;
  value_raw?: unknown;
  value_normalized?: unknown;
  unit?: string | null;
  status?: string | null;
  confidence?: number | null;
  pages?: number[];
  quote?: string;
  bbox?: unknown;
  anchor?: unknown;
  conflict?: boolean;
  conflicts?: ReportFieldConflict[];
  reviewedBy?: string | null;
  reviewedAt?: number | null;
  reviewNote?: string;
}

export interface ReportReviewEdit {
  editId: string;
  fieldKey: string;
  fieldName: string;
  action: ReportReviewAction;
  value?: string | null;
  note: string;
  actorId: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  createdAt: number;
}

export interface ReportReviewSummary {
  status?: string;
  editCount?: number;
  lastAction?: string;
  lastActor?: string;
  lastAt?: number;
  lastField?: string;
}

export interface ReportReviewResponse {
  runId: string;
  review: ReportReviewSummary;
  fields: ReportReviewField[];
  edits: ReportReviewEdit[];
  result: Record<string, unknown>;
}

export const reportKeys = {
  documents: ["reports", "documents"] as const,
  extractions: (reportId: string) =>
    ["reports", "extractions", reportId] as const,
  review: (runId: string) => ["reports", "review", runId] as const,
};

export function useReportDocuments(enabled: boolean) {
  return useQuery({
    queryKey: reportKeys.documents,
    queryFn: async () => {
      const payload = await reports.listDocuments() as unknown as {
        items?: ReportDocumentRow[];
      };
      return payload.items ?? [];
    },
    enabled,
    refetchInterval: enabled ? 5_000 : false,
  });
}

export function useReportRuns(
  reportId: string | null,
  enabled: boolean,
  pollWhileEmpty = false,
) {
  return useQuery({
    queryKey: reportKeys.extractions(reportId ?? ""),
    queryFn: async () => {
      const payload = await reports.listExtractions(
        reportId as string,
      ) as unknown as { items?: ReportRunSummary[] };
      return payload.items ?? [];
    },
    enabled: enabled && Boolean(reportId),
    refetchInterval: (query) => {
      const rows = query.state.data as ReportRunSummary[] | undefined;
      const active = (rows ?? []).some(
        (row) => row.status === "queued" || row.status === "running",
      );
      if (active) return 3_000;
      // A chat attachment can be mounted before the agent calls
      // report.extract. Keep checking so the card catches the new run
      // without requiring a page refresh.
      return pollWhileEmpty && !rows?.length ? 5_000 : false;
    },
  });
}

export function useReportReview(runId: string | null) {
  return useQuery({
    queryKey: reportKeys.review(runId ?? ""),
    queryFn: async () =>
      await reports.getReview(runId as string) as unknown as ReportReviewResponse,
    enabled: Boolean(runId),
    retry: false,
  });
}

export interface ReportReviewInput {
  reportId: string;
  runId: string;
  fieldKey: string;
  action: ReportReviewAction;
  value?: string;
  note?: string;
}

export function useReportReviewAction() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: ReportReviewInput) =>
      reports.review(input.runId, {
        fieldKey: input.fieldKey,
        action: input.action,
        ...(input.value !== undefined ? { value: input.value } : {}),
        note: input.note ?? "",
      }),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({
        queryKey: reportKeys.review(input.runId),
      });
      void client.invalidateQueries({
        queryKey: reportKeys.extractions(input.reportId),
      });
    },
  });
}

export function useStartReportExtraction(reportId: string | null) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      force?: boolean; retryOf?: string; model?: string;
    }) => reports.startExtraction(reportId as string, body),
    onSuccess: () => {
      if (reportId) {
        void client.invalidateQueries({
          queryKey: reportKeys.extractions(reportId),
        });
      }
      void client.invalidateQueries({ queryKey: reportKeys.documents });
    },
  });
}

export function useCancelReportExtraction(reportId: string | null) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) => reports.cancelExtraction(runId),
    onSuccess: () => {
      if (reportId) {
        void client.invalidateQueries({
          queryKey: reportKeys.extractions(reportId),
        });
      }
    },
  });
}
