/**
 * Endpoint wrappers (docs/49 §7.2). Every route here MUST exist in
 * schemas/api/implemented.json — endpoints.test.ts walks the `.route`
 * metadata below and fails otherwise, so the contract-vs-implementation gap
 * (P0-2) can never creep in silently.
 */

import { apiFetch } from "../client";
import { chatText } from "@/lib/chatI18n";
import type {
  AdminAppSnapshot,
  AdminOverview,
  AppConfigFile,
  AdminSettings,
  BackupAutoSettings,
  AgentToolBinding,
  AnswerResponse,
  BatchAnswerResponse,
  ApiKeyRow,
  AuditRow,
  QuotaExplain,
  QuotaMatrix,
  QuotaRow,
  BackupRow,
  DataJobRow,
  HttpsCheckResult,
  ObservabilityTestResult,
  AttentionListResponse,
  ChannelListResponse,
  ChannelRoute,
  ChannelRouteDecision,
  ChannelRouteInput,
  ChannelRow,
  CronJobListResponse,
  CronJobView,
  CronRunRow,
  MemoryAtom,
  MemoryAtomListResponse,
  MemoryEvent,
  MemoryExport,
  MemoryPauseState,
  MemorySearchResult,
  LabelMap,
  MemoryExtractionJob,
  MemoryExtractionJobListResponse,
  MemorySettings,
  MemorySummary,
  MemoryTopic,
  MemoryTopicListResponse,
  EmotionEntry,
  ModelFamilySettings,
  ModelListResponse,
  ModelProbeResult,
  ModelServiceRow,
  ModelServicesResponse,
  NotificationListResponse,
  ProactiveEvent,
  ProactiveSettings,
  NotificationRow,
  PluginMarketResponse,
  PluginRow,
  ProviderFetchModelsResult,
  ProviderListResponse,
  ProviderModelRow,
  ProviderProbeResult,
  ProviderRow,
  SecurityRule,
  SecuritySettingsPayload,
  SecuritySnapshot,
  AdminUserListResponse,
  AdminUserRow,
  UserBatchResult,
  UserImportResult,
  InviteListResponse,
  InviteRow,
  GroupAccessSummaryResponse,
  GroupListResponse,
  GroupMemberRow,
  GroupOptionRow,
  GrantAccessResponse,
  GroupRow,
  PrincipalOptionsResponse,
  ResourceGrantListResponse,
  RoleRow,
  SourceActorListResponse,
  SourceActorRow,
  SourceListResponse,
  TriggerDebugRow,
  ChannelMessageDebugRow,
  SourceView,
  MigrationRollbackStart,
  MigrationRun,
  MigrationRunStart,
  StorageBackendCreate,
  StorageBackendRow,
  StorageBackendUpdate,
  StorageMigrationJob,
  StorageMigrationStart,
  StorageOptionRow,
  StorageProbeResult,
  StorageSnapshot,
  StorageTrashRow,
  TeamListResponse,
  TeamRow,
  TeamRunResult,
  TicketCounts,
  TicketDetail,
  TicketListResponse,
  TicketTimelineResponse,
  ToolRow,
  UsageSummaryResponse,
  WebhookAccepted,
  WorkspaceFile,
  WorkspaceEntry,
  WorkspaceDocList,
  Skill,
  SkillList,
  SkillPack,
  SkillPackList,
  SkillDisplay,
  SkillUsageList,
  SkillMarketList,
  ExpertMarketList,
  ExpertInstallResult,
  WorkspaceTree,
  WorkspaceUpload,
} from "../wire";
import {
  callOpenApi,
  routeMetadata,
  type OpenApiResponse,
  type OpenApiRouteKey,
} from "../operation";
import type {
  AgentBindingsBody,
  AgentBudgetUpdate,
  AgentBundle,
  AgentBundleImportBody,
  AgentChannelsBody,
  AgentConfigCopyBody,
  AgentConfigResetBody,
  AgentCreateBody,
  AgentFileRenameBody,
  AgentFileWriteBody,
  AgentFromTemplateRequest,
  AgentPatchBody,
  AgentRollbackBody,
  AgentTestBody,
  BranchThreadBody,
  CompactThreadBody,
  CreateThreadBody,
  DocCreateBody,
  EditTurnBody,
  ExtractionCreateBody,
  ExpertTemplateImportRequest,
  InstanceCreateBody,
  InstancePatchBody,
  KbCreateBody,
  KbPatchBody,
  KnowledgeEvalRequest,
  LoginBody,
  OAuthStartBody,
  OpenApiImportBody,
  PatchThreadBody,
  PlanCancelBody,
  PlanExecuteBody,
  PlanPayloadBody,
  PlanReviseBody,
  PostTurnBody,
  ReportReviewBody,
  SearchBody,
  SteerBody,
  SubagentCreateBody,
  SubagentInstallBody,
  SubagentPatchBody,
  TextAssistRequest,
  ThreadBulkBody,
  ToolToggleBody,
  UpdateMeBody,
} from "../openapi.gen";

type Routed = { route: [method: string, path: string] };

/** Tag a wrapper with its (method, path) so tests can pin it to the whitelist. */
function op<A extends unknown[], R>(
  method: string,
  path: string, // template form, e.g. "/threads/{thread_id}/messages"
  fn: (...args: A) => Promise<R>,
): ((...args: A) => Promise<R>) & Routed {
  const routed = fn as ((...args: A) => Promise<R>) & Routed;
  routed.route = [method, path];
  return routed;
}

/** Tag a generated-contract wrapper with metadata derived from its route key. */
function opRoute<Key extends OpenApiRouteKey, A extends unknown[]>(
  key: Key,
  fn: (...args: A) => Promise<OpenApiResponse<Key>>,
): ((...args: A) => Promise<OpenApiResponse<Key>>) & Routed {
  const [method, path] = routeMetadata(key);
  return op(method, path, fn);
}

export const auth = {
  login: opRoute(
    "POST /api/v1/auth/login",
    (body: LoginBody & { mfaCode?: string | null }) =>
      callOpenApi("POST /api/v1/auth/login", {
        body,
        skipUnauthorized: true,
      }),
  ),
  me: opRoute("GET /api/v1/auth/me", () =>
    callOpenApi("GET /api/v1/auth/me", { skipUnauthorized: true })),
  updateMe: opRoute("PATCH /api/v1/auth/me", (body: UpdateMeBody) =>
    callOpenApi("PATCH /api/v1/auth/me", { body })),
  getPersonality: opRoute("GET /api/v1/auth/me/personality", () =>
    callOpenApi("GET /api/v1/auth/me/personality")),
  setPersonality: opRoute(
    "PUT /api/v1/auth/me/personality",
    (mbti: string | null) =>
      callOpenApi("PUT /api/v1/auth/me/personality", {
        body: { mbti },
      }),
  ),
  logout: opRoute("POST /api/v1/auth/logout", () =>
    callOpenApi("POST /api/v1/auth/logout", { skipUnauthorized: true })),
};

export const threads = {
  list: opRoute("GET /api/v1/threads", () =>
    callOpenApi("GET /api/v1/threads")),
  create: opRoute(
    "POST /api/v1/threads",
    (title: string, agentId?: string | null) => {
      const body: CreateThreadBody = {
        title,
        ...(agentId ? { agentId } : {}),
      };
      return callOpenApi("POST /api/v1/threads", { body });
    },
  ),
  messages: opRoute(
    "GET /api/v1/threads/{thread_id}/messages",
    (threadId: string) =>
      callOpenApi("GET /api/v1/threads/{thread_id}/messages", {
        path: { thread_id: threadId },
      }),
  ),
  update: opRoute(
    "PATCH /api/v1/threads/{thread_id}",
    (threadId: string, body: PatchThreadBody) =>
      callOpenApi("PATCH /api/v1/threads/{thread_id}", {
        path: { thread_id: threadId },
        body,
      }),
  ),
  bulk: opRoute(
    "POST /api/v1/threads/bulk",
    (body: ThreadBulkBody) =>
      callOpenApi("POST /api/v1/threads/bulk", { body }),
  ),
  remove: opRoute(
    "DELETE /api/v1/threads/{thread_id}",
    (threadId: string, compact = false) =>
      callOpenApi("DELETE /api/v1/threads/{thread_id}", {
        path: { thread_id: threadId },
        query: compact ? { compact: true } : undefined,
      }),
  ),
  branch: opRoute(
    "POST /api/v1/threads/{thread_id}/branch",
    (threadId: string, title?: string, messageId?: string) => {
      const body: BranchThreadBody = { title, messageId };
      return callOpenApi("POST /api/v1/threads/{thread_id}/branch", {
        path: { thread_id: threadId },
        body,
      });
    },
  ),
  upgradeAgentVersion: opRoute(
    "POST /api/v1/threads/{thread_id}/upgrade-agent-version",
    (threadId: string) =>
      callOpenApi(
        "POST /api/v1/threads/{thread_id}/upgrade-agent-version",
        { path: { thread_id: threadId } },
      ),
  ),
  stopTurn: opRoute(
    "POST /api/v1/threads/{thread_id}/turns/{turn_id}/stop",
    (threadId: string, turnId: string) =>
      callOpenApi("POST /api/v1/threads/{thread_id}/turns/{turn_id}/stop", {
        path: { thread_id: threadId, turn_id: turnId },
      }),
  ),
  regenerateTurn: opRoute(
    "POST /api/v1/threads/{thread_id}/turns/{turn_id}/regenerate",
    (threadId: string, turnId: string) =>
      callOpenApi(
        "POST /api/v1/threads/{thread_id}/turns/{turn_id}/regenerate",
        { path: { thread_id: threadId, turn_id: turnId } },
      ),
  ),
  editTurn: opRoute(
    "POST /api/v1/threads/{thread_id}/turns/{turn_id}/edit",
    (threadId: string, turnId: string, content: string) => {
      const body: EditTurnBody = { content };
      return callOpenApi(
        "POST /api/v1/threads/{thread_id}/turns/{turn_id}/edit",
        { path: { thread_id: threadId, turn_id: turnId }, body },
      );
    },
  ),
  trace: opRoute(
    "GET /api/v1/threads/{thread_id}/trace",
    (threadId: string) =>
      callOpenApi("GET /api/v1/threads/{thread_id}/trace", {
        path: { thread_id: threadId },
      }),
  ),
  context: opRoute(
    "GET /api/v1/threads/{thread_id}/context",
    (
      threadId: string,
      params?: { turnId?: string | null; round?: number | null },
    ) =>
      callOpenApi("GET /api/v1/threads/{thread_id}/context", {
        path: { thread_id: threadId },
        query: params && (params.turnId || params.round != null)
          ? {
              ...(params.turnId ? { turnId: params.turnId } : {}),
              ...(params.round != null ? { round: params.round } : {}),
            }
          : undefined,
      }),
  ),
  compact: opRoute(
    "POST /api/v1/threads/{thread_id}/compact",
    (
      threadId: string,
      strategy: NonNullable<CompactThreadBody["strategy"]> = "auto",
    ) => {
      const body: CompactThreadBody = { strategy };
      return callOpenApi("POST /api/v1/threads/{thread_id}/compact", {
        path: { thread_id: threadId },
        body,
      });
    },
  ),
  postTurn: opRoute(
    "POST /api/v1/threads/{thread_id}/turns",
    (
      threadId: string,
      content: string,
      clientMessageId?: string,
      mode: NonNullable<PostTurnBody["mode"]> = "act",
      attachmentIds?: string[],
    ) => {
      const body: PostTurnBody = {
        content,
        clientMessageId,
        mode,
        ...(attachmentIds?.length ? { attachmentIds } : {}),
      };
      return callOpenApi("POST /api/v1/threads/{thread_id}/turns", {
        path: { thread_id: threadId },
        body,
      });
    },
  ),
  markRead: opRoute(
    "POST /api/v1/threads/{thread_id}/read",
    (threadId: string) =>
      callOpenApi("POST /api/v1/threads/{thread_id}/read", {
        path: { thread_id: threadId },
      }),
  ),
  steerTurn: opRoute(
    "POST /api/v1/turns/{turn_id}/steer",
    (turnId: string, content: string, clientPendingId?: string) => {
      const body: SteerBody = {
        kind: "text",
        content,
        ...(clientPendingId ? { clientPendingId } : {}),
      };
      return callOpenApi("POST /api/v1/turns/{turn_id}/steer", {
        path: { turn_id: turnId },
        body,
      });
    },
  ),
  steers: opRoute(
    "GET /api/v1/turns/{turn_id}/steer",
    (turnId: string, status?: string) =>
      callOpenApi("GET /api/v1/turns/{turn_id}/steer", {
        path: { turn_id: turnId },
        query: status ? { status } : undefined,
      }),
  ),
  removeSteer: opRoute(
    "DELETE /api/v1/turns/{turn_id}/steer/{steer_id}",
    (turnId: string, steerId: string) =>
      callOpenApi("DELETE /api/v1/turns/{turn_id}/steer/{steer_id}", {
        path: { turn_id: turnId, steer_id: steerId },
      }),
  ),
  /** Execution attempts of a turn (regenerate and step retry each add one). */
  turnRuns: opRoute(
    "GET /api/v1/turns/{turn_id}/runs",
    (turnId: string) =>
      callOpenApi("GET /api/v1/turns/{turn_id}/runs", {
        path: { turn_id: turnId },
      }),
  ),
  /**
   * Raw attachment (Markdown or JSON) — plain fetch, not the JSON client.
   * Built on the server so it carries tool calls and citations with tool
   * arguments and outputs redacted there, whatever the browser had loaded.
   */
  exportTranscript: op(
    "GET",
    "/threads/{thread_id}/export",
    async (threadId: string, format: "markdown" | "json" = "markdown") => {
      const response = await fetch(
        `/api/v1/threads/${encodeURIComponent(threadId)}/export?format=${format}`,
        { credentials: "include" },
      );
      if (!response.ok) {
        throw new Error(chatText("导出失败：HTTP {status}", { status: response.status }));
      }
      // The title is the file name; it travels RFC 5987-encoded because it
      // is usually not ASCII.
      const disposition = response.headers.get("Content-Disposition") ?? "";
      const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition)?.[1];
      return {
        body: await response.text(),
        filename: encoded
          ? decodeURIComponent(encoded)
          : `polyopus-conversation.${format === "json" ? "json" : "md"}`,
      };
    },
  ),
};

