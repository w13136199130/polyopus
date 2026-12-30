/**
 * Wire-accurate types for what the backend serves TODAY.
 *
 * LV3-01: target domains (auth/agents/threads/knowledge/connectors) are
 * generated from OpenAPI and re-exported below; this file only keeps the
 * remaining domain helpers (memory/skills/admin/workspace/SSE frames).
 */

import type { SkillUsageEntry } from "./openapi.gen";

export type {
  AgentBundle,
  AgentBundleImportResult,
  AgentChannelRow,
  AgentEffective,
  AgentExplain,
  AgentFile,
  AgentFileListResponse,
  AgentListResponse,
  AgentRow,
  AgentSkillBinding,
  AgentTemplate,
  AgentVersion,
  AgentVersionListResponse,
  AttachmentInfo,
  CapabilityKey,
  CapabilitySource,
  CapabilityTier,
  CompactResult,
  ConnectorCatalogRow,
  ConnectorInstanceRow,
  ConnectorToolRow,
  ContextSegment,
  ContextSegmentName,
  ContextUsage,
  KnowledgeBaseRow,
  KnowledgeDocRow,
  KnowledgeEvalCaseRequest,
  KnowledgeEvalCaseResult,
  KnowledgeEvalRequest,
  KnowledgeEvalResult,
  KnowledgeHit,
  KnowledgePreviewChunk,
  KnowledgePreviewResponse,
  KnowledgeRetrievalCapabilities,
  KnowledgeRetrievalCheck,
  KnowledgeSearchResult,
  KnowledgeVectorBackend,
  LoginResponse,
  Message,
  MessageBlock,
  MessageListResponse,
  OpenApiImportResult,
  Personality,
  PostTurnResponse,
  RunListResponse,
  RunRow,
  SessionUser,
  SkillUsageEntry,
  SlashCommand,
  SlashCommandList,
  StepListResponse,
  StepRow,
  SteerItem,
  TextAssistRequest,
  TextAssistResult,
  SubagentCatalog,
  SubagentCatalogCategory,
  SubagentCatalogEntry,
  SubagentRow,
  Thread,
  ThreadListResponse,
  ThreadSettings,
  TraceEvent,
} from "./openapi.gen";

export interface ModelRow {
  modelId: string;
  name: string;
  provider: string;
  configured: boolean;
}

export interface ModelListResponse {
  source: "env" | "registry" | "fake" | "none";
  defaultModel: string;
  items: ModelRow[];
}

export interface WorkspaceEntry {
  name: string;
  path: string;
  type: "dir" | "file";
  size: number;
  modified: number;
  children?: WorkspaceEntry[];
}

export interface WorkspaceTree {
  root: string;
  path: string;
  items: WorkspaceEntry[];
  truncated: boolean;
  total?: number;
  offset?: number;
  limit?: number;
  nextOffset?: number | null;
  hasMore?: boolean;
}

export interface WorkspaceUpload {
  name: string;
  path: string;
  size: number;
  contentType: string;
}

export interface WorkspaceFile {
  path: string;
  content: string;
  size: number;
}

export type WorkspaceDocSource =
  | "expert_config" | "user_profile" | "memory" | "unavailable";

export interface WorkspaceDoc {
  name: string;
  title: string;
  content: string;
  source: WorkspaceDocSource;
  authority: "agent" | "profile" | "memory" | "none";
  editPath?: string;
  editable: boolean;
}

export interface WorkspaceDocList {
  items: WorkspaceDoc[];
}

/** Debug trigger row (GET /triggers). */
export interface TriggerDebugRow {
  id: string;
  sourceId: string;
  kind: string;
  status: string;
  disposition?: string | null;
  dedupeKey: string;
  threadKey?: string;
  actorId?: string | null;
  receivedAt: number;
  payload?: Record<string, unknown>;
}

/** Debug channel message row (GET /channel-messages). */
export interface ChannelMessageDebugRow {
  id: string;
  channelId: string;
  direction: "inbound" | "outbound";
  externalId: string;
  threadId?: string | null;
  ticketId?: string | null;
  status: string;
  errorCode?: string | null;
  payload?: Record<string, unknown>;
  createdAt: number;
}

/** Live SSE frame from GET /threads/{id}/events (subset of the v1.0 envelope). */
export interface WireEvent {
  seq: number;
  type: string;
  ts: number;
  turnId?: string;
  payload?: Record<string, unknown>;
}

export interface AttentionItem {
  attentionId: string;
  kind: string;
  sourceType: string;
  sourceId: string;
  payload: Record<string, unknown>;
  status: string;
  /** Resolved outcome for history rows: approved / denied / expired / answered. */
  decision?: string | null;
  turnId: string;
  threadId?: string | null;
  ticketId: string | null;
  expiresAt: number;
  readAt?: number | null;
  snoozedUntil?: number | null;
  createdAt: number;
  resolvedAt?: number | null;
  /** True when the owning task/conversation is shared read-only. */
  readOnly?: boolean;
}

export interface AttentionListResponse {
  items: AttentionItem[];
}

export interface AnswerResponse {
  attentionId: string;
  status: string;
  decision: string;
}

export interface BatchAnswerResponse {
  items: AnswerResponse[];
  count: number;
}

export interface CronJobView {
  cronJobId: string;
  sourceId: string;
  sourceName: string | null;
  sourceStatus: string | null;
  name: string;
  schedule: string;
  timezone: string;
  text: string;
  enabled: boolean;
  createdBy?: string;
  visibility?: "owner" | "groups" | "all" | string;
  nextRunAt: number | null;
  lastRunAt: number | null;
  createdAt: number;
}

export interface CronRunRow {
  runId: string;
  status: string;
  scheduledAt: number;
  startedAt: number | null;
  endedAt: number | null;
  error: string | null;
  triggerId: string | null;
}

export interface ChannelRow {
  channelId: string;
  kind: string;
  displayName: string;
  status: string;
  appId: string | null;
  sourceId: string | null;
  approvers: string[];
  credentialsSet: {
    appSecret: boolean;
    verificationToken: boolean;
    encryptKey: boolean;
  };
  webhookPath: string;
  lastError: string | null;
  createdBy: string;
  visibility: "owner" | "groups" | "all";
  createdAt: number;
  updatedAt: number;
}

