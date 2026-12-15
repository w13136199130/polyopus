/** Admin → 用户分组: groups organise members; resource grants ship later. */

import { useMemo, useState } from "react";
import {
  Button,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  ViewToggle,
} from "@/components/ui";
import {
  useAdminUsers,
  useCreateGroup,
  useDeleteGroup,
  useGroups,
  useUpdateGroup,
} from "@/features/admin/api";
import { useGroupAccessSummary, useRevokeGrants } from "@/features/grants/api";
import type { GroupRow } from "@/lib/api/wire";
import { UserAvatar } from "./UserAvatar";
import { formatDateTime, roleLabel } from "./userMeta";
import styles from "./AdminUsers.module.css";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function GroupAvatar({ name }: { name: string }) {
  const hue = [...name].reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 360;
  return (
    <span
      className={styles.groupAvatar}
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

export function AdminGroupsPanel({
  canWrite,
  onNotice,
  onError,
}: {
  canWrite: boolean;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const groupsQuery = useGroups();
  const usersQuery = useAdminUsers();
  const createGroup = useCreateGroup();
  const updateGroup = useUpdateGroup();
  const deleteGroup = useDeleteGroup();
  const revokeGrants = useRevokeGrants();

  const [view, setView] = useState<"card" | "table">("card");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [editing, setEditing] = useState<GroupRow | null>(null);
  const [form, setForm] = useState<{
    name: string;
    description: string;
    memberIds: string[];
  }>({ name: "", description: "", memberIds: [] });
  const [memberSearch, setMemberSearch] = useState("");
  const [pendingDelete, setPendingDelete] = useState<GroupRow | null>(null);
  const [accessOpen, setAccessOpen] = useState(false);
  const [selectedGrants, setSelectedGrants] = useState<Set<string>>(new Set());
  const [accessNotice, setAccessNotice] = useState<string | null>(null);
  const [accessError, setAccessError] = useState<string | null>(null);
  const accessQuery = useGroupAccessSummary(accessOpen);

  const groups = groupsQuery.data?.items ?? [];
  const users = useMemo(
    () => usersQuery.data?.items ?? [],
    [usersQuery.data],
  );
  const userById = useMemo(
    () => new Map(users.map((user) => [user.userId, user])),
    [users],
  );
  const selected = useMemo(() => new Set(form.memberIds), [form.memberIds]);
  const visibleUsers = useMemo(() => {
    const needle = memberSearch.trim().toLowerCase();
    if (!needle) return users;
    return users.filter((user) => (
      `${user.username} ${user.displayName} ${user.email ?? ""} ${user.role}`
        .toLowerCase().includes(needle)
    ));
  }, [memberSearch, users]);

  function openCreate() {
    setEditing(null);
    setForm({ name: "", description: "", memberIds: [] });
    setMemberSearch("");
    setDrawerOpen(true);
  }

  function openEdit(group: GroupRow) {
    setEditing(group);
    setForm({
      name: group.name,
      description: group.description ?? "",
      memberIds: [...group.memberIds],
    });
    setMemberSearch("");
    setDrawerOpen(true);
  }

  function toggleMember(userId: string, checked: boolean) {
    setForm((current) => {
      const next = new Set(current.memberIds);
      if (checked) next.add(userId);
      else next.delete(userId);
      return { ...current, memberIds: [...next] };
    });
  }

  function selectVisible(checked: boolean) {
    setForm((current) => {
      const next = new Set(current.memberIds);
      for (const user of visibleUsers) {
        if (checked) next.add(user.userId);
        else next.delete(user.userId);
      }
      return { ...current, memberIds: [...next] };
    });
  }

  async function save() {
    onError("");
    const name = form.name.trim();
    if (!name) {
      onError("分组名称不能为空");
      return;
    }
    if (usersQuery.isLoading) {
      onError("成员列表还在加载，请稍后保存");
      return;
    }
    const memberIds = form.memberIds.filter((userId) => userById.has(userId));
    try {
      if (editing) {
        await updateGroup.mutateAsync({
          groupId: editing.groupId,
          name,
          description: form.description.trim(),
          userIds: memberIds,
        });
        onNotice(`已保存分组「${name}」`);
      } else {
        await createGroup.mutateAsync({
          name,
          description: form.description.trim() || undefined,
          userIds: memberIds,
        });
        onNotice(`已创建分组「${name}」`);
      }
      setDrawerOpen(false);
    } catch (err) {
      onError(messageOf(err));
    }
  }

  function openAccessSummary() {
    setSelectedGrants(new Set());
    setAccessNotice(null);
    setAccessError(null);
    setAccessOpen(true);
  }

  function toggleGrant(grantId: string, checked: boolean) {
    setSelectedGrants((current) => {
      const next = new Set(current);
      if (checked) next.add(grantId);
      else next.delete(grantId);
      return next;
    });
  }

  function revokeSelected() {
    const ids = [...selectedGrants];
    if (ids.length === 0) return;
    revokeGrants.mutate(ids, {
      onSuccess: (result) => {
        setSelectedGrants(new Set());
        const message = `已撤销 ${result.revoked} 项授权`;
        setAccessNotice(message);
        setAccessError(null);
        onNotice(message);
      },
      onError: (err) => {
        const message = messageOf(err);
        setAccessError(message);
        onError(message);
      },
    });
  }

  function confirmDelete() {
    if (!pendingDelete) return;
    const group = pendingDelete;
    deleteGroup.mutate(group.groupId, {
      onSuccess: () => onNotice(`已删除分组「${group.name}」`),
      onError: (err) => onError(messageOf(err)),
    });
    setPendingDelete(null);
  }

  const busy = createGroup.isPending || updateGroup.isPending;

  return (
    <div className={styles.panel}>
      <div className={styles.roleLegend}>
        <b>用户分组</b>
        <span>
          分组只维护成员，不直接授予权限。专家、连接器、技能包和知识库可以把资源
          共享给分组，组内成员只读使用；编辑权仍由角色和资源 owner 控制。
        </span>
      </div>

      <div className={styles.toolbar}>
        <span className={styles.count}>共 {groups.length} 个分组</span>
        <span className={styles.spacer} />
        <ViewToggle value={view} onChange={setView} testIdPrefix="admin-groups-view" />
        <Button
          size="sm"
          variant="outline"
          data-testid="admin-groups-access"
          onClick={openAccessSummary}
        >
          访问汇总
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="admin-groups-refresh"
          onClick={() => void groupsQuery.refetch()}
        >
          刷新
        </Button>
        <Button
          size="sm"
          data-testid="admin-group-new"
          disabled={!canWrite}
          onClick={openCreate}
        >
          ＋ 新建分组
        </Button>
      </div>

      {groupsQuery.isLoading ? <Loading label="载入分组…" /> : groupsQuery.isError ? (
        <ErrorState message="分组加载失败" onRetry={() => void groupsQuery.refetch()} />
      ) : groups.length === 0 ? (
        <Empty
          title="还没有用户分组"
          hint="创建分组并添加成员；资源授权会在此之后接入。"
          action={canWrite ? { label: "新建分组", onClick: openCreate } : undefined}
        />
      ) : view === "table" ? (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th style={{ width: 260 }}>分组名称</th>
                <th>描述</th>
                <th style={{ width: 100 }}>成员</th>
                <th style={{ width: 170 }}>更新时间</th>
                <th style={{ width: 150, textAlign: "right" }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {groups.map((group) => (
                <tr key={group.groupId} data-testid="admin-group-row">
                  <td>
                    <div className={styles.roleCell}>
                      <GroupAvatar name={group.name} />
                      <span className={styles.roleCellText}>
                        <span className={styles.userCellName}>{group.name}</span>
                        <small>{group.groupId}</small>
                      </span>
                    </div>
                  </td>
                  <td className={styles.muted}>{group.description || "—"}</td>
                  <td>{group.memberCount} 人</td>
                  <td className={styles.muted}>{formatDateTime(group.updatedAt)}</td>
                  <td>
                    <div className={styles.rowActions}>
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="admin-group-edit"
                        disabled={!canWrite}
                        onClick={() => openEdit(group)}
                      >
                        编辑
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        data-testid="admin-group-delete"
                        disabled={!canWrite}
                        onClick={() => setPendingDelete(group)}
                      >
                        删除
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
          {groups.map((group) => (
            <article key={group.groupId} className={styles.roleCard} data-testid="admin-group-card">
              <div className={styles.roleCardHead}>
                <GroupAvatar name={group.name} />
                <span className={styles.roleCardName}>
                  <b>{group.name}</b>
                  <small>{group.groupId}</small>
                </span>
              </div>
              <p>{group.description || "—"}</p>
              <div className={styles.roleCardMeta}>
                <span>{group.memberCount} 人</span>
                <span>更新于 {formatDateTime(group.updatedAt)}</span>
              </div>
              <div className={styles.cardFooter}>
                <span className={styles.spacer} />
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="admin-group-edit"
                  disabled={!canWrite}
                  onClick={() => openEdit(group)}
                >
                  编辑
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="admin-group-delete"
                  disabled={!canWrite}
                  onClick={() => setPendingDelete(group)}
                >
                  删除
                </Button>
              </div>
            </article>
          ))}
        </div>
      )}

      <Drawer
        open={accessOpen}
        onOpenChange={setAccessOpen}
        title="分组访问汇总"
        description="查看每个分组持有的共享授权；可勾选后批量撤销。授权过期后自动失效。"
        width={680}
        footer={(
          <>
            <span className={styles.hint}>
              已选 {selectedGrants.size} 项授权
            </span>
            <Button
              size="sm"
              variant="ghost"
              data-testid="group-access-select-all"
              disabled={!accessQuery.data?.items.length}
              onClick={() => setSelectedGrants(new Set(
                (accessQuery.data?.items ?? []).flatMap((group) =>
                  group.grants
                    .filter((grant) => !grant.expired)
                    .map((grant) => grant.grantId)),
              ))}
            >
              全选生效授权
            </Button>
            <Button
              size="sm"
              variant="danger"
              data-testid="group-access-revoke"
              loading={revokeGrants.isPending}
              disabled={!canWrite || selectedGrants.size === 0}
              onClick={revokeSelected}
            >
              撤销所选
            </Button>
          </>
        )}
      >
        {accessNotice ? (
          <div className={styles.notice} data-testid="group-access-notice">
            {accessNotice}
          </div>
        ) : null}
        {accessError ? (
          <div className={styles.accessError} role="alert">
            {accessError}
          </div>
        ) : null}
        {accessQuery.isLoading ? <Loading label="载入分组授权…" /> : accessQuery.isError ? (
          <ErrorState
            message="分组访问汇总加载失败"
            onRetry={() => void accessQuery.refetch()}
          />
        ) : (accessQuery.data?.items ?? []).length === 0 ? (
          <Empty title="还没有分组" hint="先创建分组，再把资源共享给分组。" />
        ) : (
          <div className={styles.accessGroups}>
            {(accessQuery.data?.items ?? []).map((group) => (
              <section
                key={group.groupId}
                className={styles.accessGroup}
                data-testid="group-access-card"
              >
                <div className={styles.accessGroupHead}>
                  <GroupAvatar name={group.name} />
                  <div>
                    <b>{group.name}</b>
                    <small>
                      {group.memberCount} 名成员 · {group.activeGrantCount} 项生效授权
                      {group.grantCount > group.activeGrantCount
                        ? ` · ${group.grantCount - group.activeGrantCount} 项已过期`
                        : ""}
                    </small>
                  </div>
                </div>
                <p className={styles.accessMembers}>
                  成员：{group.members.length
                    ? group.members.map((member) => member.displayName).join("、")
                    : "—"}
                </p>
                {group.grants.length === 0 ? (
                  <p className={styles.hint}>该分组暂无资源授权。</p>
                ) : (
                  <ul className={styles.accessGrantList}>
                    {group.grants.map((grant) => (
                      <li
                        key={grant.grantId}
                        className={styles.accessGrant}
                        data-testid="group-access-grant"
                      >
                        <label className={styles.accessGrantMain}>
                          <input
                            type="checkbox"
                            data-testid={`group-access-check-${grant.grantId}`}
                            checked={selectedGrants.has(grant.grantId)}
                            onChange={(event) =>
                              toggleGrant(grant.grantId, event.target.checked)}
                          />
                          <span>
                            <b>{grant.resourceType}</b>
                            <code>{grant.resourceKey}</code>
                          </span>
                        </label>
                        <span
                          className={
                            grant.expired ? styles.expiredTag : styles.activeTag
                          }
                        >
                          {grant.expired
                            ? "已过期"
                            : grant.expiresAt
                              ? `到期 ${formatDateTime(grant.expiresAt)}`
                              : "长期有效"}
                        </span>
                        <small>由 {grant.grantedByName || grant.grantedBy} 授权</small>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ))}
          </div>
        )}
      </Drawer>

      <Drawer
        open={drawerOpen}
        onOpenChange={setDrawerOpen}
        title={editing ? `编辑分组 ${editing.name}` : "新建分组"}
        description="分组只用于组织成员和后续资源授权，不改变用户角色。"
        width={560}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setDrawerOpen(false)}>取消</Button>
            <Button
              data-testid="admin-group-save"
              loading={busy}
              disabled={!canWrite || usersQuery.isLoading}
              onClick={() => void save()}
            >
              {editing ? "保存" : "创建"}
            </Button>
          </>
        )}
      >
        <div className={styles.drawerForm}>
          <label className={styles.field}>
            <span>分组 ID</span>
            <input
              data-testid="admin-group-id"
              value={editing ? editing.groupId : "保存后自动生成"}
              readOnly
            />
          </label>
          <label className={styles.field}>
            <span>分组名称</span>
            <input
              data-testid="admin-group-name"
              maxLength={64}
              value={form.name}
              placeholder="例如：研发组"
              onChange={(event) => setForm({ ...form, name: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            <span>描述</span>
            <textarea
              data-testid="admin-group-description"
              maxLength={500}
              value={form.description}
              placeholder="这个分组负责什么"
              onChange={(event) => setForm({ ...form, description: event.target.value })}
            />
          </label>

          <section className={styles.drawerSection}>
            <div className={styles.sectionHeadRow}>
              <h3 className={styles.sectionTitle}>
                成员
                <span className={styles.memberCount}>已选 {selected.size} 人</span>
              </h3>
              <div className={styles.memberActions}>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={visibleUsers.length === 0}
                  onClick={() => selectVisible(true)}
                >
                  全选当前
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setForm({ ...form, memberIds: [] })}
                >
                  清空
                </Button>
              </div>
            </div>
            <input
              className={styles.memberSearch}
              type="search"
              placeholder="搜索用户名、显示名称或邮箱"
              aria-label="搜索分组成员"
              data-testid="admin-group-member-search"
              value={memberSearch}
              onChange={(event) => setMemberSearch(event.target.value)}
            />
            {usersQuery.isLoading ? <Loading label="载入用户…" /> : usersQuery.isError ? (
              <ErrorState
                message="用户列表加载失败"
                onRetry={() => void usersQuery.refetch()}
              />
            ) : visibleUsers.length === 0 ? (
              <p className={styles.hint}>没有匹配的用户。</p>
            ) : (
              <div className={styles.memberList} data-testid="admin-group-member-list">
                {visibleUsers.map((user) => (
                  <label
                    key={user.userId}
                    className={styles.memberOption}
                    data-testid={`admin-group-member-${user.userId}`}
                  >
                    <input
                      type="checkbox"
                      checked={selected.has(user.userId)}
                      onChange={(event) => toggleMember(user.userId, event.target.checked)}
                    />
                    <UserAvatar
                      name={user.displayName}
                      username={user.username}
                      emoji={user.avatarEmoji}
                      dataUrl={user.avatarDataUrl}
                      size={28}
                    />
                    <span className={styles.userCellText}>
                      <span className={styles.userCellName}>
                        {user.displayName}
                        {user.isOwner ? <span className={styles.youTag}>Owner</span> : null}
                      </span>
                      <span className={styles.userCellHandle}>
                        @{user.username} · {roleLabel(user.role)}
                      </span>
                    </span>
                  </label>
                ))}
              </div>
            )}
          </section>
        </div>
      </Drawer>

      <Dialog
        open={pendingDelete !== null}
        onOpenChange={(open) => { if (!open) setPendingDelete(null); }}
        title="删除用户分组"
        description="分组删除后，成员关系一并移除；不会删除用户账号。"
        width={420}
        align="top"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setPendingDelete(null)}>取消</Button>
            <Button
              variant="danger"
              data-testid="admin-group-delete-confirm"
              loading={deleteGroup.isPending}
              onClick={confirmDelete}
            >
              删除
            </Button>
          </>
        )}
      >
        <p>确定删除「{pendingDelete?.name}」？资源授权接入后，分组删除也会解除对应授权。</p>
      </Dialog>
    </div>
  );
}
