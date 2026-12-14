import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("admin: create, edit and delete a user group", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const username = `group_member_${stamp}`;
  const created = await page.request.post("/api/v1/users", {
    data: { username, password: `${username}-password`, roles: ["member"] },
  });
  expect(created.ok()).toBeTruthy();
  const userId = (await created.json()).userId as string;

  await page.goto("/admin?tab=users&sub=groups");
  await page.getByTestId("admin-group-new").click();
  const name = `E2E 分组 ${stamp}`;
  const drawer = page.getByRole("dialog", { name: "新建分组" });
  await drawer.getByTestId("admin-group-name").fill(name);
  await drawer.getByTestId("admin-group-description").fill("端到端测试分组");
  await drawer.getByTestId(`admin-group-member-${userId}`).getByRole("checkbox").check();
  await drawer.getByTestId("admin-group-save").click();
  await expect(page.getByText(`已创建分组「${name}」`)).toBeVisible();

  const card = page.getByTestId("admin-group-card").filter({ hasText: name });
  await expect(card).toBeVisible();
  await expect(card).toContainText("1 人");

  const renamed = `${name} 改`;
  await card.getByTestId("admin-group-edit").click();
  const edit = page.getByRole("dialog", { name: new RegExp(`编辑分组 ${name}`) });
  await edit.getByTestId("admin-group-name").fill(renamed);
  await edit.getByTestId("admin-group-save").click();
  await expect(page.getByText(`已保存分组「${renamed}」`)).toBeVisible();

  const renamedCard = page.getByTestId("admin-group-card").filter({ hasText: renamed });
  await expect(renamedCard).toBeVisible();
  await renamedCard.getByTestId("admin-group-delete").click();
  await page.getByTestId("admin-group-delete-confirm").click();
  await expect(renamedCard).toHaveCount(0);
});