export interface ChannelAdapterCapability {
  kind: string;
  displayName: string;
  sourceKind: string;
  implemented: boolean;
  supportsEventVerification: boolean;
  supportsReplies: boolean;
  supportsCards: boolean;
  supportsCardUpdate: boolean;
  supportsTyping: boolean;
  credentialFields: string[];
  webhookPathTemplate: string;
  eventReplayWindowSeconds: number;
}

export interface ChannelListResponse {
  items: ChannelRow[];
  supported: string[];
  adapters?: ChannelAdapterCapability[];
}

export interface ChannelRoute {
  routeId: string;
  channelId: string;
  priority: number;
  matchType: "command" | "mention" | "keyword" | "sender" | "default";
  pattern: string;
  agentId: string;
  enabled: boolean;
  createdAt: number;
  updatedAt: number;
}

export interface ChannelRouteInput {
  priority?: number;
  matchType: "command" | "mention" | "keyword" | "sender" | "default";
  pattern?: string;
  agentId: string;
  enabled?: boolean;
}

export interface ChannelRouteDecision {
  agentId: string;
  routeId: string;
  matchType: string;
  source: "explicit" | "sticky" | "rule" | "binding" | "none";
  stale: boolean;
}

export interface SourceView {
  sourceId: string;
  kind: string;
  name: string;
  status: string;
  webhookUrl?: string;
  secret?: string;
  secretNote?: string;
  createdBy?: string;
  visibility?: "owner" | "groups" | "all" | string;
  createdAt?: number;
  callbackUrl?: string | null;
  assessment?: string;
  replyStyle?: string;
  allowActors?: string[];
  explicitPatterns?: string[];
  schedule?: CronJobView | null;
}

export interface SourceListResponse {
  items: SourceView[];
}

export interface CronJobListResponse {
  items: CronJobView[];
}

export interface WebhookAccepted {
  disposition: string;
  ticketId?: string;
  triggerId?: string;
  duplicate?: boolean;
}

export interface TicketRow {
  ticketId: string;
  title: string;
  state: string;
  bucket: string;
  strength: string;
  sourceId: string | null;
  createdAt: number;
  sourceName?: string | null;
  sourceKind?: string | null;
  actor?: { id: string; name: string } | null;
  executor?: string | null;
  policyVersion?: number;
  /** 0..100, from the latest assignment. */
  progress?: number;
  summary?: string;
  reportState?: string | null;
  costMicros?: number;
  ownerId?: string | null;
  assigneeId?: string | null;
  visibility?: string;
}

export interface TicketListResponse {
  items: TicketRow[];
}

export interface TicketCounts {
  attention: number;
  running: number;
  queued: number;
  done: number;
}

export interface TicketTimelineItem {
  id: string;
  at: string;
  kind: string;
  title: string;
  description?: string;
  actor: { id: string; name: string };
  tone: string;
  link?: Record<string, unknown>;
}

export interface TicketTimelineResponse {
  items: TicketTimelineItem[];
}

export interface TicketArtifact {
  artifactId: string;
  kind: string;
  ref: string;
  mime: string | null;
  size: number;
  createdAt: number;
}

export interface TicketDetail extends TicketRow {
  instruction: string;
  scope: string[];
  /** The mandate budget is returned as stored, i.e. snake_case keys. */
  budget: {
    maxTotalTokens?: number;
    maxCostMicros?: number;
    max_total_tokens?: number;
    max_cost_micros?: number;
  } | null;
  costMicros?: number;
  report: { state: string; summary: string; facts: Record<string, unknown> } | null;
  artifacts?: TicketArtifact[];
}

export interface UsageSummaryItem {
  bucket: string;
  group: string;
  key: string;
  model?: string | null;
  agentId?: string | null;
  day?: string | null;
  turns: number;
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  costMicros: number;
  currency: string;
}

export interface UsageSummaryResponse {
  window: string;
  groupBy: "model" | "agent" | "day";
  rangeDays: number | null;
  startTs: number;
  endTs: number;
  items: UsageSummaryItem[];
  byDay: UsageSummaryItem[];
  byAgent: UsageSummaryItem[];
  byModel: UsageSummaryItem[];
  totals: {
    turns: number;
    inputTokens: number;
    outputTokens: number;
    cachedTokens: number;
    costMicros: number;
  };
  totalCostMicros: number;
}

export interface AdminOverview {
  generatedAt: number;
  health: {
    activeSessions: number;
    queueDepth: number;
    runningTurns: number;
    openAttentions: number;
    runs24h: number;
    failedRuns24h: number;
    errorRate: number;
    p95LatencyMs: number | null;
  };
  tickets: { attention: number; running: number; queued: number; done: number };
  usage: { todayTokens: number; todayCostMicros: number };
  backup: {
    backupId: string;
    status: string;
    createdAt: number;
    sizeBytes: number;
  } | null;
  recentAudit: Array<{
    action: string;
    actorId: string | null;
    result: string;
    resourceType: string | null;
    resourceId: string | null;
    createdAt: number;
  }>;
  recentTickets: Array<{
    ticketId: string;
    title: string;
    bucket: string;
    createdAt: number;
  }>;
}

export interface ProviderModelCaps {
  max_input_tokens?: number;
  max_output_tokens?: number;
  supports_tools?: boolean;
  supports_vision?: boolean;
  supports_audio?: boolean;
  supports_json?: boolean;
  supports_reasoning?: boolean;
  allow_disable_reasoning?: boolean;
  reasoning_effort?: "auto" | "off" | "low" | "medium" | "high" | "max";
  reasoning_levels?: string[];
  reasoning_protocol?: string;
  reasoning_strength_type?: "effort" | "token";
  cache_style?: "none" | "openai" | "anthropic";
}

export interface ProviderModelRow {
  modelId: string;
  providerId: string;
  name: string;
  displayName: string | null;
  enabled: boolean;
  isDefault: boolean;
  caps: ProviderModelCaps;
}

