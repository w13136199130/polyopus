/** Admin users/invites data hooks (V1-04). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  adminApp,
  adminModels,
  adminSecurity,
  modelServices,
  adminStorage,
  groups,
  invites,
  sourceActors,
  roles,
  storageApi,
  users,
} from "@/lib/api/endpoints";
import type {
  AppConfigFile,
  ModelServicesResponse,
  ProviderListResponse,
  SecurityRule,
  StorageBackendCreate,
  StorageBackendUpdate,
} from "@/lib/api/wire";

export const adminKeys = {
  users: ["admin-users"] as const,
  roles: ["admin-roles"] as const,
  groups: ["admin-groups"] as const,
  sourceActors: ["admin-source-actors"] as const,
  invites: ["admin-invites"] as const,
};

export function useAdminUsers() {
  return useQuery({
    queryKey: adminKeys.users,
    queryFn: users.list,
    refetchInterval: 30_000,
  });
}

export function useRoles(enabled = true) {
  return useQuery({ queryKey: adminKeys.roles, queryFn: roles.list, enabled });
}

export function useGroups(enabled = true) {
  return useQuery({ queryKey: adminKeys.groups, queryFn: groups.list, enabled });
}

export function useCreateGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: groups.create,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.groups }),
  });
}

export function useUpdateGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ groupId, ...body }: {
      groupId: string;
      name?: string;
      description?: string;
      userIds?: string[];
    }) => groups.update(groupId, body),
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.groups }),
  });
}

export function useDeleteGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: groups.remove,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.groups }),
  });
}

export function useSourceActors() {
  return useQuery({
    queryKey: adminKeys.sourceActors,
    queryFn: () => sourceActors.list(),
  });
}

export function useCreateSourceActor() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: sourceActors.create,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.sourceActors }),
  });
}

export function useUpdateSourceActor() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ actorId, ...body }: {
      actorId: string;
      displayName?: string | null;
      linkedUserId?: string | null;
      kind?: "human" | "bot" | "system";
      status?: "active" | "merged" | "deleted";
      metadata?: Record<string, unknown>;
    }) => sourceActors.update(actorId, body),
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.sourceActors }),
  });
}

export function useDeleteSourceActor() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: sourceActors.remove,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.sourceActors }),
  });
}

export function useInvites(enabled = true) {
  return useQuery({
    queryKey: adminKeys.invites,
    queryFn: invites.list,
    refetchInterval: enabled ? 5_000 : false,
    enabled,
  });
}

function useInvalidate() {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: adminKeys.users });
    void client.invalidateQueries({ queryKey: adminKeys.invites });
  };
}

export function useCreateUser() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: users.create, onSuccess: invalidate });
}

export function useUpdateUser() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: (input: {
      userId: string; displayName?: string; email?: string; avatar?: string;
      roles?: string[]; status?: string; permissions?: string[];
      maxAgents?: number; defaultAgentId?: string;
    }) => users.update(input.userId, {
      displayName: input.displayName,
      email: input.email,
      avatar: input.avatar,
      roles: input.roles,
      status: input.status,
      permissions: input.permissions,
      maxAgents: input.maxAgents,
      defaultAgentId: input.defaultAgentId,
    }),
    onSuccess: invalidate,
  });
}

export function useResetUserPassword() {
  return useMutation({ mutationFn: users.resetPassword });
}

export function useUnlockUserLogin() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: users.unlockLogin, onSuccess: invalidate });
}

export function useBatchUsers() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: users.batch, onSuccess: invalidate });
}

export function useImportUsers() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: users.importCsv,
    onSuccess: (_data, variables) => {
      if (!variables.dryRun) invalidate();
    },
  });
}

export function useCreateRole() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: roles.create,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.roles }),
  });
}

export function useUpdateRole() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ roleId, ...body }: {
      roleId: string; name?: string; description?: string; permissions?: string[];
      maxAgents?: number | null; monthlyTokenLimit?: number | null;
      allowedBackendTypes?: string[]; storageRoots?: string[];
    }) => roles.update(roleId, body),
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.roles }),
  });
}

export function useDeleteRole() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: roles.remove,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminKeys.roles }),
  });
}

export function useDeleteUser() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: users.remove, onSuccess: invalidate });
}

export function useCreateInvite() {
  const invalidate = useInvalidate();
  return useMutation({ mutationFn: invites.create, onSuccess: invalidate });
}

export function useRevokeInvite() {
  const invalidate = useInvalidate();
  return useMutation({
    mutationFn: invites.remove, onSuccess: invalidate,
  });
}

/** P2-7 admin console: quotas, audit, backup, data jobs. */

