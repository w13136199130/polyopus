import {
  Button, Dialog, Drawer, Loading, Switch,
} from "@/components/ui";
import {
  AvatarPicker, PasswordField, TokenLimitField, messageOf, rolePermissions,
} from "./AdminUsersShared";
import type { AdminUsersController } from "./useAdminUsersController";
import {
  permissionLabel, roleDescription, roleIsAdmin, roleLabel,
} from "./userMeta";
import styles from "./AdminUsers.module.css";

export function AdminUsersDialogs({ c }: { c: AdminUsersController }) {
  const {
    canWrite, onError, createOpen, setCreateOpen, createUser, newUser,
    setNewUser, roleNames, roles, catalog, submitUser, editUser, setEditUser,
    editForm, setEditForm, saveEdit, updateUser, canQuota, quotasQuery,
    inviteOpen, setInviteOpen, invite, setInvite, inviteToken, invites,
    invitesQuery, canInvite, createInvite, submitInvite, revokeInvite,
    resetUser, setResetUser, resetResult, setResetResult, resetPassword,
    confirmReset, permsUser, perms, setPermsUser, csvOpen, setCsvOpen,
    csvResult, csvRows, csvName, bulkBusy, importCsv, previewCsv, closeCsv,
    pendingDelete, setPendingDelete, confirmDelete,
  } = c;
  return (
    <>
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
    </>
  );
}