export interface ProviderRow {
  providerId: string;
  name: string;
  kind: string;
  baseUrl: string;
  status: string;
  enabled: boolean;
  configured: boolean;
  note: string;
  defaultModel: string | null;
  models: ProviderModelRow[];
  updatedAt: number;
}

export interface ModelProbeResult extends ProviderModelRow {
  ok: boolean;
  detail: string;
}

export interface ProviderProbeResult {
  ok: boolean;
  detail: string;
  model: string | null;
}

export interface ProviderFetchModelsResult {
  ok: boolean;
  items: string[];
  detail: string;
}

export interface ProviderListResponse {
  env: {
    configured: boolean;
    modelName: string | null;
    baseUrl: string | null;
    note: string;
  };
  items: ProviderRow[];
}

export type ModelServiceFamily =
  | "embedding" | "generation" | "voice_stt" | "voice_tts"
  | "decision" | "search";

export interface ModelServiceRow {
  serviceId: string;
  family: ModelServiceFamily;
  providerKey: string;
  name: string;
  kind: string;
  description: string;
  embeddingStrategy?: "local-hash" | "remote" | string | null;
  semantic?: boolean;
  baseUrl: string;
  configured: boolean;
  hasKey: boolean;
  status: "available" | "configured" | "unconfigured" | "unsupported" | string;
  enabled: boolean;
  builtin: boolean;
  requiresKey: boolean;
  supported?: boolean;
  unsupportedReason?: string;
  isCustom: boolean;
  capabilities: string[];
  models: string[];
  modelItems?: Array<{
    modelId: string;
    name: string;
    displayName: string;
    enabled: boolean;
    capabilities: string[];
    note: string;
  }>;
  note: string;
  config: Record<string, unknown>;
  isDefault: boolean;
  updatedAt: number | null;
}

export interface ModelFamilySettings {
  family: ModelServiceFamily;
  enabled: boolean;
  defaultServiceId: string | null;
  config: Record<string, unknown>;
}

export interface ModelServicesResponse {
  family: ModelServiceFamily;
  items: ModelServiceRow[];
  settings: ModelFamilySettings;
}

export interface StorageSnapshot {
  db: { path: string; bytes: number };
  database?: {
    driver: string;
    configuredDriver?: string;
    restartRequired?: boolean;
    sqlitePath: string;
    configuredSqlitePath?: string;
    runtimePostgresUrlMasked?: string;
    postgresConfigured: boolean;
    postgresUrl: string;
    postgresUrlMasked: string;
  };
  data: { path: string; bytes: number; files: number };
  workspace: { path: string; bytes: number; files: number };
  backups: { path: string; bytes: number; files: number };
  backend: string;
  remoteBackends: Array<{ kind: string; label: string; status: string }>;
  note: string;
}

export type StorageBackendKind = "local" | "s3";
export type StorageBackendStatus = "active" | "error" | "disabled";

export interface StorageBackendConfig {
  rootDir?: string;
  endpoint?: string;
  region?: string;
  bucket?: string;
  prefix?: string;
  accessKeyId?: string;
  forcePathStyle?: boolean;
  lastProbeAt?: number;
  lastError?: string;
}

export interface StorageBackendMigration {
  from: string;
  to: string;
  copiedFiles: number;
  copiedBytes: number;
}

export interface StorageBackendRow {
  backendId: string;
  name: string;
  kind: StorageBackendKind;
  status: StorageBackendStatus;
  isDefault: boolean;
  config: StorageBackendConfig;
  rootHint: string;
  hasSecret: boolean;
  createdAt: number;
  updatedAt: number;
  migration?: StorageBackendMigration;
}

export interface StorageOptionRow {
  backendId: string;
  name: string;
  kind: StorageBackendKind;
  status: StorageBackendStatus;
  isDefault: boolean;
  rootHint: string;
}

export interface StorageProbeResult {
  ok: boolean;
  latencyMs: number;
  message: string;
  status?: StorageBackendStatus;
}

export interface StorageBackendCreate {
  name: string;
  kind: StorageBackendKind;
  config: StorageBackendConfig;
  secretAccessKey?: string;
  status?: StorageBackendStatus;
}

export interface StorageBackendUpdate extends Partial<StorageBackendCreate> {
  migrateData?: boolean;
}

export type StorageMigrationCategory =
  | "attachments"
  | "exports"
  | "plugins"
  | "workspace";
export type StorageMigrationDirection = "local_to_s3" | "s3_to_local";
export type StorageMigrationStatus =
  | "pending"
  | "running"
  | "done"
  | "failed"
  | "dead"
  | "cancelled";

export interface StorageMigrationProgress {
  category: StorageMigrationCategory;
  index: number;
  total: number;
  key: string;
  action: string;
  bytesDone: number;
  bytesTotal: number;
  percent: number;
}

export interface StorageMigrationCategorySummary {
  target: { backendId: string; bucket: string; prefix: string };
  copied: number;
  skipped: number;
  deleted: number;
  failed: number;
  bytesCopied: number;
  tombstones: string[];
  trashIds?: string[];
  verified: boolean;
  sourceFiles: number | null;
  targetFiles: number | null;
  missing: string[];
  extra: string[];
  changed: string[];
}

export interface StorageMigrationSummary {
  direction: StorageMigrationDirection;
  delete: boolean;
  dryRun: boolean;
  ok: boolean;
  categories: Partial<
    Record<StorageMigrationCategory, StorageMigrationCategorySummary>
  >;
}

export interface StorageMigrationJob {
  jobId: string;
  queue: string;
  status: StorageMigrationStatus;
  phase: string;
  direction: StorageMigrationDirection;
  categories: StorageMigrationCategory[];
  delete: boolean;
  dryRun: boolean;
  progress: StorageMigrationProgress | null;
  summary: StorageMigrationSummary | null;
  error: string | null;
  errorCode: string | null;
  attempts: number;
  createdAt: number;
  updatedAt: number;
  finishedAt: number | null;
}

export interface StorageMigrationStart {
  direction: StorageMigrationDirection;
  categories?: StorageMigrationCategory[];
  delete?: boolean;
  dryRun?: boolean;
}

