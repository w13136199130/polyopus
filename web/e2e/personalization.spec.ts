import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("personalization: memory create, correct, pause and delete", async ({ page }) => {
  await login(page);
  await page.goto("/personalization");
  await expect(page.getByRole("heading", { name: /^个性化/ })).toBeVisible();
  await page.getByTestId("personalization-tab-memory").click();

  const original = `偏好：回答先给结论 ${Date.now()}`;
  await page.getByTestId("memory-new").click();
  const create = page.getByRole("dialog", { name: "新增记忆" });
  await create.getByTestId("memory-text").fill(original);
  await create.getByTestId("memory-save").click();
  await expect(page.getByText("已新增记忆")).toBeVisible();

  const row = page.getByTestId("memory-row").filter({ hasText: original });
  await expect(row).toBeVisible();

  await row.getByTestId("memory-edit").click();
  const edit = page.getByRole("dialog", { name: "纠错记忆" });
  const corrected = `${original}，再给依据`;
  await edit.getByTestId("memory-text").fill(corrected);
  await edit.getByTestId("memory-save").click();
  await expect(page.getByText("已保存记忆")).toBeVisible();
  await expect(page.getByTestId("memory-row").filter({ hasText: "再给依据" })).toBeVisible();

  await page.getByTestId("memory-pause").click();
  await expect(page.getByText("已暂停记忆写入")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("memory-pause")).toBeChecked();
  await page.getByTestId("memory-pause").click();
  await expect(page.getByText("已恢复记忆写入")).toBeVisible();

  // user-level file view: generated USER.md / MEMORY.md (read-only)
  await page.getByTestId("personalization-files-link").click();
  await expect(page.getByTestId("profile-files")).toBeVisible();
  await expect(page.getByTestId("profile-file-USER.md")).toContainText("admin");
  await expect(page.getByTestId("profile-file-MEMORY.md")).toContainText("再给依据");

  await page.getByTestId("personalization-files-back").click();
  const correctedRow = page.getByTestId("memory-row").filter({ hasText: corrected });
  await correctedRow.getByTestId("memory-delete").click();
  await page.getByRole("dialog", { name: "删除记忆" })
    .getByTestId("memory-delete-confirm").click();
  await expect(page.getByText("已删除记忆")).toBeVisible();

  await page.getByTestId("personalization-tab-tools").click();
  await expect(page).toHaveURL(/tab=tools/);
  await page.getByTestId("personalization-tab-mbti").click();
  await page.getByTestId("mbti-card-INTJ").click();
  await page.getByTestId("mbti-save").click();
  await expect(page.getByText("已保存 INTJ")).toBeVisible();
  await page.reload();
  await page.getByTestId("personalization-tab-mbti").click();
  await expect(page.getByTestId("mbti-current")).toContainText("INTJ");
  await page.getByTestId("mbti-clear").click();
  await expect(page.getByText("已清除人格偏好")).toBeVisible();
  await expect(page.getByTestId("mbti-current")).toContainText("未设置");

  await page.getByTestId("personalization-tab-skills").click();
  await expect(page.getByTestId("personal-skills-tab-installed")).toBeVisible();
  await expect(page.getByTestId("personalization-tab-skills"))
    .toHaveAttribute("aria-pressed", "true");

  // Skills has its own Octop-style sub-tabs; packs opens the market drawer.
  await page.getByTestId("personal-skills-tab-builtin").click();
  const builtinCard = page.getByTestId("builtin-skill-card")
    .filter({ hasText: "任务拆解" });
  await expect(builtinCard).toBeVisible();
  const refreshIcon = page.getByTestId("builtin-refresh").locator("svg");
  await expect(refreshIcon).toBeVisible();
  const refreshBox = await refreshIcon.boundingBox();
  expect(refreshBox).not.toBeNull();
  expect(refreshBox!.width).toBeGreaterThan(10);
  await page.getByTestId("builtin-view-table").click();
  await expect(page.getByTestId("builtin-skill-table")).toContainText("任务拆解");
  await page.getByTestId("builtin-view-card").click();
  const builtinToggle = page.getByTestId("builtin-toggle-bi_planning");
  if ((await builtinToggle.textContent())?.trim() === "停用") {
    await builtinToggle.click();
    await expect(page.getByTestId("toast")).toContainText("已停用内置技能");
    await expect(page.getByTestId("toast")).toBeHidden({ timeout: 8_000 });
  }
  await expect(builtinCard).toContainText("已停用");
  await builtinCard.click();
  const skillDetail = page.getByRole("dialog", { name: "查看技能" });
  await expect(skillDetail.getByTestId("skill-detail-name"))
    .toContainText("任务拆解");
  await expect(skillDetail.getByTestId("skill-detail-path"))
    .toContainText("/builtin/bi_planning/SKILL.md");
  await expect(skillDetail.getByTestId("skill-detail-description"))
    .toContainText("把目标拆成可验证的步骤");
  await expect(skillDetail).toContainText("技能实现内容");
  await skillDetail.getByTestId("skill-display-en").click();
  await expect(skillDetail.getByTestId("skill-detail-display-name"))
    .toContainText("任务拆解");
  await skillDetail.getByTestId("skill-display-zh").click();
  await expect(skillDetail.getByTestId("skill-detail-preview"))
    .toContainText("任务拆解");
  await expect(skillDetail.getByTestId("skill-detail-preview"))
    .toContainText("最短路径");
  await expect(skillDetail.getByTestId("skill-detail-toggle")).not.toBeChecked();
  await expect(skillDetail.getByTestId("skill-detail-close")).toBeInViewport();
  const previewBox = await skillDetail.getByTestId("skill-detail-preview")
    .boundingBox();
  const closeBox = await skillDetail.getByTestId("skill-detail-close")
    .boundingBox();
  expect(previewBox).not.toBeNull();
  expect(closeBox).not.toBeNull();
  expect(previewBox!.height).toBeGreaterThan(240);
  expect(closeBox!.y - (previewBox!.y + previewBox!.height)).toBeLessThan(72);
  await skillDetail.getByRole("tab", { name: "源码" }).click();
  await expect(skillDetail.getByTestId("skill-detail-source"))
    .toContainText("# 任务拆解");
  await skillDetail.getByTestId("skill-detail-close").click();
  await page.getByTestId("builtin-toggle-bi_planning").click();
  await expect(page.getByTestId("toast")).toContainText("已启用内置技能");

  await page.getByTestId("personal-skills-tab-market").click();
  await expect(page.getByTestId("personal-market-category-recommended")).toBeVisible();
  await page.getByTestId("personal-market-category-trending").click();
  await expect(page.getByTestId("personal-market-card")
    .filter({ hasText: "运维排障包" })).toBeVisible();
  await page.getByTestId("personal-market-category-downloads").click();
  await expect(page.getByTestId("personal-market-card").first()).toBeVisible();

  await page.getByTestId("personal-skills-tab-packs").click();
  await page.getByTestId("personal-skills-market-open").click();
  await expect(page.getByRole("dialog", { name: "从技能市场导入" })).toBeVisible();
  await expect(page.getByTestId("personal-market-card")
    .filter({ hasText: "运维排障包" })).toBeVisible();
  await page.keyboard.press("Escape");
});