import { adminOps } from "@/lib/api/endpoints";
import type { AuditRow, BackupRow, DataJobRow, QuotaRow } from "@/lib/api/wire";

export const adminOpsKeys = {
  quotas: ["admin-quotas"] as const,
  quotaMatrix: (q: string) => ["admin-quota-matrix", q] as const,
  audit: (filter: string) => ["admin-audit", filter] as const,
  backups: ["admin-backups"] as const,
  dataJobs: ["admin-data-jobs"] as const,
};

export function useQuotas(enabled = true) {
  return useQuery({
    queryKey: adminOpsKeys.quotas,
    queryFn: adminOps.quotas,
    enabled,
  });
}

export function useCreateQuota() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminOps.createQuota,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminOpsKeys.quotas }),
  });
}

export function useUpdateQuota() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { quotaId: string; limit: number }) =>
      adminOps.updateQuota(input.quotaId, input.limit),
    onSuccess: () => void client.invalidateQueries({ queryKey: adminOpsKeys.quotas }),
  });
}

export function useQuotaMatrix(q: string) {
  return useQuery({
    queryKey: adminOpsKeys.quotaMatrix(q),
    queryFn: () => adminOps.quotaMatrix({ q, limit: 100 }),
  });
}

export function useBatchQuotas() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminOps.batchQuotas,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: adminOpsKeys.quotas });
      void client.invalidateQueries({ queryKey: ["admin-quota-matrix"] });
    },
  });
}

export function useImportQuotaMatrix() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminOps.importQuotaMatrix,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: adminOpsKeys.quotas });
      void client.invalidateQueries({ queryKey: ["admin-quota-matrix"] });
    },
  });
}

export function useAudit(filter: {
  action?: string; actorId?: string; result?: string;
  since?: number; until?: number; limit?: number;
}) {
  const key = JSON.stringify(filter);
  return useQuery({
    queryKey: adminOpsKeys.audit(key),
    queryFn: () => adminOps.audit(filter),
  });
}

export function useBackups() {
  return useQuery({
    queryKey: adminOpsKeys.backups,
    queryFn: adminOps.backups,
  });
}

export function useCreateBackup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body?: { includes?: Record<string, boolean> }) =>
      adminOps.createBackup(body),
    onSuccess: () => void client.invalidateQueries({ queryKey: adminOpsKeys.backups }),
  });
}

export function useImportBackup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (contentBase64: string) => adminOps.importBackup(contentBase64),
    onSuccess: () => void client.invalidateQueries({ queryKey: adminOpsKeys.backups }),
  });
}

export function useRestoreBackup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminOps.restoreBackup,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminOpsKeys.backups }),
  });
}

export function useRemoveBackup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminOps.removeBackup,
    onSuccess: () => void client.invalidateQueries({ queryKey: adminOpsKeys.backups }),
  });
}

export function useDataJobs() {
  return useQuery({
    queryKey: adminOpsKeys.dataJobs,
    queryFn: adminOps.dataJobs,
    refetchInterval: 5_000,
  });
}