export type MigrationRunStatus =
  | "queued"
  | "running"
  | "done"
  | "failed"
  | "cancelled";
export type MigrationStepStatus =
  | "pending"
  | "running"
  | "done"
  | "failed"
  | "skipped"
  | "cancelled";

export interface MigrationRunOptions {
  kind?: "sqlite_to_pg" | "pg_to_sqlite";
  sourceSqlitePath: string;
  targetDatabaseUrlMasked: string;
  sourceDatabaseUrlMasked?: string;
  targetSqlitePath?: string;
  fileDirection: StorageMigrationDirection;
  categories: StorageMigrationCategory[];
  delete: boolean;
  applySwitch: boolean;
  configPath: string;
  tables: string[] | null;
}

export interface MigrationStep {
  stepKey: string;
  seq: number;
  title: string;
  status: MigrationStepStatus;
  progress: number;
  message: string;
  detail: Record<string, unknown>;
  startedAt: number | null;
  finishedAt: number | null;
  updatedAt: number;
}

export interface MigrationRun {
  runId: string;
  jobId: string;
  tenantId: string;
  kind: string;
  status: MigrationRunStatus;
  currentStep: string;
  options: MigrationRunOptions;
  summary: Record<string, unknown>;
  error: string | null;
  createdAt: number;
  updatedAt: number;
  startedAt: number | null;
  finishedAt: number | null;
  steps: MigrationStep[];
}

export interface MigrationRunStart {
  targetDatabaseUrl?: string;
  applySwitch?: boolean;
  fileDirection?: StorageMigrationDirection;
  categories?: StorageMigrationCategory[];
  delete?: boolean;
  configPath?: string;
  tables?: string[];
}

export interface MigrationRollbackStart {
  sourceDatabaseUrl?: string;
  targetSqlitePath?: string;
  applySwitch?: boolean;
  categories?: StorageMigrationCategory[];
  delete?: boolean;
  configPath?: string;
  tables?: string[];
}

export interface StorageTrashRow {
  id: number;
  trashId: string;
  tenantId: string;
  category: StorageMigrationCategory;
  key: string;
  trashKey: string;
  storeKind: "local" | "s3";
  backendId: string;
  size: number;
  sha256: string | null;
  reason: string;
  createdAt: number;
  restoredAt: number | null;
  purgedAt: number | null;
}

export interface SecurityRule {
  rid: string;
  priority: number;
  when: Record<string, unknown>;
  effect: "allow" | "ask" | "deny";
}

export interface SecurityToolRow {
  toolKey: string;
  description?: string;
  risk: string;
  sideEffects: boolean;
  scopes: string[];
  enabledGlobal: boolean;
  requiredScope: string | null;
}

export interface SecurityCommandRule {
  id: string;
  tools: string[];
  params: string[];
  category: string;
  severity: "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
  patterns: string[];
  description: string;
  remediation: string;
}

export interface SecuritySettingsPayload {
  toolApproval: {
    enabled: boolean;
    tools: string[];
  };
  fileAccess: {
    enabled: boolean;
    sensitivePaths: string[];
  };
  sensitiveInfo: {
    enabled: boolean;
    mode: "mask" | "remove" | "block" | "hash";
  };
  commandGuard: {
    enabled: boolean;
    mode: "warn" | "ask" | "block";
    rulesYaml: string;
  };
  skillScan: {
    mode: "warn" | "block";
  };
}

export interface SecuritySnapshot {
  policy: {
    version: number | null;
    source: string;
    rules: SecurityRule[];
    history: Array<{
      version: number;
      status: string;
      createdBy: string | null;
      createdAt: number;
      activatedAt: number | null;
    }>;
  };
  tools: SecurityToolRow[];
  security: {
    toolApproval: {
      enabled: boolean;
      tools: string[];
      recommendedTools: string[];
    };
    fileAccess: {
      enabled: boolean;
      sensitivePaths: string[];
    };
    sensitiveInfo: {
      enabled: boolean;
      mode: "mask" | "remove" | "block" | "hash";
    };
    commandGuard: {
      enabled: boolean;
      mode: "warn" | "ask" | "block";
      rulesYaml: string;
      rules: SecurityCommandRule[];
      ruleCount: number;
    };
    skillScan: {
      mode: "warn" | "block";
      supported?: boolean;
      effective?: boolean;
      reason?: string;
      note?: string;
    };
    defaults: {
      sensitivePaths: string[];
      commandRulesYaml: string;
    };
  };
  posture: {
    workspaceDir: string;
    workspaceJail: boolean;
    fileWriteApproval: string;
    auditRetentionDays: number;
    pluginSignature: string;
    mfa: string;
    mfaEnrolledUsers?: number;
    mfaTotalUsers?: number;
    commandGuard: string;
    sensitiveInfoScan: string;
    skillScan: string;
  };
}

export interface BackupAutoSettings {
  autoEnabled: boolean;
  intervalHours: number;
  retentionCount: number;
  includes: Record<string, boolean>;
}

export interface AdminUserRow {
  id: string;
  userId: string;
  username: string;
  displayName: string;
  email: string | null;
  tenantId: string;
  status: string;
  isOwner: boolean;
  roles: string[];
  role: string;
  avatarEmoji: string | null;
  avatarDataUrl: string | null;
  permissionsOverride: string[] | null;
  maxAgents: number | null;
  defaultAgentId: string | null;
  hasPassword: boolean;
  mfaEnabled: boolean;
  agentCount: number;
  loginFailedAttempts: number;
  loginLockedUntil: number | null;
  createdAt: number;
  lastLoginAt: number | null;
}

export interface AdminUserListResponse {
  items: AdminUserRow[];
}

export interface UserBatchFailure {
  id: string;
  code: string;
  message: string;
}

export interface UserBatchResult {
  ok: number;
  failed: UserBatchFailure[];
}

export interface UserImportRow {
  line: number;
  username: string;
  displayName?: string;
  role?: string;
  email?: string;
  verdict: "create" | "skip" | "fail";
  reason?: string;
  userId?: string;
  temporaryPassword?: string;
}