test("personalization: market install lands in installed with toggle and uninstall", async ({ page }) => {
  await login(page);
  const cleanup = async () => {
    const data = await (await page.request.get("/api/v1/skill-packs")).json() as {
      items: Array<{ packId: string; name: string }>;
    };
    for (const pack of data.items.filter((item) => item.name === "运维排障包")) {
      await page.request.delete(`/api/v1/skill-packs/${pack.packId}`);
    }
  };
  await cleanup();
  const agentName = `市场安装专家 ${Date.now()}`;
  const agentResponse = await page.request.post("/api/v1/agents", {
    data: { name: agentName },
  });
  expect(agentResponse.ok()).toBe(true);
  const agent = await agentResponse.json() as { agentId: string };

  await page.goto("/personalization");
  await page.getByTestId("personalization-tab-skills").click();
  await page.getByTestId("personal-skills-tab-market").click();
  await page.getByTestId(`personalization-expert-${agent.agentId}`).click();
  const marketCard = page.getByTestId("personal-market-card")
    .filter({ hasText: "运维排障包" });
  await expect(marketCard).toBeVisible();
  await marketCard.getByTestId("personal-market-install").click();
  await expect(page.getByTestId("toast")).toContainText("已安装");

  const installedCard = page.getByTestId("installed-skill-card")
    .filter({ hasText: "运维排障包" });
  await expect(installedCard).toBeVisible();
  await expect(installedCard).toContainText("已启用");

  await installedCard.getByRole("button", { name: "停用" }).click();
  await expect(page.getByTestId("toast")).toContainText("已停用技能");
  await expect(installedCard).toContainText("已停用");

  await installedCard.getByRole("button", { name: "卸载" }).click();
  const dialog = page.getByRole("dialog", { name: "卸载技能" });
  await expect(dialog).toBeVisible();
  await dialog.getByTestId("installed-uninstall-confirm").click();
  await expect(page.getByTestId("toast")).toContainText("已卸载");
  await expect(installedCard).toHaveCount(0);

  await cleanup();
  await page.request.delete(`/api/v1/agents/${agent.agentId}`);
});

