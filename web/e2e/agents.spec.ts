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

/** P1-4: template create -> card grid -> publish confirm -> version badge. */
test("agents: create from template and publish", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  await expect(page.getByRole("heading", { name: "专家", level: 1 })).toBeVisible();

  const name = `E2E 专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-template").selectOption("engineer");
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  await expect(page.getByText(`已创建草稿 ${name}`)).toBeVisible();

  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();
  await expect(card.getByTestId("agent-status")).toHaveText("草稿");

  await card.getByTestId("agent-publish").click();
  const confirm = page.getByRole("dialog", { name: "发布新版本" });
  await confirm.getByRole("button", { name: "确认发布" }).click();
  await expect(page.getByText(/已发布 .+ v1/)).toBeVisible();
  await expect(card.getByTestId("agent-status")).toHaveText("已发布 v1");

  // P0-2 regression: published expert selectable in a new chat + header chip
  await page.goto("/chat");
  await page.getByTestId("expert-pick").filter({ hasText: name }).click();
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  await expect(page.getByTestId("chat-agent-chip")).toHaveText(name);
});

/** P1-4: edit drawer — sections, draft save, publish v2 from the drawer. */
test("agents: edit drawer saves draft and publishes v2", async ({ page }) => {
  await login(page);
  await page.goto("/agents");

  const name = `抽屉专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  // open the edit drawer from the card action bar
  await card.getByTestId("agent-open").click();
  const drawer = page.getByRole("dialog", { name: /编辑专家/ });
  await expect(drawer).toBeVisible();
  await expect(drawer.getByTestId("agent-section-basic")).toBeVisible();

  // basic form edits the description
  await drawer.getByTestId("agent-drawer-desc").fill("抽屉编辑的描述");

  // prompt section: change system prompt, save draft
  await drawer.getByTestId("agent-section-prompt").click();
  const prompt = drawer.getByTestId("agent-drawer-prompt");
  await prompt.fill("你是抽屉编辑 v2 提示词");
  await drawer.getByTestId("agent-save-draft").click();
  await expect(page.getByText(`已保存 ${name} 草稿`)).toBeVisible();

  // versions section: publish v1, then draft edit + publish v2
  await drawer.getByTestId("agent-more-config").click();
  await drawer.getByTestId("agent-section-versions").click();
  await expect(drawer.getByText(/尚未发布/)).toBeVisible();

  await drawer.getByTestId("agent-section-test").click();
  await drawer.getByTestId("agent-drawer-test-message").fill("自我介绍");
  await drawer.getByTestId("agent-drawer-test-run").click();
  await expect(page.getByText(/测试对话已创建/)).toBeVisible();

  // publish v1 then v2 through the card confirm
  await drawer.getByRole("button", { name: "关闭" }).click();
  await expect(drawer).toBeHidden();
  await card.getByTestId("agent-publish").click();
  await page.getByRole("dialog", { name: "发布新版本" })
    .getByRole("button", { name: "确认发布" }).click();
  await expect(card.getByTestId("agent-status")).toHaveText("已发布 v1");

  await card.getByTestId("agent-open").click();
  await page.getByRole("dialog", { name: /编辑专家/ })
    .getByTestId("agent-section-prompt").click();
  await page.getByRole("dialog", { name: /编辑专家/ })
    .getByTestId("agent-drawer-prompt").fill("你是抽屉编辑 v3 提示词");
  await page.getByRole("dialog", { name: /编辑专家/ })
    .getByTestId("agent-save-draft").click();
  await expect(page.getByText(`已保存 ${name} 草稿`)).toBeVisible();
  await page.getByRole("dialog", { name: /编辑专家/ })
    .getByRole("button", { name: "关闭" }).click();
  await card.getByTestId("agent-publish").click();
  await page.getByRole("dialog", { name: "发布新版本" })
    .getByRole("button", { name: "确认发布" }).click();
  await expect(card.getByTestId("agent-status")).toHaveText("已发布 v2");
});

