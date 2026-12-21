/**
 * Endpoint wrappers (docs/49 §7.2). Every route here MUST exist in
 * schemas/api/implemented.json — endpoints.test.ts walks the `.route`
 * metadata below and fails otherwise, so the contract-vs-implementation gap
 * (P0-2) can never creep in silently.
 */

import { apiFetch } from "../client";
import type {
  AdminAppSnapshot,
  AdminOverview,
  AppConfigFile,
  AdminSettings,
  AgentFile,
  AgentFileListResponse,
  AgentEffective,
  AgentExplain,
  AgentBundle,
  AgentBundleImportResult,
  AgentListResponse,
  AgentSkillBinding,
  AgentVersion,
  AgentVersionListResponse,
  BackupAutoSettings,
  AgentChannelRow,
  AgentRow,
  AgentToolBinding,
  AnswerResponse,
  BatchAnswerResponse,
  ApiKeyRow,
  AttachmentInfo,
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
  ConnectorCatalogRow,
  ConnectorInstanceRow,
  ConnectorToolRow,
  CronJobListResponse,
  CronJobView,
  CronRunRow,
  LoginRequest,
  LoginResponse,
  MessageListResponse,
  MemoryAtom,
  MemoryAtomListResponse,
  MemoryEvent,
  MemoryExport,
  MemoryPauseState,
  MemorySearchResult,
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
  CompactResult,
  ContextUsage,
  PluginMarketResponse,
  PluginRow,
  PostTurnResponse,
  ProviderFetchModelsResult,
  ProviderListResponse,
  ProviderModelRow,
  ProviderProbeResult,
  ProviderRow,
  SecurityRule,
  SecuritySettingsPayload,
  SecuritySnapshot,
  SessionUser,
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
  KnowledgeBaseRow,
  KnowledgeDocRow,
  KnowledgeRetrievalCapabilities,
  KnowledgeSearchResult,
  RoleRow,
  SourceActorListResponse,
  SourceActorRow,
  SourceListResponse,
  SteerItem,
  TriggerDebugRow,
  ChannelMessageDebugRow,
  SourceView,
  StorageBackendCreate,
  StorageBackendRow,
  StorageBackendUpdate,
  StorageOptionRow,
  StorageProbeResult,
  StorageSnapshot,
  SubagentCatalog,
  SubagentRow,
  ThreadListResponse,
  ThreadSettings,
  TeamListResponse,
  TeamRow,
  TeamRunResult,
  TicketCounts,
  TicketDetail,
  TicketListResponse,
  TicketTimelineResponse,
  ToolRow,
  TraceEvent,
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
  Personality,
  SkillMarketList,
  ExpertMarketList,
  ExpertInstallResult,
  WorkspaceTree,
  WorkspaceUpload,
} from "../wire";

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

export const auth = {
  login: op("POST", "/auth/login", (body: LoginRequest) =>
    apiFetch<LoginResponse>("/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
      skipUnauthorized: true,
    })),
  me: op("GET", "/auth/me", () =>
    apiFetch<{ user: SessionUser }>("/auth/me", { skipUnauthorized: true })),
  updateMe: op("PATCH", "/auth/me", (input: {
    displayName?: string;
    notificationPrefs?: Record<string, boolean>;
  }) => apiFetch<{ user: SessionUser }>("/auth/me", {
    method: "PATCH",
    body: JSON.stringify(input),
  })),
  getPersonality: op("GET", "/auth/me/personality", () =>
    apiFetch<Personality>("/auth/me/personality")),
  setPersonality: op("PUT", "/auth/me/personality", (mbti: string | null) =>
    apiFetch<Personality>("/auth/me/personality", {
      method: "PUT",
      body: JSON.stringify({ mbti }),
    })),
  logout: op("POST", "/auth/logout", () =>
    apiFetch<{ ok: boolean }>("/auth/logout", {
      method: "POST",
      skipUnauthorized: true,
    })),
};

