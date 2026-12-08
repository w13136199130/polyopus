import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("admin: provider create, probe failure, edit and delete", async ({ page }) => {
  await login(page);
  await page.goto("/admin");
  await page.getByTestId("admin-tab-models").click();

  const name = `E2E Provider ${Date.now()}`;
  await page.getByTestId("provider-new").click();
  const dialog = page.getByRole("dialog", { name: "添加 Provider" });
  await dialog.getByTestId("provider-name").fill(name);
  await dialog.getByTestId("provider-base").fill("http://127.0.0.1:9/v1");
  await dialog.getByTestId("provider-key").fill("sk-e2e-secret");
  await dialog.getByTestId("provider-models").fill("e2e-model-a, e2e-model-b");
  await dialog.getByTestId("provider-save").click();
  await expect(page.getByText(`已添加 provider「${name}」`)).toBeVisible();

  await page.getByTestId("provider-search").fill(name);
  const row = page.getByTestId("provider-row").filter({ hasText: name });
  await expect(row).toContainText("e2e-model-a");
  await row.getByTestId("provider-probe").click();
  await expect(row).toContainText("连接失败", { timeout: 20_000 });

  await row.getByRole("button", { name: "配置" }).click();
  const edit = page.getByRole("dialog", { name: "配置 Provider" });
  await edit.getByTestId("provider-name").fill(`${name} v2`);
  await edit.getByTestId("provider-save").click();
  await expect(page.getByText(`已保存 provider「${name} v2」`)).toBeVisible();

  await page.getByTestId("provider-search").fill(`${name} v2`);
  const renamed = page.getByTestId("provider-row").filter({ hasText: `${name} v2` });
  await expect(renamed).toBeVisible();
  await renamed.getByRole("button", { name: "配置" }).click();
  const config = page.getByRole("dialog", { name: "配置 Provider" });
  await config.getByTestId("provider-delete").click();
  const confirm = page.getByRole("dialog", { name: "删除 Provider" });
  await confirm.getByRole("button", { name: "删除" }).click();
  await expect(page.getByText(`已删除 provider「${name} v2」`)).toBeVisible();
  await expect(page.getByTestId("provider-row").filter({ hasText: `${name} v2` }))
    .toHaveCount(0);
});

test("admin: model config sub-tabs keep v1.1 families honest", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=models");
  await expect(page.getByTestId("model-pool")).toBeVisible();
  await expect(page.getByTestId("provider-new")).toBeVisible();

  await page.getByTestId("admin-model-sub-voice").click();
  await expect(page).toHaveURL(/sub=voice/);
  await expect(page.getByText("语音模型随 v1.1 提供")).toBeVisible();
  await expect(page.getByTestId("provider-new")).toHaveCount(0);

  // sub-tab is URL state and survives reload
  await page.reload();
  await expect(page.getByText("语音模型随 v1.1 提供")).toBeVisible();

  await page.getByTestId("admin-model-sub-chat").click();
  await expect(page.getByTestId("provider-new")).toBeVisible();
  await expect(page.getByTestId("model-pool")).toBeVisible();
});

test("admin: storage backends and auto-backup settings", async ({ page }) => {
  await login(page);
  await page.goto("/admin");
  await page.getByTestId("admin-tab-storage").click();
  await expect(page.getByText("系统默认")).toBeVisible();
  await expect(page.getByText("实例默认工作区", { exact: true })).toBeVisible();

  const name = `E2E 本地 ${Date.now()}`;
  const root = join(tmpdir(), "polyopus-e2e-storage", String(Date.now()));
  await page.getByTestId("storage-backend-new").click();
  await page.getByTestId("storage-backend-name").fill(name);
  await page.getByTestId("storage-backend-root").fill(root);
  await page.getByTestId("storage-backend-save").click();
  await expect(page.getByText(`已添加存储后端 ${name}`)).toBeVisible();

  const card = page.getByTestId("storage-backend-card").filter({ hasText: name });
  await expect(card).toBeVisible();
  await card.getByTestId("storage-backend-probe").click();
  await expect(page.getByText(new RegExp(`${name} 探测通过`))).toBeVisible();

  await card.getByTestId("storage-backend-delete").click();
  await page.getByTestId("confirm-storage-backend-delete").click();
  await expect(page.getByText(new RegExp(`已删除存储后端 ${name}`))).toBeVisible();

  await page.getByTestId("admin-tab-app").click();
  await page.getByTestId("admin-subtab-backup").click();
  await page.getByTestId("backup-auto-enabled").check();
  await page.getByRole("button", { name: "保存设置" }).click();
  await expect(page.getByText("已保存自动备份设置")).toBeVisible();
});

test("admin: security posture and policy editor are visible", async ({ page }) => {
  await login(page);
  await page.goto("/admin");
  await page.getByTestId("admin-tab-security").click();
  await expect(page.getByText("fs.write").first()).toBeVisible();
  await expect(page.getByText(/当前策略/)).toBeVisible();

  await page.getByTestId("admin-subtab-files").click();
  await expect(page.getByText("工作区 jail 强制")).toBeVisible();

  await page.getByTestId("admin-policy-edit").click();
  const dialog = page.getByRole("dialog", { name: "编辑策略规则" });
  await expect(dialog).toBeVisible();
  await expect(dialog.locator("textarea")).toHaveValue(/r-deny-rm|r-ask-write/);
  await page.keyboard.press("Escape");
});

test("admin: overview aggregates health and quick shortcuts", async ({ page }) => {
  await login(page);
  await page.goto("/admin");
  await expect(page.getByText("活跃会话")).toBeVisible();
  await expect(page.getByText("待决 Attention")).toBeVisible();
  await expect(page.getByRole("heading", { name: "数据地图" })).toBeVisible();
  await page.getByRole("button", { name: /模型配置/ }).click();
  await expect(page.getByTestId("admin-tab-models")).toHaveAttribute(
    "aria-selected", "true",
  );
});

test("admin: plugins tab installs and toggles instance plugins", async ({ page }) => {
  await login(page);
  await page.goto("/admin");
  await page.getByTestId("admin-tab-plugins").click();
  await page.getByTestId("admin-plugin-examples").click();
  const row = page.getByTestId("admin-plugin-row").first();
  await expect(row).toBeVisible({ timeout: 15_000 });
  await row.getByTestId("admin-plugin-toggle").click();
  await expect(row).toContainText(/已启用|disabled|installed/);
});