test("agents: page tabs, search and card/table switch", async ({ page }) => {
  await login(page);
  await page.goto("/agents");

  await expect(page.getByRole("tab", { name: "我的专家" })).toHaveAttribute("aria-selected", "true");
  await page.getByRole("tab", { name: "我的团队" }).click();
  await expect(page).toHaveURL(/tab=team/);
  await expect(page.getByTestId("teams-page")).toBeVisible();

  await page.getByRole("tab", { name: "发现专家" }).click();
  await expect(page.getByTestId("discover-grid")).toBeVisible();
  await expect(page.getByTestId("agent-template-card").first()).toBeVisible();
  const template = page.getByTestId("agent-template-card")
    .filter({ hasText: "运维助手" });
  await template.getByTestId("agent-template-use").click();
  const create = page.getByRole("dialog", { name: "新建专家" });
  await expect(create.getByTestId("agent-template")).toHaveValue("ops");
  const createdName = `模板专家 ${Date.now()}`;
  await create.getByTestId("agent-name").fill(createdName);
  await create.getByTestId("agent-create").click();
  await expect(page.getByRole("dialog", { name: /编辑专家/ })).toBeVisible();
  await page.keyboard.press("Escape");

  await page.getByRole("tab", { name: "我的专家" }).click();
  await expect(page.getByTestId("agent-row").filter({ hasText: createdName }))
    .toBeVisible();
  await page.getByLabel("搜索专家").fill("不存在的专家名");
  await expect(page.getByText("没有匹配的专家")).toBeVisible();
  await page.getByLabel("搜索专家").fill("");

  await page.getByTestId("view-table").click();
  await expect(page).toHaveURL(/view=table/);
  await expect(page.getByRole("table", { name: "专家列表" })).toBeVisible();
  await page.getByTestId("view-card").click();
  await expect(page.getByTestId("agents-grid")).toBeVisible();
});

test("agents: dirty drawer asks before discarding edits", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `脏关闭专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  await card.getByTestId("agent-open").click();
  const drawer = page.getByRole("dialog", { name: /编辑专家/ });
  await expect(drawer).toBeVisible();
  await drawer.getByTestId("agent-drawer-desc").fill("未保存的描述");
  await expect(drawer.getByTestId("agent-dirty")).toBeVisible();

  await drawer.getByRole("button", { name: "关闭" }).click();
  const confirm = page.getByRole("dialog", { name: "放弃未保存的修改？" });
  await expect(confirm).toBeVisible();
  await confirm.getByRole("button", { name: "继续编辑" }).click();
  await expect(drawer).toBeVisible();

  await drawer.getByRole("button", { name: "关闭" }).click();
  await page.getByRole("dialog", { name: "放弃未保存的修改？" })
    .getByTestId("agent-discard").click();
  await expect(drawer).toBeHidden();
});

test("agents: card 试运行 opens the drawer on the test section", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `试运行专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();
  await card.getByTestId("agent-try").click();
  const drawer = page.getByRole("dialog", { name: /编辑专家/ });
  await expect(drawer.getByTestId("agent-drawer-test-message")).toBeVisible();
});

