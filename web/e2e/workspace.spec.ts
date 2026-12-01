import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("workspace: folder, targeted upload, rename and delete", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const fileName = `排障记录-${stamp}.md`;
  const renamed = `归档记录-${stamp}.md`;
  const folderName = `归档-${stamp}`;

  await page.goto("/workspace?scope=user&label=我的文件");
  await expect(page.getByRole("heading", { name: "工作区", level: 1 })).toBeVisible();
  await expect(page.getByTestId("workspace-tree")).toBeVisible();
  await expect(page.getByTestId("workspace-table")).toBeVisible();

  // Uploads follow the selected directory.
  await page.getByTestId("workspace-tree-dir").filter({ hasText: "uploads" }).click();
  await page.getByTestId("workspace-upload-input").setInputFiles({
    name: fileName,
    mimeType: "text/markdown",
    buffer: Buffer.from(`# 排障记录\n\n- 时间：${stamp}\n- 结论：**重启**\n`),
  });
  await expect(page.getByText(`已上传 ${fileName} 到 uploads`)).toBeVisible();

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
  await page.getByRole("button", { name: "关闭预览" }).click();

  // New folder inside uploads/.
  await page.getByTestId("workspace-folder-new").click();
  await page.getByTestId("workspace-folder-name").fill(folderName);
  await page.getByTestId("workspace-folder-save").click();
  await expect(page.getByText(`已创建文件夹 ${folderName}`)).toBeVisible();
  await expect(page.getByTestId("workspace-tree-dir")
    .filter({ hasText: folderName })).toBeVisible();

  // Back to uploads: rename, search, then delete.
  await page.getByTestId("workspace-tree-dir").filter({ hasText: "uploads" }).click();
  const oldRow = page.getByTestId("workspace-table-row").filter({ hasText: fileName });
  await oldRow.getByTestId("workspace-row-rename").click();
  await page.getByTestId("workspace-rename-name").fill(renamed);
  await page.getByTestId("workspace-rename-save").click();
  await expect(page.getByText(`已重命名为 ${renamed}`)).toBeVisible();
  await expect(page.getByTestId("workspace-table-row")
    .filter({ hasText: renamed })).toBeVisible();

  await page.getByLabel("搜索工作区文件").fill(renamed);
  await expect(page.getByTestId("workspace-search-results")).toContainText(renamed);
  await page.getByLabel("搜索工作区文件").fill("");

  const renamedRow = page.getByTestId("workspace-table-row")
    .filter({ hasText: renamed });
  await renamedRow.getByTestId("workspace-row-delete").click();
  await page.getByTestId("workspace-delete-confirm").click();
  await expect(page.getByText(`已删除 ${renamed}`)).toBeVisible();
  await expect(page.getByTestId("workspace-table-row")
    .filter({ hasText: renamed })).toHaveCount(0);

  const folderRow = page.getByTestId("workspace-table-row")
    .filter({ hasText: folderName });
  await folderRow.getByTestId("workspace-row-delete").click();
  await page.getByTestId("workspace-delete-confirm").click();
  await expect(page.getByTestId("workspace-table-row")
    .filter({ hasText: folderName })).toHaveCount(0);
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

test("workspace: semantic docs are read-only projections", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const agent = await page.request.post("/api/v1/agents", {
    data: { name: `文档专家 ${stamp}` },
  });
  const agentId = (await agent.json()).agentId as string;
  await page.request.put(`/api/v1/agents/${agentId}/files/AGENTS.md`, {
    data: { content: "# AGENTS.md\n\n先查日志再改代码。" },
  });

  await page.goto(`/workspace?scope=agent:${agentId}&label=文档专家`);
  await expect(page.getByTestId("workspace-doc-group")).toBeVisible();
  const agentDoc = page.getByTestId("workspace-doc").filter({ hasText: "AGENTS.md" });
  await agentDoc.click();
  await expect(page.getByTestId("workspace-doc-view")).toContainText("先查日志再改代码");
  await expect(page.getByTestId("workspace-doc-view")).toContainText("专家配置");
  await page.getByTestId("workspace-doc-source-tab").click();
  await expect(page.getByTestId("workspace-doc-source")).toContainText("先查日志再改代码");
  await page.getByTestId("workspace-doc-preview-tab").click();

  const userDoc = page.getByTestId("workspace-doc").filter({ hasText: "USER.md" });
  await userDoc.click();
  await expect(page.getByTestId("workspace-doc-view")).toContainText("admin");
  await expect(page.getByTestId("workspace-doc-view").getByRole("link", { name: "去编辑" }))
    .toHaveAttribute("href", "/settings?tab=account");

  await page.getByTestId("workspace-doc").filter({ hasText: "BOOTSTRAP.md" }).click();
  await expect(page.getByTestId("workspace-doc-view")).toContainText("尚未接入");
  await expect(page.getByTestId("workspace-doc-view")).toContainText("只读");
});