export const threads = {
  list: op("GET", "/threads", () => apiFetch<ThreadListResponse>("/threads")),
  create: op("POST", "/threads", (title: string, agentId?: string | null) =>
    apiFetch<ThreadListResponse["items"][number]>("/threads", {
      method: "POST",
      body: JSON.stringify(agentId ? { title, agentId } : { title }),
    })),
  messages: op("GET", "/threads/{thread_id}/messages", (threadId: string) =>
    apiFetch<MessageListResponse>(
      `/threads/${encodeURIComponent(threadId)}/messages`,
    )),
  update: op(
    "PATCH",
    "/threads/{thread_id}",
    (
      threadId: string,
      body: {
        title?: string;
        pinned?: boolean;
        settings?: ThreadSettings;
      },
    ) => apiFetch<ThreadListResponse["items"][number]>(
      `/threads/${encodeURIComponent(threadId)}`,
      { method: "PATCH", body: JSON.stringify(body) },
    ),
  ),
  remove: op("DELETE", "/threads/{thread_id}", (
    threadId: string, compact = false,
  ) =>
    apiFetch<{ ok: boolean; threadId: string; compact?: boolean; vacuumed?: boolean }>(
      `/threads/${encodeURIComponent(threadId)}${compact ? "?compact=true" : ""}`,
      { method: "DELETE" },
    )),
  branch: op(
    "POST",
    "/threads/{thread_id}/branch",
    (threadId: string, title?: string, messageId?: string) =>
      apiFetch<ThreadListResponse["items"][number]>(
        `/threads/${encodeURIComponent(threadId)}/branch`,
        { method: "POST", body: JSON.stringify({ title, messageId }) },
      ),
  ),
  stopTurn: op(
    "POST",
    "/threads/{thread_id}/turns/{turn_id}/stop",
    (threadId: string, turnId: string) =>
      apiFetch<{ turnId: string; status: string }>(
        `/threads/${encodeURIComponent(threadId)}/turns/${encodeURIComponent(turnId)}/stop`,
        { method: "POST" },
      ),
  ),
  regenerateTurn: op(
    "POST",
    "/threads/{thread_id}/turns/{turn_id}/regenerate",
    (threadId: string, turnId: string) =>
      apiFetch<{ turnId: string; status: string }>(
        `/threads/${encodeURIComponent(threadId)}/turns/${encodeURIComponent(turnId)}/regenerate`,
        { method: "POST" },
      ),
  ),
  editTurn: op(
    "POST",
    "/threads/{thread_id}/turns/{turn_id}/edit",
    (threadId: string, turnId: string, content: string) =>
      apiFetch<{ turnId: string; status: string }>(
        `/threads/${encodeURIComponent(threadId)}/turns/${encodeURIComponent(turnId)}/edit`,
        { method: "POST", body: JSON.stringify({ content }) },
      ),
  ),
  trace: op("GET", "/threads/{thread_id}/trace", (threadId: string) =>
    apiFetch<{ items: TraceEvent[] }>(
      `/threads/${encodeURIComponent(threadId)}/trace`,
    )),
  context: op("GET", "/threads/{thread_id}/context", (threadId: string) =>
    apiFetch<ContextUsage>(
      `/threads/${encodeURIComponent(threadId)}/context`,
    )),
  compact: op(
    "POST",
    "/threads/{thread_id}/compact",
    (threadId: string, strategy: "auto" | "clear" | "compress" = "auto") =>
      apiFetch<CompactResult>(
        `/threads/${encodeURIComponent(threadId)}/compact`,
        { method: "POST", body: JSON.stringify({ strategy }) },
      ),
  ),
  postTurn: op(
    "POST",
    "/threads/{thread_id}/turns",
    (
      threadId: string,
      content: string,
      clientMessageId?: string,
      mode: "act" | "ask" | "plan" = "act",
      attachmentIds?: string[],
    ) => apiFetch<PostTurnResponse>(`/threads/${encodeURIComponent(threadId)}/turns`, {
      method: "POST",
      body: JSON.stringify({
        content,
        clientMessageId,
        mode,
        ...(attachmentIds?.length ? { attachmentIds } : {}),
      }),
    }),
  ),
  markRead: op("POST", "/threads/{thread_id}/read", (threadId: string) =>
    apiFetch<ThreadListResponse["items"][number]>(
      `/threads/${encodeURIComponent(threadId)}/read`, { method: "POST" },
    )),
  steerTurn: op(
    "POST",
    "/turns/{turn_id}/steer",
    (turnId: string, content: string, clientPendingId?: string) =>
      apiFetch<SteerItem>(`/turns/${encodeURIComponent(turnId)}/steer`, {
        method: "POST",
        body: JSON.stringify({
          kind: "text",
          content,
          ...(clientPendingId ? { clientPendingId } : {}),
        }),
      }),
  ),
  steers: op("GET", "/turns/{turn_id}/steer", (turnId: string, status?: string) => {
    const query = status ? `?status=${encodeURIComponent(status)}` : "";
    return apiFetch<{ turnId: string; items: SteerItem[] }>(
      `/turns/${encodeURIComponent(turnId)}/steer${query}`,
    );
  }),
  removeSteer: op(
    "DELETE",
    "/turns/{turn_id}/steer/{steer_id}",
    (turnId: string, steerId: string) =>
      apiFetch<{ ok: boolean; id: string; steerId: string; status: string }>(
        `/turns/${encodeURIComponent(turnId)}/steer/${encodeURIComponent(steerId)}`,
        { method: "DELETE" },
      ),
  ),
};

