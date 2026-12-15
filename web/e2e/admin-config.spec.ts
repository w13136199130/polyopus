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
  await page.goto("/admin?tab=models");

  const name = `E2E Provider ${Date.now()}`;
  await page.getByTestId("provider-new").click();
  const dialog = page.getByRole("dialog", { name: "自定义供应商" });
  await dialog.getByTestId("provider-name").fill(name);
  await dialog.getByTestId("provider-base").fill("http://127.0.0.1:9/v1");
  await dialog.getByTestId("provider-key").fill("sk-e2e-secret");
  for (const model of ["e2e-model-a", "e2e-model-b"]) {
    await dialog.getByTestId("provider-add-model").click();
    await dialog.getByTestId("provider-model-new-input").fill(model);
    await dialog.getByTestId("provider-model-add-confirm").click();
  }
  await expect(dialog.getByTestId("provider-model-list")).toContainText("e2e-model-b");
  await dialog.getByTestId("provider-default-model").selectOption("e2e-model-a");
  await dialog.getByTestId("provider-note").fill("E2E 备注");
  await dialog.getByTestId("provider-test").click();
  await expect(page.getByTestId("toast")).toContainText("连接失败", { timeout: 20_000 });
  await dialog.getByTestId("provider-fetch-models").click();
  await expect(page.getByTestId("toast")).toContainText("获取模型列表失败", { timeout: 20_000 });
  await dialog.getByTestId("provider-save").click();
  await expect(page.getByTestId("toast")).toContainText(`已创建供应商「${name}」`);

  const poolRow = page.locator('[data-testid^="pool-model-"]')
    .filter({ hasText: "e2e-model-a" });
  await expect(poolRow).toContainText("文本");
  await expect(poolRow).toContainText("自动");
  await poolRow.getByRole("button", { name: "配置模型 e2e-model-a" }).click();
  const modelDrawer = page.getByRole("dialog", { name: "模型配置" });
  await modelDrawer.getByTestId("model-cap-reasoning").check();
  await modelDrawer.getByTestId("model-cap-vision").check();
  await modelDrawer.getByTestId("model-config-context").fill("1000000");
  await modelDrawer.getByTestId("model-config-effort").selectOption("high");
  await modelDrawer.getByTestId("model-config-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存模型「e2e-model-a」");
  await expect(poolRow).toContainText("推理");
  await expect(poolRow).toContainText("图像");
  await expect(poolRow).toContainText("上下文 1M");
  await expect(poolRow).toContainText("思考 高");
  await poolRow.getByRole("button", { name: "测试模型 e2e-model-a" }).click();
  await expect(page.getByTestId("toast")).toContainText("测试失败", { timeout: 20_000 });

  await page.getByTestId("provider-search").fill(name);
  const row = page.getByTestId("provider-row").filter({ hasText: name });
  await expect(row).toContainText("2 个模型");
  await row.getByRole("switch", { name: `启用 ${name}` }).click();
  await expect(page.getByTestId("toast")).toContainText(`已停用供应商「${name}」`);
  await expect(row).toContainText("已停用");
  await expect(poolRow).toHaveCount(0);
  await row.getByRole("switch", { name: `启用 ${name}` }).click();
  await expect(page.getByTestId("toast")).toContainText(`已启用供应商「${name}」`);
  await row.getByTestId("provider-probe").click();
  await expect(row).toContainText("连接失败", { timeout: 20_000 });

  await row.getByRole("button", { name: "配置" }).click();
  const edit = page.getByRole("dialog", { name: "编辑供应商" });
  await expect(edit.getByTestId("provider-note")).toHaveValue("E2E 备注");
  await expect(edit.getByTestId("provider-default-model")).toHaveValue("e2e-model-a");
  const editModelRow = edit.getByTestId("provider-model-row-e2e-model-a");
  await expect(editModelRow).toContainText("文本");
  await editModelRow.getByTestId("provider-model-edit-e2e-model-a").click();
  const inlineEditor = edit.getByTestId("provider-model-inline-editor");
  await inlineEditor.getByTestId("provider-inline-reasoning").check();
  await inlineEditor.getByTestId("provider-inline-context").fill("512000");
  await inlineEditor.getByTestId("provider-inline-effort").selectOption("medium");
  await inlineEditor.getByTestId("provider-inline-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存模型「e2e-model-a」");
  await expect(editModelRow).toContainText("推理");
  await expect(editModelRow).toContainText("上下文 500K");
  await expect(editModelRow).toContainText("思考 中");
  await edit.getByTestId("provider-name").fill(`${name} v2`);
  await edit.getByTestId("provider-save").click();
  await expect(page.getByTestId("toast")).toContainText(`已保存供应商「${name} v2」`);

  await page.getByTestId("provider-search").fill(`${name} v2`);
  const renamed = page.getByTestId("provider-row").filter({ hasText: `${name} v2` });
  await expect(renamed).toBeVisible();
  await renamed.getByTestId("provider-delete").click();
  const confirm = page.getByRole("dialog", { name: "删除供应商" });
  await confirm.getByRole("button", { name: "删除" }).click();
  await expect(page.getByTestId("toast")).toContainText(`已删除供应商「${name} v2」`);
  await expect(page.getByTestId("provider-row").filter({ hasText: `${name} v2` }))
    .toHaveCount(0);
});