test("workspace: drag move and batch delete", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const folder = `拖拽-${stamp}`;
  const first = `拖拽文件-${stamp}.md`;
  const second = `批量文件-${stamp}.txt`;

  const created = await page.request.post("/api/v1/workspace/folder", {
    data: { scope: "user", path: folder },
  });
  expect(created.status()).toBe(201);
  for (const [path, content] of [[first, "move me"], [second, "delete me"]]) {
    const saved = await page.request.put("/api/v1/workspace/file", {
      data: { scope: "user", path, content },
    });
    expect(saved.status()).toBe(200);
  }

  await page.goto("/workspace?scope=user&label=我的文件");
  const source = page.getByTestId("workspace-table-row").filter({ hasText: first });
  const target = page.getByTestId("workspace-tree-dir").filter({ hasText: folder });
  await source.dragTo(target);
  await expect(page.getByText(`已移动 1 项到 ${folder}`)).toBeVisible();

  await target.click();
  await expect(page.getByTestId("workspace-table-row").filter({ hasText: first }))
    .toBeVisible();

  // Move the second file in as well, then batch-delete both.
  await page.request.post("/api/v1/workspace/rename", {
    data: {
      scope: "user", fromPath: second, toPath: `${folder}/${second}`,
    },
  });
  await page.goto(`/workspace?scope=user&label=我的文件`);
  await page.getByTestId("workspace-tree-dir").filter({ hasText: folder }).click();
  await expect(page.getByTestId("workspace-table-row").filter({ hasText: second }))
    .toBeVisible();

  await page.getByRole("checkbox", { name: `选择 ${first}` }).check();
  await page.getByRole("checkbox", { name: `选择 ${second}` }).check();
  await expect(page.getByTestId("workspace-selection")).toContainText("已选 2 项");
  await page.getByTestId("workspace-batch-delete").click();
  await page.getByTestId("workspace-batch-delete-confirm").click();
  await expect(page.getByText("已删除 2 项")).toBeVisible();
  await expect(page.getByTestId("workspace-table-row")).toHaveCount(0);
});

test("workspace: image preview", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const name = `预览图-${stamp}.png`;
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Zl1sAAAAASUVORK5CYII=",
    "base64",
  );
  const uploaded = await page.request.post("/api/v1/workspace/uploads", {
    data: {
      name, contentBase64: png.toString("base64"),
      contentType: "image/png", scope: "user", targetDir: "uploads",
    },
  });
  expect(uploaded.status()).toBe(201);

  await page.goto("/workspace?scope=user&label=我的文件");
  await page.getByTestId("workspace-tree-dir").filter({ hasText: "uploads" }).click();
  const row = page.getByTestId("workspace-table-row").filter({ hasText: name });
  await row.getByRole("button", { name, exact: true }).click();
  await expect(page.getByTestId("workspace-image-preview").locator("img")).toBeVisible();
});