export const adminConfigKeys = {
  providers: ["admin-providers"] as const,
  storage: ["admin-storage"] as const,
  storageBackends: ["admin-storage-backends"] as const,
  storageMigrations: ["admin-storage-migrations"] as const,
  storageMigration: (jobId: string) =>
    ["admin-storage-migration", jobId] as const,
  storageMigrationRuns: ["admin-storage-migration-runs"] as const,
  storageMigrationRun: (runId: string) =>
    ["admin-storage-migration-run", runId] as const,
  storageTrash: ["admin-storage-trash"] as const,
  storageOptions: ["storage-options"] as const,
  backupAuto: ["admin-backup-auto"] as const,
  security: ["admin-security"] as const,
  app: ["admin-app"] as const,
  modelServices: (family: string) => ["admin-model-services", family] as const,
};

export function useProviders() {
  return useQuery({
    queryKey: adminConfigKeys.providers,
    queryFn: adminModels.list,
  });
}

export function useCreateProvider() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminModels.create,
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.providers,
    }),
  });
}

function setProvidersCache(
  client: ReturnType<typeof useQueryClient>,
  updater: (rows: ProviderListResponse["items"]) => ProviderListResponse["items"],
) {
  client.setQueryData<ProviderListResponse>(
    adminConfigKeys.providers,
    (current) => current ? { ...current, items: updater(current.items) } : current,
  );
}

export function useUpdateProvider() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ providerId, ...body }: {
      providerId: string;
      name?: string;
      baseUrl?: string;
      apiKey?: string;
      models?: string[];
      disabledModels?: string[];
      enabled?: boolean;
      note?: string;
      defaultModel?: string | null;
      clearApiKey?: boolean;
    }) => adminModels.update(providerId, body),
    onMutate: async (input) => {
      await client.cancelQueries({ queryKey: adminConfigKeys.providers });
      const previous = client.getQueryData<ProviderListResponse>(
        adminConfigKeys.providers,
      );
      if (previous) {
        setProvidersCache(client, (rows) => rows.map((row) => {
          if (row.providerId !== input.providerId) return row;
          return {
            ...row,
            ...(input.name !== undefined ? { name: input.name } : {}),
            ...(input.baseUrl !== undefined ? { baseUrl: input.baseUrl } : {}),
            ...(input.enabled !== undefined ? { enabled: input.enabled } : {}),
            ...(input.note !== undefined ? { note: input.note } : {}),
            ...(input.defaultModel !== undefined
              ? { defaultModel: input.defaultModel }
              : {}),
            ...(input.clearApiKey
              ? { configured: false, status: "unconfigured" }
              : {}),
          };
        }));
      }
      return { previous };
    },
    onError: (_error, _input, context) => {
      if (context?.previous) {
        client.setQueryData(adminConfigKeys.providers, context.previous);
      }
    },
    onSettled: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.providers,
    }),
  });
}

export function useDeleteProvider() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminModels.remove,
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.providers,
    }),
  });
}

export function useProbeProvider() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminModels.probe,
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.providers,
    }),
  });
}

export function useRevealProviderKey() {
  return useMutation({
    mutationFn: (providerId: string) => adminModels.revealKey(providerId),
  });
}

