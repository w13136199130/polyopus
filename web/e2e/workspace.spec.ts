import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("workspace: tree, table, upload, preview and source", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const fileName = `排障记录-${stamp}.md`;

  await page.goto("/workspace?scope=user&label=我的文件");
  await expect(page.getByRole("heading", { name: "工作区", level: 1 })).toBeVisible();
  await expect(page.getByTestId("workspace-tree")).toBeVisible();
  await expect(page.getByTestId("workspace-table")).toBeVisible();

  await page.getByTestId("workspace-upload-input").setInputFiles({
    name: fileName,
    mimeType: "text/markdown",
    buffer: Buffer.from(`# 排障记录\n\n- 时间：${stamp}\n- 结论：**重启**\n`),
  });
  await expect(page.getByText(`已上传 ${fileName}`)).toBeVisible();

  // Upload lands in uploads/ and the table refreshes to that directory.
  const row = page.getByTestId("workspace-table-row")
    .filter({ hasText: fileName });
  await expect(row).toBeVisible();
  await row.getByRole("button", { name: fileName, exact: true }).click();

  await expect(page.getByTestId("markdown-preview")).toContainText("排障记录");
  await page.getByTestId("workspace-file-source").click();
  await expect(page.getByTestId("workspace-file-source-view"))
    .toContainText("# 排障记录");
  await page.getByTestId("workspace-file-preview").click();
  await expect(page.getByTestId("markdown-preview")).toContainText("重启");

  // Breadcrumb returns to the file list; the tree selects the uploads folder.
  await page.getByRole("button", { name: "关闭预览" }).click();
  await page.getByTestId("workspace-tree-dir").filter({ hasText: "uploads" }).click();
  await expect(page.getByTestId("workspace-table-row")
    .filter({ hasText: fileName })).toBeVisible();
  await page.getByLabel("搜索工作区文件").fill(fileName);
  await expect(page.getByTestId("workspace-search-results")).toContainText(fileName);
});

test("workspace: Dock expand opens a side panel and keeps the chat mounted", async ({ page }) => {
  await login(page);
  await page.goto("/chat");
  await page.getByTestId("dock-toggle").click();
  await page.getByTestId("dock-workspace").click();
  await page.getByTestId("dock-expand-workspace").click();
  await expect(page.getByTestId("workspace-side-pane")).toBeVisible();
  await expect(page.getByRole("heading", { name: "工作区", level: 1 })).toBeVisible();
  await expect(page.getByTestId("workspace-tree")).toBeVisible();
  // Everything left of the workspace stays visible and interactive.
  await expect(page.getByRole("complementary", { name: "会话列表" })).toBeVisible();
  await expect(page.getByTestId("chat-header")).toBeVisible();
  await expect(page.getByLabel("消息输入框")).toBeVisible();
  await page.getByTestId("workspace-overlay-close").click();
  await expect(page.getByTestId("workspace-side-pane")).toHaveCount(0);
  await expect(page.getByTestId("chat-header")).toBeVisible();
});
