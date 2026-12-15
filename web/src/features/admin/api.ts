/** Admin users/invites data hooks (V1-04). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  adminModels,
  adminSecurity,
  modelServices,
  adminStorage,
  groups,
  invites,
  roles,
  storageApi,
  users,
} from "@/lib/api/endpoints";
import type { SecurityRule, StorageBackendCreate } from "@/lib/api/wire";

export const adminKeys = {
  users: ["admin-users"] as const,
  roles: ["admin-roles"] as const,
  groups: ["admin-groups"] as const,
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

export function useAudit(filter: { action?: string; actorId?: string; result?: string }) {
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
    mutationFn: adminOps.createBackup,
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
  storageOptions: ["storage-options"] as const,
  backupAuto: ["admin-backup-auto"] as const,
  security: ["admin-security"] as const,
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

export function useUpdateProvider() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ providerId, ...body }: {
      providerId: string;
      name?: string;
      baseUrl?: string;
      apiKey?: string;
      models?: string[];
      enabled?: boolean;
      note?: string;
      defaultModel?: string | null;
      clearApiKey?: boolean;
    }) => adminModels.update(providerId, body),
    onSuccess: () => void client.invalidateQueries({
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

export function useUpdateProviderModel() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      providerId: string;
      modelId: string;
      enabled?: boolean;
      caps?: Record<string, unknown>;
    }) => adminModels.updateModel(input.providerId, input.modelId, {
      enabled: input.enabled,
      caps: input.caps,
    }),
    onSuccess: () => void client.invalidateQueries({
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
    }) => modelServices.update(input.serviceId, {
      name: input.name,
      baseUrl: input.baseUrl,
      apiKey: input.apiKey,
      config: input.config,
      enabled: input.enabled,
    }),
    onSuccess: (_data, input) => void client.invalidateQueries({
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

export function useStorageSnapshot() {
  return useQuery({
    queryKey: adminConfigKeys.storage,
    queryFn: adminStorage.get,
    refetchInterval: 30_000,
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
    } & Partial<StorageBackendCreate>) =>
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

export function useSecuritySnapshot() {
  return useQuery({
    queryKey: adminConfigKeys.security,
    queryFn: adminSecurity.get,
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