test("agents: config files publish snapshots and version rollback", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `文件版本专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  await card.getByTestId("agent-open").click();
  let drawer = page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) });
  await drawer.getByTestId("agent-more-config").click();
  await drawer.getByTestId("agent-section-files").click();
  await drawer.getByTestId("agent-file-new-name").fill("USER.md");
  await drawer.getByTestId("agent-file-create").click();
  await drawer.getByTestId("agent-file-content").fill("v1 prompt");
  await drawer.getByTestId("agent-save-file").click();
  await expect(page.getByText("已保存 USER.md")).toBeVisible();
  await drawer.getByRole("button", { name: "关闭" }).click();
  await expect(drawer).toBeHidden();

  await card.getByTestId("agent-publish").click();
  await page.getByRole("dialog", { name: "发布新版本" })
    .getByRole("button", { name: "确认发布" }).click();
  await expect(card.getByTestId("agent-status")).toHaveText("已发布 v1");

  await card.getByTestId("agent-open").click();
  drawer = page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) });
  await drawer.getByTestId("agent-more-config").click();
  await drawer.getByTestId("agent-section-files").click();
  await drawer.getByTestId("agent-file-content").fill("v2 prompt");
  await drawer.getByTestId("agent-save-file").click();
  await expect(page.getByText("已保存 USER.md")).toBeVisible();
  await drawer.getByRole("button", { name: "关闭" }).click();

  await card.getByTestId("agent-publish").click();
  await page.getByRole("dialog", { name: "发布新版本" })
    .getByRole("button", { name: "确认发布" }).click();
  await expect(card.getByTestId("agent-status")).toHaveText("已发布 v2");

  await card.getByTestId("agent-open").click();
  drawer = page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) });
  await drawer.getByTestId("agent-more-config").click();
  await drawer.getByTestId("agent-section-versions").click();
  const v1 = drawer.getByTestId("agent-version-row").filter({ hasText: "v1" });
  await expect(v1).toBeVisible();
  await v1.click();
  await v1.getByTestId("agent-rollback").click();
  await page.getByRole("dialog", { name: "回滚版本" })
    .getByTestId("agent-rollback-confirm").click();
  await expect(page.getByText(/已回滚到 v1/)).toBeVisible();

  await drawer.getByTestId("agent-section-files").click();
  await expect(drawer.getByTestId("agent-file-content")).toHaveValue("v1 prompt");
});

test("agents: install and uninstall an expert package", async ({ page }) => {
  await login(page);
  const cleanup = async () => {
    const agents = await (await page.request.get("/api/v1/agents")).json() as {
      items: Array<{ agentId: string; name: string }>;
    };
    for (const agent of agents.items.filter((item) => item.name === "运维专家")) {
      await page.request.delete(`/api/v1/agents/${agent.agentId}`);
    }
    const packs = await (await page.request.get("/api/v1/skill-packs")).json() as {
      items: Array<{ packId: string; name: string }>;
    };
    for (const pack of packs.items.filter((item) => item.name === "运维专家")) {
      await page.request.delete(`/api/v1/skill-packs/${pack.packId}`);
    }
  };
  await cleanup();

  await page.goto("/agents?tab=discover");
  const market = page.getByTestId("expert-market-section");
  await expect(market).toBeVisible();
  const marketCard = page.getByTestId("expert-market-card")
    .filter({ hasText: "运维专家" });
  await expect(marketCard).toBeVisible();
  await marketCard.getByTestId("expert-market-install").click();
  await expect(page.getByTestId("toast")).toContainText("已安装专家");

  const drawer = page.getByRole("dialog", { name: /编辑专家/ });
  await expect(drawer).toBeVisible();
  await page.keyboard.press("Escape");

  const installed = page.getByTestId("agent-row").filter({ hasText: "运维专家" });
  await expect(installed).toBeVisible();
  await expect(installed).toContainText("专家市场");
  await installed.getByTestId("agent-more").click();
  await installed.getByTestId("agent-uninstall").click();
  const confirm = page.getByRole("dialog", { name: "卸载专家包" });
  await expect(confirm).toBeVisible();
  await confirm.getByTestId("agent-uninstall-confirm").click();
  await expect(page.getByTestId("toast")).toContainText("已卸载");
  await expect(installed).toHaveCount(0);

  await cleanup();
});

test("agents: card menu opens management and info drawers", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `菜单专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  await card.getByTestId("agent-more").click();
  await page.getByTestId("agent-manage-tools").click();
  const tools = page.getByRole("dialog", { name: "工具", exact: true });
  await expect(tools.getByTestId("agent-tool-toggle").first()).toBeVisible();
  await page.keyboard.press("Escape");

  await card.getByTestId("agent-more").click();
  await page.getByTestId("agent-manage-plugins").click();
  const plugins = page.getByRole("dialog", { name: "插件", exact: true });
  await expect(plugins.getByRole("link", { name: "打开插件管理" })).toBeVisible();
  await page.keyboard.press("Escape");
});

test("agents: avatar, color and tagline save to the card", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `资料专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  await card.getByTestId("agent-open").click();
  const drawer = page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) });
  await drawer.locator('[data-testid="agent-avatar-option"][data-avatar="🧠"]').click();
  await drawer.locator('[data-testid="agent-color-option"][data-color="#7c3aed"]').click();
  await drawer.getByTestId("agent-drawer-tagline").fill("一句话标签");
  await drawer.getByTestId("agent-visibility-all").check();
  await drawer.getByTestId("agent-avatar-upload").setInputFiles({
    name: "avatar.png",
    mimeType: "image/png",
    buffer: Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=",
      "base64",
    ),
  });
  await drawer.getByTestId("agent-save-draft").click();
  await expect(page.getByText(`已保存 ${name} 草稿`)).toBeVisible();
  await page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) })
    .getByRole("button", { name: "关闭" }).click();

  await expect(card.locator("img")).toBeVisible();
  await expect(card).toContainText("一句话标签");
});

test("agents: bind an expert to a local storage backend", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const backendName = `E2E 存储 ${stamp}`;
  const root = join(tmpdir(), "polyopus-e2e-agent-storage", String(stamp));
  const createdBackend = await page.request.post(
    "/api/v1/admin/storage/backends",
    {
      data: {
        name: backendName,
        kind: "local",
        config: { rootDir: root },
      },
    },
  );
  expect(createdBackend.status()).toBe(201);
  const backend = await createdBackend.json();

  await page.goto("/agents");
  const name = `存储专家 ${stamp}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  await card.getByTestId("agent-open").click();
  const drawer = page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) });
  const drawerBody = drawer.locator('div[class*="drawerBody"]');
  await expect.poll(async () => drawerBody.evaluate(
    (el) => (el as HTMLElement).scrollWidth - (el as HTMLElement).clientWidth,
  )).toBe(0);
  await drawer.getByTestId("agent-storage-backend").scrollIntoViewIfNeeded();
  await drawer.getByTestId("agent-storage-backend").selectOption(backend.backendId);
  await expect(drawer.getByText(/只影响此后新写入的文件/)).toBeVisible();
  await drawer.getByTestId("agent-save-draft").click();
  await expect(page.getByText(`已保存 ${name} 草稿`)).toBeVisible();
  await drawer.getByRole("button", { name: "关闭" }).click();

  await card.getByTestId("agent-open").click();
  const reopened = page.getByRole("dialog", { name: new RegExp(`编辑专家 · ${name}`) });
  await expect(reopened.getByTestId("agent-storage-backend"))
    .toHaveValue(backend.backendId);
  await expect(reopened.getByTestId("agent-storage-root")).toContainText(root);

  const agents = await page.request.get(`/api/v1/agents?q=${encodeURIComponent(name)}`);
  const agentId = (await agents.json()).items[0].agentId as string;
  await reopened.getByRole("button", { name: "关闭" }).click();
  await page.request.patch(`/api/v1/agents/${agentId}`, {
    data: { storageBackendId: "" },
  });
  await page.request.delete(`/api/v1/agents/${agentId}`);
  await page.request.delete(`/api/v1/admin/storage/backends/${backend.backendId}`);
});