test("personalization: expert selector scopes tools and MBTI", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const names = [`个性化 A ${stamp}`, `个性化 B ${stamp}`];
  const agents = [] as Array<{ agentId: string; name: string }>;
  for (const name of names) {
    const response = await page.request.post("/api/v1/agents", { data: { name } });
    expect(response.ok()).toBe(true);
    agents.push(await response.json());
  }
  const [first, second] = agents;

  await page.goto("/personalization?tab=tools");
  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  const firstTool = page.locator("article").filter({ hasText: "fs.read" })
    .getByTestId("personalization-agent-tool");
  await expect(firstTool).toBeChecked();
  await firstTool.uncheck();
  await page.getByTestId("personalization-tools-save").click();

  await page.getByTestId(`personalization-expert-${second.agentId}`).click();
  const secondTool = page.locator("article").filter({ hasText: "fs.read" })
    .getByTestId("personalization-agent-tool");
  await expect(secondTool).toBeChecked();

  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  await expect(page.locator("article").filter({ hasText: "fs.read" })
    .getByTestId("personalization-agent-tool")).not.toBeChecked();

  await page.getByTestId("personalization-tab-mbti").click();
  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  await page.getByTestId("mbti-card-INTJ").click();
  await page.getByTestId("mbti-save").click();
  await expect(page.getByText("已保存 INTJ")).toBeVisible();
  await page.getByTestId(`personalization-expert-${second.agentId}`).click();
  await expect(page.getByTestId("mbti-current")).toContainText("未设置");
  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  await expect(page.getByTestId("mbti-current")).toContainText("INTJ");

  for (const agent of agents) {
    await page.request.delete(`/api/v1/agents/${agent.agentId}`);
  }
});

test("personalization: channels bind per expert", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const channelName = `个性化通道 ${stamp}`;
  const agents = [] as Array<{ agentId: string; name: string }>;
  for (const name of [`通道 A ${stamp}`, `通道 B ${stamp}`]) {
    const response = await page.request.post("/api/v1/agents", { data: { name } });
    expect(response.ok()).toBe(true);
    agents.push(await response.json());
  }
  const channelResponse = await page.request.post("/api/v1/channels", {
    data: {
      kind: "feishu",
      displayName: channelName,
      appId: `cli_${stamp}`,
      appSecret: "secret",
    },
  });
  expect(channelResponse.ok()).toBe(true);
  const channel = await channelResponse.json() as { channelId: string };
  const [first, second] = agents;

  await page.goto("/personalization?tab=channels");
  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  const toggle = page.getByTestId("personalization-channel-toggle");
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await expect(toggle).toBeChecked();

  await page.getByTestId(`personalization-expert-${second.agentId}`).click();
  await expect(page.getByTestId("personalization-channel-toggle")).not.toBeChecked();
  await expect(page.getByText(`当前绑定：${first.name}`)).toBeVisible();
  await page.getByTestId("personalization-channel-toggle").click();
  await expect(page.getByTestId("personalization-channel-toggle")).toBeChecked();

  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  await expect(page.getByTestId("personalization-channel-toggle")).not.toBeChecked();

  await page.request.delete(`/api/v1/channels/${channel.channelId}`);
  for (const agent of agents) {
    await page.request.delete(`/api/v1/agents/${agent.agentId}`);
  }
});