export function useUpdateProviderModel() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      providerId: string;
      modelId: string;
      enabled?: boolean;
      isDefault?: boolean;
      displayName?: string | null;
      caps?: Record<string, unknown>;
    }) => adminModels.updateModel(input.providerId, input.modelId, {
      enabled: input.enabled,
      isDefault: input.isDefault,
      displayName: input.displayName,
      caps: input.caps,
    }),
    onMutate: async (input) => {
      await client.cancelQueries({ queryKey: adminConfigKeys.providers });
      const previous = client.getQueryData<ProviderListResponse>(
        adminConfigKeys.providers,
      );
      if (previous) {
        setProvidersCache(client, (rows) => rows.map((row) => ({
          ...row,
          models: row.models.map((model) => {
            const isTarget = row.providerId === input.providerId
              && model.modelId === input.modelId;
            if (isTarget) {
              const nextEnabled = input.enabled ?? model.enabled;
              return {
                ...model,
                enabled: nextEnabled,
                isDefault: input.isDefault === true
                  ? true
                  : (input.isDefault === false ? false : model.isDefault),
                ...(input.displayName !== undefined
                  ? { displayName: input.displayName }
                  : {}),
                caps: input.caps
                  ? { ...model.caps, ...input.caps }
                  : model.caps,
              };
            }
            if (input.isDefault === true) {
              return { ...model, isDefault: false };
            }
            return model;
          }),
        })));
      }
      return { previous };
    },
    onError: (_error, _input, context) => {
      if (context?.previous) {
        client.setQueryData(adminConfigKeys.providers, context.previous);
      }
    },
    onSettled: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.providers,
    }),
  });
}

export function useProbeProviderModel() {
  return useMutation({
    mutationFn: (input: { providerId: string; modelId: string }) =>
      adminModels.probeModel(input.providerId, input.modelId),
  });
}

export function useUpdateProviderModels() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { providerId: string; enabled: boolean }) =>
      adminModels.updateModels(input.providerId, input.enabled),
    onMutate: async (input) => {
      await client.cancelQueries({ queryKey: adminConfigKeys.providers });
      const previous = client.getQueryData<ProviderListResponse>(
        adminConfigKeys.providers,
      );
      if (previous) {
        setProvidersCache(client, (rows) => rows.map((row) => (
          row.providerId === input.providerId
            ? {
              ...row,
              models: row.models.map((model) => ({
                ...model,
                enabled: input.enabled,
                isDefault: model.isDefault,
              })),
            }
            : row
        )));
      }
      return { previous };
    },
    onError: (_error, _input, context) => {
      if (context?.previous) {
        client.setQueryData(adminConfigKeys.providers, context.previous);
      }
    },
    onSettled: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.providers,
    }),
  });
}

export function useProbeProviderConfig() {
  return useMutation({
    mutationFn: (body: {
      providerId?: string; baseUrl?: string; apiKey?: string; model?: string;
    }) => adminModels.probeConfig(body),
  });
}

export function useFetchProviderModels() {
  return useMutation({
    mutationFn: (body: {
      providerId?: string; baseUrl?: string; apiKey?: string;
    }) => adminModels.fetchModels(body),
  });
}

export function useRevealModelServiceKey() {
  return useMutation({
    mutationFn: (serviceId: string) => modelServices.revealKey(serviceId),
  });
}

export function useTestModelService() {
  return useMutation({
    mutationFn: (input: {
      serviceId: string; model?: string; capability?: string; input?: string;
    }) => modelServices.test(input.serviceId, {
      model: input.model,
      capability: input.capability,
      input: input.input,
    }),
  });
}

export function useFetchModelServiceModels() {
  return useMutation({
    mutationFn: (body: {
      serviceId?: string; baseUrl?: string; apiKey?: string;
    }) => modelServices.fetchModels(body),
  });
}

export function useModelServices(family: string) {
  return useQuery({
    queryKey: adminConfigKeys.modelServices(family),
    queryFn: () => modelServices.list(family),
  });
}

export function useCreateModelService() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ family, ...body }: {
      family: string;
      name: string;
      kind?: string;
      baseUrl?: string;
      apiKey?: string;
      config?: Record<string, unknown>;
    }) => modelServices.create(family, body),
    onSuccess: (_data, input) => void client.invalidateQueries({
      queryKey: adminConfigKeys.modelServices(input.family),
    }),
  });
}