export const attachments = {
  upload: op("POST", "/attachments", (file: File, threadId?: string | null) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (threadId) form.append("threadId", threadId);
    return apiFetch<AttachmentInfo>("/attachments", { method: "POST", body: form });
  }),
  meta: op("GET", "/attachments/{attachment_id}", (attachmentId: string) =>
    apiFetch<AttachmentInfo>(
      `/attachments/${encodeURIComponent(attachmentId)}?meta=true`,
    )),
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

export const tickets = {
  list: op("GET", "/tickets", () => apiFetch<TicketListResponse>("/tickets")),
  create: op("POST", "/tickets", (body: {
    title: string; content?: string; priority?: number;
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
  reassign: op("POST", "/tickets/{ticket_id}/reassign", (ticketId: string) =>
    apiFetch<{ ticketId: string; bucket: string; state: string }>(
      `/tickets/${encodeURIComponent(ticketId)}/reassign`,
      { method: "POST" },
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
  catalog: op("GET", "/connectors/catalog", () =>
    apiFetch<{ items: ConnectorCatalogRow[] }>("/connectors/catalog")),
  instances: op("GET", "/connectors/instances", () =>
    apiFetch<{ items: ConnectorInstanceRow[] }>("/connectors/instances")),
  create: op("POST", "/connectors/instances", (body: {
    kind: string;
    displayName: string;
    config: Record<string, unknown>;
    defaultOpen?: boolean;
    shared?: boolean;
  }) => apiFetch<ConnectorInstanceRow>("/connectors/instances", {
    method: "POST", body: JSON.stringify(body),
  })),
  update: op("PATCH", "/connectors/instances/{instance_id}", (
    instanceId: string,
    body: {
      displayName?: string;
      config?: Record<string, unknown>;
      status?: string;
      shared?: boolean;
      defaultOpen?: boolean;
    },
  ) => apiFetch<ConnectorInstanceRow>(
    `/connectors/instances/${encodeURIComponent(instanceId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  remove: op("DELETE", "/connectors/instances/{instance_id}", (instanceId: string) =>
    apiFetch<{ ok: boolean; instanceId: string }>(
      `/connectors/instances/${encodeURIComponent(instanceId)}`,
      { method: "DELETE" },
    )),
  probe: op("POST", "/connectors/instances/{instance_id}/probe", (instanceId: string) =>
    apiFetch<ConnectorInstanceRow & {
      ok: boolean;
      error?: string;
      mode?: string;
      remoteChecked?: boolean;
      message?: string;
    }>(
      `/connectors/instances/${encodeURIComponent(instanceId)}/probe`,
      { method: "POST" },
    )),
  tools: op("GET", "/connectors/instances/{instance_id}/tools", (instanceId: string) =>
    apiFetch<{ items: ConnectorToolRow[] }>(
      `/connectors/instances/${encodeURIComponent(instanceId)}/tools`,
    )),
  toggleTool: op("PATCH", "/connectors/instances/{instance_id}/tools", (
    instanceId: string, body: { toolKey: string; enabled: boolean },
  ) => apiFetch<ConnectorToolRow>(
    `/connectors/instances/${encodeURIComponent(instanceId)}/tools`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  discover: op("POST", "/connectors/instances/{instance_id}/discover", (instanceId: string) =>
    apiFetch<{
      items: ConnectorToolRow[];
      errors: Array<{ server: string; error: string }>;
    }>(
      `/connectors/instances/${encodeURIComponent(instanceId)}/discover`,
      { method: "POST" },
    )),
  oauthStart: op("POST", "/connectors/oauth/start", (input: {
    kind: string; instanceId?: string; redirectUri?: string; scopes?: string[];
  }) => apiFetch<{
    stateId: string; authorizeUrl: string; status: string;
    kind?: string; instanceId?: string; expiresAt?: number;
    redirectUri?: string; scopes?: string[];
  }>(
    "/connectors/oauth/start",
    { method: "POST", body: JSON.stringify(input) },
  )),
  oauthPending: op("GET", "/connectors/oauth/pending/{state_id}", (stateId: string) =>
    apiFetch<{
      stateId: string; kind: string; status: string;
      instanceId?: string; expiresAt?: number;
      redirectUri?: string; scopes?: string[];
    }>(
      `/connectors/oauth/pending/${encodeURIComponent(stateId)}`,
    )),
  oauthCallback: op("GET", "/connectors/oauth/callback", (
    state: string, code: string,
  ) => {
    const params = new URLSearchParams({ state, code });
    return apiFetch<{ ok: boolean; stateId: string; status: string }>(
      `/connectors/oauth/callback?${params.toString()}`,
    );
  }),
  oauthRefresh: op("POST", "/connectors/instances/{instance_id}/oauth/refresh", (
    instanceId: string,
  ) => apiFetch<ConnectorInstanceRow & { refreshed: boolean; expiresAt?: number }>(
    `/connectors/instances/${encodeURIComponent(instanceId)}/oauth/refresh`,
    { method: "POST" },
  )),
  oauthRevoke: op("POST", "/connectors/instances/{instance_id}/oauth/revoke", (
    instanceId: string,
  ) => apiFetch<ConnectorInstanceRow & {
    revoked: boolean; remoteRevoked: boolean;
  }>(
    `/connectors/instances/${encodeURIComponent(instanceId)}/oauth/revoke`,
    { method: "POST" },
  )),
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
  listKbs: op("GET", "/knowledge-bases", () =>
    apiFetch<{
      items: KnowledgeBaseRow[];
      retrieval?: KnowledgeRetrievalCapabilities;
    }>("/knowledge-bases")),
  createKb: op("POST", "/knowledge-bases", (body: {
    name: string; description?: string;
  }) => apiFetch<KnowledgeBaseRow>("/knowledge-bases", {
    method: "POST", body: JSON.stringify(body),
  })),
  updateKb: op("PATCH", "/knowledge-bases/{kb_id}", (
    kbId: string, body: { name?: string; description?: string },
  ) => apiFetch<KnowledgeBaseRow>(
    `/knowledge-bases/${encodeURIComponent(kbId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  removeKb: op("DELETE", "/knowledge-bases/{kb_id}", (kbId: string) =>
    apiFetch<{ ok: boolean; kbId: string }>(
      `/knowledge-bases/${encodeURIComponent(kbId)}`, { method: "DELETE" },
    )),
  docs: op("GET", "/knowledge-bases/{kb_id}/docs", (kbId: string, q?: string) => {
    const suffix = q ? `?q=${encodeURIComponent(q)}` : "";
    return apiFetch<{ items: KnowledgeDocRow[] }>(
      `/knowledge-bases/${encodeURIComponent(kbId)}/docs${suffix}`,
    );
  }),
  upload: op("POST", "/knowledge-bases/{kb_id}/docs", (
    kbId: string, body: {
      filename: string; content?: string; contentBase64?: string;
    },
  ) => apiFetch<KnowledgeDocRow>(
    `/knowledge-bases/${encodeURIComponent(kbId)}/docs`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  removeDoc: op("DELETE", "/knowledge-docs/{doc_id}", (docId: string) =>
    apiFetch<{ ok: boolean; docId: string }>(
      `/knowledge-docs/${encodeURIComponent(docId)}`, { method: "DELETE" },
    )),
  preview: op("GET", "/knowledge-docs/{doc_id}/preview", (docId: string) =>
    apiFetch<{ doc: KnowledgeDocRow; chunks: Array<{
      idx: number; heading: string | null; content: string;
    }> }>(`/knowledge-docs/${encodeURIComponent(docId)}/preview`)),
  search: op("POST", "/knowledge-bases/{kb_id}/search", (
    kbId: string, query: string, mode = "lexical",
  ) => apiFetch<KnowledgeSearchResult>(
    `/knowledge-bases/${encodeURIComponent(kbId)}/search`,
    { method: "POST", body: JSON.stringify({ query, mode }) },
  )),
  reindex: op("POST", "/knowledge-bases/{kb_id}/reindex-all", (kbId: string) =>
    apiFetch<KnowledgeBaseRow>(
      `/knowledge-bases/${encodeURIComponent(kbId)}/reindex-all`,
      { method: "POST" },
    )),
  reindexDoc: op("POST", "/knowledge-docs/{doc_id}/reindex", (docId: string) =>
    apiFetch<KnowledgeDocRow>(
      `/knowledge-docs/${encodeURIComponent(docId)}/reindex`, { method: "POST" },
    )),
};

export const agents = {
  list: op("GET", "/agents", (params?: { status?: string; q?: string }) => {
    const query = new URLSearchParams();
    if (params?.status) query.set("status", params.status);
    if (params?.q) query.set("q", params.q);
    const suffix = query.toString();
    return apiFetch<AgentListResponse>(`/agents${suffix ? `?${suffix}` : ""}`);
  }),
  create: op("POST", "/agents", (body: {
    name: string; description?: string; model?: string; systemPrompt?: string;
    storageBackendId?: string;
  }) => apiFetch<AgentRow>("/agents", {
    method: "POST", body: JSON.stringify(body),
  })),
  exportBundle: op("GET", "/agents/{agent_id}/bundle", (
    agentId: string, versionId?: string,
  ) => {
    const suffix = versionId ? `?versionId=${encodeURIComponent(versionId)}` : "";
    return apiFetch<AgentBundle>(
      `/agents/${encodeURIComponent(agentId)}/bundle${suffix}`,
    );
  }),
  importBundle: op("POST", "/agents/import-bundle", (
    bundle: AgentBundle, name?: string,
  ) => apiFetch<AgentBundleImportResult>("/agents/import-bundle", {
    method: "POST", body: JSON.stringify({ bundle, name }),
  })),
  update: op("PATCH", "/agents/{agent_id}", (
    agentId: string,
    body: {
      name?: string; description?: string; model?: string;
      systemPrompt?: string; status?: string;
      avatar?: string; color?: string; tagline?: string; mbti?: string;
      visibility?: "private" | "all";
      knowledge?: string[];
      storageBackendId?: string;
    },
  ) => apiFetch<AgentRow>(`/agents/${encodeURIComponent(agentId)}`, {
    method: "PATCH", body: JSON.stringify(body),
  })),
  remove: op("DELETE", "/agents/{agent_id}", (agentId: string) =>
    apiFetch<{ ok: boolean; agentId: string }>(
      `/agents/${encodeURIComponent(agentId)}`, { method: "DELETE" },
    )),
  publish: op("POST", "/agents/{agent_id}/publish", (agentId: string) =>
    apiFetch<AgentRow>(`/agents/${encodeURIComponent(agentId)}/publish`, {
      method: "POST",
    })),
  test: op("POST", "/agents/{agent_id}/test", (agentId: string, message: string) =>
    apiFetch<{ turnId: string; threadId: string; status: string }>(
      `/agents/${encodeURIComponent(agentId)}/test`,
      { method: "POST", body: JSON.stringify({ message }) },
    )),
  effective: op("GET", "/agents/{agent_id}/effective", (
    agentId: string,
    params?: { threadId?: string; versionId?: string },
  ) => {
    const query = new URLSearchParams();
    if (params?.threadId) query.set("threadId", params.threadId);
    if (params?.versionId) query.set("versionId", params.versionId);
    const suffix = query.toString();
    return apiFetch<AgentEffective>(
      `/agents/${encodeURIComponent(agentId)}/effective${suffix ? `?${suffix}` : ""}`,
    );
  }),
  explain: op("GET", "/agents/{agent_id}/explain", (
    agentId: string,
    params: {
      capability: string;
      item?: string;
      threadId?: string;
      versionId?: string;
    },
  ) => {
    const query = new URLSearchParams({ capability: params.capability });
    if (params.item) query.set("item", params.item);
    if (params.threadId) query.set("threadId", params.threadId);
    if (params.versionId) query.set("versionId", params.versionId);
    return apiFetch<AgentExplain>(
      `/agents/${encodeURIComponent(agentId)}/explain?${query.toString()}`,
    );
  }),
  copyConfig: op("POST", "/agents/{agent_id}/config/copy", (
    agentId: string, sourceAgentId: string, modules: string[],
  ) => apiFetch<{
    sourceAgentId: string;
    targetAgentId: string;
    modules: string[];
    copied: Record<string, number>;
    skipped: Record<string, number>;
    warnings: string[];
  }>(
    `/agents/${encodeURIComponent(agentId)}/config/copy`,
    {
      method: "POST",
      body: JSON.stringify({ sourceAgentId, modules }),
    },
  )),
  resetConfig: op("POST", "/agents/{agent_id}/config/reset", (
    agentId: string, module: string,
  ) => apiFetch<{ agentId: string; module: string; cleared: number }>(
    `/agents/${encodeURIComponent(agentId)}/config/reset`,
    { method: "POST", body: JSON.stringify({ module }) },
  )),
  subagents: op("GET", "/agents/{agent_id}/subagents", (agentId: string) =>
    apiFetch<{ items: SubagentRow[] }>(
      `/agents/${encodeURIComponent(agentId)}/subagents`,
    )),
  createSubagent: op("POST", "/agents/{agent_id}/subagents", (
    agentId: string,
    body: {
      slug: string; name: string; description: string; instructions: string;
      emoji?: string; color?: string; model?: string | null;
    },
  ) => apiFetch<SubagentRow>(
    `/agents/${encodeURIComponent(agentId)}/subagents`,
    { method: "POST", body: JSON.stringify(body) },
  )),
  updateSubagent: op("PATCH", "/agents/{agent_id}/subagents/{subagent_id}", (
    agentId: string,
    subagentId: string,
    body: {
      name?: string; description?: string; instructions?: string;
      emoji?: string; color?: string; model?: string | null;
    },
  ) => apiFetch<SubagentRow>(
    `/agents/${encodeURIComponent(agentId)}/subagents/${encodeURIComponent(subagentId)}`,
    { method: "PATCH", body: JSON.stringify(body) },
  )),
  removeSubagent: op("DELETE", "/agents/{agent_id}/subagents/{subagent_id}", (
    agentId: string, subagentId: string,
  ) => apiFetch<{ ok: boolean; subagentId: string }>(
    `/agents/${encodeURIComponent(agentId)}/subagents/${encodeURIComponent(subagentId)}`,
    { method: "DELETE" },
  )),
  installSubagent: op("POST", "/agents/{agent_id}/subagents/install", (
    agentId: string, catalogId: string,
  ) => apiFetch<SubagentRow>(
    `/agents/${encodeURIComponent(agentId)}/subagents/install`,
    { method: "POST", body: JSON.stringify({ catalogId }) },
  )),
  subagentUpgrades: op("GET", "/agents/{agent_id}/subagents/upgrades", (
    agentId: string,
  ) => apiFetch<{ items: SubagentRow[] }>(
    `/agents/${encodeURIComponent(agentId)}/subagents/upgrades`,
  )),
  upgradeSubagent: op("POST", "/agents/{agent_id}/subagents/{subagent_id}/upgrade", (
    agentId: string, subagentId: string,
  ) => apiFetch<SubagentRow>(
    `/agents/${encodeURIComponent(agentId)}/subagents/${encodeURIComponent(subagentId)}/upgrade`,
    { method: "POST" },
  )),
  channels: op("GET", "/agents/{agent_id}/channels", (agentId: string) =>
    apiFetch<{ items: AgentChannelRow[] }>(
      `/agents/${encodeURIComponent(agentId)}/channels`,
    )),
  setChannels: op("PUT", "/agents/{agent_id}/channels", (
    agentId: string, channelIds: string[],
  ) => apiFetch<{ items: AgentChannelRow[] }>(
    `/agents/${encodeURIComponent(agentId)}/channels`,
    { method: "PUT", body: JSON.stringify({ channelIds }) },
  )),
  listFiles: op("GET", "/agents/{agent_id}/files", (agentId: string) =>
    apiFetch<AgentFileListResponse>(
      `/agents/${encodeURIComponent(agentId)}/files`,
    )),
  getFile: op("GET", "/agents/{agent_id}/files/{name}", (agentId: string, name: string) =>
    apiFetch<AgentFile>(
      `/agents/${encodeURIComponent(agentId)}/files/${encodeURIComponent(name)}`,
    )),
  putFile: op("PUT", "/agents/{agent_id}/files/{name}", (
    agentId: string, name: string, content: string,
  ) => apiFetch<AgentFile>(
    `/agents/${encodeURIComponent(agentId)}/files/${encodeURIComponent(name)}`,
    { method: "PUT", body: JSON.stringify({ content }) },
  )),
  deleteFile: op("DELETE", "/agents/{agent_id}/files/{name}", (
    agentId: string, name: string,
  ) => apiFetch<{ ok: boolean; name: string }>(
    `/agents/${encodeURIComponent(agentId)}/files/${encodeURIComponent(name)}`,
    { method: "DELETE" },
  )),
  renameFile: op("POST", "/agents/{agent_id}/files/{name}/rename", (
    agentId: string, name: string, to: string,
  ) => apiFetch<AgentFile>(
    `/agents/${encodeURIComponent(agentId)}/files/${encodeURIComponent(name)}/rename`,
    { method: "POST", body: JSON.stringify({ to }) },
  )),
  listSkills: op("GET", "/agents/{agent_id}/skills", (agentId: string) =>
    apiFetch<{ items: AgentSkillBinding[] }>(
      `/agents/${encodeURIComponent(agentId)}/skills`,
    )),
  setSkills: op("PUT", "/agents/{agent_id}/skills", (
    agentId: string,
    payload: string[] | Array<{ skillId: string; enabled: boolean }>,
  ) => apiFetch<{ items: AgentSkillBinding[] }>(
    `/agents/${encodeURIComponent(agentId)}/skills`,
    {
      method: "PUT",
      body: JSON.stringify(
        typeof payload[0] === "string"
          ? { skillIds: payload }
          : { items: payload },
      ),
    },
  )),
  listVersions: op("GET", "/agents/{agent_id}/versions", (agentId: string) =>
    apiFetch<AgentVersionListResponse>(
      `/agents/${encodeURIComponent(agentId)}/versions`,
    )),
  getVersion: op("GET", "/agents/{agent_id}/versions/{version}", (
    agentId: string, version: number,
  ) => apiFetch<AgentVersion>(
    `/agents/${encodeURIComponent(agentId)}/versions/${version}`,
  )),
  rollback: op("POST", "/agents/{agent_id}/rollback", (
    agentId: string, version: number,
  ) => apiFetch<AgentRow>(
    `/agents/${encodeURIComponent(agentId)}/rollback`,
    { method: "POST", body: JSON.stringify({ version }) },
  )),
};

export const subagentCatalog = {
  list: op("GET", "/subagent-catalog", (q: string = "", category: string = "") => {
    const search = new URLSearchParams();
    if (q) search.set("q", q);
    if (category) search.set("category", category);
    const suffix = search.toString();
    return apiFetch<SubagentCatalog>(
      `/subagent-catalog${suffix ? `?${suffix}` : ""}`,
    );
  }),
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
  tree: op("GET", "/workspace/tree", (scope: string = "user", path?: string) => {
    const query = new URLSearchParams({ scope });
    if (path) query.set("path", path);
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
  get: op("GET", "/admin/storage", () =>
    apiFetch<StorageSnapshot>("/admin/storage")),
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
  }) => apiFetch<TeamRow>("/teams", {
    method: "POST", body: JSON.stringify(body),
  })),
  get: op("GET", "/teams/{team_id}", (teamId: string) =>
    apiFetch<TeamRow>(`/teams/${encodeURIComponent(teamId)}`)),
  update: op("PATCH", "/teams/{team_id}", (
    teamId: string, body: { name?: string; description?: string },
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
    teamId: string, body: { task: string; memberIds?: string[] },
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
  auth, threads, attentions, attachments, sources, channels, cronJobs, tickets, usage,
  users, roles, groups, sourceActors, resourceGrants, invites, notifications, agents, teams,
  tools, knowledge, modelServices,
  connectors, plugins, settings, adminOps, models, workspace, memories, proactive,
  skills,
  skillMarket, expertMarket, subagentCatalog,
  adminModels, adminStorage, adminSecurity, adminApp, adminOverview, storageApi,
];
