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
  await expect(poolRow).not.toContainText("上下文");
  const poolRowB = page.locator('[data-testid^="pool-model-"]')
    .filter({ hasText: "e2e-model-b" });
  await poolRowB.getByRole("button", { name: "设为默认模型 e2e-model-b" }).click();
  await expect(page.getByTestId("toast")).toContainText("已设为默认模型「e2e-model-b」");
  await expect(poolRowB.getByRole("button", { name: "当前默认模型 e2e-model-b" })).toBeVisible();
  const poolSwitch = poolRow.getByRole("switch", { name: "激活模型 e2e-model-a" });
  await poolSwitch.click();
  await expect(page.getByTestId("toast")).toContainText("已停用模型「e2e-model-a」");
  await expect(poolRow).toContainText("未激活");
  await poolSwitch.click();
  await expect(page.getByTestId("toast")).toContainText("已激活模型「e2e-model-a」");
  await expect(poolRow).not.toContainText("未激活");
  await poolRow.getByRole("button", { name: "配置模型 e2e-model-a" }).click();
  const modelDrawer = page.getByRole("dialog", { name: "配置模型" });
  await modelDrawer.getByTestId("model-config-reasoning").check();
  await modelDrawer.getByTestId("model-config-vision").click();
  await modelDrawer.getByTestId("model-config-context").fill("1000000");
  await modelDrawer.getByTestId("model-config-max-output").fill("16384");
  await modelDrawer.getByTestId("model-config-effort").selectOption("high");
  await modelDrawer.getByTestId("model-config-level-high").click();
  await modelDrawer.getByTestId("model-config-level-max").click();
  await modelDrawer.getByTestId("model-config-protocol").selectOption("deepseek");
  await modelDrawer.getByTestId("model-config-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存模型「e2e-model-a」");
  await expect(poolRow).toContainText("推理");
  await expect(poolRow).toContainText("图像");
  await expect(poolRow).toContainText("上下文 1M");
  await expect(poolRow).toContainText("思考 high");
  await poolRow.getByRole("button", { name: "测试模型 e2e-model-a" }).click();
  await expect(page.getByTestId("toast")).toContainText("测试失败", { timeout: 20_000 });

  await page.getByTestId("provider-search").fill(name);
  const row = page.getByTestId("provider-row").filter({ hasText: name });
  await expect(row).toContainText("2 个模型");
  await row.getByRole("switch", { name: `激活 ${name}` }).click();
  await expect(page.getByTestId("toast")).toContainText(`已停用供应商「${name}」`);
  await expect(row).toContainText("未激活");
  await expect(poolRow).toHaveCount(0);
  await row.getByRole("switch", { name: `激活 ${name}` }).click();
  await expect(page.getByTestId("toast")).toContainText(`已激活供应商「${name}」`);
  await row.getByTestId("provider-probe").click();
  await expect(row).toContainText("连接失败", { timeout: 20_000 });

  await row.getByRole("button", { name: "配置" }).click();
  const edit = page.getByRole("dialog", { name: "编辑供应商" });
  await expect(edit.getByTestId("provider-note")).toHaveValue("E2E 备注");
  await edit.getByRole("button", { name: "显示 API Key" }).click();
  await expect(edit.getByTestId("provider-key")).toHaveValue("sk-e2e-secret");
  await edit.getByRole("button", { name: "隐藏 API Key" }).click();
  await expect(edit.getByTestId("provider-default-model")).toHaveValue("e2e-model-a");
  const editModelRow = edit.getByTestId("provider-model-row-e2e-model-a");
  await expect(editModelRow).toContainText("文本");
  await edit.getByTestId("provider-models-deactivate-all").click();
  await expect(page.getByTestId("toast")).toContainText(`已停用「${name}」的全部模型`);
  await expect(editModelRow.getByRole("switch")).not.toBeChecked();
  await edit.getByTestId("provider-models-activate-all").click();
  await expect(page.getByTestId("toast")).toContainText(`已激活「${name}」的全部模型`);
  await expect(editModelRow.getByRole("switch")).toBeChecked();
  await editModelRow.getByTestId("provider-model-edit-e2e-model-a").click();
  const inlineEditor = edit.getByTestId("provider-model-inline-editor");
  await inlineEditor.getByTestId("provider-inline-reasoning").check();
  await inlineEditor.getByTestId("provider-inline-context").fill("512000");
  await inlineEditor.getByTestId("provider-inline-effort").selectOption("medium");
  await inlineEditor.getByTestId("provider-inline-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存模型「e2e-model-a」");
  await expect(editModelRow).toContainText("推理");
  await expect(editModelRow).toContainText("上下文 500K");
  await expect(editModelRow).toContainText("思考 medium");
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
  await expect(drawer.getByTestId("model-service-fetch-models")).toBeVisible();
  await drawer.getByTestId("model-service-name").fill(name);
  await drawer.getByTestId("model-service-base").fill("http://127.0.0.1:9/v1");
  await drawer.getByTestId("model-service-key").fill("sk-family-secret");
  for (const model of ["embed-a", "embed-b"]) {
    await drawer.getByTestId("model-service-model-new").fill(model);
    await drawer.getByTestId("model-service-model-add").click();
  }
  await expect(drawer.getByTestId("model-service-model-row-embed-b")).toBeVisible();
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
  await page.getByTestId("decision-enabled").check();
  const layaCard = page.locator('[data-testid="model-service-card"][data-service-key="laya"]');
  await layaCard.click();
  const layaToggle = layaCard.getByRole("switch", { name: "启用 Laya" });
  if (!(await layaToggle.isChecked())) await layaToggle.click();
  await expect(layaToggle).toBeChecked();
  await page.getByTestId("decision-filter-tools").check();
  await page.getByTestId("decision-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存决策模型设置");

  // restore so later specs (chat/subagents) run without the local filter
  await page.getByTestId("decision-enabled").uncheck();
  await page.getByTestId("decision-save").click();
  await expect(page.getByTestId("toast")).toContainText("已保存决策模型设置");
});