test("agents: workspace opens in a modal, not a route jump", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `工作区专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  await card.getByTestId("agent-workspace").click();
  const dialog = page.getByRole("dialog", { name: "工作区", exact: true });
  await expect(dialog).toBeVisible();
  await expect(page).toHaveURL(/\/agents/);
  await expect(dialog.getByTestId("workspace-side-pane")).toHaveCount(0);
  await dialog.getByRole("button", { name: "关闭" }).click();
  await expect(dialog).toBeHidden();
  await expect(page).toHaveURL(/\/agents/);
});

test("agents: MBTI, memory and channels open as module dialogs", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  const name = `模块专家 ${Date.now()}`;
  await page.getByTestId("agent-new").click();
  await page.getByTestId("agent-name").fill(name);
  await page.getByTestId("agent-create").click();
  const card = page.getByTestId("agent-row").filter({ hasText: name });
  await expect(card).toBeVisible();

  for (const [menu, title] of [
    ["agent-manage-mbti", "MBTI 人格选择"],
    ["agent-manage-memory", "记忆"],
    ["agent-manage-channels", "通道"],
  ] as const) {
    await card.getByTestId("agent-more").click();
    await page.getByTestId(menu).click();
    const dialog = page.getByRole("dialog", { name: title, exact: true });
    await expect(dialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});

test("agents: shared experts are listed and read-only for other members", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const alice = `alice_${stamp}`;
  const bob = `bob_${stamp}`;
  for (const name of [alice, bob]) {
    const created = await page.request.post("/api/v1/users", {
      data: { username: name, password: `${name}-password`, roles: ["member"] },
    });
    expect(created.ok()).toBeTruthy();
  }

  await page.request.post("/api/v1/auth/logout");
  const aliceLogin = await page.request.post("/api/v1/auth/login", {
    data: { username: alice, password: `${alice}-password` },
  });
  expect(aliceLogin.ok()).toBeTruthy();
  const expertName = `共享专家 ${stamp}`;
  const created = await page.request.post("/api/v1/agents", {
    data: { name: expertName },
  });
  expect(created.ok()).toBeTruthy();
  const agentId = (await created.json()).agentId as string;
  const shared = await page.request.patch(`/api/v1/agents/${agentId}`, {
    data: { visibility: "all" },
  });
  expect(shared.ok()).toBeTruthy();

  await page.request.post("/api/v1/auth/logout");
  const bobLogin = await page.request.post("/api/v1/auth/login", {
    data: { username: bob, password: `${bob}-password` },
  });
  expect(bobLogin.ok()).toBeTruthy();

  await page.goto("/agents");
  const card = page.getByTestId("agent-row").filter({ hasText: expertName });
  await expect(card).toBeVisible();
  await expect(card.getByText("共享 · 只读")).toBeVisible();
  await expect(card.getByTestId("agent-open")).toBeDisabled();
  await expect(card.getByTestId("agent-delete")).toBeDisabled();
  await expect(card.getByTestId("agent-publish")).toBeDisabled();
  await expect(card.getByTestId("agent-try")).toBeEnabled();

  await page.getByRole("button", { name: /^共享/ }).click();
  await expect(card).toBeVisible();
  await page.getByTestId("view-table").click();
  const row = page.getByRole("row").filter({ hasText: expertName });
  await expect(row).toBeVisible();
  await expect(row.getByText("共享 · 只读")).toBeVisible();
});
