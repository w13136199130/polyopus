/** Admin → 用户管理: Octop-style toolbar, table/card views and drawers. */

import { useMemo, useState, type FormEvent } from "react";
import {
  Button,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  Switch,
  ViewToggle,
} from "@/components/ui";
import icons, { type IconName } from "@/layouts/icons";
import { useCan } from "@/lib/auth/permissions";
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
  AdminUserRow, QuotaRow, RoleRow, UserImportResult, UserImportRow,
} from "@/lib/api/wire";
import { UserAvatar } from "./UserAvatar";
import {
  AVATAR_PRESETS,
  formatDateTime,
  formatRelative,
  permissionLabel,
  permissionSummary,
  roleDescription,
  roleIsAdmin,
  roleLabel,
} from "./userMeta";
import styles from "./AdminUsers.module.css";

interface NewUserForm {
  username: string;
  displayName: string;
  email: string;
  avatar: string;
  password: string;
  confirm: string;
  role: string;
  tokenEnabled: boolean;
  tokenMillions: string;
  maxAgentsEnabled: boolean;
  maxAgents: string;
}

interface EditForm {
  displayName: string;
  email: string;
  avatar: string;
  role: string;
  status: string;
  tokenEnabled: boolean;
  tokenMillions: string;
  maxAgentsEnabled: boolean;
  maxAgents: string;
}

function textToBase64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

const EMPTY_NEW_USER: NewUserForm = {
  username: "",
  displayName: "",
  email: "",
  avatar: "",
  password: "",
  confirm: "",
  role: "member",
  tokenEnabled: false,
  tokenMillions: "1",
  maxAgentsEnabled: false,
  maxAgents: "10",
};

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function rolePermissions(role: string, roles: RoleRow[]): string[] {
  const row = roles.find((item) => item.name === role);
  return (row?.permissions ?? []).filter((permission) => permission !== "*");
}

async function fileToAvatar(file: File): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error("请选择图片文件");
  if (file.size > 5 * 1024 * 1024) throw new Error("图片不能超过 5 MB");
  const url = URL.createObjectURL(file);
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const img = new Image();
      img.onload = () => resolve(img);
      img.onerror = () => reject(new Error("图片读取失败"));
      img.src = url;
    });
    const max = 256;
    const scale = Math.min(1, max / Math.max(image.width, image.height));
    const width = Math.max(1, Math.round(image.width * scale));
    const height = Math.max(1, Math.round(image.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("图片处理失败");
    context.drawImage(image, 0, 0, width, height);
    return canvas.toDataURL("image/jpeg", 0.82);
  } finally {
    URL.revokeObjectURL(url);
  }
}

function PasswordField({
  label,
  value,
  onChange,
  testId,
  autoComplete = "new-password",
}: {
  label: string;
  value: string;
  onChange: (next: string) => void;
  testId: string;
  autoComplete?: string;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <label className={styles.field}>
      <span>{label}</span>
      <span className={styles.passwordField}>
        <input
          data-testid={testId}
          required
          type={visible ? "text" : "password"}
          minLength={8}
          autoComplete={autoComplete}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
        <button
          type="button"
          className={styles.passwordEye}
          aria-label={visible ? "隐藏密码" : "显示密码"}
          onClick={() => setVisible((current) => !current)}
        >
          <Glyph name={visible ? "eyeOff" : "eye"} />
        </button>
      </span>
    </label>
  );
}


function roleTone(name: string): string {
  if (name === "admin") return styles.badgeBlue;
  if (name === "auditor") return styles.badgeAmber;
  return "";
}

function Glyph({ name, size = 14 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={icons[name]} />
    </svg>
  );
}

function IconButton({
  icon, label, testId, onClick, disabled, danger,
}: {
  icon: IconName;
  label: string;
  testId: string;
  onClick: () => void;
  disabled?: boolean;
  danger?: boolean;
}) {
  return (
    <button
      type="button"
      className={`${styles.iconBtn} ${danger ? styles.iconBtnDanger : ""}`}
      title={label}
      aria-label={label}
      data-testid={testId}
      disabled={disabled}
      onClick={onClick}
    >
      <Glyph name={icon} />
    </button>
  );
}

function AvatarPicker({
  value,
  onChange,
  testIdPrefix,
  onError,
}: {
  value: string;
  onChange: (next: string) => void;
  testIdPrefix: string;
  onError: (message: string) => void;
}) {
  const uploaded = value.startsWith("data:image/");
  return (
    <div className={styles.avatarPicker} data-testid={`${testIdPrefix}-avatar`}>
      {uploaded ? (
        <img
          src={value}
          alt=""
          className={`${styles.avatarOption} ${styles.avatarSelected}`}
          style={{ objectFit: "cover" }}
        />
      ) : null}
      {AVATAR_PRESETS.map((emoji) => {
        const preset = `emoji:${emoji}`;
        return (
          <button
            key={preset}
            type="button"
            className={`${styles.avatarOption} ${
              value === preset ? styles.avatarSelected : ""
            }`}
            aria-label={`头像 ${emoji}`}
            aria-pressed={value === preset}
            onClick={() => onChange(preset)}
          >
            {emoji}
          </button>
        );
      })}
      <label className={styles.avatarUpload}>
        <Glyph name="upload" />
        上传
        <input
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif"
          hidden
          data-testid={`${testIdPrefix}-avatar-upload`}
          onChange={async (event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (!file) return;
            try {
              onChange(await fileToAvatar(file));
            } catch (err) {
              onError(messageOf(err));
            }
          }}
        />
      </label>
      <button
        type="button"
        className={styles.avatarClear}
        data-testid={`${testIdPrefix}-avatar-clear`}
        onClick={() => onChange("")}
      >
        使用默认头像
      </button>
      <p className={styles.hint}>
        可选 PNG、JPG、WebP 或 GIF，不超过 5 MB；上传后自动压缩到 256px。
      </p>
    </div>
  );
}