test("admin: storage backends and auto-backup settings", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=storage");
  await expect(page.getByText("系统默认")).toBeVisible();
  await expect(page.getByText("实例默认工作区", { exact: true })).toBeVisible();
  await page.getByTestId("admin-storage-tab-types").click();
  await expect(page.getByTestId("storage-type-card-cos")).toBeVisible();
  await expect(page.getByTestId("storage-type-card-local")).toBeVisible();
  await expect(page.getByTestId("storage-type-card-docker")).toBeDisabled();
  await page.getByTestId("storage-type-card-local").click();
  const presetDialog = page.getByRole("dialog", { name: "添加存储后端" });
  await expect(presetDialog.getByTestId("storage-backend-kind")).toHaveValue("local");
  await expect(presetDialog.getByTestId("storage-backend-name")).toHaveValue("本地文件系统");
  await presetDialog.getByRole("button", { name: "取消" }).click();
  await page.getByTestId("admin-storage-tab-mine").click();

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

  const movedRoot = `${root}-moved`;
  await card.getByTestId("storage-backend-edit").click();
  const editDialog = page.getByRole("dialog", { name: "编辑存储后端" });
  await editDialog.getByTestId("storage-backend-root").fill(movedRoot);
  await expect(editDialog.getByTestId("storage-path-change")).toBeVisible();
  await expect(editDialog.getByTestId("storage-backend-migrate")).toBeChecked();
  await editDialog.getByTestId("storage-backend-save").click();
  await expect(page.getByTestId("toast")).toContainText(`已更新存储后端 ${name}`);
  await expect(card).toContainText(movedRoot);

  await card.getByTestId("storage-backend-delete").click();
  await page.getByTestId("confirm-storage-backend-delete").click();
  await expect(page.getByText(new RegExp(`已删除存储后端 ${name}`))).toBeVisible();

  await page.goto("/admin?tab=app");
  await page.getByTestId("admin-subtab-backup").click();  await page.getByTestId("backup-auto-enabled").check();
  await page.getByRole("button", { name: "保存设置" }).click();
  await expect(page.getByText("已保存自动备份设置")).toBeVisible();
});