export interface UserImportResult {
  dryRun: boolean;
  total: number;
  created: number;
  skipped: number;
  failed: UserBatchFailure[];
  rows: UserImportRow[];
}

export interface InviteRow {
  id: string;
  inviteId: string;
  email: string;
  role: string;
  status: string;
  expiresAt: number;
  createdAt: number;
  token?: string;
}

export interface InviteListResponse {
  items: InviteRow[];
}

export interface RoleRow {
  id: string;
  name: string;
  description: string | null;
  builtin: boolean;
  permissions: string[];
  userCount: number;
  maxAgents: number | null;
  monthlyTokenLimit: number | null;
  allowedBackendTypes: string[];
  storageRoots: string[];
}

export interface RoleListResponse {
  items: RoleRow[];
  /** Permission points a custom role may grant. */
  catalog: string[];
}

export interface GroupRow {
  id: string;
  groupId: string;
  name: string;
  description: string | null;
  memberCount: number;
  memberIds: string[];
  createdAt: number;
  updatedAt: number;
}

export interface GroupMemberRow {
  userId: string;
  username: string;
  displayName: string;
  email: string | null;
  status: string;
}

export interface GroupListResponse {
  items: GroupRow[];
}

export interface SourceActorRow {
  id: string;
  actorId: string;
  sourceKind: string;
  externalId: string;
  displayName: string | null;
  kind: "human" | "bot" | "system" | string;
  linkedUserId: string | null;
  linkedUsername?: string | null;
  linkedDisplayName?: string | null;
  status: "active" | "merged" | "deleted" | string;
  metadata?: Record<string, unknown>;
  createdAt: number;
  updatedAt: number;
}

export interface SourceActorListResponse {
  items: SourceActorRow[];
}

export interface GroupOptionRow {
  groupId: string;
  name: string;
}

export interface PrincipalUserRow {
  userId: string;
  username: string;
  displayName: string;
}

export interface PrincipalOptionsResponse {
  users: PrincipalUserRow[];
  groups: GroupOptionRow[];
}

export interface ResourceGrantRow {
  grantId: string;
  principalType: "user" | "group";
  principalId: string;
  principalName: string;
  permission: "view";
  expiresAt?: number | null;
  expired?: boolean;
  grantedBy?: string;
  createdAt: number;
  groupId?: string;
  groupName?: string;
}

export interface ResourceGrantListResponse {
  visibility: "owner" | "groups" | "all";
  items: ResourceGrantRow[];
}

export type GrantReasonKind =
  | "owner" | "all" | "user_grant" | "group_grant" | "assignee";

export interface GrantReason {
  kind: GrantReasonKind;
  grantId?: string;
  principalId?: string;
  groupId?: string;
  groupName?: string;
  expiresAt?: number | null;
}

export interface GrantAccessUser {
  userId: string;
  username: string;
  displayName: string;
  access: "owner" | "write" | "read";
  reasons: GrantReason[];
}

export interface GrantAccessResponse {
  resourceType: string;
  resourceKey: string;
  ownerId: string | null;
  ownerName: string | null;
  visibility: "owner" | "groups" | "all";
  items: ResourceGrantRow[];
  users: GrantAccessUser[];
}

export interface GroupGrantSummaryItem {
  grantId: string;
  resourceType: string;
  resourceKey: string;
  permission: "view";
  expiresAt: number | null;
  expired: boolean;
  grantedBy: string;
  grantedByName: string;
  createdAt: number;
}

export interface GroupAccessSummaryRow {
  groupId: string;
  name: string;
  description: string | null;
  memberCount: number;
  members: Array<{ userId: string; username: string; displayName: string }>;
  grantCount: number;
  activeGrantCount: number;
  resourceTypes: string[];
  grants: GroupGrantSummaryItem[];
}

export interface GroupAccessSummaryResponse {
  items: GroupAccessSummaryRow[];
}

export interface NotificationRow {
  id: string;
  notificationId: string;
  kind: "task" | "cloud" | "export" | "system";
  title: string;
  body: string | null;
  link: string | null;
  readAt: number | null;
  createdAt: number;
}

export interface NotificationListResponse {
  items: NotificationRow[];
  unreadCount: number;
  nextCursor: string | null;
}


export interface TeamMemberRow {
  agentId: string;
  name: string;
  role: "lead" | "member";
  status: "draft" | "published" | "disabled";
  version: number;
}

/** v1.1 orchestration: persisted team roster + supervisor/plan metadata. */
export type TeamMode = "parallel_fanout" | "supervisor";
export type TeamPlanner = "none" | "caller" | "lead" | "fallback";

export interface TeamExecutionMeta {
  mode: TeamMode;
  planner: TeamPlanner;
  summaryMode: string;
  negotiation: boolean;
}

export interface TeamTaskPlan {
  id: string;
  memberAgentId: string;
  task: string;
  dependsOn: string[];
  priority: number;
}

export interface TeamPlan {
  tasks: TeamTaskPlan[];
  summary?: string;
}

export interface TeamBudget {
  maxTasks: number;
  maxPlanningRounds: number;
  maxPlannerTokens: number;
  planningTimeoutSeconds: number;
  maxTotalSeconds: number;
  maxSynthesisTokens: number;
  synthesisTimeoutSeconds: number;
}

export interface TeamRunRow {
  id: string;
  runId: string;
  teamId: string;
  roomThreadId: string;
  task: string;
  mode: TeamMode;
  planner: TeamPlanner;
  state: string;
  plan: TeamPlan;
  budget: Partial<TeamBudget>;
  usage: Record<string, unknown>;
  fallbackReason: string;
  createdBy: string;
  createdAt: number;
  updatedAt: number;
  endedAt: number | null;
}

export interface TeamDelegationRow {
  id: string;
  delegationId: string;
  teamId: string;
  parentRunId: string;
  memberAgentId: string;
  speaker: string;
  childThreadId: string | null;
  state: "pending" | "running" | "ended" | "dead" | string;
  taskId: string;
  task: string;
  dependsOn: string[];
  priority: number;
  summary?: string | null;
  result?: Record<string, unknown> | null;
  reason?: string | null;
  artifacts?: Array<Record<string, unknown>>;
  roomThreadId?: string | null;
  attempts: number;
}

