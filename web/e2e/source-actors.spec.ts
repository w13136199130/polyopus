import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("admin: create, link and deactivate an external identity mapping", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=users&sub=actors");
  await expect(page.getByTestId("admin-subtab-actors"))
    .toHaveAttribute("aria-selected", "true");

  const stamp = Date.now();
  const externalId = `e2e_actor_${stamp}`;
  const name = `E2E 外部 ${stamp}`;
  await page.getByTestId("source-actor-new").click();
  const drawer = page.getByRole("dialog", { name: "新建外部身份映射" });
  await drawer.getByTestId("source-actor-source-kind").fill("webhook");
  await drawer.getByTestId("source-actor-external-id").fill(externalId);
  await drawer.getByTestId("source-actor-display-name").fill(name);
  await drawer.getByTestId("source-actor-linked-select").selectOption({ index: 1 });
  await drawer.getByTestId("source-actor-save").click();
  await expect(page.getByText(`已创建外部身份「${name}」`)).toBeVisible();

  const row = page.getByTestId("source-actor-row").filter({ hasText: externalId });
  await expect(row).toBeVisible();
  await expect(row.getByTestId("source-actor-linked-user")).toContainText("@admin");

  await row.getByTestId("source-actor-edit").click();
  const edit = page.getByRole("dialog", { name: `编辑外部身份 ${externalId}` });
  await edit.getByTestId("source-actor-display-name").fill(`${name} 改`);
  await edit.getByTestId("source-actor-save").click();
  await expect(page.getByText(`已保存外部身份「${name} 改」`)).toBeVisible();
  await expect(row).toContainText(`${name} 改`);

  await row.getByTestId("source-actor-delete").click();
  await page.getByTestId("source-actor-delete-confirm").click();
  await expect(page.getByText(/已停用外部身份/)).toBeVisible();
  await expect(row.getByTestId("source-actor-status")).toContainText("已删除");
});