test("admin: chat model presets cover common vendors and prefill configuration", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=models");
  const presets = page.getByTestId("provider-preset-row");
  await expect(presets.filter({ hasText: "DeepSeek" })).toBeVisible();
  await expect(presets.filter({ hasText: "通义千问" })).toBeVisible();
  await expect(presets.filter({ hasText: "智谱 GLM" })).toBeVisible();
  await expect(presets.filter({ hasText: "豆包" })).toBeVisible();
  await page.getByTestId("provider-preset-deepseek").click();
  const drawer = page.getByRole("dialog", { name: "配置 DeepSeek" });
  await expect(drawer).toBeVisible();
  await expect(drawer.getByTestId("provider-base")).toHaveValue("https://api.deepseek.com/v1");
  await expect(drawer.getByTestId("provider-model-list")).toContainText("deepseek-chat");
  await expect(drawer.getByTestId("provider-test")).toBeVisible();
  await expect(drawer.getByTestId("provider-fetch-models")).toBeVisible();
  await expect(drawer.getByTestId("provider-add-model")).toBeVisible();
  await drawer.getByRole("button", { name: "取消" }).click();
});

test("admin: model config sub-tabs render every model family panel", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=models");
  await expect(page.getByTestId("model-pool")).toBeVisible();
  await expect(page.getByTestId("provider-new")).toBeVisible();
  await expect(page.getByTestId("provider-refresh")).toBeVisible();

  await page.getByTestId("admin-model-sub-embedding").click();
  await expect(page.getByTestId("embedding-model-pool")).toBeVisible();
  await page.getByTestId("admin-model-sub-generation").click();
  await expect(page.getByTestId("generation-route")).toBeVisible();
  await page.getByTestId("admin-model-sub-voice").click();
  await expect(page.getByTestId("voice-stt-section")).toBeVisible();
  await expect(page.getByTestId("voice-tts-section")).toBeVisible();
  await page.getByTestId("admin-model-sub-decision").click();
  await expect(page.getByTestId("decision-settings")).toBeVisible();
  await page.getByTestId("admin-model-sub-search").click();
  await expect(page.getByTestId("search-current")).toContainText("内置搜索");

  // sub-tab is URL state and survives reload
  await page.reload();
  await expect(page.getByTestId("search-current")).toBeVisible();

  await page.getByTestId("admin-model-sub-chat").click();
  await expect(page.getByTestId("provider-new")).toBeVisible();
  await expect(page.getByTestId("model-pool")).toBeVisible();
});

test("admin: model family services persist configuration from cards", async ({ page }) => {
  await login(page);
  const name = `E2E 向量服务 ${Date.now()}`;
  await page.goto("/admin?tab=models&sub=embedding");
  await page.getByTestId("model-service-add").click();
  const drawer = page.getByRole("dialog", { name: "添加自定义服务" });
  await drawer.getByTestId("model-service-name").fill(name);
  await drawer.getByTestId("model-service-base").fill("http://127.0.0.1:9/v1");
  await drawer.getByTestId("model-service-key").fill("sk-family-secret");
  await drawer.getByTestId("model-service-models").fill("embed-a, embed-b");
  await drawer.getByTestId("model-service-save").click();
  await expect(page.getByTestId("toast")).toContainText(`已创建服务「${name}」`);
  const card = page.getByTestId("model-service-card").filter({ hasText: name });
  await expect(card).toBeVisible();
  await expect(card).toContainText("已配置");
  await expect(card).toContainText("embed-a");
  await card.getByRole("button", { name: "设为当前" }).click();
  await expect(page.getByTestId("toast")).toContainText(`已切换到「${name}」`);

  // cleanup the throwaway service so later runs stay deterministic
  const listed = await page.request.get("/api/v1/admin/model-services/embedding");
  const body = await listed.json();
  const row = body.items.find((item: { name: string }) => item.name === name);
  if (row) {
    await page.request.delete(`/api/v1/admin/model-services/${row.serviceId}`);
  }

  await page.getByTestId("admin-model-sub-decision").click();
  await page.getByTestId("decision-filter-tools").check();
  await page.getByTestId("decision-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存决策模型设置");
});

test("admin: storage backends and auto-backup settings", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=storage");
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

  await page.goto("/admin?tab=app");
  await page.getByTestId("admin-subtab-backup").click();  await page.getByTestId("backup-auto-enabled").check();
  await page.getByRole("button", { name: "保存设置" }).click();
  await expect(page.getByText("已保存自动备份设置")).toBeVisible();
});

test("admin: security posture and policy editor are visible", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=security");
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

test("admin: defaults to user management with no overview page", async ({ page }) => {
  await login(page);
  await page.goto("/admin");
  await expect(page.getByRole("heading", { name: "用户管理", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-subtab-users")).toHaveAttribute(
    "aria-selected", "true",
  );
  await expect(page.getByRole("button", { name: "概览" })).toHaveCount(0);
  await expect(page.getByTestId("admin-user-search")).toBeVisible();
});

test("admin: plugins tab installs and toggles instance plugins", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=plugins");
  await page.getByTestId("admin-plugin-examples").click();
  const row = page.getByTestId("admin-plugin-row").first();
  await expect(row).toBeVisible({ timeout: 15_000 });
  await row.getByTestId("admin-plugin-toggle").click();
  await expect(row).toContainText(/已启用|disabled|installed/);
});
