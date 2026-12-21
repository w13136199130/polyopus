/** Admin → 用户管理: Octop-style toolbar, table/card views and drawers. */

import {
  Button, Empty, ErrorState, Loading, Switch, ViewToggle,
} from "@/components/ui";
import { useAdminUsersController } from "./useAdminUsersController";
import { AdminUsersDialogs } from "./AdminUsersDialogs";
import {
  Glyph, IconButton, roleTone,
} from "./AdminUsersShared";
import {
  formatDateTime, formatRelative, permissionLabel, permissionSummary,
  roleLabel,
} from "./userMeta";
import { UserAvatar } from "./UserAvatar";
import styles from "./AdminUsers.module.css";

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
  const c = useAdminUsersController({ canWrite, onNotice, onError, onOpenQuotas });
  const {
    usersQuery, canInvite, canQuota, search, setSearch, filtered, view, setView,
    refresh, setCsvOpen, setInviteOpen, openCreate, selected, setSelected,
    bulkBusy, bulkStatus, bulkDelete, users, openEdit, toggleStatus,
    setPermsUser, setResetUser, setResetResult, unlockBusy, unlockUser,
    setPendingDelete, currentPage, totalPages, pageSize, setPageSize, setPage,
    roles, pageRows, allPageSelected, toggleAll,
  } = c;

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

      <AdminUsersDialogs c={c} />
    </div>
  );
}
