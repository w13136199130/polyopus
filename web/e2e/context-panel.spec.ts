import { expect, test } from "@playwright/test";

/**
 * P0-04: the context panel reads the actual model-request manifest recorded
 * for the newest turn, not a live recomputation.
 */
const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("context panel shows the actual request manifest", async ({ page }) => {
  await login(page);
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);

  const box = page.getByLabel("消息输入框");
  await box.fill("context manifest e2e");
  await box.press("Enter");
  await expect(page.getByTestId("bubble-assistant").last())
    .toContainText("echo[", { timeout: 20_000 });

  await page.getByTestId("chat-usage").hover();
  await expect(page.getByTestId("chat-status-popover")).toBeVisible();
  await expect(page.getByTestId("chat-status-popover")).toContainText("会话统计");

  await page.getByTestId("chat-context-open").click();
  await expect(page.getByTestId("chat-context-dialog")).toBeVisible();
  await expect(page.getByTestId("chat-context-source"))
    .toHaveText("实际模型请求");
  await expect(page.getByTestId("chat-context-manifest-turn"))
    .toBeVisible();
  await expect(page.getByTestId("chat-context-manifest-meta"))
    .toContainText("请求模型");
  await expect(page.getByTestId("chat-context-estimate-note")).toHaveCount(0);
});