test("admin: security settings tabs save and advanced policy editor opens", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=security");
  await expect(page.getByTestId("security-settings")).toBeVisible();
  await expect(page.getByTestId("security-approval-enabled")).toBeVisible();
  await expect(page.getByTestId("security-tool-fs.write").locator("input")).toBeChecked();
  await expect(page.getByTestId("security-tool-fs.read")).toBeVisible();

  await page.getByTestId("admin-subtab-files").click();
  await expect(page.getByText("工作区 jail 强制")).toBeVisible();
  await expect(page.getByTestId("security-sensitive-paths")).toHaveValue(/\/etc\/\*\*/);

  await page.getByTestId("admin-subtab-pii").click();
  await page.getByTestId("security-pii-mode").selectOption("remove");

  await page.getByTestId("admin-subtab-command").click();
  await expect(page.getByText(/防护规则（10 条）/)).toBeVisible();
  await page.getByTestId("security-command-mode").selectOption("ask");
  await page.getByTestId("security-command-reset-rules").click();
  await expect(page.getByTestId("security-command-rules")).toHaveValue(/TOOL_CMD_DANGEROUS_RM/);

  await page.getByTestId("security-save-all").click();
  await expect(page.getByTestId("toast")).toContainText("已保存全部安全设置");

  await page.getByTestId("admin-subtab-approval").click();
  await page.getByTestId("security-advanced-policy").locator("summary").click();
  await page.getByTestId("security-policy-edit").click();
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

test("admin: plugin marketplace installs a real plugin and opens details", async ({ page }) => {
  await login(page);
  await page.request.delete("/api/v1/plugins/unit-convert");
  await page.goto("/admin?tab=plugins");
  await expect(page.getByTestId("admin-plugin-tab-installed")).toHaveAttribute(
    "aria-selected", "true",
  );
  await page.getByTestId("admin-plugin-help-toggle").click();
  await expect(page.getByTestId("admin-plugin-help")).toContainText("manifest.json");

  await page.getByTestId("admin-plugin-tab-market").click();
  await expect(page.getByTestId("admin-plugin-market-card").first()).toBeVisible();
  const categories = page.getByTestId("admin-plugin-category-工具");
  await categories.click();
  await page.getByTestId("admin-plugin-market-search").fill("单位换算");
  const marketCard = page.getByTestId("admin-plugin-market-card")
    .filter({ hasText: "单位换算" });
  await expect(marketCard).toBeVisible();
  await marketCard.getByTestId("admin-plugin-install-unit-convert").click();
  await expect(page.getByTestId("toast")).toContainText("已安装插件「单位换算」");

  await page.getByTestId("admin-plugin-tab-installed").click();
  const installedCard = page.getByTestId("admin-plugin-card")
    .filter({ hasText: "单位换算" });
  await expect(installedCard).toBeVisible();
  await expect(installedCard).toContainText("已加载");
  await installedCard.getByTestId("admin-plugin-detail").click();
  const drawer = page.getByRole("dialog", { name: "单位换算" });
  await expect(drawer).toBeVisible();
  await expect(drawer).toContainText("plugin.unit-convert.convert");
  await expect(drawer).toContainText("MCP");
  await page.keyboard.press("Escape");

  const toggle = installedCard.getByRole("switch", { name: "停用 单位换算" });
  await toggle.click();
  await expect(installedCard).toContainText("已停用");
  await installedCard.getByTestId("admin-plugin-detail").click();
  const detailDrawer = page.getByRole("dialog", { name: "单位换算" });
  await expect(detailDrawer.getByTestId("admin-plugin-trust"))
    .toContainText("Ed25519 公钥验签通过");
  await expect(detailDrawer.getByTestId("admin-plugin-sandbox"))
    .toContainText("P3-04/D-09");
  await detailDrawer.getByTestId("admin-plugin-detail-remove").click();
  const confirm = page.getByRole("dialog", { name: "卸载插件" });
  await expect(confirm).toBeVisible();
  await confirm.getByTestId("confirm-admin-plugin-remove").click();
  await expect(page.getByTestId("toast")).toContainText("已卸载插件「单位换算」");
  await expect(page.getByTestId("admin-plugin-card").filter({ hasText: "单位换算" })).toHaveCount(0);
});

test("admin: app settings tabs, env vars and update info", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=app");
  await expect(page.getByTestId("admin-app-settings")).toBeVisible();
  await expect(page.getByTestId("admin-subtab-env")).toHaveAttribute(
    "aria-selected", "true",
  );

  const varName = `E2E_APP_KEY_${Date.now()}`;
  await page.getByTestId("app-env-add").click();
  const envDialog = page.getByRole("dialog", { name: "添加环境变量" });
  await envDialog.getByTestId("app-env-name").fill(varName);
  await envDialog.getByTestId("app-env-value").fill("sk-test-value");
  await envDialog.getByTestId("app-env-secret").check();
  await envDialog.getByTestId("app-env-save").click();
  await expect(page.getByTestId("toast")).toContainText(`已添加环境变量 ${varName}`);
  const envRow = page.getByTestId("app-env-row").filter({ hasText: varName });
  await expect(envRow).toContainText("加密");
  await expect(envRow).not.toContainText("sk-test-value");
  await page.getByRole("button", { name: `查看 ${varName}` }).click();
  await expect(envRow).toContainText("sk-test-value");
  await page.getByTestId(`app-env-delete-${varName}`).click();
  await page.getByTestId("app-env-delete-confirm").click();
  await expect(page.getByTestId("toast")).toContainText(`已删除环境变量 ${varName}`);

  await page.getByTestId("admin-subtab-observability").click();
  await expect(page.getByTestId("app-observability-not-effective"))
    .toContainText("不会实际导出对话 trace");
  await page.getByTestId("app-observability-enabled").check();
  await expect(page.getByTestId("app-langfuse-url")).toBeVisible();
  await expect(page.getByTestId("app-observability-test")).toBeVisible();

  await page.getByTestId("admin-subtab-https").click();
  await expect(page.getByTestId("app-https-local-only"))
    .toContainText("不会 DNS 验证、不会申请证书");
  await page.getByTestId("app-https-check").click();
  await expect(page.getByTestId("toast")).toContainText("HTTPS 检查");

  await page.getByTestId("admin-subtab-captcha").click();
  await expect(page.getByTestId("app-captcha-not-effective")).toContainText("不会生效");
  await expect(page.getByTestId("app-captcha-provider")).toBeVisible();
  await expect(page.getByTestId("app-captcha-provider")).toBeDisabled();
  await expect(page.getByTestId("app-captcha-save")).toBeDisabled();

  await page.getByTestId("admin-subtab-passkeys").click();
  await expect(page.getByTestId("app-passkey-not-effective")).toContainText("当前不会生效");
  await expect(page.getByTestId("app-passkey-fill-site")).toBeVisible();
  await expect(page.getByTestId("app-passkey-enabled")).toBeDisabled();
  await expect(page.getByTestId("app-passkey-save")).toBeDisabled();

  await page.getByTestId("admin-subtab-appconfig").click();
  await expect(page.getByTestId("app-config-editor")).toBeVisible();
  await expect(page.getByTestId("app-config-bind-host")).toBeVisible();
  await page.getByTestId("app-config-port").fill("8123");
  await expect(page.getByTestId("app-config-save")).toBeEnabled();
  await expect(page.getByText("修改写入文件后，需要重启服务才会生效。")).toBeVisible();

  await page.getByTestId("admin-subtab-updates").click();
  await expect(page.getByTestId("app-update-not-integrated")).toContainText("在线检查更新");
  await expect(page.getByTestId("app-update-stable-only")).toBeDisabled();
  await page.getByTestId("app-update-check").click();
  await expect(page.getByTestId("toast")).toContainText("当前版本");
});
