import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

/** Compatibility route `/extensions` reuses the real plugin marketplace UI. */
test("extensions: plugin marketplace is available", async ({ page }) => {
  await login(page);
  await page.goto("/extensions");
  await expect(page.getByTestId("admin-plugin-tab-market")).toBeVisible();
  await page.getByTestId("admin-plugin-tab-market").click();
  await expect(page.getByTestId("admin-plugin-market-card").first()).toBeVisible();
  await page.goto("/extensions?tab=skills");
  await expect(page).toHaveURL(/\/skills$/);
  await expect(page.getByRole("heading", { name: "技能包", level: 1 })).toBeVisible();
});

/** P1-6: registry tab — global switch persists across reload. */
test("extensions: registry and global tool switch", async ({ page }) => {
  await login(page);
  await page.goto("/extensions");
  await page.getByTestId("ext-tab-tools").click();

  const readRow = page.getByTestId("tool-row").filter({ hasText: "fs.read" });
  await expect(readRow).toBeVisible();
  const checkbox = readRow.getByTestId("tool-enabled");
  await expect(checkbox).toBeChecked();
  await checkbox.click();
  await expect(page.getByText("fs.read 全局停用")).toBeVisible();

  await page.reload();
  await page.getByTestId("ext-tab-tools").click();
  const reloaded = page.getByTestId("tool-row").filter({ hasText: "fs.read" })
    .getByTestId("tool-enabled");
  await expect(reloaded).not.toBeChecked();
  await reloaded.click();
  await expect(reloaded).toBeChecked();
});

test("extensions: members cannot open global extension management", async ({ page }) => {
  await login(page);
  const username = `ext_member_${Date.now()}`;
  const password = `${username}-pw`;
  const created = await page.request.post("/api/v1/users", {
    data: { username, password, roles: ["member"] },
  });
  expect(created.ok()).toBeTruthy();

  await page.request.post("/api/v1/auth/logout");
  const loggedIn = await page.request.post("/api/v1/auth/login", {
    data: { username, password },
  });
  expect(loggedIn.ok()).toBeTruthy();

  await page.goto("/extensions");
  await expect(page.getByTestId("error-page-403")).toBeVisible();
});
