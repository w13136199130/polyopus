import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("upload: mirror error is visible, attachment stays usable and retry recovers", async ({ page }) => {
  await login(page);
  let retries = 0;
  await page.route("**/api/v1/attachments", async (route) => {
    if (route.request().method() !== "POST") {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id: "af_e2e_upload", attachmentId: "af_e2e_upload",
        name: "洪评报告.md", filename: "洪评报告.md", mime: "text/markdown",
        size: 12, sha256: "e2e-sha", createdAt: 1,
        url: "/api/v1/attachments/af_e2e_upload",
        workspaceError: "DISK_FULL: workspace mirror disk full",
      }),
    });
  });
  await page.route("**/api/v1/attachments/af_e2e_upload/retry", async (route) => {
    retries += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id: "af_e2e_upload", attachmentId: "af_e2e_upload",
        name: "洪评报告.md", filename: "洪评报告.md", mime: "text/markdown",
        size: 12, sha256: "e2e-sha", createdAt: 1,
        url: "/api/v1/attachments/af_e2e_upload",
        workspacePath: "uploads/e2e-sha-洪评报告.md",
        retried: true,
      }),
    });
  });
  await page.getByTestId("composer-file").setInputFiles({
    name: "洪评报告.md", mimeType: "text/markdown",
    buffer: Buffer.from("洪评报告测试内容"),
  });
  const errors = page.getByTestId("attachment-sync-errors");
  await expect(errors).toContainText("DISK_FULL");
  await page.getByLabel("重试附件处理 洪评报告.md").click();
  await expect(errors).toBeHidden();
  expect(retries).toBe(1);
});
