import { expect, test } from "@playwright/test";

/** V1-04: admin user CRUD, role assignment and invite lifecycle. */

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("admin: create user, change role, delete", async ({ page }) => {
  await login(page);
  await page.goto("/admin");

  const name = `e2e-user-${Date.now()}`;
  await page.getByTestId("admin-new-user").click();
  const dialog = page.getByRole("dialog", { name: "新建用户" });
  await dialog.getByTestId("admin-new-username").fill(name);
  await dialog.getByTestId("admin-new-email").fill(`${name}@example.com`);
  await dialog.getByTestId("admin-new-password").fill("e2e-password");
  await dialog.getByTestId("admin-new-password-confirm").fill("e2e-password");
  await dialog.getByTestId("admin-create-user").click();
  await expect(dialog).toHaveCount(0);

  await page.getByTestId("admin-user-search").fill(name);
  const row = page.getByTestId("admin-user-row").filter({ hasText: name });
  await expect(row).toBeVisible();
  await expect(row).toContainText(`${name}@example.com`);

  await row.getByTestId("admin-edit-user").click();
  const edit = page.getByRole("dialog", { name: /编辑用户/ });
  await edit.getByTestId("admin-edit-role").selectOption("auditor");
  await edit.getByTestId("admin-save-user").click();
  await expect(row).toContainText("只读审计");

  await row.getByTestId("admin-delete-user").click();
  await page.getByTestId("confirm-admin-delete").click();
  await expect(row).toHaveCount(0);
});

test("admin: reset password shows a one-time temporary password", async ({ page }) => {
  await login(page);
  const name = `reset-user-${Date.now()}`;
  const created = await page.request.post("/api/v1/users", {
    data: { username: name, password: "reset-pass-1", roles: ["member"] },
  });
  expect(created.ok()).toBe(true);

  await page.goto("/admin");
  await page.getByTestId("admin-user-search").fill(name);
  const row = page.getByTestId("admin-user-row").filter({ hasText: name });
  await expect(row).toBeVisible();
  await row.getByTestId("admin-reset-password").click();
  const dialog = page.getByRole("dialog", { name: new RegExp(`重置 ${name}`) });
  await dialog.getByTestId("admin-reset-password-submit").click();
  await expect(dialog.getByTestId("admin-reset-password-result")).toBeVisible();
  await expect(dialog.getByTestId("admin-reset-password-result")).not.toHaveText("");
});

test("admin: create, edit and delete a custom role", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=users&sub=roles");

  const name = `客服-${Date.now()}`;
  await page.getByTestId("admin-role-new").click();
  const dialog = page.getByRole("dialog", { name: "新建角色" });
  await dialog.getByTestId("admin-role-name").fill(name);
  await dialog.getByTestId("admin-role-group-对话").locator("summary").click();
  await dialog.getByTestId("admin-role-perm-chat:read").click();
  await dialog.getByTestId("admin-role-group-任务").locator("summary").click();
  await dialog.getByTestId("admin-role-perm-ticket:read").click();
  await dialog.getByTestId("admin-role-max-agents").fill("2");
  await dialog.getByTestId("admin-role-token-limit").fill("1.5");
  await dialog.getByTestId("admin-role-backend-local").check();
  await dialog.getByTestId("admin-role-save").click();
  await expect(page.getByText(`已创建角色「${name}」`)).toBeVisible();

  const row = page.getByTestId("admin-role-card").filter({ hasText: name });
  await expect(row).toBeVisible();
  await expect(row).toContainText("2 项");
  await expect(row).toContainText("专家 ≤ 2");
  await expect(row).toContainText("Token 1.5M/月");
  await row.getByTestId("admin-role-edit").click();
  const edit = page.getByRole("dialog", { name: new RegExp(`编辑角色 ${name}`) });
  await edit.getByTestId("admin-role-group-Token 统计").locator("summary").click();
  await edit.getByTestId("admin-role-perm-usage:read").click();
  await edit.getByTestId("admin-role-max-agents").fill("3");
  await edit.getByTestId("admin-role-save").click();
  await expect(row).toContainText("3 项");
  await expect(row).toContainText("专家 ≤ 3");

  await row.getByTestId("admin-role-delete").click();
  await page.getByTestId("admin-role-delete-confirm").click();
  await expect(row).toHaveCount(0);
});

test("admin: builtin roles can be opened and edited, but not deleted", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=users&sub=roles");

  const member = page.getByTestId("admin-role-card").filter({ hasText: "成员" });
  await member.getByTestId("admin-role-edit").click();
  const dialog = page.getByRole("dialog", { name: /编辑角色/ });
  await expect(dialog.getByTestId("admin-role-name")).toHaveAttribute("readonly", "");
  await dialog.getByTestId("admin-role-description").fill("普通成员（已调整）");
  await dialog.getByTestId("admin-role-save").click();
  await expect(page.getByText(/已保存角色/)).toBeVisible();
  await expect(member.getByTestId("admin-role-delete")).toBeDisabled();

  const admin = page.getByTestId("admin-role-card").filter({ hasText: "管理员" });
  await admin.getByTestId("admin-role-edit").click();
  await expect(page.getByText(/不能单独调整/)).toBeVisible();
  await expect(page.getByTestId("admin-role-max-agents")).toBeDisabled();
});