export function useUpdateModelService() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      serviceId: string;
      family: string;
      name?: string;
      baseUrl?: string;
      apiKey?: string;
      config?: Record<string, unknown>;
      enabled?: boolean;
      clearApiKey?: boolean;
    }) => modelServices.update(input.serviceId, {
      name: input.name,
      baseUrl: input.baseUrl,
      apiKey: input.apiKey,
      config: input.config,
      enabled: input.enabled,
      clearApiKey: input.clearApiKey,
    }),
    onMutate: async (input) => {
      const key = adminConfigKeys.modelServices(input.family);
      await client.cancelQueries({ queryKey: key });
      const previous = client.getQueryData<ModelServicesResponse>(key);
      if (previous) {
        client.setQueryData<ModelServicesResponse>(key, {
          ...previous,
          items: previous.items.map((item) => (
            item.serviceId === input.serviceId
              ? {
                ...item,
                ...(input.name !== undefined ? { name: input.name } : {}),
                ...(input.baseUrl !== undefined ? { baseUrl: input.baseUrl } : {}),
                ...(input.enabled !== undefined ? { enabled: input.enabled } : {}),
                ...(input.config !== undefined
                  ? { config: { ...item.config, ...input.config } }
                  : {}),
                ...(input.clearApiKey ? { hasKey: false, configured: false } : {}),
              }
              : item
          )),
        });
      }
      return { previous, key };
    },
    onError: (_error, _input, context) => {
      if (context?.previous) {
        client.setQueryData(context.key, context.previous);
      }
    },
    onSettled: (_data, _error, input) => void client.invalidateQueries({
      queryKey: adminConfigKeys.modelServices(input.family),
    }),
  });
}

export function useDeleteModelService() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ serviceId }: {
      serviceId: string;
      family: string;
    }) => modelServices.remove(serviceId),
    onSuccess: (_data, input) => void client.invalidateQueries({
      queryKey: adminConfigKeys.modelServices(input.family),
    }),
  });
}

export function useSaveModelFamilySettings() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ family, ...body }: {
      family: string;
      enabled?: boolean;
      defaultServiceId?: string | null;
      config?: Record<string, unknown>;
    }) => modelServices.settings(family, body),
    onSuccess: (_data, input) => void client.invalidateQueries({
      queryKey: adminConfigKeys.modelServices(input.family),
    }),
  });
}

export function useStorageSnapshot(includeSizes = true) {
  return useQuery({
    queryKey: [...adminConfigKeys.storage, includeSizes ? "sizes" : "runtime"],
    queryFn: () => adminStorage.get(includeSizes),
    staleTime: 60_000,
  });
}

export function useStorageBackends() {
  return useQuery({
    queryKey: adminConfigKeys.storageBackends,
    queryFn: adminStorage.listBackends,
  });
}

function useInvalidateStorage() {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: adminConfigKeys.storageBackends });
    void client.invalidateQueries({ queryKey: adminConfigKeys.storage });
    void client.invalidateQueries({ queryKey: adminConfigKeys.storageOptions });
  };
}

export function useCreateStorageBackend() {
  const invalidate = useInvalidateStorage();
  return useMutation({
    mutationFn: (body: StorageBackendCreate) => adminStorage.createBackend(body),
    onSuccess: invalidate,
  });
}

export function useUpdateStorageBackend() {
  const invalidate = useInvalidateStorage();
  return useMutation({
    mutationFn: ({ backendId, ...body }: {
      backendId: string;
    } & StorageBackendUpdate) =>
      adminStorage.updateBackend(backendId, body),
    onSuccess: invalidate,
  });
}

export function useRemoveStorageBackend() {
  const invalidate = useInvalidateStorage();
  return useMutation({
    mutationFn: adminStorage.removeBackend,
    onSuccess: invalidate,
  });
}

export function useProbeStorageBackend() {
  const invalidate = useInvalidateStorage();
  return useMutation({
    mutationFn: adminStorage.probeBackend,
    onSuccess: invalidate,
  });
}

export function useSetDefaultStorageBackend() {
  const invalidate = useInvalidateStorage();
  return useMutation({
    mutationFn: adminStorage.setDefaultBackend,
    onSuccess: invalidate,
  });
}

