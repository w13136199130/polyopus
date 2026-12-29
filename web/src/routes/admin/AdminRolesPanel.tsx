/** Admin → 角色管理: role templates with permission picker. */
import { apiErrorMessage } from "@/lib/api/client";

import { useMemo, useState } from "react";
import {
  Button,
  Drawer,
  ErrorState,
  Loading,
  ViewToggle,
} from "@/components/ui";
import { useCan } from "@/lib/auth/permissions";
import { adminUsersText, useAdminUsersT } from "@/lib/adminUsersI18n";
import {
  useCreateRole,
  useDeleteRole,
  useRoles,
  useUpdateRole,
} from "@/features/admin/api";
import type { RoleRow } from "@/lib/api/wire";
import {
  PERMISSION_DEPENDENT_WRITES,
  PERMISSION_GROUPS,
  PERMISSION_IMPLIED_READ,
  roleDescription,
  roleIsAdmin,
  roleLabel,
} from "./userMeta";
import styles from "./AdminUsers.module.css";

function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

function RoleAvatar({ name }: { name: string }) {
  const hue = [...name].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 360;
  return (
    <span
      className={styles.roleAvatar}
      style={{
        background: `hsl(${hue} 55% 93%)`,
        color: `hsl(${hue} 45% 34%)`,
      }}
      aria-hidden="true"
    >
      {(name.trim() || "?").slice(0, 1).toUpperCase()}
    </span>
  );
}

function permissionCount(role: RoleRow): string {
  if (role.permissions.includes("*")) return adminUsersText("全部（管理员）");
  return adminUsersText("{n} 项", { n: role.permissions.length });
}

function policySummary(role: RoleRow): string {
  const parts: string[] = [];
  if (role.maxAgents) parts.push(adminUsersText("专家 ≤ {n}", { n: role.maxAgents }));
  if (role.monthlyTokenLimit) {
    const millions = role.monthlyTokenLimit / 1_000_000;
    parts.push(adminUsersText("Token {n}M/月", {
      n: Number.isInteger(millions) ? millions : millions.toFixed(1),
    }));
  }
  if (role.allowedBackendTypes.length) {
    parts.push(role.allowedBackendTypes.join(" / "));
  }
  if (role.storageRoots.length) {
    parts.push(adminUsersText("{n} 个存储根", { n: role.storageRoots.length }));
  }
  return parts.length ? parts.join(" · ") : adminUsersText("不限制");
}