export interface TeamRow extends TeamExecutionMeta {
  id: string;
  teamId: string;
  name: string;
  description: string | null;
  routing?: Record<string, unknown>;
  memberCount: number;
  members: TeamMemberRow[];
  createdBy: string;
  createdAt: number;
  updatedAt: number;
  version: number;
  latestRun?: TeamRunRow | null;
  latestDelegations?: TeamDelegationRow[];
}

export interface TeamListResponse {
  items: TeamRow[];
}

export interface TeamRunResult extends TeamExecutionMeta {
  runId: string;
  parentRunId: string;
  roomThreadId: string;
  task: string;
  plan: TeamPlan;
  budget: Partial<TeamBudget>;
  usage: Record<string, unknown>;
  fallbackReason: string;
  delegations: TeamDelegationRow[];
}

export interface ToolRow {
  toolKey: string;
  source: string;
  version: string;
  description: string;
  risk: "low" | "medium" | "high" | "critical";
  sideEffects: boolean;
  idempotent: boolean;
  scopes: string[];
  enabledGlobal: boolean;
  inputSchema: Record<string, unknown>;
}

export interface AgentToolBinding {
  toolKey: string;
  enabled: boolean;
  config?: Record<string, unknown>;
}

export interface PluginRow {
  pluginId: string;
  name: string;
  description?: string;
  category?: string;
  icon?: string;
  color?: string;
  source?: "market" | "zip" | "manual" | string;
  packagePath?: string;
  ui?: string;
  version: string;
  apiVersion: string;
  status: "registered" | "ready" | "enabled" | "disabled" | "failed";
  permissions: string[];
  requiresNetwork?: boolean;
  tools: string[];
  toolDetails?: Array<{
    toolKey: string;
    name: string;
    description: string;
  }>;
  toolCount?: number;
  runtimeKind?: "none" | "mcp";
  runtimeTransport?: string;
  runtimeEnvVars?: string[];
  runtimeReady?: boolean;
  discoveredAt?: number | null;
  lastError?: string | null;
  signed: boolean;
  signatureAlgorithm?: "ed25519" | "legacy" | "none" | string;
  signer?: string;
  signatureVerified?: boolean;
  trustState?: "verified" | "untrusted" | "unsigned" | string;
  runtimeTimeoutSeconds?: number | null;
  sandboxMode?: string;
  sandboxRequestedMode?: string;
  sandboxBlockedReason?: string;
  isolationLevel?: string;
  osSandboxed?: boolean;
  revoked?: boolean;
  revokedAt?: number | null;
  revocationReason?: string;
  revocationVersion?: string;
  permissionSummary?: Record<string, unknown>;
  networkAllowlist?: string[];
  dependencies?: Record<string, string>;
  installedAt: number;
}

export interface PluginMarketItem {
  id: string;
  pluginId: string;
  name: string;
  description: string;
  category: string;
  icon: string;
  color: string;
  version: string;
  latestVersion: string;
  permissions: string[];
  requiresNetwork: boolean;
  tools: string[];
  toolCount: number;
  installed: boolean;
  installedVersion: string | null;
  installedStatus: PluginRow["status"] | null;
  updateAvailable: boolean;
}

export interface PluginMarketResponse {
  items: PluginMarketItem[];
  categories: string[];
}

export interface ApiKeyRow {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  lastUsedAt: number | null;
  expiresAt: number | null;
  revokedAt: number | null;
  createdAt: number;
}

export interface AdminSettings {
  environment: string;
  version: string;
  modelName: string | null;
  modelConfigured: boolean;
  modelSource: "env" | "registry" | "fake" | "none";
  dataDir: string | null;
  workspaceDir: string | null;
  publicBaseUrl: string | null;
  auditRetentionDays: number | null;
  dailyCostBudgetMicros: number | null;
  readOnly: boolean;
  deployment?: {
    databaseDriver: string;
    databaseTarget: string;
    keyId: string;
    keyVersion: number;
    configFingerprint: string;
    configPath: string;
    configExists: boolean;
  } | null;
  retrieval?: {
    memory?: {
      mode?: string | null;
      label?: string | null;
      description?: string | null;
      scoring?: string | null;
      rerank?: Record<string, unknown> | null;
    } | null;
    knowledge?: {
      defaultMode?: string | null;
      modes?: string[] | null;
      embeddingConfigured?: boolean | null;
      embeddingStrategy?: string | null;
      embeddingSemantic?: boolean | null;
      vectorBackend?: {
        engine?: string;
        available?: boolean;
        version?: string | null;
        detail?: string | null;
      } | null;
      rerank?: Record<string, unknown> | null;
      ocr?: Record<string, unknown> | null;
    } | null;
  } | null;
  memoryQuality?: {
    total?: number;
    active?: number;
    conflictCount?: number;
    conflictRate?: number;
    staleCount?: number;
    staleRate?: number;
    pollutionCount?: number;
    pollutionRate?: number;
    probe?: { total: number; hits: number; hitRate: number } | null;
    probeVersion?: string;
  } | null;
}

export interface AppEnvVarRow {
  name: string;
  value: string;
  secret: boolean;
  hasValue: boolean;
  preview: string;
  createdAt: number;
  updatedAt: number;
}

export interface AppObservabilitySettings {
  enabled: boolean;
  baseUrl: string;
  publicKey: string;
  hasSecretKey: boolean;
  supported?: boolean;
  effective?: boolean;
  traceExport?: boolean;
  connectionTestAvailable?: boolean;
  reason?: string;
  note?: string;
}

export interface AppCaptchaSettings {
  provider: string;
  supported?: boolean;
  effective?: boolean;
  reason?: string;
  note?: string;
}

export interface AppPasskeySettings {
  loginEnabled: boolean;
  rpId: string;
  rpName: string;
  origins: string[];
  supported?: boolean;
  effective?: boolean;
  reason?: string;
  note?: string;
}