export function useStorageMigrations() {
  return useQuery({
    queryKey: adminConfigKeys.storageMigrations,
    queryFn: adminStorage.listMigrations,
  });
}

export function useStorageMigration(jobId: string | null) {
  return useQuery({
    queryKey: adminConfigKeys.storageMigration(jobId ?? ""),
    queryFn: () => adminStorage.getMigration(jobId as string),
    enabled: Boolean(jobId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "pending" || status === "running" ? 1_000 : false;
    },
  });
}

function useInvalidateStorageMigrations() {
  const client = useQueryClient();
  return (jobId?: string) => {
    void client.invalidateQueries({
      queryKey: adminConfigKeys.storageMigrations,
    });
    if (jobId) {
      void client.invalidateQueries({
        queryKey: adminConfigKeys.storageMigration(jobId),
      });
    }
  };
}

export function useStartStorageMigration() {
  const invalidate = useInvalidateStorageMigrations();
  return useMutation({
    mutationFn: adminStorage.startMigration,
    onSuccess: (job) => invalidate(job.jobId),
  });
}

export function useCancelStorageMigration() {
  const invalidate = useInvalidateStorageMigrations();
  return useMutation({
    mutationFn: adminStorage.cancelMigration,
    onSuccess: (job) => invalidate(job.jobId),
  });
}

export function useStorageMigrationRuns() {
  return useQuery({
    queryKey: adminConfigKeys.storageMigrationRuns,
    queryFn: adminStorage.listMigrationRuns,
  });
}

export function useStorageMigrationRun(runId: string | null) {
  return useQuery({
    queryKey: adminConfigKeys.storageMigrationRun(runId ?? ""),
    queryFn: () => adminStorage.getMigrationRun(runId as string),
    enabled: Boolean(runId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "queued" || status === "running" ? 1_000 : false;
    },
  });
}

function useInvalidateMigrationRuns() {
  const client = useQueryClient();
  return (runId?: string) => {
    void client.invalidateQueries({
      queryKey: adminConfigKeys.storageMigrationRuns,
    });
    if (runId) {
      void client.invalidateQueries({
        queryKey: adminConfigKeys.storageMigrationRun(runId),
      });
    }
  };
}

export function useStartStorageMigrationRun() {
  const invalidate = useInvalidateMigrationRuns();
  return useMutation({
    mutationFn: adminStorage.startMigrationRun,
    onSuccess: (run) => invalidate(run.runId),
  });
}

export function useStartStorageRollback() {
  const invalidate = useInvalidateMigrationRuns();
  return useMutation({
    mutationFn: adminStorage.startRollback,
    onSuccess: (run) => invalidate(run.runId),
  });
}

export function useCancelStorageMigrationRun() {
  const invalidate = useInvalidateMigrationRuns();
  return useMutation({
    mutationFn: adminStorage.cancelMigrationRun,
    onSuccess: (run) => invalidate(run.runId),
  });
}

export function useStorageTrash(enabled = true) {
  return useQuery({
    queryKey: adminConfigKeys.storageTrash,
    queryFn: adminStorage.listTrash,
    enabled,
  });
}

function useInvalidateStorageTrash() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({
    queryKey: adminConfigKeys.storageTrash,
  });
}

export function useRestoreStorageTrash() {
  const invalidate = useInvalidateStorageTrash();
  return useMutation({
    mutationFn: adminStorage.restoreTrash,
    onSuccess: invalidate,
  });
}

export function usePurgeStorageTrash() {
  const invalidate = useInvalidateStorageTrash();
  return useMutation({
    mutationFn: adminStorage.purgeTrash,
    onSuccess: invalidate,
  });
}

export function usePurgeAllStorageTrash() {
  const invalidate = useInvalidateStorageTrash();
  return useMutation({
    mutationFn: adminStorage.purgeAllTrash,
    onSuccess: invalidate,
  });
}