function TokenLimitField({
  enabled,
  millions,
  onEnabledChange,
  onMillionsChange,
  testIdPrefix,
  hint,
}: {
  enabled: boolean;
  millions: string;
  onEnabledChange: (next: boolean) => void;
  onMillionsChange: (next: string) => void;
  testIdPrefix: string;
  hint?: string;
}) {
  return (
    <div className={styles.field}>
      <span>Token 使用上限</span>
      <div className={styles.tokenField}>
        <Switch
          label="启用 Token 使用上限"
          testId={`${testIdPrefix}-token-enabled`}
          checked={enabled}
          onChange={onEnabledChange}
        />
        <input
          type="number"
          min="0.1"
          step="0.1"
          inputMode="decimal"
          data-testid={`${testIdPrefix}-token-limit`}
          value={millions}
          disabled={!enabled}
          onChange={(event) => onMillionsChange(event.target.value)}
          aria-label="每月 Token 上限（百万）"
        />
        <span className={styles.muted}>百万 tokens / 月</span>
      </div>
      <p className={styles.hint}>
        {hint ?? "该用户所有专家累计的输入 + 输出 token；关闭表示跟随角色策略，角色也未设置则不限制。"}
      </p>
    </div>
  );
}

function quotaMillions(quotas: QuotaRow[], userId: string): number | null {
  const row = quotas.find((quota) => (
    quota.scope === "user"
    && quota.scopeId === userId
    && (quota.subjectId ?? "") === ""
    && quota.metric === "tokens"
    && quota.window === "month"
  ));
  return row ? row.limit / 1_000_000 : null;
}