export interface AppConfigFile {
  bind_host: string;
  port: number;
  log_level: string;
  max_upload_mb: number;
  cors_origins: string[];
  access_token_ttl_seconds: number;
  session_ttl_seconds: number;
  approval_ttl_seconds: number;
  audit_retention_days: number;
  daily_cost_budget_micros: number;
  login_max_attempts: number;
  login_lockout_seconds: number;
  enable_dashboard: boolean;
  enable_api_docs: boolean;
  database: {
    driver: string;
    sqlite_path: string;
    url: string;
    urlConfigured?: boolean;
    urlMasked?: string;
  };
  tls: {
    enabled: boolean;
    acme_staging: boolean;
    mode: string;
    http_port: number;
    cert_file: string;
    key_file: string;
    issued_at: string;
    expires_at: string;
    domains: string[];
  };
}

export interface AppConfigSnapshot {
  readOnly: boolean;
  source: string;
  path: string;
  exists: boolean;
  raw: AppConfigFile;
  deployment: {
    env: string;
    dataDir: string;
    workspaceDir: string;
    publicBaseUrl: string;
    embeddedWorker: boolean;
    capabilityShadowEnabled: boolean;
    capabilitySnapshotRead: boolean;
    skillPromptMode?: string;
    skillMarketMode: string;
    databasePath: string;
  };
}

export interface AppUpdateInfo {
  currentVersion: string;
  latestVersion: string;
  updateAvailable: boolean;
  channel: string;
  supported?: boolean;
  reason?: string;
  mode?: string;
  checked?: boolean;
  autoCheck?: boolean;
  checkedAt?: number | null;
  note: string;
}

export interface AppHttpsSettings {
  supported: boolean;
  localCheckSupported?: boolean;
  reason?: string;
  note?: string;
}

export interface AdminAppSnapshot {
  envVars: AppEnvVarRow[];
  observability: AppObservabilitySettings;
  captcha: AppCaptchaSettings;
  passkeys: AppPasskeySettings;
  https?: AppHttpsSettings;
  config: AppConfigSnapshot;
  update: AppUpdateInfo;
}

export interface HttpsCheckStep {
  id: string;
  label: string;
  status: "ok" | "warn" | "pending";
  detail: string;
}

export interface HttpsCheckResult {
  ok: boolean;
  supported?: boolean;
  localCheckSupported?: boolean;
  reason?: string;
  mode?: string;
  acmeIntegrated?: boolean;
  certificateIssued?: boolean;
  stagingRequested?: boolean;
  steps: HttpsCheckStep[];
  message: string;
}

export interface ObservabilityTestResult {
  ok: boolean;
  message: string;
  latencyMs: number;
}

export interface QuotaRow {
  quotaId: string;
  scope: "tenant" | "user" | "model" | "user_agent";
  scopeId: string;
  subjectId?: string;
  metric: "tokens" | "cost" | "requests";
  limit: number;
  window: "day" | "month" | "absolute";
}

export interface QuotaUsage {
  limit: number;
  used: number;
  window: "day" | "month" | "absolute";
}

export interface QuotaMatrixRow {
  userId: string;
  username: string | null;
  displayName: string | null;
  agentId: string;
  agentName: string | null;
  lastUsedAt: number | null;
  limits: Partial<Record<"requests" | "tokens" | "cost", QuotaUsage>>;
}

export interface QuotaMatrix {
  items: QuotaMatrixRow[];
  total: number;
}

export interface QuotaExplainLayer {
  scope: "tenant" | "user" | "model" | "user_agent";
  scopeId: string;
  subjectId?: string;
  metric: "tokens" | "cost" | "requests";
  window: "day" | "month" | "absolute";
  limit: number;
  used: number;
  denied: boolean;
  violated: boolean;
  retryAt?: number;
}

export interface QuotaExplain {
  userId: string;
  agentId: string;
  allowed: boolean;
  code?: string;
  retryAt?: number;
  layers: QuotaExplainLayer[];
}

export interface AuditRow {
  auditId: string;
  createdAt: number;
  actorId: string | null;
  actorName?: string | null;
  action: string;
  resourceType: string | null;
  resourceId: string | null;
  result: string;
  ticketId: string | null;
  detail: Record<string, unknown>;
  ip: string | null;
  traceId: string | null;
}

export interface BackupRow {
  backupId: string;
  kind: string;
  manifest?: { includes?: Record<string, boolean>; [key: string]: unknown };
  checksum: string;
  sizeBytes: number;
  auto: boolean;
  status: string;
  createdAt: number;
  restoredAt: number | null;
}

export interface DataJobRow {
  jobId: string;
  kind: "export" | "delete";
  status: string;
  progress: number;
  storageRef: string | null;
  error: string | null;
  createdAt: number;
  finishedAt: number | null;
}


export type MemoryKind = "fact" | "preference" | "episode" | "profile" | "skill";
export type MemoryStatus = "active" | "retired" | "pending_review";

export interface MemoryAtom {
  id: string;
  kind: MemoryKind;
  text: string;
  confidence: number;
  status: MemoryStatus;
  source: string;
  validFrom?: string | null;
  validTo?: string | null;
  supersedes?: string | null;
  evidence: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
}

export interface MemoryAtomListResponse {
  items: MemoryAtom[];
  nextCursor?: string | null;
}

/** Rebuildable topic cluster over active atoms (memory tree). */
export interface MemoryTopic {
  topicId: string;
  title: string;
  summary: string;
  kind: MemoryKind;
  atomCount: number;
  confidence: number;
  builtAt: string;
  atoms: MemoryAtom[];
}

export interface MemoryTopicListResponse {
  items: MemoryTopic[];
}

export interface MemoryRetrievalWeights {
  lexical: number;
  vector: number;
  recency: number;
  confidence: number;
}

export interface MemoryExplanation {
  mode: "keyword" | "hybrid" | string;
  weights: MemoryRetrievalWeights;
  components: {
    lexical: {
      score: number;
      overlap?: number;
      bm25?: number;
      kindMatch?: boolean;
      weight?: number;
    };
    vector: {
      score: number;
      raw?: number | null;
      weight?: number;
      available?: boolean;
      model?: string | null;
      error?: string | null;
    };
    recency: {
      score: number;
      ageDays?: number;
      weight?: number;
    };
    confidence: {
      score: number;
      weight?: number;
    };
  };
  total: number;
}