/** Run attempts' tool steps and single-step retry (G-CHAT-04). */
export const runs = {
  steps: opRoute(
    "GET /api/v1/runs/{run_id}/steps",
    (runId: string) =>
      callOpenApi("GET /api/v1/runs/{run_id}/steps", {
        path: { run_id: runId },
      }),
  ),
  /** Re-queues the turn from one failed step; resolves like regenerate. */
  retryStep: opRoute(
    "POST /api/v1/runs/{run_id}/steps/{step_id}/retry",
    (runId: string, stepId: string) =>
      callOpenApi("POST /api/v1/runs/{run_id}/steps/{step_id}/retry", {
        path: { run_id: runId, step_id: stepId },
      }),
  ),
};

/** P1-02: structured, revisioned plans and confirmation-driven execution. */
export const plans = {
  list: opRoute(
    "GET /api/v1/threads/{thread_id}/plans",
    (threadId: string, cursor?: string) =>
      callOpenApi("GET /api/v1/threads/{thread_id}/plans", {
        path: { thread_id: threadId },
        query: cursor ? { cursor } : undefined,
      }),
  ),
  get: opRoute(
    "GET /api/v1/plans/{plan_id}",
    (planId: string, revision?: number) =>
      callOpenApi("GET /api/v1/plans/{plan_id}", {
        path: { plan_id: planId },
        query: revision ? { revision } : undefined,
      }),
  ),
  create: opRoute(
    "POST /api/v1/threads/{thread_id}/plans",
    (threadId: string, body: PlanPayloadBody) =>
      callOpenApi("POST /api/v1/threads/{thread_id}/plans", {
        path: { thread_id: threadId },
        body,
      }),
  ),
  revise: opRoute(
    "POST /api/v1/plans/{plan_id}/revisions",
    (planId: string, body: PlanReviseBody) =>
      callOpenApi("POST /api/v1/plans/{plan_id}/revisions", {
        path: { plan_id: planId },
        body,
      }),
  ),
  execute: opRoute(
    "POST /api/v1/plans/{plan_id}/execute",
    (planId: string, revision: number) =>
      callOpenApi("POST /api/v1/plans/{plan_id}/execute", {
        path: { plan_id: planId },
        body: { revision } satisfies PlanExecuteBody,
      }),
  ),
  cancel: opRoute(
    "POST /api/v1/plans/{plan_id}/cancel",
    (planId: string, revision?: number) =>
      callOpenApi("POST /api/v1/plans/{plan_id}/cancel", {
        path: { plan_id: planId },
        body: (revision ? { revision } : {}) satisfies PlanCancelBody,
      }),
  ),
};

/** P1-01/P1-06: unified AgentRun projection for the run panel. */
export const agentRuns = {
  list: opRoute(
    "GET /api/v1/threads/{thread_id}/agent-runs",
    (
      threadId: string,
      limit = 50,
      cursor?: string | null,
      excludeChat = false,
    ) =>
      callOpenApi("GET /api/v1/threads/{thread_id}/agent-runs", {
        path: { thread_id: threadId },
        query: {
          limit: Number(limit),
          ...(cursor ? { cursor } : {}),
          ...(excludeChat ? { excludeChat: true } : {}),
        },
      }),
  ),
  get: opRoute(
    "GET /api/v1/agent-runs/{run_id}",
    (runId: string) =>
      callOpenApi("GET /api/v1/agent-runs/{run_id}", {
        path: { run_id: runId },
      }),
  ),
};

/** Composer helpers: slash command registry and text assist (G-CHAT-01/02). */
export const chatAssist = {
  slashCommands: opRoute(
    "GET /api/v1/slash/commands",
    (locale?: string) =>
      callOpenApi("GET /api/v1/slash/commands", {
        query: locale ? { locale } : undefined,
      }),
  ),
  textAssist: opRoute(
    "POST /api/v1/text-assist",
    (body: TextAssistRequest) =>
      callOpenApi("POST /api/v1/text-assist", { body }),
  ),
};

export const attachments = {
  upload: opRoute(
    "POST /api/v1/attachments",
    (
      file: File,
      threadId?: string | null,
      scope?: string,
      options?: { autoExtract?: boolean; mode?: string },
    ) => {
      const form = new FormData();
      form.append("file", file, file.name);
      if (threadId) form.append("threadId", threadId);
      if (scope) form.append("scope", scope);
      if (options?.mode) form.append("mode", options.mode);
      if (options?.autoExtract) form.append("autoExtract", "true");
      return callOpenApi("POST /api/v1/attachments", { form });
    },
  ),
  retry: opRoute(
    "POST /api/v1/attachments/{attachment_id}/retry",
    (
      attachmentId: string,
      body: {
        threadId?: string | null;
        scope?: string;
        autoExtract?: boolean;
        mode?: string;
      },
    ) => callOpenApi("POST /api/v1/attachments/{attachment_id}/retry", {
      path: { attachment_id: attachmentId },
      body,
    }),
  ),
  meta: opRoute(
    "GET /api/v1/attachments/{attachment_id}",
    (attachmentId: string) =>
      callOpenApi("GET /api/v1/attachments/{attachment_id}", {
        path: { attachment_id: attachmentId },
        query: { meta: true },
      }),
  ),
};

/** P1-04 explicit dispatch decisions: list, confirm or dismiss ask proposals. */
export const orchestration = {
  decisions: opRoute(
    "GET /api/v1/threads/{thread_id}/orchestration/decisions",
    (threadId: string) =>
      callOpenApi("GET /api/v1/threads/{thread_id}/orchestration/decisions", {
        path: { thread_id: threadId },
      }),
  ),
  confirm: opRoute(
    "POST /api/v1/threads/{thread_id}/orchestration/decisions/{decision_id}/confirm",
    (threadId: string, decisionId: string) =>
      callOpenApi(
        "POST /api/v1/threads/{thread_id}/orchestration/decisions/{decision_id}/confirm",
        { path: { thread_id: threadId, decision_id: decisionId } },
      ),
  ),
  dismiss: opRoute(
    "POST /api/v1/threads/{thread_id}/orchestration/decisions/{decision_id}/dismiss",
    (threadId: string, decisionId: string) =>
      callOpenApi(
        "POST /api/v1/threads/{thread_id}/orchestration/decisions/{decision_id}/dismiss",
        { path: { thread_id: threadId, decision_id: decisionId } },
      ),
  ),
};

/** Flood-impact report library, extraction recovery and human review. */
export const reports = {
  listDocuments: opRoute(
    "GET /api/v1/reports/documents",
    (limit: number = 100) =>
      callOpenApi("GET /api/v1/reports/documents", { query: { limit } }),
  ),
  listExtractions: opRoute(
    "GET /api/v1/reports/extractions",
    (reportId?: string | null) =>
      callOpenApi("GET /api/v1/reports/extractions", {
        query: reportId ? { reportId, limit: 50 } : { limit: 50 },
      }),
  ),
  startExtraction: opRoute(
    "POST /api/v1/reports/documents/{report_id}/extractions",
    (reportId: string, body: ExtractionCreateBody = {}) =>
      callOpenApi("POST /api/v1/reports/documents/{report_id}/extractions", {
        path: { report_id: reportId },
        body,
      }),
  ),
  cancelExtraction: opRoute(
    "POST /api/v1/reports/extractions/{run_id}/cancel",
    (runId: string) =>
      callOpenApi("POST /api/v1/reports/extractions/{run_id}/cancel", {
        path: { run_id: runId },
      }),
  ),
  getReview: opRoute(
    "GET /api/v1/reports/extractions/{run_id}/review",
    (runId: string) =>
      callOpenApi("GET /api/v1/reports/extractions/{run_id}/review", {
        path: { run_id: runId },
      }),
  ),
  review: opRoute(
    "POST /api/v1/reports/extractions/{run_id}/review",
    (runId: string, body: ReportReviewBody) =>
      callOpenApi("POST /api/v1/reports/extractions/{run_id}/review", {
        path: { run_id: runId },
        body,
      }),
  ),
};

export const attentions = {
  list: op("GET", "/attentions", (params?: {
    includeResolved?: boolean; limit?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.includeResolved) query.set("includeResolved", "1");
    if (params?.limit) query.set("limit", String(params.limit));
    const suffix = query.toString();
    return apiFetch<AttentionListResponse>(
      `/attentions${suffix ? `?${suffix}` : ""}`,
    );
  }),
  answer: op(
    "POST",
    "/attentions/{attention_id}/answer",
    (attentionId: string, decision?: "approve" | "approve_session" | "deny" | "answer", answer?: string) =>
      apiFetch<AnswerResponse>(
        `/attentions/${encodeURIComponent(attentionId)}/answer`,
        { method: "POST", body: JSON.stringify({ decision, answer }) },
      ),
  ),
  markRead: op("POST", "/attentions/{attention_id}/read", (attentionId: string) =>
    apiFetch<AttentionListResponse["items"][number]>(
      `/attentions/${encodeURIComponent(attentionId)}/read`, { method: "POST" },
    )),
  markAllRead: op("POST", "/attentions/read-all", () =>
    apiFetch<{ updated: number }>("/attentions/read-all", { method: "POST" })),
  snooze: op("POST", "/attentions/{attention_id}/snooze", (
    attentionId: string, until: number,
  ) => apiFetch<AttentionListResponse["items"][number]>(
    `/attentions/${encodeURIComponent(attentionId)}/snooze`,
    { method: "POST", body: JSON.stringify({ until }) },
  )),
  answerBatch: op(
    "POST",
    "/attentions/answer-batch",
    (attentionIds: string[], decision: "approve" | "approve_session" | "deny") =>
      apiFetch<BatchAnswerResponse>("/attentions/answer-batch", {
        method: "POST",
        body: JSON.stringify({ attention_ids: attentionIds, decision }),
      }),
  ),
};

export interface CreateSourceBody {
  name: string;
  allowActors?: string[];
  explicitPatterns?: string[];
  defaultScope?: string[];
  maxTotalTokens?: number;
  generateSecret?: boolean;
  callbackUrl?: string;
  replyStyle?: "structured" | "full";
}

export interface TestReplyResult {
  delivered: boolean;
  statusCode: number | null;
  callbackUrl: string;
  error?: string;
}

export interface WebhookPayload {
  external_id: string;
  thread_key?: string;
  actor?: { id: string; kind?: string };
  text: string;
}

export const sources = {
  create: op("POST", "/sources", (body: CreateSourceBody) =>
    apiFetch<SourceView>("/sources", {
      method: "POST",
      body: JSON.stringify(body),
    })),
  list: op("GET", "/sources", () => apiFetch<SourceListResponse>("/sources")),
  pause: op("POST", "/sources/{source_id}/pause", (sourceId: string) =>
    apiFetch<{ sourceId: string; status: string }>(
      `/sources/${encodeURIComponent(sourceId)}/pause`,
      { method: "POST" },
    )),
  resume: op("POST", "/sources/{source_id}/resume", (sourceId: string) =>
    apiFetch<{ sourceId: string; status: string }>(
      `/sources/${encodeURIComponent(sourceId)}/resume`,
      { method: "POST" },
    )),
  remove: op("DELETE", "/sources/{source_id}", (sourceId: string) =>
    apiFetch<{ sourceId: string; deleted: boolean }>(
      `/sources/${encodeURIComponent(sourceId)}`,
      { method: "DELETE" },
    )),
  testReply: op(
    "POST",
    "/sources/{source_id}/test-reply",
    (sourceId: string, callbackUrl?: string) =>
      apiFetch<TestReplyResult>(
        `/sources/${encodeURIComponent(sourceId)}/test-reply`,
        {
          method: "POST",
          body: JSON.stringify(callbackUrl ? { callbackUrl } : {}),
        },
      ),
  ),
  triggers: op("GET", "/triggers", (params?: {
    sourceId?: string; status?: string; cursor?: string; limit?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.sourceId) query.set("sourceId", params.sourceId);
    if (params?.status) query.set("status", params.status);
    if (params?.cursor) query.set("cursor", params.cursor);
    if (params?.limit) query.set("limit", String(params.limit));
    const suffix = query.toString();
    return apiFetch<{ items: TriggerDebugRow[]; nextCursor?: string | null }>(
      `/triggers${suffix ? `?${suffix}` : ""}`,
    );
  }),
  /** Public webhook intake (HMAC-signed by the caller). */
  postWebhook: op(
    "POST",
    "/webhooks/{source_id}",
    (sourceId: string, payload: WebhookPayload, signature?: string) =>
      apiFetch<WebhookAccepted>(`/webhooks/${encodeURIComponent(sourceId)}`, {
        method: "POST",
        body: JSON.stringify(payload),
        ...(signature ? { headers: { "X-Signature": signature } } : {}),
      }),
  ),
};

export interface CreateCronBody {
  name: string;
  schedule: string;
  timezone: string;
  text: string;
}