export function AdminUsersList({
  canWrite,
  onNotice,
  onError,
  onOpenQuotas,
}: {
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
  onOpenQuotas: () => void;
}) {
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
        roleLabel(row.role),
        ...row.roles.map(roleLabel),
      ].some((value) => value.toLowerCase().includes(needle));
    });
  }, [search, users]);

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
      throw new Error("Token 上限需大于 0");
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
      onError("用户名不能为空");
      return;
    }
    if (newUser.password.length < 8) {
      onError("密码至少 8 位");
      return;
    }
    if (newUser.password !== newUser.confirm) {
      onError("两次输入的密码不一致");
      return;
    }
    if (newUser.maxAgentsEnabled) {
      const value = Number(newUser.maxAgents);
      if (!Number.isFinite(value) || value < 1) {
        onError("专家数量上限需大于 0");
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
        onError(`用户已创建，但 Token 上限设置失败：${messageOf(err)}`);
      }
      onNotice(`已创建用户 ${created.username}`);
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
        onError("专家数量上限需大于 0");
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
          onError(`资料已保存，但 Token 上限设置失败：${messageOf(err)}`);
        }
      }
      onNotice(`已保存用户 ${editUser.username}`);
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
      onNotice(`已解除 ${row.username} 的登录锁定`);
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
      onNotice(`已重置 ${resetUser.username} 的密码`);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    deleteUser.mutate(pendingDelete.id, {
      onSuccess: () => onNotice(`已删除用户 ${pendingDelete.name}`),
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
      onNotice(
        `批量${status === "active" ? "启用" : "禁用"}：成功 ${
          result.ok
        } · 失败 ${result.failed.length}`,
      );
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
      onNotice(`批量删除：成功 ${result.ok} · 失败 ${result.failed.length}`);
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
      onNotice(`已创建邀请 ${invite.email}`);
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
      onNotice(`CSV 导入：成功 ${result.created} · 失败 ${result.failed.length}`);
    } catch (err) {
      onError(messageOf(err));
    } finally {
      setBulkBusy(false);
    }
  }

  const perms = permsUser ? permissionSummary(permsUser, roles) : null;

  return (
    <div className={styles.panel}>
      <div className={styles.roleLegend}>
        <b>账号类型</b>
        <span>
          管理员可管理系统设置、用户与全部数据；成员仅使用自有专家与工作区，不能管理其他用户或修改全局配置。
          本实例中角色直接决定权限，修改自定义角色会立即影响其成员。
        </span>
      </div>

      <div className={styles.toolbar}>
        <div className={styles.search}>
          <Glyph name="search" />
          <input
            data-testid="admin-user-search"
            placeholder="搜索用户名、显示名称、邮箱或角色名称"
            value={search}
            onChange={(event) => { setSearch(event.target.value); setPage(1); }}
          />
        </div>
        <span className={styles.count}>共 {filtered.length} 个用户</span>
        <span className={styles.spacer} />
        {canQuota ? (
          <Button
            size="sm"
            variant="outline"
            data-testid="admin-quotas-open"
            onClick={onOpenQuotas}
          >
            配额策略
          </Button>
        ) : null}
        <ViewToggle
          value={view}
          onChange={setView}
          testIdPrefix="admin-users-view"
        />
        <Button
          size="sm"
          variant="outline"
          data-testid="admin-users-refresh"
          onClick={refresh}
        >
          刷新
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="admin-csv-open"
          disabled={!canWrite}
          onClick={() => setCsvOpen(true)}
        >
          批量导入
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="admin-invite-open"
          disabled={!canInvite}
          onClick={() => setInviteOpen(true)}
        >
          邀请用户
        </Button>
        <Button
          size="sm"
          data-testid="admin-new-user"
          disabled={!canWrite}
          onClick={openCreate}
        >
          ＋ 新建用户
        </Button>
      </div>

      {selected.size > 0 ? (
        <div className={styles.bulkbar} data-testid="admin-bulkbar">
          已选 {selected.size} 项
          <Button size="sm" disabled={!canWrite || bulkBusy}
            onClick={() => void bulkStatus("active")}>
            启用
          </Button>
          <Button size="sm" disabled={!canWrite || bulkBusy}
            onClick={() => void bulkStatus("disabled")}>
            禁用
          </Button>
          <Button size="sm" variant="danger" disabled={!canWrite || bulkBusy}
            onClick={() => void bulkDelete()}>
            删除
          </Button>
          <span className={styles.bulkNote}>逐项返回成功/失败</span>
        </div>
      ) : null}

      {usersQuery.isLoading ? <Loading label="载入用户…" /> : usersQuery.isError ? (
        <ErrorState message="用户加载失败" onRetry={() => void usersQuery.refetch()} />
      ) : users.length === 0 ? (
        <Empty
          title="暂无用户"
          action={canWrite ? { label: "新建用户", onClick: openCreate } : undefined}
        />
      ) : view === "table" ? (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th style={{ width: 34 }}>
                  <input
                    type="checkbox"
                    aria-label="全选用户"
                    data-testid="admin-select-all"
                    disabled={!canWrite}
                    checked={allPageSelected}
                    onChange={(event) => toggleAll(event.target.checked)}
                  />
                </th>
                <th style={{ width: 210 }}>用户名</th>
                <th style={{ width: 150 }}>邮箱</th>
                <th style={{ width: 100 }}>登录方式</th>
                <th style={{ width: 64 }}>专家</th>
                <th style={{ width: 130 }}>角色名称</th>
                <th style={{ width: 110 }}>权限</th>
                <th style={{ width: 64 }}>已启用</th>
                <th style={{ width: 150 }}>创建时间</th>
                <th style={{ width: 90 }}>最近登录</th>
                <th style={{ width: 80 }}>登录锁定</th>
                <th style={{ width: 100, textAlign: "right" }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {pageRows.map((row) => {
                const summary = permissionSummary(row, roles);
                return (
                  <tr
                    key={row.userId}
                    data-testid="admin-user-row"
                    className={row.status === "active" ? "" : styles.rowDisabled}
                  >
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`选择 ${row.username}`}
                        data-testid="admin-user-check"
                        disabled={!canWrite}
                        checked={selected.has(row.userId)}
                        onChange={(event) => setSelected((current) => {
                          const next = new Set(current);
                          if (event.target.checked) next.add(row.userId);
                          else next.delete(row.userId);
                          return next;
                        })}
                      />
                    </td>
                    <td>
                      <div className={styles.userCell}>
                        <UserAvatar
                          name={row.displayName}
                          username={row.username}
                          emoji={row.avatarEmoji}
                          dataUrl={row.avatarDataUrl}
                        />
                        <span className={styles.userCellText}>
                          <span className={styles.userCellName}>
                            {row.displayName}
                            {row.isOwner ? <span className={styles.youTag}>你</span> : null}
                          </span>
                          <span className={styles.userCellHandle}>@{row.username}</span>
                        </span>
                      </div>
                    </td>
                    <td className={`${styles.muted} ${styles.ellipsis}`}
                      title={row.email ?? undefined}>
                      {row.email ?? "—"}
                    </td>
                    <td className={styles.muted}>
                      {row.hasPassword
                        ? (row.mfaEnabled ? "密码 · MFA" : "密码")
                        : "—"}
                    </td>
                    <td>
                      <span className={styles.agentCount} title="该用户创建的专家">
                        <Glyph name="bot" size={13} />{row.agentCount}
                      </span>
                    </td>
                    <td>
                      <span className={`${styles.badge} ${roleTone(row.role)}`}>
                        {roleLabel(row.role)}
                      </span>
                    </td>
                    <td>
                      {summary.all ? (
                        <button
                          type="button"
                          className={styles.linkBtn}
                          data-testid="admin-user-permissions"
                          onClick={() => setPermsUser(row)}
                        >
                          全部（管理员）
                        </button>
                      ) : summary.keys.length ? (
                        <button
                          type="button"
                          className={styles.linkBtn}
                          data-testid="admin-user-permissions"
                          title={summary.keys.map(permissionLabel).join("、")}
                          onClick={() => setPermsUser(row)}
                        >
                          {summary.keys.length} 项
                        </button>
                      ) : <span className={styles.muted}>—</span>}
                    </td>
                    <td>
                      <Switch
                        checked={row.status === "active"}
                        disabled={!canWrite}
                        label={`${row.status === "active" ? "禁用" : "启用"} ${row.username}`}
                        testId="admin-user-status"
                        onChange={() => toggleStatus(row)}
                      />
                    </td>
                    <td className={`${styles.muted} ${styles.nowrap}`}>
                      {formatDateTime(row.createdAt)}
                    </td>
                    <td className={`${styles.muted} ${styles.nowrap}`}
                      title={formatDateTime(row.lastLoginAt)}>
                      {formatRelative(row.lastLoginAt)}
                    </td>
                    <td
                      className={`${styles.muted} ${styles.nowrap}`}
                      title={row.loginLockedUntil
                        ? `锁定至 ${formatDateTime(row.loginLockedUntil)}`
                        : "连续登录失败达到阈值后会临时锁定"}
                    >
                      {row.loginLockedUntil && row.loginLockedUntil * 1000 > Date.now() ? (
                        <button
                          type="button"
                          className={styles.linkBtn}
                          data-testid="admin-unlock-user"
                          disabled={!canWrite || unlockBusy === row.userId}
                          title={`锁定至 ${formatDateTime(row.loginLockedUntil)}，点击解除`}
                          onClick={() => void unlockUser(row)}
                        >
                          已锁定 · 解锁
                        </button>
                      ) : row.loginFailedAttempts > 0 ? (
                        <span title="尚未达到锁定阈值">失败 {row.loginFailedAttempts} 次</span>
                      ) : "—"}
                    </td>
                    <td>
                      <div className={styles.rowActions}>
                        <IconButton
                          icon="edit"
                          label="编辑"
                          testId="admin-edit-user"
                          onClick={() => openEdit(row)}
                        />
                        <IconButton
                          icon="key"
                          label="重置密码"
                          testId="admin-reset-password"
                          onClick={() => { setResetResult(null); setResetUser(row); }}
                        />
                        <IconButton
                          icon="trash"
                          label="删除"
                          testId="admin-delete-user"
                          danger
                          disabled={row.isOwner}
                          onClick={() => setPendingDelete({ id: row.userId, name: row.username })}
                        />
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <div className={styles.cardGrid}>
          {pageRows.map((row) => {
            const summary = permissionSummary(row, roles);
            return (
              <article
                key={row.userId}
                className={`${styles.userCard} ${
                  row.status === "active" ? "" : styles.userCardDisabled
                }`}
                data-testid="admin-user-card"
              >
                <div className={styles.cardHead}>
                  <input
                    type="checkbox"
                    className={styles.cardCheck}
                    aria-label={`选择 ${row.username}`}
                    data-testid="admin-user-check"
                    disabled={!canWrite}
                    checked={selected.has(row.userId)}
                    onChange={(event) => setSelected((current) => {
                      const next = new Set(current);
                      if (event.target.checked) next.add(row.userId);
                      else next.delete(row.userId);
                      return next;
                    })}
                  />
                  <UserAvatar
                    name={row.displayName}
                    username={row.username}
                    emoji={row.avatarEmoji}
                    dataUrl={row.avatarDataUrl}
                    size={40}
                  />
                  <span className={styles.userCellText}>
                    <span className={styles.userCellName}>
                      {row.displayName}
                      {row.isOwner ? <span className={styles.youTag}>你</span> : null}
                    </span>
                    <span className={styles.userCellHandle}>@{row.username}</span>
                  </span>
                  <span className={`${styles.badge} ${roleTone(row.role)}`}>
                    {roleLabel(row.role)}
                  </span>
                </div>
                <div className={styles.cardMeta}>
                  <div><b>邮箱</b><span>{row.email ?? "—"}</span></div>
                  <div><b>登录</b><span>{row.hasPassword ? "密码" : "—"}</span></div>
                  <div><b>专家</b><span>{row.agentCount}</span></div>
                  <div>
                    <b>权限</b>
                    <span>{summary.all ? "全部（管理员）" : `${summary.keys.length} 项`}</span>
                  </div>
                  <div><b>创建</b><span>{formatDateTime(row.createdAt)}</span></div>
                  <div><b>最近登录</b><span>{formatRelative(row.lastLoginAt)}</span></div>
                  <div>
                    <b>登录锁定</b>
                    <span>
                      {row.loginLockedUntil && row.loginLockedUntil * 1000 > Date.now()
                        ? (
                          <button
                            type="button"
                            className={styles.linkBtn}
                            data-testid="admin-unlock-user"
                            disabled={!canWrite || unlockBusy === row.userId}
                            title={`锁定至 ${formatDateTime(row.loginLockedUntil)}，点击解除`}
                            onClick={() => void unlockUser(row)}
                          >
                            已锁定 · 解锁
                          </button>
                        )
                        : row.loginFailedAttempts > 0
                          ? `失败 ${row.loginFailedAttempts} 次`
                          : "—"}
                    </span>
                  </div>
                </div>
                <div className={styles.cardFooter}>
                  <Switch
                    checked={row.status === "active"}
                    disabled={!canWrite}
                    label={`${row.status === "active" ? "禁用" : "启用"} ${row.username}`}
                    onChange={() => toggleStatus(row)}
                  />
                  <span className={styles.spacer} />
                  <IconButton icon="edit" label="编辑" testId="admin-edit-user"
                    onClick={() => openEdit(row)} />
                  <IconButton icon="key" label="重置密码" testId="admin-reset-password"
                    onClick={() => { setResetResult(null); setResetUser(row); }} />
                  <IconButton icon="trash" label="删除" testId="admin-delete-user" danger
                    disabled={row.isOwner}
                    onClick={() => setPendingDelete({ id: row.userId, name: row.username })} />
                </div>
              </article>
            );
          })}
        </div>
      )}

      {filtered.length > 0 && totalPages > 1 ? (
        <div className={styles.pager}>
          <span>第 {currentPage} / {totalPages} 页</span>
          <span className={styles.spacer} />
          <select value={pageSize}
            data-testid="admin-page-size"
            onChange={(event) => { setPageSize(Number(event.target.value)); setPage(1); }}>
            <option value={10}>10</option>
            <option value={20}>20</option>
            <option value={50}>50</option>
          </select>
          <span>条 / 页</span>
          <Button size="sm" variant="ghost" disabled={currentPage <= 1}
            onClick={() => setPage(currentPage - 1)}>
            上一页
          </Button>
          <Button size="sm" variant="ghost" disabled={currentPage >= totalPages}
            onClick={() => setPage(currentPage + 1)}>
            下一页
          </Button>
        </div>
      ) : null}

      <Drawer
        open={createOpen}
        onOpenChange={setCreateOpen}
        title="新建用户"
        description="创建后立即生效；初始密码请通过安全渠道转交。"
        width={520}
        footer={
          <>
            <Button variant="ghost" onClick={() => setCreateOpen(false)}>取消</Button>
            <Button
              data-testid="admin-create-user"
              type="submit"
              form="admin-create-form"
              loading={createUser.isPending}
              disabled={!canWrite}
            >
              创建用户
            </Button>
          </>
        }
      >
        <form id="admin-create-form" className={styles.drawerForm}
          onSubmit={(event) => void submitUser(event)}>
          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>账号信息</h3>
            <div className={styles.field}>
              <span>头像</span>
              <AvatarPicker
                value={newUser.avatar}
                onChange={(avatar) => setNewUser({ ...newUser, avatar })}
                testIdPrefix="admin-new"
                onError={onError}
              />
            </div>
            <label className={styles.field}>
              <span>用户名</span>
              <input
                data-testid="admin-new-username"
                required
                pattern="[A-Za-z0-9_-]{1,64}"
                title="1-64 位字母、数字、下划线或连字符"
                value={newUser.username}
                onChange={(event) => setNewUser({ ...newUser, username: event.target.value })}
              />
            </label>
            <label className={styles.field}>
              <span>显示名称（可选）</span>
              <input
                data-testid="admin-new-display"
                value={newUser.displayName}
                onChange={(event) => setNewUser({ ...newUser, displayName: event.target.value })}
              />
            </label>
            <label className={styles.field}>
              <span>邮箱（可选）</span>
              <input
                data-testid="admin-new-email"
                type="email"
                value={newUser.email}
                onChange={(event) => setNewUser({ ...newUser, email: event.target.value })}
              />
            </label>
            <div className={styles.field}>
              <span>目录账号</span>
              <div className={styles.tokenField}>
                <Switch
                  checked={false}
                  disabled
                  label="目录账号（LDAP 尚未接入）"
                  onChange={() => undefined}
                />
                <span className={styles.muted}>LDAP 尚未接入</span>
              </div>
              <p className={styles.hint}>
                开启后不设置本地密码，用户名须与目录登录名一致。请先保存 LDAP 配置。
              </p>
            </div>
            <PasswordField
              label="密码"
              testId="admin-new-password"
              value={newUser.password}
              onChange={(password) => setNewUser({ ...newUser, password })}
            />
            <PasswordField
              label="确认密码"
              testId="admin-new-password-confirm"
              value={newUser.confirm}
              onChange={(confirm) => setNewUser({ ...newUser, confirm })}
            />
          </section>

          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>角色与权限</h3>
            <p className={styles.hint}>用于控制某些页面或功能是否可用。</p>
            <label className={styles.field}>
              <span>角色</span>
              <select
                data-testid="admin-new-role"
                value={newUser.role}
                onChange={(event) => setNewUser({
                  ...newUser, role: event.target.value,
                })}
              >
                {roleNames.map((role) => (
                  <option key={role} value={role}>{roleLabel(role)}</option>
                ))}
              </select>
            </label>
            <p className={styles.hint}>{roleDescription(newUser.role, roles)}</p>
            <div className={styles.field}>
              <span>角色权限</span>
              <p className={styles.rolePermSummary}>
                {roleIsAdmin(newUser.role, roles)
                  ? "全部（管理员）"
                  : `跟随角色「${roleLabel(newUser.role)}」· ${
                    rolePermissions(newUser.role, roles).length
                  } 项权限`}
              </p>
              {!roleIsAdmin(newUser.role, roles) && catalog.length > 0 ? (
                <details className={styles.inlineDetails}>
                  <summary>查看权限详情</summary>
                  <div className={styles.permissionChips}>
                    {rolePermissions(newUser.role, roles).map((permission) => (
                      <span key={permission} className={styles.permissionChip}>
                        {permissionLabel(permission)}
                      </span>
                    ))}
                  </div>
                </details>
              ) : null}
            </div>
            <p className={styles.hint}>权限由角色决定，调整请到「角色管理」。</p>
          </section>

          

          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>资源使用策略</h3>
            <TokenLimitField
              enabled={newUser.tokenEnabled}
              millions={newUser.tokenMillions}
              onEnabledChange={(tokenEnabled) => setNewUser({ ...newUser, tokenEnabled })}
              onMillionsChange={(tokenMillions) => setNewUser({ ...newUser, tokenMillions })}
              testIdPrefix="admin-new"
            />
            <div className={styles.field}>
              <span>专家数量上限</span>
              <div className={styles.tokenField}>
                <Switch
                  checked={newUser.maxAgentsEnabled}
                  label="启用专家数量上限"
                  testId="admin-new-max-agents-enabled"
                  onChange={(maxAgentsEnabled) => setNewUser({
                    ...newUser, maxAgentsEnabled,
                  })}
                />
                <input
                  type="number"
                  min="1"
                  step="1"
                  data-testid="admin-new-max-agents"
                  value={newUser.maxAgents}
                  disabled={!newUser.maxAgentsEnabled}
                  onChange={(event) => setNewUser({
                    ...newUser, maxAgents: event.target.value,
                  })}
                />
                <span className={styles.muted}>个专家</span>
              </div>
              <p className={styles.hint}>该用户可创建的专家数量（不含团队）；关闭表示跟随角色策略，角色也未设置则不限制。</p>
            </div>
            <p className={styles.hint}>
              可用后端类型与存储根目录跟随所选角色的资源策略；用户级覆盖尚未接入。
            </p>
          </section>
        </form>
      </Drawer>

      <Drawer
        open={editUser !== null}
        onOpenChange={(open) => { if (!open) setEditUser(null); }}
        title={editUser ? `编辑用户 ${editUser.username}` : "编辑用户"}
        width={520}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditUser(null)}>取消</Button>
            <Button data-testid="admin-save-user" loading={updateUser.isPending}
              onClick={() => void saveEdit()}>
              保存
            </Button>
          </>
        }
      >
        <div className={styles.drawerForm}>
          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>账号信息</h3>
            <div className={styles.field}>
              <span>头像</span>
              <AvatarPicker
                value={editForm.avatar}
                onChange={(avatar) => setEditForm({ ...editForm, avatar })}
                testIdPrefix="admin-edit"
                onError={onError}
              />
            </div>
            <label className={styles.field}>
              <span>显示名称</span>
              <input data-testid="admin-edit-display" value={editForm.displayName}
                onChange={(event) => setEditForm({ ...editForm, displayName: event.target.value })} />
            </label>
            <label className={styles.field}>
              <span>邮箱</span>
              <input data-testid="admin-edit-email" type="email" value={editForm.email}
                onChange={(event) => setEditForm({ ...editForm, email: event.target.value })} />
            </label>
          </section>

          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>角色与权限</h3>
            <label className={styles.field}>
              <span>角色</span>
              <select data-testid="admin-edit-role" value={editForm.role}
                onChange={(event) => setEditForm({
                  ...editForm, role: event.target.value,
                })}>
                {roleNames.map((role) => (
                  <option key={role} value={role}>{roleLabel(role)}</option>
                ))}
              </select>
            </label>
            <p className={styles.hint}>{roleDescription(editForm.role, roles)}</p>
            <p className={styles.hint}>
              权限由角色决定；修改角色立即生效，调整权限请到「角色管理」。
            </p>
            {editUser?.permissionsOverride ? (
              <p className={styles.notice}>
                该用户存在历史单独权限设置；修改角色后会恢复为角色权限。
              </p>
            ) : null}
            <div className={styles.field}>
              <span>角色权限</span>
              <p className={styles.rolePermSummary}>
                {roleIsAdmin(editForm.role, roles)
                  ? "全部（管理员）"
                  : `跟随角色「${roleLabel(editForm.role)}」· ${
                    rolePermissions(editForm.role, roles).length
                  } 项权限`}
              </p>
              {!roleIsAdmin(editForm.role, roles) && catalog.length > 0 ? (
                <details className={styles.inlineDetails}>
                  <summary>查看权限详情</summary>
                  <div className={styles.permissionChips}>
                    {rolePermissions(editForm.role, roles).map((permission) => (
                      <span key={permission} className={styles.permissionChip}>
                        {permissionLabel(permission)}
                      </span>
                    ))}
                  </div>
                </details>
              ) : null}
            </div>
            <label className={styles.field}>
              <span>状态</span>
              <select data-testid="admin-edit-status" value={editForm.status}
                onChange={(event) => setEditForm({ ...editForm, status: event.target.value })}>
                <option value="active">已启用</option>
                <option value="disabled">已禁用</option>
              </select>
            </label>
          </section>

          

          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>资源使用策略</h3>
            {canQuota && quotasQuery.isSuccess ? (
              <TokenLimitField
                enabled={editForm.tokenEnabled}
                millions={editForm.tokenMillions}
                onEnabledChange={(tokenEnabled) => setEditForm({ ...editForm, tokenEnabled })}
                onMillionsChange={(tokenMillions) => setEditForm({ ...editForm, tokenMillions })}
                testIdPrefix="admin-edit"
              />
            ) : (
              <p className={styles.hint}>
                {canQuota ? "配额加载中…" : "当前账号无用量读取权限，无法查看或修改 Token 上限。"}
              </p>
            )}
            <div className={styles.field}>
              <span>专家数量上限</span>
              <div className={styles.tokenField}>
                <Switch
                  checked={editForm.maxAgentsEnabled}
                  label="启用专家数量上限"
                  testId="admin-edit-max-agents-enabled"
                  onChange={(maxAgentsEnabled) => setEditForm({
                    ...editForm, maxAgentsEnabled,
                  })}
                />
                <input
                  type="number"
                  min="1"
                  step="1"
                  data-testid="admin-edit-max-agents"
                  value={editForm.maxAgents}
                  disabled={!editForm.maxAgentsEnabled}
                  onChange={(event) => setEditForm({
                    ...editForm, maxAgents: event.target.value,
                  })}
                />
                <span className={styles.muted}>个专家</span>
              </div>
              <p className={styles.hint}>该用户可创建的专家数量（不含团队）；关闭表示跟随角色策略，角色也未设置则不限制。</p>
            </div>
            <p className={styles.hint}>
              可用后端类型与存储根目录跟随所选角色的资源策略；用户级覆盖尚未接入。
            </p>
          </section>
        </div>
      </Drawer>

      <Dialog
        open={inviteOpen}
        onOpenChange={setInviteOpen}
        title="邀请用户"
        description="邀请链接只显示一次；对方接受后按角色创建账号。"
        width={600}
        footer={<Button variant="secondary" onClick={() => setInviteOpen(false)}>关闭</Button>}
      >
        <form className={styles.drawerForm} onSubmit={(event) => void submitInvite(event)}>
          <label className={styles.field}>
            <span>邮箱</span>
            <input data-testid="admin-invite-email" type="email" required
              value={invite.email}
              onChange={(event) => setInvite({ ...invite, email: event.target.value })} />
          </label>
          <label className={styles.field}>
            <span>角色</span>
            <select data-testid="admin-invite-role" value={invite.role}
              onChange={(event) => setInvite({ ...invite, role: event.target.value })}>
              {roleNames.map((role) => (
                <option key={role} value={role}>{roleLabel(role)}</option>
              ))}
            </select>
          </label>
          <Button type="submit" disabled={!canInvite} loading={createInvite.isPending}
            data-testid="admin-create-invite">
            创建邀请
          </Button>
        </form>

        {inviteToken ? (
          <div className={styles.notice} data-testid="admin-invite-token">
            <strong>邀请 token 只显示一次</strong>
            <code className={styles.code}>{inviteToken}</code>
          </div>
        ) : null}

        {invitesQuery.isLoading ? <Loading label="载入邀请…" /> : invites.length === 0 ? (
          <p className={styles.hint}>还没有待处理邀请。</p>
        ) : (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead><tr><th>邮箱</th><th>角色</th><th>状态</th><th /></tr></thead>
              <tbody>
                {invites.map((row) => (
                  <tr key={row.inviteId} data-testid="admin-invite-row">
                    <td>{row.email}</td>
                    <td>{roleLabel(row.role)}</td>
                    <td className={styles.muted}>{row.status}</td>
                    <td>
                      <div className={styles.rowActions}>
                        <Button size="sm" variant="ghost"
                          disabled={!canInvite || row.status !== "pending"}
                          data-testid="admin-invite-revoke"
                          onClick={() => revokeInvite.mutate(row.inviteId, {
                            onError: (err) => onError(messageOf(err)),
                          })}>
                          撤销
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Dialog>

      <Dialog
        open={resetUser !== null}
        onOpenChange={(open) => {
          if (!open) { setResetUser(null); setResetResult(null); }
        }}
        title={resetUser ? `重置 ${resetUser.username} 的密码` : "重置密码"}
        description="用户需使用新密码重新登录；该账号的现有会话会被立即撤销。"
        footer={resetResult ? (
          <Button variant="secondary" onClick={() => {
            setResetUser(null);
            setResetResult(null);
          }}>关闭</Button>
        ) : (
          <>
            <Button variant="ghost" onClick={() => setResetUser(null)}>取消</Button>
            <Button
              data-testid="admin-reset-password-submit"
              loading={resetPassword.isPending}
              onClick={() => void confirmReset()}
            >
              重置
            </Button>
          </>
        )}
      >
        {resetResult ? (
          <div className={styles.drawerForm}>
            <p className={styles.hint}>临时密码只显示一次，请通过安全渠道转交：</p>
            <code className={styles.code} data-testid="admin-reset-password-result">
              {resetResult}
            </code>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void navigator.clipboard?.writeText(resetResult)}
            >
              复制密码
            </Button>
          </div>
        ) : (
          <p className={styles.hint}>将生成一次性临时密码并撤销该用户的全部登录会话。</p>
        )}
      </Dialog>

      <Dialog
        open={permsUser !== null}
        onOpenChange={(open) => { if (!open) setPermsUser(null); }}
        title={permsUser ? `${permsUser.displayName} 的权限` : "权限"}
        description="权限由角色决定；如需调整请到「角色管理」编辑角色。"
        footer={<Button variant="secondary" onClick={() => setPermsUser(null)}>关闭</Button>}
      >
        {perms?.all ? (
          <p className={styles.hint}>全部（管理员）：管理员自动拥有全部模块权限。</p>
        ) : perms && perms.keys.length ? (
          <div className={styles.permissionChips}>
            {perms.keys.map((permission) => (
              <span key={permission} className={styles.permissionChip}>
                {permissionLabel(permission)}
              </span>
            ))}
          </div>
        ) : <p className={styles.hint}>该用户当前没有额外权限。</p>}
      </Dialog>

      <Dialog
        open={csvOpen}
        onOpenChange={(open) => { if (open) setCsvOpen(true); else closeCsv(); }}
        title="批量导入用户"
        description="列：username,display_name,role,email；先 dry-run 预览，重复或非法行不写入。"
        width={680}
        footer={
          csvResult && !csvResult.dryRun ? (
            <Button variant="secondary" onClick={closeCsv}>完成</Button>
          ) : (
            <>
              <Button variant="ghost" onClick={closeCsv}>取消</Button>
              <Button
                data-testid="admin-csv-import"
                disabled={!canWrite || bulkBusy
                  || csvRows.filter((row) => row.verdict === "create").length === 0}
                loading={bulkBusy}
                onClick={() => void importCsv()}
              >
                确认导入（{csvRows.filter((row) => row.verdict === "create").length}）
              </Button>
            </>
          )
        }
      >
        <div className={styles.drawerForm}>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <input
              type="file"
              accept=".csv,text/csv"
              aria-label="选择 CSV"
              data-testid="admin-csv-file"
              disabled={!canWrite || (csvResult !== null && !csvResult.dryRun)}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = "";
                if (!file) return;
                void previewCsv(file);
              }}
            />
            {csvName ? <span className={styles.hint}>{csvName}</span> : null}
          </div>
          {csvRows.length > 0 ? (
            <>
              <div className={styles.notice} data-testid="admin-csv-summary">
                {csvResult && !csvResult.dryRun ? (
                  <>
                    导入结果：已创建 {csvResult.created}
                    {" · "}跳过 {csvResult.skipped}
                    {" · "}失败 {csvResult.failed.length}
                  </>
                ) : (
                  <>
                    Dry-run 结果：可创建 {csvRows.filter((r) => r.verdict === "create").length}
                    {" · "}跳过 {csvRows.filter((r) => r.verdict === "skip").length}（重复）
                    {" · "}失败 {csvRows.filter((r) => r.verdict === "fail").length}（非法）
                  </>
                )}
              </div>
              {csvResult && !csvResult.dryRun
                && csvRows.some((row) => row.temporaryPassword) ? (
                  <div className={styles.notice} data-testid="admin-csv-passwords">
                    <strong>初始密码只显示一次，请通过安全渠道转交：</strong>
                    {csvRows.filter((row) => row.temporaryPassword).map((row) => (
                      <div key={row.username}>
                        <code className={styles.mono}>{row.username}</code>
                        {" · "}
                        <code className={styles.code}>{row.temporaryPassword}</code>
                      </div>
                    ))}
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => void navigator.clipboard?.writeText(
                        csvRows.filter((row) => row.temporaryPassword)
                          .map((row) => `${row.username},${row.temporaryPassword}`)
                          .join("\n"),
                      )}
                    >
                      复制账号与初始密码
                    </Button>
                  </div>
                ) : null}
              <div className={styles.tableWrap}>
                <table className={styles.table}>
                  <thead>
                    <tr><th>行</th><th>用户</th><th>角色</th><th>结果</th><th>原因</th></tr>
                  </thead>
                  <tbody>
                    {csvRows.map((row) => (
                      <tr key={row.line} data-testid="admin-csv-row">
                        <td>{row.line}</td>
                        <td className={styles.mono}>{row.username || "—"}</td>
                        <td>{row.role || "—"}</td>
                        <td>
                          <span className={styles.badge}>{row.verdict}</span>
                        </td>
                        <td className={styles.muted}>{row.reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : null}
        </div>
      </Dialog>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
        title="确认删除用户"
        description={pendingDelete ? `将软删除 ${pendingDelete.name} 并撤销其会话。` : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)}>取消</Button>
            <Button variant="danger" data-testid="confirm-admin-delete" onClick={confirmDelete}>
              确认删除
            </Button>
          </>
        }
      >
        <p className={styles.hint}>最后一名管理员不可删除；当前登录用户不可删除自己。</p>
      </Dialog>
    </div>
  );
}