export interface MemoryHit {
  atom: MemoryAtom;
  score: number;
  retrievalMode?: "keyword" | "hybrid" | string;
  explanation?: MemoryExplanation;
  source?: string;
  evidence?: Record<string, unknown>;
}

export interface MemoryRetrievalInfo {
  mode: "keyword" | "hybrid" | string;
  label: string;
  semantic: boolean;
  vector: boolean;
  bm25?: boolean;
  hybrid?: boolean;
  description: string;
  scoring: string;
  weights?: MemoryRetrievalWeights;
  embedding?: {
    provider?: string;
    serviceId?: string;
    model?: string;
    strategy?: string;
    semantic?: boolean;
  };
  fallbackReason?: string;
}

export interface MemorySearchResult {
  query: string;
  retrieval?: MemoryRetrievalInfo;
  items: MemoryHit[];
}

export interface MemoryExtractionJob {
  jobId: string;
  ownerId: string;
  threadId: string;
  model: string;
  status: "failed" | "running" | "done" | string;
  attempts: number;
  errorCode?: string | null;
  error?: string | null;
  rawEventIds: string[];
  createdAt: number;
  updatedAt: number;
}

export interface MemoryExtractionJobStats {
  failed: number;
  running: number;
  done: number;
  total: number;
}

export interface MemoryExtractionJobListResponse {
  items: MemoryExtractionJob[];
  stats: MemoryExtractionJobStats;
}

export interface MemorySummary {
  total: number;
  active: number;
  pending: number;
  retired: number;
  byKind: Record<string, number>;
  activeByKind: Record<string, number>;
  growth: Array<{ date: string; count: number }>;
  newLast7Days: number;
  recent: MemoryAtom[];
  retrieval?: MemoryRetrievalInfo;
}

export interface MemoryEvent {
  eventId: string;
  atomId: string;
  kind: string;
  atomKind: string;
  text: string;
  agentId?: string | null;
  payload: Record<string, unknown>;
  createdAt: string;
}

export interface EmotionEntry {
  entryId: string;
  mood: string;
  note: string;
  agentId?: string | null;
  createdAt: string;
}

export interface MemorySettings {
  enabled: boolean;
  captureMode: "turn_end" | "idle" | "interval";
  idleMinutes: number;
  intervalMinutes: number;
  extractorModel: string;
  lastRunAt?: string | null;
}

export interface MemoryPauseState {
  paused: boolean;
  until?: string | null;
  updatedAt: string;
}

export interface LabelEntry {
  key: string;
  label: string;
  icon?: string;
}

export interface LabelMap {
  locale: string;
  entries: LabelEntry[];
}

export interface ProactiveSettings {
  enabled: boolean;
  scheduleEnabled: boolean;
  dailyTime: string;
  idleHours: number;
  emotionTrigger: boolean;
  conversationTrigger: boolean;
  cooldownHours: number;
  modelEnabled: boolean;
  lastRunAt?: string | null;
}

export interface ProactiveEvent {
  eventId: string;
  trigger: "schedule" | "idle" | "emotion" | "conversation" | "manual";
  status: "sent" | "failed";
  threadId: string | null;
  messageId: string | null;
  message: string;
  reason: string | null;
  generationSource: "template" | "model" | "model_filtered";
  generationModel?: string | null;
  createdAt: string;
}

export interface MemoryExport {
  format: "jsonl" | "json";
  items: MemoryAtom[];
}


export interface SkillPack {
  packId: string;
  name: string;
  description: string;
  shared: boolean;
  ownerId?: string;
  ownerName: string;
  skillCount: number;
  source?: "manual" | "market" | "import" | "expert" | "expert-install";
  createdAt: number;
  updatedAt: number;
}

export interface SkillPackList {
  items: SkillPack[];
}

export interface SkillMarketEntry {
  entryId: string;
  name: string;
  description: string;
  emoji: string;
  author: string;
  version: string;
  tags: string[];
  featured: boolean;
  trending: boolean;
  downloads: number;
  statsSource: "none" | "hub";
  publishedAt: string;
  skills: string[];
  skillCount: number;
  source?: "local" | "hub";
}

export interface SkillMarketList {
  items: SkillMarketEntry[];
  statsSource: "none" | "hub";
}

export interface ExpertMarketEntry {
  slug: string;
  name: string;
  description: string;
  scene: string;
  emoji: string;
  skillSlugs: string[];
  skillCount: number;
  content?: string;
}

export interface ExpertMarketList {
  items: ExpertMarketEntry[];
}

export interface ExpertInstallResult {
  agentId: string;
  packId: string;
  name: string;
}

export interface SkillDisplayLocale {
  name: string;
  description: string;
}

export interface SkillDisplay {
  zh?: SkillDisplayLocale;
  en?: SkillDisplayLocale;
}

export interface SkillDependencyIssue {
  dependency: string;
  kind: "skill" | "tool" | "unknown";
  target: string;
  reason:
    | "not_found" | "disabled" | "not_bound" | "not_enabled"
    | "cycle" | "invalid" | "unsupported";
}

export interface SkillDependencyStatus {
  ok: boolean;
  missingDependencies: string[];
  issues: SkillDependencyIssue[];
}

export interface SkillUsageList {
  skillId: string;
  total: number;
  lastUsedAt?: number | null;
  items: SkillUsageEntry[];
}

export interface Skill {
  skillId: string;
  packId: string;
  packName: string;
  name: string;
  description: string;
  emoji: string;
  display?: SkillDisplay;
  metadata?: Record<string, string>;
  version?: string;
  dependencies?: string[];
  allowedTools?: string[];
  whenToUse?: string;
  dependencyStatus?: SkillDependencyStatus;
  updatedAt: number;
  path: string;
  builtin?: boolean;
  source?: "builtin" | "market" | "import" | "manual";
  enabled?: boolean;
  content?: string;
}

export interface SkillList {
  items: Skill[];
}

export interface AgentSkillBindingItem {
  skillId: string;
  enabled: boolean;
}