export const cronJobs = {
  list: op("GET", "/cron-jobs", () =>
    apiFetch<CronJobListResponse>("/cron-jobs")),
  create: op("POST", "/cron-jobs", (body: CreateCronBody) =>
    apiFetch<CronJobView>("/cron-jobs", {
      method: "POST",
      body: JSON.stringify(body),
    })),
  update: op(
    "PATCH",
    "/cron-jobs/{job_id}",
    (
      jobId: string,
      body: {
        enabled?: boolean;
        name?: string;
        schedule?: string;
        timezone?: string;
        text?: string;
      },
    ) => apiFetch<CronJobView>(`/cron-jobs/${encodeURIComponent(jobId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  ),
  setEnabled: op(
    "PATCH",
    "/cron-jobs/{job_id}",
    (jobId: string, enabled: boolean) =>
      apiFetch<CronJobView>(`/cron-jobs/${encodeURIComponent(jobId)}`, {
        method: "PATCH",
        body: JSON.stringify({ enabled }),
      }),
  ),
  run: op("POST", "/cron-jobs/{job_id}/run", (jobId: string) =>
    apiFetch<{
      runId: string;
      status: string;
      triggerId: string | null;
      ticketId: string | null;
      error: string | null;
    }>(`/cron-jobs/${encodeURIComponent(jobId)}/run`, { method: "POST" })),
  runs: op("GET", "/cron-jobs/{job_id}/runs", (jobId: string) =>
    apiFetch<{ items: CronRunRow[] }>(
      `/cron-jobs/${encodeURIComponent(jobId)}/runs`,
    )),
  remove: op("DELETE", "/cron-jobs/{job_id}", (jobId: string) =>
    apiFetch<{ cronJobId: string; deleted: boolean }>(
      `/cron-jobs/${encodeURIComponent(jobId)}`,
      { method: "DELETE" },
    )),
};

export type TicketExecutor = "builtin" | "codex" | "claude_code" | "dsh";

export const tickets = {
  list: op("GET", "/tickets", () => apiFetch<TicketListResponse>("/tickets")),
  create: op("POST", "/tickets", (body: {
    title: string; content?: string; priority?: number;
    executor?: TicketExecutor;
  }) => apiFetch<{ ticketId: string; bucket: string; state: string }>(
    "/tickets", { method: "POST", body: JSON.stringify(body) },
  )),
  counts: op("GET", "/tickets/counts", () =>
    apiFetch<TicketCounts>("/tickets/counts")),
  detail: op("GET", "/tickets/{ticket_id}", (ticketId: string) =>
    apiFetch<TicketDetail>(`/tickets/${encodeURIComponent(ticketId)}`)),
  timeline: op("GET", "/tickets/{ticket_id}/timeline", (ticketId: string) =>
    apiFetch<TicketTimelineResponse>(
      `/tickets/${encodeURIComponent(ticketId)}/timeline`,
    )),
  stop: op("POST", "/tickets/{ticket_id}/stop", (ticketId: string) =>
    apiFetch<{ ticketId: string; state: string }>(
      `/tickets/${encodeURIComponent(ticketId)}/stop`,
      { method: "POST" },
    )),
  update: op("PATCH", "/tickets/{ticket_id}", (
    ticketId: string, body: { title?: string; content?: string },
  ) => apiFetch<{ ticketId: string; updated: boolean }>(
    `/tickets/${encodeURIComponent(ticketId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  reassign: op("POST", "/tickets/{ticket_id}/reassign", (
    ticketId: string, body?: { executor?: TicketExecutor; note?: string },
  ) =>
    apiFetch<{ ticketId: string; bucket: string; state: string }>(
      `/tickets/${encodeURIComponent(ticketId)}/reassign`,
      {
        method: "POST",
        ...(body ? { body: JSON.stringify(body) } : {}),
      },
    )),
  rerun: op("POST", "/tickets/{ticket_id}/rerun", (ticketId: string) =>
    apiFetch<{ ticketId: string; bucket: string; state: string }>(
      `/tickets/${encodeURIComponent(ticketId)}/rerun`,
      { method: "POST" },
    )),
  remove: op("DELETE", "/tickets/{ticket_id}", (ticketId: string) =>
    apiFetch<{ ticketId: string; deleted: boolean }>(
      `/tickets/${encodeURIComponent(ticketId)}`,
      { method: "DELETE" },
    )),
  addBudget: op(
    "POST",
    "/tickets/{ticket_id}/budget",
    (ticketId: string, body: { additionalCostMicros?: number; additionalTokens?: number }) =>
      apiFetch<{
        ticketId: string;
        maxCostMicros: number | null;
        maxTotalTokens: number | null;
      }>(`/tickets/${encodeURIComponent(ticketId)}/budget`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  ),
  watchdogRun: op("POST", "/tickets/watchdog/run", () =>
    apiFetch<{ alerts: number }>("/tickets/watchdog/run", { method: "POST" })),
};

export interface UsageQuery {
  range: 7 | 30 | 90;
  groupBy: "model" | "agent" | "day";
  asUser?: string;
  agentId?: string;
}

function usageParams(query: UsageQuery): string {
  const params = new URLSearchParams({
    range: String(query.range),
    groupBy: query.groupBy,
  });
  if (query.asUser) params.set("asUser", query.asUser);
  if (query.agentId) params.set("agentId", query.agentId);
  return params.toString();
}

export const usage = {
  summary: op(
    "GET",
    "/usage/summary",
    (query: UsageQuery) =>
      apiFetch<UsageSummaryResponse>(`/usage/summary?${usageParams(query)}`),
  ),
  /** Raw CSV — plain fetch, not the JSON client. */
  exportCsv: op(
    "GET",
    "/usage/export",
    (query: UsageQuery) =>
      fetch(`/api/v1/usage/export?${usageParams(query)}`, {
        credentials: "include",
      }).then((response) => {
        if (!response.ok) throw new Error(`export failed: HTTP ${response.status}`);
        return response.text();
      }),
  ),
};

/** All wrapper groups — tests walk this for whitelist enforcement. */
export const users = {
  list: op("GET", "/users", () => apiFetch<AdminUserListResponse>("/users")),
  create: op("POST", "/users", (body: {
    username: string; displayName?: string; email?: string; avatar?: string;
    password: string; roles: string[]; permissions?: string[];
    maxAgents?: number; defaultAgentId?: string;
  }) => apiFetch<AdminUserRow>("/users", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/users/{user_id}", (
    userId: string,
    body: {
      displayName?: string; email?: string; avatar?: string;
      status?: string; roles?: string[]; permissions?: string[];
      maxAgents?: number; defaultAgentId?: string;
    },
  ) => apiFetch<AdminUserRow>(`/users/${encodeURIComponent(userId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  resetPassword: op("POST", "/users/{user_id}/reset-password", (userId: string) =>
    apiFetch<{ userId: string; temporaryPassword: string }>(
      `/users/${encodeURIComponent(userId)}/reset-password`, { method: "POST" },
    )),
  unlockLogin: op("POST", "/users/{user_id}/unlock-login", (userId: string) =>
    apiFetch<AdminUserRow>(
      `/users/${encodeURIComponent(userId)}/unlock-login`, { method: "POST" },
    )),
  batch: op("POST", "/users/batch", (body: {
    userIds: string[]; action: "enable" | "disable" | "delete";
  }) => apiFetch<UserBatchResult>("/users/batch", {
    method: "POST", body: JSON.stringify(body),
  })),
  importCsv: op("POST", "/users/import", (body: {
    csvBase64: string; dryRun?: boolean;
  }) => apiFetch<UserImportResult>("/users/import", {
    method: "POST", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/users/{user_id}", (userId: string) =>
    apiFetch<{ userId: string; deleted: boolean }>(
      `/users/${encodeURIComponent(userId)}`, { method: "DELETE" },
    )),
};

export const roles = {
  list: op("GET", "/roles", () =>
    apiFetch<{ items: RoleRow[]; catalog: string[] }>("/roles")),
  create: op("POST", "/roles", (body: {
    name: string; description?: string; permissions: string[];
    maxAgents?: number | null; monthlyTokenLimit?: number | null;
    allowedBackendTypes?: string[]; storageRoots?: string[];
  }) => apiFetch<RoleRow>("/roles", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/roles/{role_id}", (
    roleId: string,
    body: {
      name?: string; description?: string; permissions?: string[];
      maxAgents?: number | null; monthlyTokenLimit?: number | null;
      allowedBackendTypes?: string[]; storageRoots?: string[];
    },
  ) => apiFetch<RoleRow>(`/roles/${encodeURIComponent(roleId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/roles/{role_id}", (roleId: string) =>
    apiFetch<{ roleId: string; deleted: boolean }>(
      `/roles/${encodeURIComponent(roleId)}`, { method: "DELETE" },
    )),
};

export const sourceActors = {
  list: op("GET", "/admin/source-actors", (params?: {
    q?: string; sourceKind?: string; status?: string;
    limit?: number; offset?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.q) query.set("q", params.q);
    if (params?.sourceKind) query.set("sourceKind", params.sourceKind);
    if (params?.status) query.set("status", params.status);
    if (params?.limit !== undefined) query.set("limit", String(params.limit));
    if (params?.offset !== undefined) query.set("offset", String(params.offset));
    const suffix = query.size ? `?${query.toString()}` : "";
    return apiFetch<SourceActorListResponse>(`/admin/source-actors${suffix}`);
  }),
  create: op("POST", "/admin/source-actors", (body: {
    sourceKind: string;
    externalId: string;
    displayName?: string | null;
    kind?: "human" | "bot" | "system";
    linkedUserId?: string | null;
    actorId?: string;
    status?: "active" | "merged" | "deleted";
  }) => apiFetch<SourceActorRow>("/admin/source-actors", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/admin/source-actors/{actor_id}", (
    actorId: string,
    body: {
      displayName?: string | null;
      linkedUserId?: string | null;
      kind?: "human" | "bot" | "system";
      status?: "active" | "merged" | "deleted";
      metadata?: Record<string, unknown>;
    },
  ) => apiFetch<SourceActorRow>(
    `/admin/source-actors/${encodeURIComponent(actorId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  remove: op("DELETE", "/admin/source-actors/{actor_id}", (actorId: string) =>
    apiFetch<{ actorId: string; deleted: boolean; status: string }>(
      `/admin/source-actors/${encodeURIComponent(actorId)}`,
      { method: "DELETE" },
    )),
};

export const groups = {
  list: op("GET", "/groups", () => apiFetch<GroupListResponse>("/groups")),
  options: op("GET", "/groups/options", () =>
    apiFetch<{ items: GroupOptionRow[] }>("/groups/options")),
  create: op("POST", "/groups", (body: {
    name: string; description?: string; userIds?: string[];
  }) => apiFetch<GroupRow>("/groups", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/groups/{group_id}", (
    groupId: string,
    body: { name?: string; description?: string; userIds?: string[] },
  ) => apiFetch<GroupRow>(`/groups/${encodeURIComponent(groupId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/groups/{group_id}", (groupId: string) =>
    apiFetch<{ groupId: string; deleted: boolean }>(
      `/groups/${encodeURIComponent(groupId)}`, { method: "DELETE" },
    )),
  accessSummary: op("GET", "/groups/access-summary", () =>
    apiFetch<GroupAccessSummaryResponse>("/groups/access-summary")),
  members: op("GET", "/groups/{group_id}/members", (groupId: string) =>
    apiFetch<{ items: GroupMemberRow[] }>(
      `/groups/${encodeURIComponent(groupId)}/members`,
    )),
  setMembers: op("POST", "/groups/{group_id}/members", (
    groupId: string, userIds: string[],
  ) => apiFetch<GroupRow>(`/groups/${encodeURIComponent(groupId)}/members`, {
    method: "POST", body: JSON.stringify({ userIds }),
  })),
};

export const resourceGrants = {
  principals: op("GET", "/resource-grants/principals", () =>
    apiFetch<PrincipalOptionsResponse>("/resource-grants/principals")),
  list: op("GET", "/resource-grants", (
    resourceType: string, resourceKey: string,
  ) => {
    const query = new URLSearchParams({ resourceType, resourceKey });
    return apiFetch<ResourceGrantListResponse>(
      `/resource-grants?${query.toString()}`,
    );
  }),
  set: op("PUT", "/resource-grants", (
    resourceType: string,
    resourceKey: string,
    groupIds: string[],
    userIds: string[] = [],
    visibility?: "owner" | "groups" | "all",
    expiresAt?: number | null,
  ) => apiFetch<ResourceGrantListResponse>("/resource-grants", {
    method: "PUT",
    body: JSON.stringify({
      resourceType, resourceKey, groupIds, userIds,
      ...(visibility ? { visibility } : {}),
      ...(expiresAt !== undefined ? { expiresAt } : {}),
    }),
  })),
  access: op("GET", "/resource-grants/access", (
    resourceType: string, resourceKey: string,
  ) => {
    const query = new URLSearchParams({ resourceType, resourceKey });
    return apiFetch<GrantAccessResponse>(
      `/resource-grants/access?${query.toString()}`,
    );
  }),
  revoke: op("POST", "/resource-grants/revoke", (grantIds: string[]) =>
    apiFetch<{ revoked: number; grantIds: string[] }>("/resource-grants/revoke", {
      method: "POST",
      body: JSON.stringify({ grantIds }),
    })),
};

export const invites = {
  list: op("GET", "/invites", () =>
    apiFetch<InviteListResponse>("/invites")),
  create: op("POST", "/invites", (body: {
    email: string; role: string; expiresInHours?: number;
  }) => apiFetch<InviteRow>("/invites", {
    method: "POST", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/invites/{invite_id}", (inviteId: string) =>
    apiFetch<{ inviteId: string; revoked: boolean }>(
      `/invites/${encodeURIComponent(inviteId)}`, { method: "DELETE" },
    )),
  accept: op("POST", "/invites/accept", (body: {
    token: string; password: string; displayName?: string;
  }) => apiFetch<unknown>("/invites/accept", {
    method: "POST", body: JSON.stringify(body),
  })),
};

export const labels = {
  toolLabels: op("GET", "/tool-labels", (locale: string = "") => {
    const query = locale ? `?locale=${encodeURIComponent(locale)}` : "";
    return apiFetch<LabelMap>(`/tool-labels${query}`);
  }),
  skillLabels: op("GET", "/skill-labels", (locale: string = "") => {
    const query = locale ? `?locale=${encodeURIComponent(locale)}` : "";
    return apiFetch<LabelMap>(`/skill-labels${query}`);
  }),
};

export const tools = {
  list: op("GET", "/tools", () =>
    apiFetch<{ items: ToolRow[] }>("/tools")),
  update: op("PATCH", "/tools/{tool_key}", (toolKey: string, enabledGlobal: boolean) =>
    apiFetch<ToolRow>(`/tools/${encodeURIComponent(toolKey)}`, {
      method: "PATCH", body: JSON.stringify({ enabledGlobal }),
    })),
  agentBindings: op("GET", "/agents/{agent_id}/tools", (agentId: string) =>
    apiFetch<{ agentId: string; items: AgentToolBinding[] }>(
      `/agents/${encodeURIComponent(agentId)}/tools`,
    )),
  updateAgentBindings: op(
    "PATCH",
    "/agents/{agent_id}/tools",
    (agentId: string, items: AgentToolBinding[]) =>
      apiFetch<{ agentId: string; items: AgentToolBinding[] }>(
        `/agents/${encodeURIComponent(agentId)}/tools`,
        { method: "PATCH", body: JSON.stringify({ items }) },
      ),
  ),
};

export const channels = {
  list: op("GET", "/channels", () =>
    apiFetch<ChannelListResponse>("/channels")),
  create: op("POST", "/channels", (body: {
    kind: string; displayName: string; appId: string; appSecret: string;
    verificationToken?: string; encryptKey?: string; approvers?: string[];
  }) => apiFetch<ChannelRow>("/channels", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/channels/{channel_id}", (
    channelId: string,
    body: {
      displayName?: string; appId?: string; appSecret?: string;
      verificationToken?: string; encryptKey?: string; approvers?: string[];
      status?: string;
    },
  ) => apiFetch<ChannelRow>(`/channels/${encodeURIComponent(channelId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/channels/{channel_id}", (channelId: string) =>
    apiFetch<{ ok: boolean; channelId: string }>(
      `/channels/${encodeURIComponent(channelId)}`, { method: "DELETE" },
    )),
  probe: op("POST", "/channels/{channel_id}/probe", (channelId: string) =>
    apiFetch<ChannelRow & { ok: boolean; error: string | null }>(
      `/channels/${encodeURIComponent(channelId)}/probe`, { method: "POST" },
    )),
  routes: op("GET", "/channels/{channel_id}/routes", (channelId: string) =>
    apiFetch<{ items: ChannelRoute[] }>(
      `/channels/${encodeURIComponent(channelId)}/routes`,
    )),
  setRoutes: op("PUT", "/channels/{channel_id}/routes", (
    channelId: string, items: ChannelRouteInput[],
  ) => apiFetch<{ items: ChannelRoute[] }>(
    `/channels/${encodeURIComponent(channelId)}/routes`,
    { method: "PUT", body: JSON.stringify({ items }) },
  )),
  testRoute: op("POST", "/channels/{channel_id}/routes/test", (
    channelId: string,
    body: { text: string; actor?: string; threadKey?: string; mentions?: string[] },
  ) => apiFetch<ChannelRouteDecision>(
    `/channels/${encodeURIComponent(channelId)}/routes/test`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  messages: op("GET", "/channel-messages", (params?: {
    channelId?: string; threadId?: string; status?: string;
    cursor?: string; limit?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.channelId) query.set("channelId", params.channelId);
    if (params?.threadId) query.set("threadId", params.threadId);
    if (params?.status) query.set("status", params.status);
    if (params?.cursor) query.set("cursor", params.cursor);
    if (params?.limit) query.set("limit", String(params.limit));
    const suffix = query.toString();
    return apiFetch<{ items: ChannelMessageDebugRow[]; nextCursor?: string | null }>(
      `/channel-messages${suffix ? `?${suffix}` : ""}`,
    );
  }),
};

export const connectors = {
  catalog: opRoute("GET /api/v1/connectors/catalog", () =>
    callOpenApi("GET /api/v1/connectors/catalog")),
  importOpenApi: opRoute(
    "POST /api/v1/connectors/openapi/import",
    (body: OpenApiImportBody) =>
      callOpenApi("POST /api/v1/connectors/openapi/import", { body }),
  ),
  instances: opRoute("GET /api/v1/connectors/instances", () =>
    callOpenApi("GET /api/v1/connectors/instances")),
  create: opRoute(
    "POST /api/v1/connectors/instances",
    (body: InstanceCreateBody) =>
      callOpenApi("POST /api/v1/connectors/instances", { body }),
  ),
  update: opRoute(
    "PATCH /api/v1/connectors/instances/{instance_id}",
    (instanceId: string, body: InstancePatchBody) =>
      callOpenApi("PATCH /api/v1/connectors/instances/{instance_id}", {
        path: { instance_id: instanceId },
        body,
      }),
  ),
  remove: opRoute(
    "DELETE /api/v1/connectors/instances/{instance_id}",
    (instanceId: string) =>
      callOpenApi("DELETE /api/v1/connectors/instances/{instance_id}", {
        path: { instance_id: instanceId },
      }),
  ),
  probe: opRoute(
    "POST /api/v1/connectors/instances/{instance_id}/probe",
    (instanceId: string) =>
      callOpenApi("POST /api/v1/connectors/instances/{instance_id}/probe", {
        path: { instance_id: instanceId },
      }),
  ),
  tools: opRoute(
    "GET /api/v1/connectors/instances/{instance_id}/tools",
    (instanceId: string) =>
      callOpenApi("GET /api/v1/connectors/instances/{instance_id}/tools", {
        path: { instance_id: instanceId },
      }),
  ),
  toggleTool: opRoute(
    "PATCH /api/v1/connectors/instances/{instance_id}/tools",
    (instanceId: string, body: ToolToggleBody) =>
      callOpenApi("PATCH /api/v1/connectors/instances/{instance_id}/tools", {
        path: { instance_id: instanceId },
        body,
      }),
  ),
  discover: opRoute(
    "POST /api/v1/connectors/instances/{instance_id}/discover",
    (instanceId: string) =>
      callOpenApi("POST /api/v1/connectors/instances/{instance_id}/discover", {
        path: { instance_id: instanceId },
      }),
  ),
  oauthStart: opRoute(
    "POST /api/v1/connectors/oauth/start",
    (body: OAuthStartBody) =>
      callOpenApi("POST /api/v1/connectors/oauth/start", { body }),
  ),
  oauthPending: opRoute(
    "GET /api/v1/connectors/oauth/pending/{state_id}",
    (stateId: string) =>
      callOpenApi("GET /api/v1/connectors/oauth/pending/{state_id}", {
        path: { state_id: stateId },
      }),
  ),
  oauthCallback: opRoute(
    "GET /api/v1/connectors/oauth/callback",
    (state: string, code: string) =>
      callOpenApi("GET /api/v1/connectors/oauth/callback", {
        query: { state, code },
      }),
  ),
  oauthRefresh: opRoute(
    "POST /api/v1/connectors/instances/{instance_id}/oauth/refresh",
    (instanceId: string) =>
      callOpenApi(
        "POST /api/v1/connectors/instances/{instance_id}/oauth/refresh",
        { path: { instance_id: instanceId } },
      ),
  ),
  oauthRevoke: opRoute(
    "POST /api/v1/connectors/instances/{instance_id}/oauth/revoke",
    (instanceId: string) =>
      callOpenApi(
        "POST /api/v1/connectors/instances/{instance_id}/oauth/revoke",
        { path: { instance_id: instanceId } },
      ),
  ),
};

/** P2-7 admin console: quotas, audit, backup, data jobs. */
export const adminOps = {
  quotas: op("GET", "/admin/quotas", () =>
    apiFetch<{ items: QuotaRow[] }>("/admin/quotas")),
  createQuota: op("POST", "/admin/quotas", (body: {
    scope: string; scopeId: string; subjectId?: string;
    metric: string; limit: number; window: string;
  }) => apiFetch<QuotaRow>("/admin/quotas", {
    method: "POST", body: JSON.stringify(body),
  })),
  quotaMatrix: op("GET", "/admin/quotas/matrix", (params?: {
    q?: string; limit?: number; offset?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.q) query.set("q", params.q);
    if (params?.limit !== undefined) query.set("limit", String(params.limit));
    if (params?.offset !== undefined) query.set("offset", String(params.offset));
    const suffix = query.size ? `?${query.toString()}` : "";
    return apiFetch<QuotaMatrix>(`/admin/quotas/matrix${suffix}`);
  }),
  batchQuotas: op("POST", "/admin/quotas/batch", (body: {
    items: Array<{
      scope: string; scopeId: string; subjectId?: string;
      metric: string; limit: number; window: string;
    }>;
  }) => apiFetch<{ updated: number; skipped: number }>("/admin/quotas/batch", {
    method: "POST", body: JSON.stringify(body),
  })),
  exportQuotaMatrix: op("GET", "/admin/quotas/matrix/export", (q: string = "") => {
    const query = q ? `?q=${encodeURIComponent(q)}` : "";
    return apiFetch<{ csv: string; filename: string }>(
      `/admin/quotas/matrix/export${query}`,
    );
  }),
  importQuotaMatrix: op("POST", "/admin/quotas/matrix/import", (csv: string) =>
    apiFetch<{ updated: number; skipped: number }>(
      "/admin/quotas/matrix/import",
      { method: "POST", body: JSON.stringify({ csv }) },
    )),
  explainQuota: op("GET", "/admin/quotas/explain", (
    userId: string, agentId: string,
  ) => {
    const query = new URLSearchParams({ userId, agentId });
    return apiFetch<QuotaExplain>(`/admin/quotas/explain?${query.toString()}`);
  }),
  updateQuota: op("PATCH", "/admin/quotas/{quota_id}", (
    quotaId: string, limit: number,
  ) => apiFetch<QuotaRow>(`/admin/quotas/${encodeURIComponent(quotaId)}`, {
    method: "PATCH", body: JSON.stringify({ limit }),
  })),
  audit: op("GET", "/admin/audit", (params?: {
    action?: string; actorId?: string; result?: string;
    since?: number; until?: number; limit?: number;
  }) => {
    const query = new URLSearchParams();
    if (params?.action) query.set("action", params.action);
    if (params?.actorId) query.set("actorId", params.actorId);
    if (params?.result) query.set("result", params.result);
    if (params?.since !== undefined) query.set("since", String(params.since));
    if (params?.until !== undefined) query.set("until", String(params.until));
    if (params?.limit !== undefined) query.set("limit", String(params.limit));
    const suffix = query.toString();
    return apiFetch<{ items: AuditRow[] }>(
      `/admin/audit${suffix ? `?${suffix}` : ""}`,
    );
  }),
  backups: op("GET", "/admin/backup", () =>
    apiFetch<{ items: BackupRow[] }>("/admin/backup")),
  createBackup: op("POST", "/admin/backup", (body?: {
    includes?: Record<string, boolean>;
  }) => apiFetch<BackupRow>("/admin/backup", {
    method: "POST", body: JSON.stringify(body ?? {}),
  })),
  importBackup: op("POST", "/admin/backup/import", (
    contentBase64: string,
  ) => apiFetch<BackupRow>("/admin/backup/import", {
    method: "POST", body: JSON.stringify({ contentBase64 }),
  })),
  restoreBackup: op("POST", "/admin/backup/{backup_id}/restore", (backupId: string) =>
    apiFetch<BackupRow>(
      `/admin/backup/${encodeURIComponent(backupId)}/restore`, { method: "POST" },
    )),
  removeBackup: op("DELETE", "/admin/backup/{backup_id}", (backupId: string) =>
    apiFetch<{ ok: boolean; backupId: string }>(
      `/admin/backup/${encodeURIComponent(backupId)}`, { method: "DELETE" },
    )),
  dataJobs: op("GET", "/admin/data-jobs", () =>
    apiFetch<{ items: DataJobRow[] }>("/admin/data-jobs")),
};


export const adminApp = {
  get: op("GET", "/admin/app", () =>
    apiFetch<AdminAppSnapshot>("/admin/app")),
  createEnvVar: op("POST", "/admin/app/env-vars", (body: {
    name: string; value: string; secret?: boolean;
  }) => apiFetch<AdminAppSnapshot["envVars"][number]>("/admin/app/env-vars", {
    method: "POST", body: JSON.stringify(body),
  })),
  updateEnvVar: op("PATCH", "/admin/app/env-vars/{name}", (
    name: string, body: { value?: string; secret?: boolean },
  ) => apiFetch<AdminAppSnapshot["envVars"][number]>(
    `/admin/app/env-vars/${encodeURIComponent(name)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  deleteEnvVar: op("DELETE", "/admin/app/env-vars/{name}", (name: string) =>
    apiFetch<{ ok: boolean; name: string }>(
      `/admin/app/env-vars/${encodeURIComponent(name)}`, { method: "DELETE" },
    )),
  revealEnvVar: op("POST", "/admin/app/env-vars/{name}/reveal", (name: string) =>
    apiFetch<{ name: string; value: string }>(
      `/admin/app/env-vars/${encodeURIComponent(name)}/reveal`,
      { method: "POST" },
    )),
  saveObservability: op("PUT", "/admin/app/observability", (body: {
    enabled: boolean; baseUrl: string; publicKey: string;
    secretKey?: string; clearSecret?: boolean;
  }) => apiFetch<AdminAppSnapshot>("/admin/app/observability", {
    method: "PUT", body: JSON.stringify(body),
  })),
  testObservability: op("POST", "/admin/app/observability/test", (body: {
    baseUrl: string; publicKey: string; secretKey?: string;
  }) => apiFetch<ObservabilityTestResult>("/admin/app/observability/test", {
    method: "POST", body: JSON.stringify(body),
  })),
  revealObservabilityKey: op("POST", "/admin/app/observability/reveal-key", () =>
    apiFetch<{ secretKey: string }>("/admin/app/observability/reveal-key", {
      method: "POST",
    })),
  saveCaptcha: op("PUT", "/admin/app/captcha", (provider: string) =>
    apiFetch<AdminAppSnapshot>("/admin/app/captcha", {
      method: "PUT", body: JSON.stringify({ provider }),
    })),
  savePasskeys: op("PUT", "/admin/app/passkeys", (body: {
    loginEnabled: boolean; rpId: string; rpName: string; origins: string[];
  }) => apiFetch<AdminAppSnapshot>("/admin/app/passkeys", {
    method: "PUT", body: JSON.stringify(body),
  })),
  checkHttps: op("POST", "/admin/app/https/check", (body: {
    domain: string; staging: boolean;
  }) => apiFetch<HttpsCheckResult>("/admin/app/https/check", {
    method: "POST", body: JSON.stringify(body),
  })),
  checkUpdate: op("GET", "/admin/app/update", () =>
    apiFetch<AdminAppSnapshot["update"]>("/admin/app/update")),
  saveConfig: op("PUT", "/admin/app/config", (config: AppConfigFile) =>
    apiFetch<AdminAppSnapshot & { saved: boolean; restartRequired: boolean }>(
      "/admin/app/config",
      { method: "PUT", body: JSON.stringify({ config }) },
    )),
};

export const settings = {
  exportData: op("POST", "/me/export", (body?: {
    format?: "jsonl" | "json";
    includeArtifacts?: boolean;
  }) => apiFetch<DataJobRow>("/me/export", {
    method: "POST",
    body: JSON.stringify(body ?? { format: "jsonl", includeArtifacts: true }),
  })),
  exportJob: op("GET", "/me/export/{job_id}", (jobId: string) =>
    apiFetch<DataJobRow>(`/me/export/${encodeURIComponent(jobId)}`)),
  get: op("GET", "/admin/settings", () =>
    apiFetch<AdminSettings>("/admin/settings")),
  reauth: op("POST", "/auth/reauth", (password: string, mfaCode?: string) =>
    apiFetch<{ grantToken: string; expiresAt: number }>("/auth/reauth", {
      method: "POST", body: JSON.stringify({ password, mfaCode }),
    })),
  mfaEnroll: op("POST", "/auth/mfa/totp/enroll", () =>
    apiFetch<{ secret: string; otpauthUrl: string }>("/auth/mfa/totp/enroll", {
      method: "POST",
    })),
  mfaVerify: op("POST", "/auth/mfa/totp/verify", (code: string) =>
    apiFetch<{ enabled: boolean; recoveryCodes: string[] }>(
      "/auth/mfa/totp/verify", { method: "POST", body: JSON.stringify({ code }) },
    )),
  mfaDisable: op("DELETE", "/auth/mfa/{method}", (method: string) =>
    apiFetch<{ enabled: boolean }>(`/auth/mfa/${encodeURIComponent(method)}`, {
      method: "DELETE",
    })),
  apiKeys: op("GET", "/me/api-keys", () =>
    apiFetch<{ items: ApiKeyRow[] }>("/me/api-keys")),
  createApiKey: op("POST", "/me/api-keys", (body: {
    name: string; scopes: string[]; expiresInSeconds?: number;
  }) => apiFetch<{ key: ApiKeyRow; secret: string }>("/me/api-keys", {
    method: "POST", body: JSON.stringify(body),
  })),
  revokeApiKey: op("DELETE", "/me/api-keys/{api_key_id}", (apiKeyId: string) =>
    apiFetch<{ apiKeyId: string; revoked: boolean }>(
      `/me/api-keys/${encodeURIComponent(apiKeyId)}`, { method: "DELETE" },
    )),
};

export const plugins = {
  list: op("GET", "/plugins", () =>
    apiFetch<{ items: PluginRow[] }>("/plugins")),
  market: op("GET", "/plugins/market", () =>
    apiFetch<PluginMarketResponse>("/plugins/market")),
  installMarket: op("POST", "/plugins/market/{plugin_id}/install", (
    pluginId: string, overwrite = false,
  ) => apiFetch<PluginRow>(
    `/plugins/market/${encodeURIComponent(pluginId)}/install${
      overwrite ? "?overwrite=true" : ""
    }`,
    { method: "POST" },
  )),
  reload: op("POST", "/plugins/reload", () =>
    apiFetch<{ items: PluginRow[] }>("/plugins/reload", { method: "POST" })),
  installZip: op("POST", "/plugins/install-zip", (body: {
    filename: string;
    contentBase64: string;
    overwrite?: boolean;
    signature: string;
    signer?: string;
  }) => apiFetch<PluginRow>("/plugins/install-zip", {
    method: "POST", body: JSON.stringify(body),
  })),
  install: op("POST", "/plugins/{plugin_id}/install", (
    pluginId: string,
    body: { manifest: Record<string, unknown>; signature: string; signer?: string },
  ) => apiFetch<PluginRow>(`/plugins/${encodeURIComponent(pluginId)}/install`, {
    method: "POST", body: JSON.stringify(body),
  })),
  installExamples: op("POST", "/plugins/examples/install", () =>
    apiFetch<{ items: PluginRow[] }>("/plugins/examples/install", {
      method: "POST",
    })),
  installRuntimeExample: op("POST", "/plugins/examples/install-runtime", () =>
    apiFetch<PluginRow>("/plugins/examples/install-runtime", {
      method: "POST",
    })),
  setEnabled: op("PATCH", "/plugins/{plugin_id}", (
    pluginId: string, enabled: boolean,
  ) => apiFetch<PluginRow>(`/plugins/${encodeURIComponent(pluginId)}`, {
    method: "PATCH", body: JSON.stringify({ enabled }),
  })),
  remove: op("DELETE", "/plugins/{plugin_id}", (pluginId: string) =>
    apiFetch<{ ok: boolean; pluginId: string }>(
      `/plugins/${encodeURIComponent(pluginId)}`, { method: "DELETE" },
    )),
};

export const knowledge = {
  listKbs: opRoute("GET /api/v1/knowledge-bases", () =>
    callOpenApi("GET /api/v1/knowledge-bases")),
  createKb: opRoute(
    "POST /api/v1/knowledge-bases",
    (body: KbCreateBody) =>
      callOpenApi("POST /api/v1/knowledge-bases", { body }),
  ),
  updateKb: opRoute(
    "PATCH /api/v1/knowledge-bases/{kb_id}",
    (kbId: string, body: KbPatchBody) =>
      callOpenApi("PATCH /api/v1/knowledge-bases/{kb_id}", {
        path: { kb_id: kbId },
        body,
      }),
  ),
  removeKb: opRoute(
    "DELETE /api/v1/knowledge-bases/{kb_id}",
    (kbId: string) =>
      callOpenApi("DELETE /api/v1/knowledge-bases/{kb_id}", {
        path: { kb_id: kbId },
      }),
  ),
  docs: opRoute(
    "GET /api/v1/knowledge-bases/{kb_id}/docs",
    (kbId: string, q?: string) =>
      callOpenApi("GET /api/v1/knowledge-bases/{kb_id}/docs", {
        path: { kb_id: kbId },
        query: q ? { q } : undefined,
      }),
  ),
  upload: opRoute(
    "POST /api/v1/knowledge-bases/{kb_id}/docs",
    (kbId: string, body: DocCreateBody) =>
      callOpenApi("POST /api/v1/knowledge-bases/{kb_id}/docs", {
        path: { kb_id: kbId },
        body,
      }),
  ),
  removeDoc: opRoute(
    "DELETE /api/v1/knowledge-docs/{doc_id}",
    (docId: string) =>
      callOpenApi("DELETE /api/v1/knowledge-docs/{doc_id}", {
        path: { doc_id: docId },
      }),
  ),
  preview: opRoute(
    "GET /api/v1/knowledge-docs/{doc_id}/preview",
    (docId: string, chunkId?: string) =>
      callOpenApi("GET /api/v1/knowledge-docs/{doc_id}/preview", {
        path: { doc_id: docId },
        // Anchors the window at one chunk: where a chat citation jumps to.
        query: chunkId ? { chunkId } : undefined,
      }),
  ),
  search: opRoute(
    "POST /api/v1/knowledge-bases/{kb_id}/search",
    (
      kbId: string,
      query: string,
      mode: NonNullable<SearchBody["mode"]> = "lexical",
    ) => {
      const body: SearchBody = { query, mode };
      return callOpenApi("POST /api/v1/knowledge-bases/{kb_id}/search", {
        path: { kb_id: kbId },
        body,
      });
    },
  ),
  reindex: opRoute(
    "POST /api/v1/knowledge-bases/{kb_id}/reindex-all",
    (kbId: string) =>
      callOpenApi("POST /api/v1/knowledge-bases/{kb_id}/reindex-all", {
        path: { kb_id: kbId },
      }),
  ),
  reindexDoc: opRoute(
    "POST /api/v1/knowledge-docs/{doc_id}/reindex",
    (docId: string) =>
      callOpenApi("POST /api/v1/knowledge-docs/{doc_id}/reindex", {
        path: { doc_id: docId },
      }),
  ),
  evalKb: opRoute(
    "POST /api/v1/knowledge-bases/{kb_id}/eval",
    (kbId: string, body: KnowledgeEvalRequest) =>
      callOpenApi("POST /api/v1/knowledge-bases/{kb_id}/eval", {
        path: { kb_id: kbId },
        body,
      }),
  ),
};

export const agents = {
  list: opRoute(
    "GET /api/v1/agents",
    (params?: { status?: string; q?: string }) =>
      callOpenApi("GET /api/v1/agents", {
        query: params ? { status: params.status, q: params.q } : undefined,
      }),
  ),
  create: opRoute(
    "POST /api/v1/agents",
    (body: AgentCreateBody) =>
      callOpenApi("POST /api/v1/agents", { body }),
  ),
  templates: opRoute(
    "GET /api/v1/experts/templates",
    (params?: { q?: string; tag?: string }) =>
      callOpenApi("GET /api/v1/experts/templates", {
        query: params,
      }),
  ),
  fromTemplate: opRoute(
    "POST /api/v1/agents/from-template",
    (body: AgentFromTemplateRequest) =>
      callOpenApi("POST /api/v1/agents/from-template", { body }),
  ),
  exportTemplate: opRoute(
    "GET /api/v1/experts/templates/{template_id}/export",
    (templateId: string) =>
      callOpenApi("GET /api/v1/experts/templates/{template_id}/export", {
        path: { template_id: templateId },
      }),
  ),
  importTemplate: opRoute(
    "POST /api/v1/experts/templates/import",
    (body: ExpertTemplateImportRequest) =>
      callOpenApi("POST /api/v1/experts/templates/import", { body }),
  ),
  exportBundle: opRoute(
    "GET /api/v1/agents/{agent_id}/bundle",
    (agentId: string, versionId?: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/bundle", {
        path: { agent_id: agentId },
        query: versionId ? { versionId } : undefined,
      }),
  ),
  exportPoly: opRoute(
    "GET /api/v1/agents/{agent_id}/export",
    (agentId: string, versionId?: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/export", {
        path: { agent_id: agentId },
        query: versionId ? { versionId } : undefined,
      }),
  ),
  importPoly: opRoute(
    "POST /api/v1/agents/import",
    (bundle: AgentBundle, name?: string) => {
      const body: AgentBundleImportBody = {
        bundle: bundle as unknown as Record<string, unknown>,
        ...(name !== undefined ? { name } : {}),
      };
      return callOpenApi("POST /api/v1/agents/import", { body });
    },
  ),
  budget: opRoute(
    "GET /api/v1/agents/{agent_id}/budget",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/budget", {
        path: { agent_id: agentId },
      }),
  ),
  setBudget: opRoute(
    "PUT /api/v1/agents/{agent_id}/budget",
    (agentId: string, body: AgentBudgetUpdate) =>
      callOpenApi("PUT /api/v1/agents/{agent_id}/budget", {
        path: { agent_id: agentId },
        body,
      }),
  ),
  importBundle: opRoute(
    "POST /api/v1/agents/import-bundle",
    (bundle: AgentBundle, name?: string) => {
      const body: AgentBundleImportBody = {
        bundle: bundle as unknown as Record<string, unknown>,
        ...(name !== undefined ? { name } : {}),
      };
      return callOpenApi("POST /api/v1/agents/import-bundle", { body });
    },
  ),
  update: opRoute(
    "PATCH /api/v1/agents/{agent_id}",
    (agentId: string, body: AgentPatchBody) =>
      callOpenApi("PATCH /api/v1/agents/{agent_id}", {
        path: { agent_id: agentId },
        body,
      }),
  ),
  remove: opRoute(
    "DELETE /api/v1/agents/{agent_id}",
    (agentId: string) =>
      callOpenApi("DELETE /api/v1/agents/{agent_id}", {
        path: { agent_id: agentId },
      }),
  ),
  publish: opRoute(
    "POST /api/v1/agents/{agent_id}/publish",
    (agentId: string) =>
      callOpenApi("POST /api/v1/agents/{agent_id}/publish", {
        path: { agent_id: agentId },
      }),
  ),
  test: opRoute(
    "POST /api/v1/agents/{agent_id}/test",
    (agentId: string, message: string) => {
      const body: AgentTestBody = { message };
      return callOpenApi("POST /api/v1/agents/{agent_id}/test", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
  effective: opRoute(
    "GET /api/v1/agents/{agent_id}/effective",
    (agentId: string, params?: { threadId?: string; versionId?: string }) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/effective", {
        path: { agent_id: agentId },
        query: params
          ? { threadId: params.threadId, versionId: params.versionId }
          : undefined,
      }),
  ),
  explain: opRoute(
    "GET /api/v1/agents/{agent_id}/explain",
    (
      agentId: string,
      params: {
        capability: string;
        item?: string;
        threadId?: string;
        versionId?: string;
      },
    ) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/explain", {
        path: { agent_id: agentId },
        query: {
          capability: params.capability,
          item: params.item,
          threadId: params.threadId,
          versionId: params.versionId,
        },
      }),
  ),
  copyConfig: opRoute(
    "POST /api/v1/agents/{agent_id}/config/copy",
    (agentId: string, sourceAgentId: string, modules: string[]) => {
      const body: AgentConfigCopyBody = { sourceAgentId, modules };
      return callOpenApi("POST /api/v1/agents/{agent_id}/config/copy", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
  resetConfig: opRoute(
    "POST /api/v1/agents/{agent_id}/config/reset",
    (agentId: string, module: string) => {
      const body: AgentConfigResetBody = { module };
      return callOpenApi("POST /api/v1/agents/{agent_id}/config/reset", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
  subagents: opRoute(
    "GET /api/v1/agents/{agent_id}/subagents",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/subagents", {
        path: { agent_id: agentId },
      }),
  ),
  createSubagent: opRoute(
    "POST /api/v1/agents/{agent_id}/subagents",
    (agentId: string, body: SubagentCreateBody) =>
      callOpenApi("POST /api/v1/agents/{agent_id}/subagents", {
        path: { agent_id: agentId },
        body,
      }),
  ),
  updateSubagent: opRoute(
    "PATCH /api/v1/agents/{agent_id}/subagents/{subagent_id}",
    (agentId: string, subagentId: string, body: SubagentPatchBody) =>
      callOpenApi(
        "PATCH /api/v1/agents/{agent_id}/subagents/{subagent_id}",
        { path: { agent_id: agentId, subagent_id: subagentId }, body },
      ),
  ),
  removeSubagent: opRoute(
    "DELETE /api/v1/agents/{agent_id}/subagents/{subagent_id}",
    (agentId: string, subagentId: string) =>
      callOpenApi(
        "DELETE /api/v1/agents/{agent_id}/subagents/{subagent_id}",
        { path: { agent_id: agentId, subagent_id: subagentId } },
      ),
  ),
  installSubagent: opRoute(
    "POST /api/v1/agents/{agent_id}/subagents/install",
    (agentId: string, catalogId: string) => {
      const body: SubagentInstallBody = { catalogId };
      return callOpenApi("POST /api/v1/agents/{agent_id}/subagents/install", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
  subagentUpgrades: opRoute(
    "GET /api/v1/agents/{agent_id}/subagents/upgrades",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/subagents/upgrades", {
        path: { agent_id: agentId },
      }),
  ),
  upgradeSubagent: opRoute(
    "POST /api/v1/agents/{agent_id}/subagents/{subagent_id}/upgrade",
    (agentId: string, subagentId: string) =>
      callOpenApi(
        "POST /api/v1/agents/{agent_id}/subagents/{subagent_id}/upgrade",
        { path: { agent_id: agentId, subagent_id: subagentId } },
      ),
  ),
  channels: opRoute(
    "GET /api/v1/agents/{agent_id}/channels",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/channels", {
        path: { agent_id: agentId },
      }),
  ),
  setChannels: opRoute(
    "PUT /api/v1/agents/{agent_id}/channels",
    (agentId: string, channelIds: string[]) => {
      const body: AgentChannelsBody = { channelIds };
      return callOpenApi("PUT /api/v1/agents/{agent_id}/channels", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
  listFiles: opRoute(
    "GET /api/v1/agents/{agent_id}/files",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/files", {
        path: { agent_id: agentId },
      }),
  ),
  getFile: opRoute(
    "GET /api/v1/agents/{agent_id}/files/{name}",
    (agentId: string, name: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/files/{name}", {
        path: { agent_id: agentId, name },
      }),
  ),
  putFile: opRoute(
    "PUT /api/v1/agents/{agent_id}/files/{name}",
    (agentId: string, name: string, content: string) => {
      const body: AgentFileWriteBody = { content };
      return callOpenApi("PUT /api/v1/agents/{agent_id}/files/{name}", {
        path: { agent_id: agentId, name },
        body,
      });
    },
  ),
  deleteFile: opRoute(
    "DELETE /api/v1/agents/{agent_id}/files/{name}",
    (agentId: string, name: string) =>
      callOpenApi("DELETE /api/v1/agents/{agent_id}/files/{name}", {
        path: { agent_id: agentId, name },
      }),
  ),
  renameFile: opRoute(
    "POST /api/v1/agents/{agent_id}/files/{name}/rename",
    (agentId: string, name: string, to: string) => {
      const body: AgentFileRenameBody = { to };
      return callOpenApi(
        "POST /api/v1/agents/{agent_id}/files/{name}/rename",
        { path: { agent_id: agentId, name }, body },
      );
    },
  ),
  listSkills: opRoute(
    "GET /api/v1/agents/{agent_id}/skills",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/skills", {
        path: { agent_id: agentId },
      }),
  ),
  setSkills: opRoute(
    "PUT /api/v1/agents/{agent_id}/skills",
    (
      agentId: string,
      payload: string[] | Array<{ skillId: string; enabled: boolean }>,
    ) => {
      const body: AgentBindingsBody = typeof payload[0] === "string"
        ? { skillIds: payload as string[] }
        : { items: payload as AgentBindingsBody["items"] };
      return callOpenApi("PUT /api/v1/agents/{agent_id}/skills", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
  listVersions: opRoute(
    "GET /api/v1/agents/{agent_id}/versions",
    (agentId: string) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/versions", {
        path: { agent_id: agentId },
      }),
  ),
  getVersion: opRoute(
    "GET /api/v1/agents/{agent_id}/versions/{version}",
    (agentId: string, version: number) =>
      callOpenApi("GET /api/v1/agents/{agent_id}/versions/{version}", {
        path: { agent_id: agentId, version },
      }),
  ),
  rollback: opRoute(
    "POST /api/v1/agents/{agent_id}/rollback",
    (agentId: string, version: number) => {
      const body: AgentRollbackBody = { version };
      return callOpenApi("POST /api/v1/agents/{agent_id}/rollback", {
        path: { agent_id: agentId },
        body,
      });
    },
  ),
};

export const subagentCatalog = {
  list: opRoute(
    "GET /api/v1/subagent-catalog",
    (q: string = "", category: string = "") =>
      callOpenApi("GET /api/v1/subagent-catalog", {
        query: {
          ...(q ? { q } : {}),
          ...(category ? { category } : {}),
        },
      }),
  ),
};

export const notifications = {
  list: op("GET", "/notifications", (params?: {
    unreadOnly?: boolean; limit?: number; cursor?: string;
  }) => {
    const query = new URLSearchParams();
    if (params?.unreadOnly) query.set("unreadOnly", "1");
    if (params?.limit) query.set("limit", String(params.limit));
    if (params?.cursor) query.set("cursor", params.cursor);
    const suffix = query.toString();
    return apiFetch<NotificationListResponse>(
      `/notifications${suffix ? `?${suffix}` : ""}`,
    );
  }),
  markRead: op("POST", "/notifications/{notification_id}/read", (id: string) =>
    apiFetch<NotificationRow>(
      `/notifications/${encodeURIComponent(id)}/read`, { method: "POST" },
    )),
  markAllRead: op("POST", "/notifications/read-all", () =>
    apiFetch<{ ok: boolean; updated: number }>("/notifications/read-all", {
      method: "POST",
    })),
};

export const models = {
  list: op("GET", "/models", () => apiFetch<ModelListResponse>("/models")),
};

export const modelServices = {
  list: op("GET", "/admin/model-services/{family}", (family: string) =>
    apiFetch<ModelServicesResponse>(
      `/admin/model-services/${encodeURIComponent(family)}`,
    )),
  create: op("POST", "/admin/model-services/{family}", (
    family: string,
    body: {
      name: string;
      kind?: string;
      baseUrl?: string;
      apiKey?: string;
      config?: Record<string, unknown>;
    },
  ) => apiFetch<{ family: string; item: ModelServiceRow }>(
    `/admin/model-services/${encodeURIComponent(family)}`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  revealKey: op("POST", "/admin/model-services/{service_id}/reveal-key", (
    serviceId: string,
  ) => apiFetch<{ serviceId: string; apiKey: string }>(
    `/admin/model-services/${encodeURIComponent(serviceId)}/reveal-key`,
    { method: "POST" },
  )),
  test: op("POST", "/admin/model-services/{service_id}/test", (
    serviceId: string,
    body: { model?: string; capability?: string; input?: string },
  ) => apiFetch<{
    ok: boolean;
    detail: string;
    family?: string;
    model?: string;
    dimension?: number;
    provider?: string;
  }>(
    `/admin/model-services/${encodeURIComponent(serviceId)}/test`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  fetchModels: op("POST", "/admin/model-services/fetch-models", (body: {
    serviceId?: string; baseUrl?: string; apiKey?: string;
  }) => apiFetch<ProviderFetchModelsResult>("/admin/model-services/fetch-models", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/admin/model-services/{service_id}", (
    serviceId: string,
    body: {
      name?: string;
      baseUrl?: string;
      apiKey?: string;
      config?: Record<string, unknown>;
      enabled?: boolean;
      clearApiKey?: boolean;
    },
  ) => apiFetch<{ family: string; item: ModelServiceRow }>(
    `/admin/model-services/${encodeURIComponent(serviceId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  settings: op("PUT", "/admin/model-services/{family}/settings", (
    family: string,
    body: {
      enabled?: boolean;
      defaultServiceId?: string | null;
      config?: Record<string, unknown>;
    },
  ) => apiFetch<{ family: string; settings: ModelFamilySettings }>(
    `/admin/model-services/${encodeURIComponent(family)}/settings`,
    { method: "PUT", body: JSON.stringify(body) },
  )),
  remove: op("DELETE", "/admin/model-services/{service_id}", (serviceId: string) =>
    apiFetch<{ serviceId: string; deleted: boolean }>(
      `/admin/model-services/${encodeURIComponent(serviceId)}`,
      { method: "DELETE" },
    )),
};

/** Read-only workspace viewer behind the chat Dock (文件/工作区 tabs). */
export const skills = {
  list: op("GET", "/skills", () => apiFetch<SkillList>("/skills")),
  getById: op("GET", "/skills/{skill_id}", (skillId: string) =>
    apiFetch<Skill>(`/skills/${encodeURIComponent(skillId)}`)),
  setEnabled: op("PUT", "/skills/{skill_id}/enabled", (
    skillId: string, enabled: boolean,
  ) => apiFetch<{ skillId: string; enabled: boolean }>(
    `/skills/${encodeURIComponent(skillId)}/enabled`,
    { method: "PUT", body: JSON.stringify({ enabled }) },
  )),
  usage: op("GET", "/skills/{skill_id}/usage", (
    skillId: string, limit?: number,
  ) => apiFetch<SkillUsageList>(
    `/skills/${encodeURIComponent(skillId)}/usage`
    + (limit ? `?limit=${limit}` : ""),
  )),
  listPacks: op("GET", "/skill-packs", () => apiFetch<SkillPackList>("/skill-packs")),
  createPack: op("POST", "/skill-packs", (body: {
    name: string; description?: string; shared?: boolean;
  }) => apiFetch<SkillPack>("/skill-packs", {
    method: "POST", body: JSON.stringify(body),
  })),
  importPack: op("POST", "/skill-packs/import", (body: {
    contentBase64: string; filename?: string; name?: string;
  }) => apiFetch<SkillPack>("/skill-packs/import", {
    method: "POST",
    body: JSON.stringify(body),
  })),
  updatePack: op("PATCH", "/skill-packs/{pack_id}", (
    packId: string, body: { name?: string; description?: string; shared?: boolean },
  ) => apiFetch<SkillPack>(`/skill-packs/${encodeURIComponent(packId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  deletePack: op("DELETE", "/skill-packs/{pack_id}", (packId: string) =>
    apiFetch<{ ok: boolean; packId: string }>(
      `/skill-packs/${encodeURIComponent(packId)}`, { method: "DELETE" },
    )),
  listPackSkills: op("GET", "/skill-packs/{pack_id}/skills", (packId: string) =>
    apiFetch<SkillList>(`/skill-packs/${encodeURIComponent(packId)}/skills`)),
  createSkill: op("POST", "/skill-packs/{pack_id}/skills", (
    packId: string, body: {
      name: string; description?: string; emoji?: string; content: string;
      display?: SkillDisplay; metadata?: Record<string, string>;
      version?: string; dependencies?: string[]; allowedTools?: string[];
    },
  ) => apiFetch<Skill>(`/skill-packs/${encodeURIComponent(packId)}/skills`, {
    method: "POST", body: JSON.stringify(body),
  })),
  getSkill: op("GET", "/skill-packs/{pack_id}/skills/{skill_id}", (
    packId: string, skillId: string,
  ) => apiFetch<Skill>(
    `/skill-packs/${encodeURIComponent(packId)}/skills/${encodeURIComponent(skillId)}`,
  )),
  polish: op("POST", "/skill-packs/{pack_id}/skills/polish", (
    packId: string, body: {
      text: string;
      field: "description" | "displayName" | "displayDescription" | "content";
      locale: "zh" | "en";
    },
  ) => apiFetch<{ text: string }>(
    `/skill-packs/${encodeURIComponent(packId)}/skills/polish`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  updateSkill: op("PUT", "/skill-packs/{pack_id}/skills/{skill_id}", (
    packId: string, skillId: string, body: {
      name?: string; description?: string; emoji?: string; content?: string;
      display?: SkillDisplay; metadata?: Record<string, string>;
      version?: string; dependencies?: string[]; allowedTools?: string[];
    },
  ) => apiFetch<Skill>(
    `/skill-packs/${encodeURIComponent(packId)}/skills/${encodeURIComponent(skillId)}`,
    { method: "PUT", body: JSON.stringify(body) },
  )),
  deleteSkill: op("DELETE", "/skill-packs/{pack_id}/skills/{skill_id}", (
    packId: string, skillId: string,
  ) => apiFetch<{ ok: boolean; skillId: string }>(
    `/skill-packs/${encodeURIComponent(packId)}/skills/${encodeURIComponent(skillId)}`,
    { method: "DELETE" },
  )),
};

export const skillMarket = {
  list: op("GET", "/skill-market", (category: string = "", query: string = "") => {
    const params = new URLSearchParams();
    if (category) params.set("category", category);
    if (query.trim()) params.set("q", query.trim());
    const qs = params.toString();
    return apiFetch<SkillMarketList>(`/skill-market${qs ? `?${qs}` : ""}`);
  }),
  install: op("POST", "/skill-market/{entry_id}/install", (
    entryId: string, name: string = "", agentId: string = "",
  ) => {
    const params = new URLSearchParams();
    if (name.trim()) params.set("name", name.trim());
    if (agentId) params.set("agent_id", agentId);
    const query = params.toString();
    return apiFetch<SkillPack>(
      `/skill-market/${encodeURIComponent(entryId)}/install${query ? `?${query}` : ""}`,
      { method: "POST" },
    );
  }),
};

export const expertMarket = {
  list: op("GET", "/expert-market", (query: string = "", scene: string = "") => {
    const params = new URLSearchParams();
    if (query.trim()) params.set("q", query.trim());
    if (scene) params.set("scene", scene);
    const qs = params.toString();
    return apiFetch<ExpertMarketList>(`/expert-market${qs ? `?${qs}` : ""}`);
  }),
  importPack: op("POST", "/expert-market/{slug}/import", (slug: string) =>
    apiFetch<SkillPack>(`/expert-market/${encodeURIComponent(slug)}/import`, {
      method: "POST",
    })),
  install: op("POST", "/expert-market/{slug}/install", (slug: string) =>
    apiFetch<ExpertInstallResult>(`/expert-market/${encodeURIComponent(slug)}/install`, {
      method: "POST",
    })),
  uninstall: op("DELETE", "/expert-market/installations/{agent_id}", (agentId: string) =>
    apiFetch<{ ok: boolean }>(
      `/expert-market/installations/${encodeURIComponent(agentId)}`,
      { method: "DELETE" },
    )),
};

export const workspace = {
  docs: op("GET", "/workspace/docs", (scope: string = "user") =>
    apiFetch<WorkspaceDocList>(
      `/workspace/docs?scope=${encodeURIComponent(scope)}`,
    )),
  tree: op("GET", "/workspace/tree", (
    scope: string = "user",
    path?: string,
    options?: { depth?: number; limit?: number; offset?: number },
  ) => {
    const query = new URLSearchParams({ scope });
    if (path) query.set("path", path);
    if (options?.depth !== undefined) query.set("depth", String(options.depth));
    if (options?.limit !== undefined) query.set("limit", String(options.limit));
    if (options?.offset !== undefined) query.set("offset", String(options.offset));
    return apiFetch<WorkspaceTree>(`/workspace/tree?${query.toString()}`);
  }),
  file: op("GET", "/workspace/file", (scope: string, path: string) =>
    apiFetch<WorkspaceFile>(
      `/workspace/file?scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}`,
    )),
  saveFile: op("PUT", "/workspace/file", (
    scope: string, path: string, content: string,
  ) => apiFetch<{ path: string; content: string; size: number }>(
    "/workspace/file",
    { method: "PUT", body: JSON.stringify({ scope, path, content }) },
  )),
  upload: op("POST", "/workspace/uploads", (
    scope: string, name: string, contentBase64: string, contentType?: string,
    targetDir?: string,
  ) => apiFetch<WorkspaceUpload>("/workspace/uploads", {
    method: "POST",
    body: JSON.stringify({
      name, contentBase64, contentType, targetDir, scope,
    }),
  })),
  uploadFile: opRoute(
    "POST /api/v1/workspace/uploads/multipart",
    (scope: string, file: File, targetDir: string = "") => {
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("scope", scope);
      form.append("targetDir", targetDir);
      if (file.type) form.append("contentType", file.type);
      return callOpenApi("POST /api/v1/workspace/uploads/multipart", { form });
    },
  ),
  createFolder: op("POST", "/workspace/folder", (
    scope: string, path: string,
  ) => apiFetch<WorkspaceEntry>("/workspace/folder", {
    method: "POST",
    body: JSON.stringify({ scope, path }),
  })),
  rename: op("POST", "/workspace/rename", (
    scope: string, fromPath: string, toPath: string,
  ) => apiFetch<WorkspaceEntry>("/workspace/rename", {
    method: "POST",
    body: JSON.stringify({ scope, fromPath, toPath }),
  })),
  deleteFile: op("DELETE", "/workspace/file", (scope: string, path: string) =>
    apiFetch<{ ok: boolean; path: string }>(
      `/workspace/file?scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}`,
      { method: "DELETE" },
    )),
  deleteUpload: op("DELETE", "/workspace/uploads", (scope: string, path: string) =>
    apiFetch<{ ok: boolean; path: string }>(
      `/workspace/uploads?scope=${encodeURIComponent(scope)}&path=${encodeURIComponent(path)}`,
      { method: "DELETE" },
    )),
  tidyRoot: op("POST", "/workspace/tidy-root", (scope: string = "user") =>
    apiFetch<{ moved: Array<{ from: string; to: string; size: number }> }>(
      `/workspace/tidy-root?scope=${encodeURIComponent(scope)}`,
      { method: "POST" },
    )),
};

/** Direct browser URL for a workspace download (cookie auth). */
export function workspaceDownloadUrl(
  scope: string, path: string, inline = false,
): string {
  const query = new URLSearchParams({ scope, path });
  if (inline) query.set("inline", "1");
  return `/api/v1/workspace/download?${query.toString()}`;
}

/** Direct browser URL for a skill-pack ZIP export (cookie auth). */
export function skillPackExportUrl(packId: string): string {
  return `/api/v1/skill-packs/${encodeURIComponent(packId)}/export`;
}


export const adminOverview = {
  get: op("GET", "/admin/overview", () =>
    apiFetch<AdminOverview>("/admin/overview")),
};

export const adminModels = {
  list: op("GET", "/admin/providers", () =>
    apiFetch<ProviderListResponse>("/admin/providers")),
  create: op("POST", "/admin/providers", (body: {
    name: string; baseUrl: string; apiKey: string; models: string[];
    disabledModels?: string[];
    note?: string; defaultModel?: string | null;
  }) => apiFetch<ProviderRow>("/admin/providers", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/admin/providers/{provider_id}", (
    providerId: string,
    body: {
      name?: string; baseUrl?: string; apiKey?: string; models?: string[];
      enabled?: boolean;
    },
  ) => apiFetch<ProviderRow>(`/admin/providers/${encodeURIComponent(providerId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  updateModel: op("PATCH", "/admin/providers/{provider_id}/models/{model_id}", (
    providerId: string,
    modelId: string,
    body: {
      enabled?: boolean; isDefault?: boolean;
      displayName?: string | null;
      caps?: Record<string, unknown>;
    },
  ) => apiFetch<ProviderModelRow>(
    `/admin/providers/${encodeURIComponent(providerId)}/models/${encodeURIComponent(modelId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  probeModel: op("POST", "/admin/providers/{provider_id}/models/{model_id}/probe", (
    providerId: string,
    modelId: string,
  ) => apiFetch<ModelProbeResult>(
    `/admin/providers/${encodeURIComponent(providerId)}/models/${encodeURIComponent(modelId)}/probe`,
    { method: "POST" },
  )),
  updateModels: op("PATCH", "/admin/providers/{provider_id}/models", (
    providerId: string,
    enabled: boolean,
  ) => apiFetch<{ providerId: string; enabled: boolean; items: ProviderModelRow[] }>(
    `/admin/providers/${encodeURIComponent(providerId)}/models`,
    { method: "PATCH", body: JSON.stringify({ enabled }) },
  )),
  remove: op("DELETE", "/admin/providers/{provider_id}", (providerId: string) =>
    apiFetch<{ ok: boolean; providerId: string }>(
      `/admin/providers/${encodeURIComponent(providerId)}`, { method: "DELETE" },
    )),
  probe: op("POST", "/admin/providers/{provider_id}/probe", (providerId: string) =>
    apiFetch<ProviderRow & { ok: boolean; detail: string }>(
      `/admin/providers/${encodeURIComponent(providerId)}/probe`, { method: "POST" },
    )),
  revealKey: op("POST", "/admin/providers/{provider_id}/reveal-key", (
    providerId: string,
  ) => apiFetch<{ providerId: string; apiKey: string }>(
    `/admin/providers/${encodeURIComponent(providerId)}/reveal-key`,
    { method: "POST" },
  )),
  probeConfig: op("POST", "/admin/providers/probe", (body: {
    providerId?: string; baseUrl?: string; apiKey?: string; model?: string;
  }) => apiFetch<ProviderProbeResult>("/admin/providers/probe", {
    method: "POST", body: JSON.stringify(body),
  })),
  fetchModels: op("POST", "/admin/providers/fetch-models", (body: {
    providerId?: string; baseUrl?: string; apiKey?: string;
  }) => apiFetch<ProviderFetchModelsResult>("/admin/providers/fetch-models", {
    method: "POST", body: JSON.stringify(body),
  })),
};

export const adminStorage = {
  get: op("GET", "/admin/storage", (includeSizes = true) =>
    apiFetch<StorageSnapshot>(
      includeSizes ? "/admin/storage" : "/admin/storage?sizes=false",
    )),
  listBackends: op("GET", "/admin/storage/backends", () =>
    apiFetch<{ items: StorageBackendRow[] }>("/admin/storage/backends")),
  createBackend: op("POST", "/admin/storage/backends", (body: StorageBackendCreate) =>
    apiFetch<StorageBackendRow>("/admin/storage/backends", {
      method: "POST", body: JSON.stringify(body),
    })),
  updateBackend: op("PATCH", "/admin/storage/backends/{backend_id}", (
    backendId: string,
    body: StorageBackendUpdate,
  ) => apiFetch<StorageBackendRow>(
    `/admin/storage/backends/${encodeURIComponent(backendId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  removeBackend: op("DELETE", "/admin/storage/backends/{backend_id}", (
    backendId: string,
  ) => apiFetch<{ ok: boolean; backendId: string }>(
    `/admin/storage/backends/${encodeURIComponent(backendId)}`,
    { method: "DELETE" },
  )),
  probeBackend: op("POST", "/admin/storage/backends/{backend_id}/probe", (
    backendId: string,
  ) => apiFetch<StorageProbeResult>(
    `/admin/storage/backends/${encodeURIComponent(backendId)}/probe`,
    { method: "POST" },
  )),
  setDefaultBackend: op("POST", "/admin/storage/backends/{backend_id}/default", (
    backendId: string,
  ) => apiFetch<StorageBackendRow & {
    previousDefaultId?: string;
    note?: string;
  }>(
    `/admin/storage/backends/${encodeURIComponent(backendId)}/default`,
    { method: "POST" },
  )),
  listMigrations: op("GET", "/admin/storage/migrations", () =>
    apiFetch<{ items: StorageMigrationJob[] }>("/admin/storage/migrations")),
  startMigration: op("POST", "/admin/storage/migrations", (
    body: StorageMigrationStart,
  ) => apiFetch<StorageMigrationJob>("/admin/storage/migrations", {
    method: "POST", body: JSON.stringify(body),
  })),
  getMigration: op("GET", "/admin/storage/migrations/{job_id}", (
    jobId: string,
  ) => apiFetch<StorageMigrationJob>(
    `/admin/storage/migrations/${encodeURIComponent(jobId)}`,
  )),
  cancelMigration: op("POST", "/admin/storage/migrations/{job_id}/cancel", (
    jobId: string,
  ) => apiFetch<StorageMigrationJob>(
    `/admin/storage/migrations/${encodeURIComponent(jobId)}/cancel`,
    { method: "POST" },
  )),
  listMigrationRuns: op("GET", "/admin/storage/migration-runs", () =>
    apiFetch<{ items: MigrationRun[] }>("/admin/storage/migration-runs")),
  startMigrationRun: op("POST", "/admin/storage/migration-runs", (
    body: MigrationRunStart,
  ) => apiFetch<MigrationRun>("/admin/storage/migration-runs", {
    method: "POST", body: JSON.stringify(body),
  })),
  startRollback: op("POST", "/admin/storage/migration-runs/rollback", (
    body: MigrationRollbackStart,
  ) => apiFetch<MigrationRun>("/admin/storage/migration-runs/rollback", {
    method: "POST", body: JSON.stringify(body),
  })),
  getMigrationRun: op("GET", "/admin/storage/migration-runs/{run_id}", (
    runId: string,
  ) => apiFetch<MigrationRun>(
    `/admin/storage/migration-runs/${encodeURIComponent(runId)}`,
  )),
  cancelMigrationRun: op("POST", "/admin/storage/migration-runs/{run_id}/cancel", (
    runId: string,
  ) => apiFetch<MigrationRun>(
    `/admin/storage/migration-runs/${encodeURIComponent(runId)}/cancel`,
    { method: "POST" },
  )),
  listTrash: op("GET", "/admin/storage/trash", () =>
    apiFetch<{ items: StorageTrashRow[] }>("/admin/storage/trash")),
  purgeAllTrash: op("POST", "/admin/storage/trash/purge-all", (body: {
    category?: string;
    search?: string;
  }) => apiFetch<{
    purged: number;
    failed: number;
    errors?: Array<{ trashId: string; key: string; error: string }>;
  }>("/admin/storage/trash/purge-all", {
    method: "POST",
    body: JSON.stringify(body),
  })),
  restoreTrash: op("POST", "/admin/storage/trash/{trash_id}/restore", (
    trashId: string,
  ) => apiFetch<StorageTrashRow>(
    `/admin/storage/trash/${encodeURIComponent(trashId)}/restore`,
    { method: "POST" },
  )),
  purgeTrash: op("POST", "/admin/storage/trash/{trash_id}/purge", (
    trashId: string,
  ) => apiFetch<StorageTrashRow>(
    `/admin/storage/trash/${encodeURIComponent(trashId)}/purge`,
    { method: "POST" },
  )),
  backupAuto: op("GET", "/admin/backup/auto", () =>
    apiFetch<BackupAutoSettings>("/admin/backup/auto")),
  updateBackupAuto: op("PUT", "/admin/backup/auto", (body: {
    autoEnabled?: boolean;
    intervalHours?: number;
    retentionCount?: number;
    includes?: Record<string, boolean>;
  }) => apiFetch<BackupAutoSettings>("/admin/backup/auto", {
    method: "PUT", body: JSON.stringify(body),
  })),
  runBackupAuto: op("POST", "/admin/backup/auto/run", () =>
    apiFetch<{ backupId: string; status: string }>("/admin/backup/auto/run", {
      method: "POST",
    })),
};

export const adminSecurity = {
  get: op("GET", "/admin/security", () =>
    apiFetch<SecuritySnapshot>("/admin/security")),
  saveSettings: op("PUT", "/admin/security/settings", (
    body: SecuritySettingsPayload,
  ) => apiFetch<SecuritySnapshot & { saved: boolean }>(
    "/admin/security/settings",
    { method: "PUT", body: JSON.stringify(body) },
  )),
  publish: op("PUT", "/admin/security/policy", (rules: SecurityRule[]) =>
    apiFetch<SecuritySnapshot & { published: { version: number } }>(
      "/admin/security/policy",
      { method: "PUT", body: JSON.stringify({ rules }) },
    )),
  rollback: op("POST", "/admin/security/policy/rollback", (version: number) =>
    apiFetch<SecuritySnapshot & { rolledBack: { version: number } }>(
      "/admin/security/policy/rollback",
      { method: "POST", body: JSON.stringify({ version }) },
    )),
};

export const teams = {
  list: op("GET", "/teams", (params?: { q?: string }) => {
    const suffix = params?.q ? `?q=${encodeURIComponent(params.q)}` : "";
    return apiFetch<TeamListResponse>(`/teams${suffix}`);
  }),
  create: op("POST", "/teams", (body: {
    name: string; description?: string; leadId?: string; memberIds?: string[];
    mode?: "parallel_fanout" | "supervisor";
    routing?: Record<string, unknown>;
  }) => apiFetch<TeamRow>("/teams", {
    method: "POST", body: JSON.stringify(body),
  })),
  get: op("GET", "/teams/{team_id}", (teamId: string) =>
    apiFetch<TeamRow>(`/teams/${encodeURIComponent(teamId)}`)),
  update: op("PATCH", "/teams/{team_id}", (
    teamId: string, body: {
      name?: string; description?: string;
      mode?: "parallel_fanout" | "supervisor";
      routing?: Record<string, unknown>;
    },
  ) => apiFetch<TeamRow>(`/teams/${encodeURIComponent(teamId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/teams/{team_id}", (teamId: string) =>
    apiFetch<{ ok: boolean; teamId: string }>(
      `/teams/${encodeURIComponent(teamId)}`, { method: "DELETE" },
    )),
  addMember: op("POST", "/teams/{team_id}/members", (
    teamId: string, member: { agentId: string; role?: string },
  ) => apiFetch<TeamRow>(`/teams/${encodeURIComponent(teamId)}/members`, {
    method: "POST", body: JSON.stringify(member),
  })),
  removeMember: op("DELETE", "/teams/{team_id}/members/{agent_id}", (
    teamId: string, agentId: string,
  ) => apiFetch<TeamRow>(
    `/teams/${encodeURIComponent(teamId)}/members/${encodeURIComponent(agentId)}`,
    { method: "DELETE" },
  )),
  run: op("POST", "/teams/{team_id}/runs", (
    teamId: string, body: {
      task: string; memberIds?: string[];
      mode?: "parallel_fanout" | "supervisor";
      plan?: Array<Record<string, unknown>>;
      budget?: Record<string, unknown>;
    },
  ) => apiFetch<TeamRunResult>(
    `/teams/${encodeURIComponent(teamId)}/runs`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  stop: op("POST", "/teams/{team_id}/stop", (
    teamId: string, body: { scope?: string } = {},
  ) => apiFetch<{ stopped: number }>(
    `/teams/${encodeURIComponent(teamId)}/stop`,
    { method: "POST", body: JSON.stringify(body) },
  )),
};

export const memories = {
  list: op("GET", "/memories", (params?: {
    kind?: string; status?: string; source?: string;
    agentId?: string; cursor?: string; limit?: number;
  }) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params ?? {})) {
      if (value !== undefined && value !== "") query.set(key, String(value));
    }
    const suffix = query.toString();
    return apiFetch<MemoryAtomListResponse>(`/memories${suffix ? `?${suffix}` : ""}`);
  }),
  create: op("POST", "/memories", (body: {
    kind: string; text: string; confidence?: number;
    evidence?: Record<string, unknown>; agentId?: string;
  }) => apiFetch<MemoryAtom>("/memories", {
    method: "POST", body: JSON.stringify(body),
  })),
  search: op("GET", "/memories/search", (
    q: string, limit?: number, agentId?: string,
  ) => {
    const query = new URLSearchParams({ q });
    if (limit) query.set("limit", String(limit));
    if (agentId) query.set("agentId", agentId);
    return apiFetch<MemorySearchResult>(`/memories/search?${query.toString()}`);
  }),
  extractionJobs: op("GET", "/memories/extraction-jobs", (
    status?: string, limit?: number,
  ) => {
    const query = new URLSearchParams();
    if (status) query.set("status", status);
    if (limit) query.set("limit", String(limit));
    const suffix = query.toString();
    return apiFetch<MemoryExtractionJobListResponse>(
      `/memories/extraction-jobs${suffix ? `?${suffix}` : ""}`,
    );
  }),
  retryExtractionJob: op("POST", "/memories/extraction-jobs/{job_id}/retry", (
    jobId: string,
  ) => apiFetch<MemoryExtractionJob>(
    `/memories/extraction-jobs/${encodeURIComponent(jobId)}/retry`,
    { method: "POST" },
  )),
  summary: op("GET", "/memories/summary", (agentId?: string) => {
    const query = new URLSearchParams();
    if (agentId) query.set("agentId", agentId);
    const suffix = query.toString();
    return apiFetch<MemorySummary>(
      `/memories/summary${suffix ? `?${suffix}` : ""}`,
    );
  }),
  topics: op("GET", "/memories/topics", (agentId?: string) => {
    const query = new URLSearchParams();
    if (agentId) query.set("agentId", agentId);
    const suffix = query.toString();
    return apiFetch<MemoryTopicListResponse>(
      `/memories/topics${suffix ? `?${suffix}` : ""}`,
    );
  }),
  rebuildTopics: op("POST", "/memories/topics/rebuild", (agentId?: string) =>
    apiFetch<MemoryTopicListResponse>("/memories/topics/rebuild", {
      method: "POST", body: JSON.stringify({ agentId }),
    })),
  updateTopic: op("PATCH", "/memories/topics/{topic_id}", (
    topicId: string, body: { title?: string; summary?: string },
  ) => apiFetch<MemoryTopic>(
    `/memories/topics/${encodeURIComponent(topicId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  removeTopic: op("DELETE", "/memories/topics/{topic_id}", (topicId: string) =>
    apiFetch<{ ok: boolean; topicId: string }>(
      `/memories/topics/${encodeURIComponent(topicId)}`,
      { method: "DELETE" },
    )),
  events: op("GET", "/memories/events", (agentId?: string) => {
    const query = new URLSearchParams();
    if (agentId) query.set("agentId", agentId);
    const suffix = query.toString();
    return apiFetch<{ items: MemoryEvent[] }>(
      `/memories/events${suffix ? `?${suffix}` : ""}`,
    );
  }),
  settings: op("GET", "/memories/settings", (agentId?: string) => {
    const query = new URLSearchParams();
    if (agentId) query.set("agentId", agentId);
    const suffix = query.toString();
    return apiFetch<MemorySettings>(
      `/memories/settings${suffix ? `?${suffix}` : ""}`,
    );
  }),
  setSettings: op("PUT", "/memories/settings", (body: {
    enabled: boolean;
    captureMode: "turn_end" | "idle" | "interval";
    idleMinutes: number;
    intervalMinutes: number;
    extractorModel?: string;
    agentId?: string;
  }) => apiFetch<MemorySettings>("/memories/settings", {
    method: "PUT", body: JSON.stringify(body),
  })),
  resolve: op("POST", "/memories/{memory_id}/resolve", (
    memoryId: string, keep: "new" | "old",
  ) => apiFetch<MemoryAtom>(
    `/memories/${encodeURIComponent(memoryId)}/resolve`,
    { method: "POST", body: JSON.stringify({ keep }) },
  )),
  emotions: op("GET", "/memories/emotions", (agentId?: string) => {
    const query = new URLSearchParams();
    if (agentId) query.set("agentId", agentId);
    const suffix = query.toString();
    return apiFetch<{ items: EmotionEntry[] }>(
      `/memories/emotions${suffix ? `?${suffix}` : ""}`,
    );
  }),
  createEmotion: op("POST", "/memories/emotions", (body: {
    mood: string; note: string; agentId?: string;
  }) => apiFetch<EmotionEntry>("/memories/emotions", {
    method: "POST", body: JSON.stringify(body),
  })),
  removeEmotion: op("DELETE", "/memories/emotions/{entry_id}", (
    entryId: string,
  ) => apiFetch<{ ok: boolean; entryId: string }>(
    `/memories/emotions/${encodeURIComponent(entryId)}`,
    { method: "DELETE" },
  )),
  export: op("GET", "/memories/export", (format: "jsonl" | "json" = "json") =>
    apiFetch<MemoryExport>(`/memories/export?format=${format}`)),
  getPause: op("GET", "/memories/pause", () =>
    apiFetch<MemoryPauseState>("/memories/pause")),
  setPause: op("POST", "/memories/pause", (body: { paused: boolean; until?: string }) =>
    apiFetch<MemoryPauseState>("/memories/pause", {
      method: "POST", body: JSON.stringify(body),
    })),
  get: op("GET", "/memories/{memory_id}", (memoryId: string) =>
    apiFetch<MemoryAtom>(`/memories/${encodeURIComponent(memoryId)}`)),
  update: op("PATCH", "/memories/{memory_id}", (
    memoryId: string,
    body: { text?: string; status?: string; reason?: string },
  ) => apiFetch<MemoryAtom>(`/memories/${encodeURIComponent(memoryId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/memories/{memory_id}", (memoryId: string) =>
    apiFetch<{ ok: boolean; memoryId: string }>(
      `/memories/${encodeURIComponent(memoryId)}`, { method: "DELETE" },
    )),
};

export const proactive = {
  settings: op("GET", "/proactive/settings", (agentId?: string) => {
    const query = new URLSearchParams();
    if (agentId) query.set("agentId", agentId);
    const suffix = query.toString();
    return apiFetch<ProactiveSettings>(
      `/proactive/settings${suffix ? `?${suffix}` : ""}`,
    );
  }),
  setSettings: op("PUT", "/proactive/settings", (body: {
    enabled: boolean;
    scheduleEnabled: boolean;
    dailyTime: string;
    idleHours: number;
    emotionTrigger: boolean;
    conversationTrigger: boolean;
    cooldownHours: number;
    modelEnabled?: boolean;
    agentId?: string;
  }) => apiFetch<ProactiveSettings>("/proactive/settings", {
    method: "PUT", body: JSON.stringify(body),
  })),
  events: op("GET", "/proactive/events", (
    agentId?: string, limit = 50,
  ) => {
    const query = new URLSearchParams({ limit: String(limit) });
    if (agentId) query.set("agentId", agentId);
    return apiFetch<{ items: ProactiveEvent[] }>(
      `/proactive/events?${query.toString()}`,
    );
  }),
  run: op("POST", "/proactive/run", (agentId?: string) =>
    apiFetch<ProactiveEvent>("/proactive/run", {
      method: "POST", body: JSON.stringify({ agentId }),
    })),
};

export const storageApi = {
  options: op("GET", "/storage/backends", () =>
    apiFetch<{ items: StorageOptionRow[] }>("/storage/backends")),
};

export const ENDPOINT_GROUPS = [
  auth, threads, runs, chatAssist, attentions, attachments, sources, channels,
  cronJobs, tickets, usage,
  users, roles, groups, sourceActors, resourceGrants, invites, notifications, agents, teams,
  tools, labels, knowledge, modelServices,
  connectors, plugins, settings, adminOps, models, workspace, memories, proactive,
  skills,
  skillMarket, expertMarket, subagentCatalog,
  adminModels, adminStorage, adminSecurity, adminApp, adminOverview, storageApi,
];