test("admin: create and revoke an invite", async ({ page }) => {
  await login(page);
  await page.goto("/admin");

  const email = `e2e-${Date.now()}@example.com`;
  await page.getByTestId("admin-invite-open").click();
  const dialog = page.getByRole("dialog", { name: "邀请用户" });
  await dialog.getByTestId("admin-invite-email").fill(email);
  await dialog.getByTestId("admin-create-invite").click();

  await expect(dialog.getByTestId("admin-invite-token")).toBeVisible();
  const row = dialog.getByTestId("admin-invite-row").filter({ hasText: email });
  await expect(row).toBeVisible();
  await row.getByTestId("admin-invite-revoke").click();
  await expect(row).toContainText("revoked");
});

/** P2-7: quotas (users toolbar entry), audit (security sub-tab), backup (app). */
test("admin: quota create/edit, audit filter, backup create", async ({ page }) => {
  await login(page);
  await page.goto("/admin");

  // quotas: create a user quota, then edit its limit inline
  await page.getByTestId("admin-quotas-open").click();
  await page.getByTestId("quota-scope-id").fill("us_console_e2e");
  await page.getByTestId("quota-limit").fill("5");
  await page.getByTestId("quota-create").click();
  const quotaRow = page.getByTestId("quota-row").filter({ hasText: "us_console_e2e" });
  await expect(quotaRow).toBeVisible({ timeout: 10_000 });
  await quotaRow.getByTestId("quota-edit").click();
  await quotaRow.getByTestId("quota-limit-edit").fill("0");
  await quotaRow.getByTestId("quota-save").click();
  await expect(page.getByText("已更新限额")).toBeVisible();
  await expect(quotaRow).toContainText("不限");

  // audit: create one explicit user event so the filter is independent of order
  const auditUser = `audit_${Date.now()}`;
  const createdUser = await page.request.post("/api/v1/users", {
    data: { username: auditUser, password: "audit-pw-12", roles: ["member"] },
  });
  expect(createdUser.ok()).toBeTruthy();
  await page.goto("/admin?tab=security");
  await page.getByTestId("admin-subtab-audit").click();
  await page.getByTestId("audit-action").selectOption("user.create");
  await page.getByTestId("audit-filter").click();
  await expect(page.getByTestId("audit-row").first()).toBeVisible({
    timeout: 10_000,
  });
  await expect(page.getByTestId("audit-row").first()).toContainText("创建用户");

  // backup: create -> ready in 应用设置 / 备份与恢复
  await page.goto("/admin?tab=app");
  await page.getByTestId("admin-subtab-backup").click();
  await page.getByTestId("backup-create").click();
  const backupRow = page.getByTestId("backup-row").first();
  await expect(backupRow.locator("span", { hasText: "ready" })).toBeVisible({
    timeout: 20_000,
  });
});

/** admin-bulk 原型: 批量禁用逐项结果 + CSV dry-run 预览（重复行跳过）。 */
test("admin: bulk disable and CSV dry-run preview", async ({ page }) => {
  await login(page);
  await page.goto("/admin");

  // create two throwaway users
  const stamp = Date.now();
  for (const name of [`bulk-a-${stamp}`, `bulk-b-${stamp}`]) {
    const created = await page.request.post("/api/v1/users", {
      data: { username: name, password: "bulk-pass-1", roles: ["member"] },
    });
    expect(created.ok()).toBe(true);
  }
  await page.reload();

  // select ONLY the throwaway users — disabling the session owner would
  // revoke our own session (correct behavior, but it ends the test)
  for (const name of [`bulk-a-${stamp}`, `bulk-b-${stamp}`]) {
    await page.getByTestId("admin-user-search").fill(name);
    await page.locator('[data-testid="admin-user-row"]', { hasText: name })
      .getByTestId("admin-user-check").check();
  }
  await page.getByTestId("admin-user-search").fill("");
  await expect(page.getByTestId("admin-bulkbar")).toContainText("已选 2 项");
  await page.getByTestId("admin-bulkbar").getByRole("button", { name: "禁用" }).click();
  await expect(page.getByText(/批量禁用：成功 2 · 失败 0/)).toBeVisible({
    timeout: 30_000,
  });

  // CSV dry-run: one new row (create) + one duplicate (skip)
  const csv = `username,display_name,role,email\n`
    + `csv-user-${stamp},CSV User,member,csv@example.com\n`
    + `admin,Admin,admin,admin@example.com\n`;
  await page.getByTestId("admin-csv-open").click();
  const dialog = page.getByRole("dialog", { name: "批量导入用户" });
  await dialog.getByTestId("admin-csv-file").setInputFiles({
    name: "users.csv", mimeType: "text/csv", buffer: Buffer.from(csv, "utf-8"),
  });
  await expect(dialog.getByTestId("admin-csv-summary")).toContainText("可创建 1", {
    timeout: 10_000,
  });
  await expect(dialog.getByTestId("admin-csv-summary")).toContainText("跳过 1");
  const rows = dialog.getByTestId("admin-csv-row");
  await expect(rows).toHaveCount(2);

  // confirm import: the create row lands; the duplicate never does
  await dialog.getByTestId("admin-csv-import").click();
  await expect(page.getByText(/CSV 导入：成功 1 · 失败 0/)).toBeVisible({
    timeout: 30_000,
  });
  await expect(dialog.getByTestId("admin-csv-passwords"))
    .toContainText(`csv-user-${stamp}`);
});