export function AdminRolesPanel({
  onNotice,
  onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminUsersT();
  const rolesQuery = useRoles();
  const canWrite = useCan("admin:write");
  const createRole = useCreateRole();
  const updateRole = useUpdateRole();
  const deleteRole = useDeleteRole();

  const [view, setView] = useState<"card" | "table">("card");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editing, setEditing] = useState<RoleRow | null>(null);
  const [form, setForm] = useState<{
    name: string;
    description: string;
    permissions: string[];
    maxAgents: string;
    monthlyTokenLimit: string;
    allowedBackendTypes: string[];
    storageRoots: string;
  }>({
    name: "", description: "", permissions: [],
    maxAgents: "", monthlyTokenLimit: "",
    allowedBackendTypes: [], storageRoots: "",
  });
  const [pendingDelete, setPendingDelete] = useState<RoleRow | null>(null);

  const roles = rolesQuery.data?.items ?? [];
  const catalog = useMemo(() => rolesQuery.data?.catalog ?? [], [rolesQuery.data]);
  const groups = useMemo(
    () => PERMISSION_GROUPS.map((group) => ({
      label: group.label,
      permissions: group.permissions.filter(([key]) => catalog.includes(key)),
    })).filter((group) => group.permissions.length > 0),
    [catalog],
  );

  function openCreate() {
    setEditing(null);
    setForm({
      name: "", description: "", permissions: [],
      maxAgents: "", monthlyTokenLimit: "",
      allowedBackendTypes: [], storageRoots: "",
    });
    setDrawerOpen(true);
  }

  function openEdit(role: RoleRow) {
    setEditing(role);
    setForm({
      name: role.name,
      description: role.builtin
        ? roleDescription(role.name, roles)
        : (role.description ?? ""),
      permissions: role.permissions.filter((permission) => permission !== "*"),
      maxAgents: role.maxAgents ? String(role.maxAgents) : "",
      monthlyTokenLimit: role.monthlyTokenLimit
        ? String(role.monthlyTokenLimit / 1_000_000)
        : "",
      allowedBackendTypes: [...role.allowedBackendTypes],
      storageRoots: role.storageRoots.join("\n"),
    });
    setDrawerOpen(true);
  }

  function togglePermission(key: string, checked: boolean) {
    setForm((current) => {
      const next = new Set(current.permissions);
      if (checked) {
        next.add(key);
        const read = PERMISSION_IMPLIED_READ[key];
        if (read) next.add(read);
      } else {
        next.delete(key);
        for (const write of PERMISSION_DEPENDENT_WRITES[key] ?? []) next.delete(write);
      }
      return { ...current, permissions: [...next] };
    });
  }

  function toggleGroup(keys: string[], selectAll: boolean) {
    setForm((current) => {
      const next = new Set(current.permissions);
      for (const key of keys) {
        if (selectAll) next.add(key);
        else next.delete(key);
      }
      return { ...current, permissions: [...next] };
    });
  }

  async function save() {
    onError("");
    const name = form.name.trim();
    const adminRole = editing ? roleIsAdmin(editing.name, roles) : false;
    if (!name) {
      onError(ct("角色名称不能为空"));
      return;
    }
    if (!adminRole && form.permissions.length === 0) {
      onError(ct("至少选择一个权限"));
      return;
    }
    const maxAgents = form.maxAgents.trim()
      ? Number(form.maxAgents)
      : null;
    if (maxAgents !== null && (!Number.isInteger(maxAgents) || maxAgents < 1)) {
      onError(ct("专家数量上限需为正整数，留空表示不限制"));
      return;
    }
    const tokenMillions = form.monthlyTokenLimit.trim()
      ? Number(form.monthlyTokenLimit)
      : null;
    if (
      tokenMillions !== null
      && (!Number.isFinite(tokenMillions) || tokenMillions <= 0)
    ) {
      onError(ct("Token 上限需大于 0，留空表示不限制"));
      return;
    }
    const monthlyTokenLimit = tokenMillions === null
      ? null
      : Math.round(tokenMillions * 1_000_000);
    const storageRoots = form.storageRoots
      .split(/\r?\n/)
      .map((item) => item.trim())
      .filter(Boolean);
    const policy = adminRole ? {} : {
      maxAgents,
      monthlyTokenLimit,
      allowedBackendTypes: form.allowedBackendTypes,
      storageRoots,
    };
    try {
      if (editing) {
        await updateRole.mutateAsync({
          roleId: editing.id,
          ...(editing.builtin ? {} : { name }),
          description: form.description.trim(),
          permissions: adminRole ? undefined : form.permissions,
          ...policy,
        });
        onNotice(ct("已保存角色「{name}」", { name: roleLabel(editing.name) }));
      } else {
        await createRole.mutateAsync({
          name,
          description: form.description.trim() || undefined,
          permissions: form.permissions,
          ...policy,
        });
        onNotice(ct("已创建角色「{name}」", { name }));
      }
      setDrawerOpen(false);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    const role = pendingDelete;
    deleteRole.mutate(role.id, {
      onSuccess: () => onNotice(ct("已删除角色「{name}」", { name: role.name })),
      onError: (err) => onError(messageOf(err)),
    });
    setPendingDelete(null);
  }

  const busy = createRole.isPending || updateRole.isPending;
  const policyLocked = editing ? roleIsAdmin(editing.name, roles) : false;

  function toggleBackend(kind: string, checked: boolean) {
    setForm((current) => ({
      ...current,
      allowedBackendTypes: checked
        ? [...new Set([...current.allowedBackendTypes, kind])]
        : current.allowedBackendTypes.filter((item) => item !== kind),
    }));
  }

  return (
    <div className={styles.panel}>
      <div className={styles.roleLegend}>
        <b>{ct("角色管理")}</b>
        <span>
          {ct("角色定义菜单、功能权限和资源使用策略，修改后立即影响其成员。用户新建/编辑时只需选择角色。内置角色可调整描述、权限和策略，但不能重命名或删除；管理员角色固定为全部权限且不限制资源。")}
        </span>
      </div>

      <div className={styles.toolbar}>
        <span className={styles.count}>{ct("共 {n} 个角色", { n: roles.length })}</span>
        <span className={styles.spacer} />
        <ViewToggle value={view} onChange={setView} testIdPrefix="admin-roles-view" />
        <Button
          size="sm"
          variant="outline"
          data-testid="admin-roles-refresh"
          onClick={() => void rolesQuery.refetch()}
        >
          {ct("刷新")}
        </Button>
        <Button
          size="sm"
          data-testid="admin-role-new"
          disabled={!canWrite}
          onClick={openCreate}
        >
          ＋ {ct("新建角色")}
        </Button>
      </div>

      {rolesQuery.isLoading ? <Loading label={ct("载入角色…")} /> : rolesQuery.isError ? (
        <ErrorState message={ct("角色加载失败")} onRetry={() => void rolesQuery.refetch()} />
      ) : view === "table" ? (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th style={{ width: 240 }}>{ct("角色名称")}</th>
                <th>{ct("角色描述")}</th>
                <th style={{ width: 100 }}>{ct("用户")}</th>
                <th style={{ width: 130 }}>{ct("权限")}</th>
                <th style={{ width: 110 }}>{ct("资源策略")}</th>
                <th style={{ width: 150, textAlign: "right" }}>{ct("操作")}</th>
              </tr>
            </thead>
            <tbody>
              {roles.map((role) => (
                <tr key={role.id} data-testid="admin-role-row">
                  <td>
                    <div className={styles.roleCell}>
                      <RoleAvatar name={roleLabel(role.name)} />
                      <span className={styles.roleCellText}>
                        <span className={styles.userCellName}>
                          {roleLabel(role.name)}
                          {role.builtin ? <span className={styles.badge}>{ct("内置")}</span> : null}
                        </span>
                      </span>
                    </div>
                  </td>
                  <td className={styles.muted}>
                    {role.builtin
                      ? roleDescription(role.name, roles)
                      : (role.description ?? "—")}
                  </td>
                  <td>{ct("{n} 人", { n: role.userCount })}</td>
                  <td>{permissionCount(role)}</td>
                  <td className={styles.muted} title={policySummary(role)}>
                    {policySummary(role)}
                  </td>
                  <td>
                    <div className={styles.rowActions}>
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="admin-role-edit"
                        disabled={!canWrite}
                        title={ct("编辑")}
                        onClick={() => openEdit(role)}
                      >
                        {ct("编辑")}
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="admin-role-delete"
                        disabled={!canWrite || role.builtin || role.userCount > 0}
                        title={
                          role.builtin
                            ? ct("内置角色不能删除")
                            : role.userCount > 0
                              ? ct("仍有成员使用该角色，不能删除")
                              : ct("删除")
                        }
                        onClick={() => setPendingDelete(role)}
                      >
                        {ct("删除")}
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className={styles.roleCardGrid}>
          {roles.map((role) => (
            <article key={role.id} className={styles.roleCard} data-testid="admin-role-card">
              <div className={styles.roleCardHead}>
                <RoleAvatar name={roleLabel(role.name)} />
                <span className={styles.roleCardName}>
                  <b>{roleLabel(role.name)}</b>
                </span>
                {role.builtin ? <span className={styles.badge}>{ct("内置")}</span> : null}
              </div>
              <p>
                {role.builtin
                  ? roleDescription(role.name, roles)
                  : (role.description ?? "—")}
              </p>
              <div className={styles.roleCardMeta}>
                <span>{ct("{n} 人", { n: role.userCount })}</span>
                <span>{permissionCount(role)}</span>
                <span>{policySummary(role)}</span>
              </div>
              <div className={styles.cardFooter}>
                <span className={styles.spacer} />
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="admin-role-edit"
                  disabled={!canWrite}
                  onClick={() => openEdit(role)}
                >
                  {ct("编辑")}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="admin-role-delete"
                  disabled={!canWrite || role.builtin || role.userCount > 0}
                  onClick={() => setPendingDelete(role)}
                >
                  {ct("删除")}
                </Button>
              </div>
            </article>
          ))}
        </div>
      )}

      <Drawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        title={editing
          ? ct("编辑角色 {name}", { name: roleLabel(editing.name) })
          : ct("新建角色")}
        description={
          editing
            ? ct("修改权限会影响跟随该角色的用户。")
            : ct("角色只提供权限模板；创建后可在用户上选择。")
        }
        width={520}
        footer={
          <>
            <Button variant="ghost" onClick={() => setDrawerOpen(false)}>{ct("取消")}</Button>
            <Button
              data-testid="admin-role-save"
              loading={busy}
              disabled={!canWrite}
              onClick={() => void save()}
            >
              {editing ? ct("保存") : ct("创建")}
            </Button>
          </>
        }
      >
        <div className={styles.drawerForm}>
          <label className={styles.field}>
            <span>{ct("角色名称")}</span>
            <input
              data-testid="admin-role-name"
              maxLength={64}
              value={form.name}
              readOnly={Boolean(editing?.builtin)}
              onChange={(event) => setForm({ ...form, name: event.target.value })}
            />
            {editing?.builtin ? (
              <p className={styles.hint}>{ct("内置角色名称不可修改。")}</p>
            ) : null}
          </label>
          <label className={styles.field}>
            <span>{ct("角色描述")}</span>
            <textarea
              data-testid="admin-role-description"
              maxLength={500}
              value={form.description}
              onChange={(event) => setForm({ ...form, description: event.target.value })}
            />
          </label>
          <p className={styles.notice}>
            {editing?.builtin
              ? ct("内置角色可以调整描述和权限，但不能重命名或删除；管理员角色固定拥有全部权限。")
              : ct("自定义角色只提供权限和资源策略；账号类型在用户上单独设置。修改角色后，跟随该角色的用户会立即生效。")}
          </p>

          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>{ct("权限")}</h3>
            <p className={styles.hint}>
              {ct("菜单权限控制左侧菜单是否显示；功能权限控制页面内操作。勾选功能权限会自动带上对应菜单权限。")}
            </p>
            {editing && roleIsAdmin(editing.name, roles) ? (
              <p className={styles.hint}>{ct("全部（管理员）：管理员自动拥有全部模块权限，不能单独调整。")}</p>
            ) : catalog.length === 0 ? (
              <p className={styles.hint}>{ct("暂无可用权限项。")}</p>
            ) : (
              <div className={styles.permPicker}>
                {groups.map((group) => {
                  const keys = group.permissions.map(([key]) => key);
                  const selected = keys.filter((key) => form.permissions.includes(key)).length;
                  const allSelected = selected === keys.length;
                  return (
                    <details
                      key={group.label}
                      className={styles.permGroupDetails}
                      data-testid={`admin-role-group-${group.label}`}
                    >
                      <summary>
                        <span>{ct(group.label)}</span>
                        <span className={styles.permGroupCount}>
                          {selected}/{keys.length}
                        </span>
                      </summary>
                      <div className={styles.permGroupBody}>
                        <div className={styles.permGroupHead}>
                          <span>{allSelected ? ct("已全选") : ct("选择该组的菜单/功能")}</span>
                          <button
                            type="button"
                            onClick={() => toggleGroup(keys, !allSelected)}
                          >
                            {allSelected ? ct("清空") : ct("全选")}
                          </button>
                        </div>
                        <div className={styles.permGrid}>
                          {group.permissions.map(([key, label, kind]) => {
                            const checked = form.permissions.includes(key);
                            return (
                              <label
                                key={key}
                                className={`${styles.permOption} ${
                                  checked ? styles.permOptionSelected : ""
                                }`}
                                data-testid={`admin-role-perm-${key}`}
                                title={key}
                              >
                                <input
                                  type="checkbox"
                                  checked={checked}
                                  onChange={(event) =>
                                    togglePermission(key, event.target.checked)}
                                />
                                <span>{ct(label)}</span>
                                <em className={styles.permKind}>
                                  {kind === "menu" ? ct("菜单") : ct("功能")}
                                </em>
                              </label>
                            );
                          })}
                        </div>
                      </div>
                    </details>
                  );
                })}
              </div>
            )}
            <p className={styles.hint}>
              {ct("已选 {n} 项；内置「管理员」角色自动拥有全部权限，无需勾选。", {
                n: form.permissions.length,
              })}
            </p>
          </section>

          <section className={styles.drawerSection}>
            <h3 className={styles.sectionTitle}>{ct("资源使用策略")}</h3>
            <p className={styles.hint}>
              {ct("用户级覆盖优先；用户没有单独设置时跟随角色。多个角色并存时取最宽松的策略。管理员角色固定不限制。")}
            </p>
            <label className={styles.field}>
              <span>{ct("专家数量上限")}</span>
              <input
                type="number"
                min="1"
                step="1"
                data-testid="admin-role-max-agents"
                value={form.maxAgents}
                disabled={policyLocked}
                placeholder={ct("留空不限制")}
                onChange={(event) => setForm({
                  ...form, maxAgents: event.target.value,
                })}
              />
              <p className={styles.hint}>{ct("该角色用户可创建的专家数量（不含团队）。")}</p>
            </label>
            <label className={styles.field}>
              <span>{ct("Token 使用上限（百万 / 月）")}</span>
              <input
                type="number"
                min="0.1"
                step="0.1"
                data-testid="admin-role-token-limit"
                value={form.monthlyTokenLimit}
                disabled={policyLocked}
                placeholder={ct("留空不限制")}
                onChange={(event) => setForm({
                  ...form, monthlyTokenLimit: event.target.value,
                })}
              />
              <p className={styles.hint}>
                {ct("该角色用户所有专家累计的输入 + 输出 token；用户显式配额优先。")}
              </p>
            </label>
            <div className={styles.field}>
              <span>{ct("可用后端类型")}</span>
              <div className={styles.backendOptions} data-testid="admin-role-backends">
                {([
                  ["local", ct("本地目录"), ct("专家工作区保存在服务器本机目录")],
                  ["s3", ct("S3 兼容存储"), ct("专家工作区保存在对象存储")],
                ] as const).map(([kind, label, description]) => {
                  const checked = form.allowedBackendTypes.includes(kind);
                  return (
                    <label
                      key={kind}
                      className={`${styles.backendOption} ${
                        checked ? styles.backendOptionOn : ""
                      }`}
                      data-testid={`admin-role-backend-option-${kind}`}
                    >
                      <input
                        type="checkbox"
                        data-testid={`admin-role-backend-${kind}`}
                        checked={checked}
                        disabled={policyLocked}
                        onChange={(event) =>
                          toggleBackend(kind, event.target.checked)}
                      />
                      <span>
                        <b>{label}</b>
                        <small>{description}</small>
                      </span>
                    </label>
                  );
                })}
              </div>
              <p className={styles.hint}>{ct("全部不勾选表示不限制；限制后创建专家必须选择允许的后端。")}</p>
            </div>
            <label className={styles.field}>
              <span>{ct("允许的存储根目录")}</span>
              <textarea
                data-testid="admin-role-storage-roots"
                rows={3}
                value={form.storageRoots}
                disabled={policyLocked}
                placeholder={ct("每行一个绝对路径，例如：\n/data/experts")}
                onChange={(event) => setForm({
                  ...form, storageRoots: event.target.value,
                })}
              />
              <p className={styles.hint}>
                {ct("仅对本地后端生效；留空不限制，配置后本地根目录必须位于其一之下。")}
              </p>
            </label>
          </section>
        </div>
      </Drawer>

      <Drawer
        open={pendingDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
        title={pendingDelete
          ? ct("删除角色「{name}」？", { name: roleLabel(pendingDelete.name) })
          : ct("删除角色")}
        description={ct("只有没有成员的自定义角色可以删除；已创建的用户不会受影响。")}
        width={440}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="admin-role-delete-confirm"
              loading={deleteRole.isPending}
              onClick={() => void confirmDelete()}
            >
              {ct("确认删除")}
            </Button>
          </>
        }
      >
        <p className={styles.hint}>{ct("删除后该角色从用户分配列表中消失。")}</p>
      </Drawer>
    </div>
  );
}
