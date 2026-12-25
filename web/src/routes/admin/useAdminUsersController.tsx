import { useMemo, useState, type FormEvent } from "react";
import { useCan } from "@/lib/auth/permissions";
import { useLocale } from "@/lib/i18n";
import { useAdminUsersT } from "@/lib/adminUsersI18n";
import {
  useAdminUsers,
  useBatchUsers,
  useCreateInvite,
  useCreateQuota,
  useCreateUser,
  useDeleteUser,
  useImportUsers,
  useInvites,
  useQuotas,
  useResetUserPassword,
  useRevokeInvite,
  useRoles,
  useUnlockUserLogin,
  useUpdateUser,
} from "@/features/admin/api";
import type {
  AdminUserRow, UserImportResult, UserImportRow,
} from "@/lib/api/wire";
import {
  EMPTY_NEW_USER, messageOf, quotaMillions, textToBase64,
  type EditForm, type NewUserForm,
} from "./AdminUsersShared";
import { permissionSummary, roleLabel } from "./userMeta";

export interface AdminUsersControllerArgs {
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  onOpenQuotas: () => void;
}

export function useAdminUsersController({
  canWrite,
  onNotice,
  onError,
  onOpenQuotas,
}: AdminUsersControllerArgs) {
  const ct = useAdminUsersT();
  const locale = useLocale();
  const usersQuery = useAdminUsers();
  const canInvite = useCan("invite:write");
  const canInviteRead = useCan("invite:read");
  const canRoleRead = useCan("role:read");
  const canQuota = useCan("usage:read");
  const rolesQuery = useRoles(canRoleRead);
  const invitesQuery = useInvites(canInviteRead);
  const quotasQuery = useQuotas(canQuota);

  const createUser = useCreateUser();
  const updateUser = useUpdateUser();
  const deleteUser = useDeleteUser();
  const batchUsers = useBatchUsers();
  const importUsers = useImportUsers();
  const resetPassword = useResetUserPassword();
  const unlockLogin = useUnlockUserLogin();
  const createInvite = useCreateInvite();
  const revokeInvite = useRevokeInvite();
  const createQuota = useCreateQuota();

  const [search, setSearch] = useState("");
  const [view, setView] = useState<"card" | "table">("table");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const [newUser, setNewUser] = useState<NewUserForm>(EMPTY_NEW_USER);
  const [editUser, setEditUser] = useState<AdminUserRow | null>(null);
  const [editForm, setEditForm] = useState<EditForm>({
    displayName: "", email: "", avatar: "", role: "member", status: "active",
    tokenEnabled: false, tokenMillions: "1",
    maxAgentsEnabled: false, maxAgents: "10",
  });
  const [inviteOpen, setInviteOpen] = useState(false);
  const [invite, setInvite] = useState({ email: "", role: "member" });
  const [inviteToken, setInviteToken] = useState<string | null>(null);
  const [csvOpen, setCsvOpen] = useState(false);
  const [csvName, setCsvName] = useState<string | null>(null);
  const [csvBase64, setCsvBase64] = useState("");
  const [csvResult, setCsvResult] = useState<UserImportResult | null>(null);
  const [csvRows, setCsvRows] = useState<UserImportRow[]>([]);
  const [pendingDelete, setPendingDelete] = useState<{ id: string; name: string } | null>(null);
  const [permsUser, setPermsUser] = useState<AdminUserRow | null>(null);
  const [resetUser, setResetUser] = useState<AdminUserRow | null>(null);
  const [resetResult, setResetResult] = useState<string | null>(null);
  const [unlockBusy, setUnlockBusy] = useState<string | null>(null);

  const users = useMemo(() => usersQuery.data?.items ?? [], [usersQuery.data]);
  const roles = useMemo(() => rolesQuery.data?.items ?? [], [rolesQuery.data]);
  const catalog = rolesQuery.data?.catalog ?? [];
  const invites = invitesQuery.data?.items ?? [];
  const quotas = quotasQuery.data?.items ?? [];
  const roleNames = roles.length ? roles.map((role) => role.name) : ["admin", "member", "auditor"];

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return users.filter((row) => {
      if (!needle) return true;
      return [
        row.username,
        row.displayName,
        row.email ?? "",
        roleLabel(row.role, locale),
        ...row.roles.map((role) => roleLabel(role, locale)),
      ].some((value) => value.toLowerCase().includes(needle));
    });
  }, [search, users, locale]);

  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  const pageRows = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const allPageSelected = pageRows.length > 0
    && pageRows.every((row) => selected.has(row.userId));

  function toggleAll(checked: boolean) {
    setSelected((current) => {
      const next = new Set(current);
      for (const row of pageRows) {
        if (checked) next.add(row.userId);
        else next.delete(row.userId);
      }
      return next;
    });
  }

  function refresh() {
    void usersQuery.refetch();
    void rolesQuery.refetch();
    void invitesQuery.refetch();
    void quotasQuery.refetch();
  }

  async function syncTokenQuota(userId: string, enabled: boolean, millions: string) {
    if (!canQuota) return;
    const value = Number(millions);
    if (enabled && (!Number.isFinite(value) || value <= 0)) {
      throw new Error(ct("Token 上限需大于 0"));
    }
    await createQuota.mutateAsync({
      scope: "user",
      scopeId: userId,
      subjectId: "",
      metric: "tokens",
      limit: enabled ? Math.round(value * 1_000_000) : 0,
      window: "month",
    });
  }

  function openCreate() {
    setNewUser({
      ...EMPTY_NEW_USER,
      role: "member",
    });
    setCreateOpen(true);
  }

  async function submitUser(event: FormEvent) {
    event.preventDefault();
    onError("");
    if (!newUser.username.trim()) {
      onError(ct("用户名不能为空"));
      return;
    }
    if (newUser.password.length < 8) {
      onError(ct("密码至少 8 位"));
      return;
    }
    if (newUser.password !== newUser.confirm) {
      onError(ct("两次输入的密码不一致"));
      return;
    }
    if (newUser.maxAgentsEnabled) {
      const value = Number(newUser.maxAgents);
      if (!Number.isFinite(value) || value < 1) {
        onError(ct("专家数量上限需大于 0"));
        return;
      }
    }
    try {
      const created = await createUser.mutateAsync({
        username: newUser.username.trim(),
        displayName: newUser.displayName.trim() || undefined,
        email: newUser.email.trim() || undefined,
        avatar: newUser.avatar || undefined,
        password: newUser.password,
        roles: [newUser.role],
        maxAgents: newUser.maxAgentsEnabled ? Number(newUser.maxAgents) : 0,
      });
      try {
        await syncTokenQuota(created.userId, newUser.tokenEnabled, newUser.tokenMillions);
      } catch (err) {
        onError(ct("用户已创建，但 Token 上限设置失败：{error}", { error: messageOf(err) }));
      }
      onNotice(ct("已创建用户 {name}", { name: created.username }));
      setNewUser(EMPTY_NEW_USER);
      setCreateOpen(false);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function openEdit(row: AdminUserRow) {
    const millions = quotaMillions(quotas, row.userId);
    setEditForm({
      displayName: row.displayName,
      email: row.email ?? "",
      avatar: row.avatarDataUrl
        ?? (row.avatarEmoji ? `emoji:${row.avatarEmoji}` : ""),
      role: row.role,
      status: row.status,
      tokenEnabled: millions !== null && millions > 0,
      tokenMillions: millions && millions > 0 ? String(millions) : "1",
      maxAgentsEnabled: row.maxAgents !== null && row.maxAgents > 0,
      maxAgents: row.maxAgents && row.maxAgents > 0 ? String(row.maxAgents) : "10",
    });
    setEditUser(row);
  }

  async function saveEdit() {
    if (!editUser) return;
    onError("");
    if (editForm.maxAgentsEnabled) {
      const value = Number(editForm.maxAgents);
      if (!Number.isFinite(value) || value < 1) {
        onError(ct("专家数量上限需大于 0"));
        return;
      }
    }
    const roleChanged = editForm.role !== editUser.role;
    try {
      await updateUser.mutateAsync({
        userId: editUser.userId,
        displayName: editForm.displayName.trim(),
        email: editForm.email.trim(),
        avatar: editForm.avatar,
        status: editForm.status,
        ...(roleChanged ? { roles: [editForm.role] } : {}),
        maxAgents: editForm.maxAgentsEnabled ? Number(editForm.maxAgents) : 0,
      });
      if (canQuota && quotasQuery.isSuccess) {
        try {
          await syncTokenQuota(editUser.userId, editForm.tokenEnabled, editForm.tokenMillions);
        } catch (err) {
          onError(ct("资料已保存，但 Token 上限设置失败：{error}", { error: messageOf(err) }));
        }
      }
      onNotice(ct("已保存用户 {name}", { name: editUser.username }));
      setEditUser(null);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function toggleStatus(row: AdminUserRow) {
    updateUser.mutate(
      { userId: row.userId, status: row.status === "active" ? "disabled" : "active" },
      { onError: (err) => onError(messageOf(err)) },
    );
  }

  async function unlockUser(row: AdminUserRow) {
    onError("");
    setUnlockBusy(row.userId);
    try {
      await unlockLogin.mutateAsync(row.userId);
      onNotice(ct("已解除 {name} 的登录锁定", { name: row.username }));
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setUnlockBusy(null);
    }
  }

  async function confirmReset() {
    if (!resetUser) return;
    onError("");
    try {
      const result = await resetPassword.mutateAsync(resetUser.userId);
      setResetResult(result.temporaryPassword);
      onNotice(ct("已重置 {name} 的密码", { name: resetUser.username }));
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    deleteUser.mutate(pendingDelete.id, {
      onSuccess: () => onNotice(ct("已删除用户 {name}", { name: pendingDelete.name })),
      onError: (err) => onError(messageOf(err)),
    });
    setPendingDelete(null);
  }

  async function bulkStatus(status: "active" | "disabled") {
    if (selected.size === 0) return;
    setBulkBusy(true);
    onError("");
    try {
      const result = await batchUsers.mutateAsync({
        userIds: Array.from(selected),
        action: status === "active" ? "enable" : "disable",
      });
      onNotice(ct("批量{action}：成功 {ok} · 失败 {failed}", {
        action: status === "active" ? ct("启用") : ct("禁用"),
        ok: result.ok, failed: result.failed.length,
      }));
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setBulkBusy(false);
    }
  }

  async function bulkDelete() {
    if (selected.size === 0) return;
    setBulkBusy(true);
    onError("");
    try {
      const result = await batchUsers.mutateAsync({
        userIds: Array.from(selected),
        action: "delete",
      });
      onNotice(ct("批量删除：成功 {ok} · 失败 {failed}", {
        ok: result.ok, failed: result.failed.length,
      }));
      setSelected(new Set());
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setBulkBusy(false);
    }
  }

  async function submitInvite(event: FormEvent) {
    event.preventDefault();
    onError("");
    try {
      const created = await createInvite.mutateAsync({
        email: invite.email.trim(), role: invite.role,
      });
      setInviteToken(created.token ?? null);
      onNotice(ct("已创建邀请 {email}", { email: invite.email }));
      setInvite({ email: "", role: "member" });
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function resetCsv() {
    setCsvRows([]);
    setCsvResult(null);
    setCsvBase64("");
    setCsvName(null);
  }

  function closeCsv() {
    resetCsv();
    setCsvOpen(false);
  }

  async function previewCsv(file: File) {
    onError("");
    setCsvName(file.name);
    setCsvResult(null);
    setCsvRows([]);
    setBulkBusy(true);
    try {
      const encoded = textToBase64(await file.text());
      setCsvBase64(encoded);
      const result = await importUsers.mutateAsync({
        csvBase64: encoded, dryRun: true,
      });
      setCsvResult(result);
      setCsvRows(result.rows);
    } catch (err) {
      setCsvBase64("");
      onError(messageOf(err));
    } finally {
      setBulkBusy(false);
    }
  }

  async function importCsv() {
    if (!csvBase64) return;
    setBulkBusy(true);
    onError("");
    try {
      const result = await importUsers.mutateAsync({
        csvBase64, dryRun: false,
      });
      setCsvResult(result);
      setCsvRows(result.rows);
      onNotice(ct("CSV 导入：成功 {ok} · 失败 {failed}", {
        ok: result.created, failed: result.failed.length,
      }));
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setBulkBusy(false);
    }
  }

  const perms = permsUser ? permissionSummary(permsUser, roles) : null;

  return {
    canWrite, onNotice, onError, onOpenQuotas,
    usersQuery, canInvite, canInviteRead, canRoleRead, canQuota,
    rolesQuery, invitesQuery, quotasQuery,
    createUser, updateUser, deleteUser, batchUsers, importUsers,
    resetPassword, unlockLogin, createInvite, revokeInvite, createQuota,
    search, setSearch, view, setView, page, setPage, pageSize, setPageSize,
    selected, setSelected, bulkBusy, setBulkBusy,
    createOpen, setCreateOpen, newUser, setNewUser,
    editUser, setEditUser, editForm, setEditForm,
    inviteOpen, setInviteOpen, invite, setInvite,
    inviteToken, setInviteToken,
    csvOpen, setCsvOpen, csvName, setCsvName, csvBase64, setCsvBase64,
    csvResult, setCsvResult, csvRows, setCsvRows,
    pendingDelete, setPendingDelete,
    permsUser, setPermsUser, resetUser, setResetUser,
    resetResult, setResetResult, unlockBusy, setUnlockBusy,
    users, roles, catalog, invites, quotas, roleNames,
    filtered, totalPages, currentPage, pageRows, allPageSelected,
    toggleAll, refresh, syncTokenQuota, openCreate, submitUser, openEdit,
    saveEdit, toggleStatus, unlockUser, confirmReset, confirmDelete,
    bulkStatus, bulkDelete, submitInvite, resetCsv, closeCsv, previewCsv,
    importCsv, perms,
  };
}

export type AdminUsersController = ReturnType<typeof useAdminUsersController>;