export function useStorageOptions() {
  return useQuery({
    queryKey: adminConfigKeys.storageOptions,
    queryFn: storageApi.options,
  });
}

export function useBackupAuto() {
  return useQuery({
    queryKey: adminConfigKeys.backupAuto,
    queryFn: adminStorage.backupAuto,
  });
}

export function useUpdateBackupAuto() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminStorage.updateBackupAuto,
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.backupAuto,
    }),
  });
}

export function useRunBackupAuto() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminStorage.runBackupAuto,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: adminConfigKeys.storage });
      void client.invalidateQueries({ queryKey: adminOpsKeys.backups });
    },
  });
}

export function useAdminApp() {
  return useQuery({
    queryKey: adminConfigKeys.app,
    queryFn: adminApp.get,
  });
}

function useInvalidateApp() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({ queryKey: adminConfigKeys.app });
}

export function useSaveEnvVar() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (input: { name: string; value: string; secret?: boolean }) =>
      adminApp.createEnvVar(input),
    onSuccess: invalidate,
  });
}

export function useUpdateEnvVar() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (input: {
      name: string; value?: string; secret?: boolean;
    }) => adminApp.updateEnvVar(input.name, {
      ...(input.value !== undefined ? { value: input.value } : {}),
      ...(input.secret !== undefined ? { secret: input.secret } : {}),
    }),
    onSuccess: invalidate,
  });
}

export function useDeleteEnvVar() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (name: string) => adminApp.deleteEnvVar(name),
    onSuccess: invalidate,
  });
}

export function useSaveObservability() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (input: {
      enabled: boolean; baseUrl: string; publicKey: string;
      secretKey?: string; clearSecret?: boolean;
    }) => adminApp.saveObservability(input),
    onSuccess: invalidate,
  });
}

export function useTestObservability() {
  return useMutation({
    mutationFn: (input: {
      baseUrl: string; publicKey: string; secretKey?: string;
    }) => adminApp.testObservability(input),
  });
}

export function useRevealObservabilityKey() {
  return useMutation({ mutationFn: adminApp.revealObservabilityKey });
}

export function useRevealEnvVar() {
  return useMutation({
    mutationFn: (name: string) => adminApp.revealEnvVar(name),
  });
}

export function useSaveCaptcha() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (provider: string) => adminApp.saveCaptcha(provider),
    onSuccess: invalidate,
  });
}

export function useSavePasskeys() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (input: {
      loginEnabled: boolean; rpId: string; rpName: string; origins: string[];
    }) => adminApp.savePasskeys(input),
    onSuccess: invalidate,
  });
}

export function useCheckHttps() {
  return useMutation({
    mutationFn: (input: { domain: string; staging: boolean }) =>
      adminApp.checkHttps(input),
  });
}

export function useCheckUpdate() {
  return useMutation({ mutationFn: adminApp.checkUpdate });
}

export function useSaveAppConfig() {
  const invalidate = useInvalidateApp();
  return useMutation({
    mutationFn: (config: AppConfigFile) => adminApp.saveConfig(config),
    onSuccess: invalidate,
  });
}

export function useSecuritySnapshot() {
  return useQuery({
    queryKey: adminConfigKeys.security,
    queryFn: adminSecurity.get,
  });
}

export function useSaveSecuritySettings() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: adminSecurity.saveSettings,
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.security,
    }),
  });
}

export function usePublishPolicy() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (rules: SecurityRule[]) => adminSecurity.publish(rules),
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.security,
    }),
  });
}

export function useRollbackPolicy() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (version: number) => adminSecurity.rollback(version),
    onSuccess: () => void client.invalidateQueries({
      queryKey: adminConfigKeys.security,
    }),
  });
}

export type { AuditRow, BackupRow, DataJobRow, QuotaRow };
