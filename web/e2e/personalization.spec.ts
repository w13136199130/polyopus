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
  await expect(page.getByTestId("memory-retrieval-mode")).toContainText("关键词召回");

  const original = `偏好：回答先给结论 ${Date.now()}`;
  await page.getByTestId("memory-new").click();
  const create = page.getByRole("dialog", { name: "新增记忆" });
  await create.getByTestId("memory-text").fill(original);
  await create.getByTestId("memory-save").click();
  await expect(page.getByText("已新增记忆")).toBeVisible();

  await page.getByTestId("memory-tab-longterm").click();
  const row = page.getByTestId("memory-row").filter({ hasText: original });
  await expect(row).toBeVisible();

  // D-05: recall test shows explainable score breakdown and evidence.
  await page.getByTestId("memory-recall-input").fill("回答先给结论");
  await page.getByTestId("memory-recall-run").click();
  const recallResult = page.getByTestId("memory-recall-result");
  await expect(recallResult.getByTestId("memory-recall-mode")).toContainText("关键词召回");
  const recallHit = recallResult.getByTestId("memory-recall-hit")
    .filter({ hasText: original });
  await expect(recallHit).toBeVisible();
  await expect(recallHit.getByTestId("memory-why-source")).toContainText("用户显式写入");
  await expect(recallHit.getByTestId("memory-why-evidence")).toContainText("记录人");
  await expect(recallHit.getByTestId("explain-lexical")).toBeVisible();
  await expect(recallHit.getByTestId("memory-why-total")).toContainText("关键词召回");

  await row.getByTestId("memory-edit").click();
  const edit = page.getByRole("dialog", { name: "纠错记忆" });
  const corrected = `${original}，再给依据`;
  await edit.getByTestId("memory-text").fill(corrected);
  await edit.getByTestId("memory-save").click();
  await expect(page.getByText("已保存记忆")).toBeVisible();
  await expect(page.getByTestId("memory-row").filter({ hasText: "再给依据" })).toBeVisible();

  await page.getByTestId("memory-tab-settings").click();
  await expect(page.getByTestId("memory-retrieval-note")).toContainText("关键词召回");
  await expect(page.getByTestId("memory-extraction-jobs")).toBeVisible();
  await expect(page.getByTestId("memory-extraction-stats")).toContainText("失败");
  await page.getByTestId("memory-capture-idle").click();
  await page.getByTestId("memory-settings-save").click();
  await expect(page.getByText("已保存记忆提取设置")).toBeVisible();
  await page.getByTestId("memory-pause").click();
  await expect(page.getByText("已暂停记忆写入")).toBeVisible();
  await page.reload();
  await page.getByTestId("personalization-tab-memory").click();
  await page.getByTestId("memory-tab-settings").click();
  await expect(page.getByTestId("memory-capture-idle")).toBeChecked();
  await expect(page.getByTestId("memory-pause")).toBeChecked();
  await page.getByTestId("memory-pause").click();
  await expect(page.getByText("已恢复记忆写入")).toBeVisible();

  // read-only projections: USER.md / MEMORY.md
  await page.getByTestId("memory-tab-userfile").click();
  await expect(page.getByTestId("profile-file-USER.md")).toContainText("admin");
  await page.getByTestId("memory-tab-strong").click();
  await expect(page.getByTestId("profile-file-MEMORY.md")).toContainText("再给依据");

  await page.getByTestId("memory-tab-longterm").click();
  const correctedRow = page.getByTestId("memory-row").filter({ hasText: corrected });
  await correctedRow.getByTestId("memory-delete").click();
  await page.getByRole("dialog", { name: "删除记忆" })
    .getByTestId("memory-delete-confirm").click();
  await expect(page.getByText("已删除记忆")).toBeVisible();

  // emotion diary is manual and stores real rows
  await page.getByTestId("memory-tab-emotion").click();
  await page.getByTestId("memory-emotion-mood-happy").click();
  await page.getByTestId("memory-emotion-note").fill("今天整理了记忆页");
  await page.getByTestId("memory-emotion-save").click();
  await expect(page.getByText("已记录今天的心情")).toBeVisible();
  const emotionRow = page.getByTestId("memory-emotion-row")
    .filter({ hasText: "今天整理了记忆页" });
  await expect(emotionRow).toBeVisible();
  await emotionRow.getByTestId("memory-emotion-delete").click();
  await page.getByRole("dialog", { name: "删除情绪记录" })
    .getByTestId("memory-emotion-delete-confirm").click();
  await expect(page.getByText("已删除情绪记录")).toBeVisible();

  await page.getByTestId("memory-tab-events").click();
  await expect(page.getByTestId("memory-event-row").first()).toBeVisible();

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
  await expect(page.getByText("已清除风格偏好")).toBeVisible();
  await expect(page.getByTestId("mbti-current")).toContainText("尚未选择风格偏好");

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
  // CAP-13: enabling a builtin now belongs to an expert assembly; this page
  // only previews the catalog, so no toggle assertion here.
  await expect(builtinCard).toContainText("内置");
  await builtinCard.click();
  const skillDetail = page.getByRole("dialog", { name: "查看技能" });
  await expect(skillDetail.getByTestId("skill-detail-name"))
    .toContainText("任务拆解");
  await expect(skillDetail.getByTestId("skill-detail-path"))
    .toContainText("/builtin/bi_planning/SKILL.md");
  await expect(skillDetail.getByTestId("skill-detail-description"))
    .toContainText("把目标拆成可验证的步骤");
  await expect(skillDetail.getByTestId("skill-detail-version")).toBeVisible();
  await expect(skillDetail.getByTestId("skill-detail-usage")).toContainText("尚未使用");
  await expect(skillDetail).toContainText("技能实现内容");
  await skillDetail.getByTestId("skill-display-en").click();
  await expect(skillDetail.getByTestId("skill-detail-display-name"))
    .toContainText("任务拆解");
  await skillDetail.getByTestId("skill-display-zh").click();
  await expect(skillDetail.getByTestId("skill-detail-preview"))
    .toContainText("任务拆解");
  await expect(skillDetail.getByTestId("skill-detail-preview"))
    .toContainText("最短路径");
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
  const firstCard = page.locator("article").filter({ hasText: "fs.read" });
  const firstTool = firstCard.getByTestId("personalization-agent-tool");
  await expect(firstTool).toBeChecked();
  await firstCard.getByRole("button", { name: "查看" }).click();
  const detail = page.getByRole("dialog", { name: "读取文件" });
  await expect(detail).toContainText("输入参数");
  await detail.getByTestId("tool-detail-close").click();
  await firstTool.uncheck();
  await expect(page.getByTestId("toast")).toContainText("读取文件已停用");
  await page.getByTestId("toast").click();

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
  await expect(page.getByTestId("mbti-current")).toContainText("尚未选择风格偏好");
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
  const channelCard = page.locator("article").filter({ hasText: channelName });
  const toggle = channelCard.getByRole("switch");
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await expect(toggle).toBeChecked();

  await page.getByTestId(`personalization-expert-${second.agentId}`).click();
  await expect(channelCard.getByRole("switch")).not.toBeChecked();
  await expect(channelCard).toContainText(`当前绑定：${first.name}`);
  await channelCard.getByRole("switch").click();
  await expect(channelCard.getByRole("switch")).toBeChecked();

  await page.getByTestId(`personalization-expert-${first.agentId}`).click();
  await expect(channelCard.getByRole("switch")).not.toBeChecked();

  await page.request.delete(`/api/v1/channels/${channel.channelId}`);
  for (const agent of agents) {
    await page.request.delete(`/api/v1/agents/${agent.agentId}`);
  }
});

test("personalization: copy, preview and reset expert config", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const created: Array<{ agentId: string; name: string }> = [];
  for (const name of [`配置源 ${stamp}`, `配置目标 ${stamp}`]) {
    const response = await page.request.post("/api/v1/agents", { data: { name } });
    expect(response.ok()).toBe(true);
    created.push(await response.json());
  }
  const [source, target] = created;
  const patched = await page.request.patch(`/api/v1/agents/${source.agentId}`, {
    data: { mbti: "INTJ" },
  });
  expect(patched.ok()).toBe(true);

  await page.goto(`/personalization?tab=mbti&agent=${target.agentId}`);
  await page.getByTestId("personalization-config").click();
  const drawer = page.getByRole("dialog", { name: "配置操作" });
  await expect(drawer).toBeVisible();
  await drawer.getByTestId("config-source").selectOption(source.agentId);

  // Keep the copy deterministic: only the MBTI module.
  for (const key of ["skills", "subagents", "tools", "plugins", "channels", "memory"]) {
    const box = drawer.getByTestId(`config-module-${key}`);
    if (await box.isChecked()) await box.uncheck();
  }
  await drawer.getByTestId("config-copy").click();
  await expect(page.getByTestId("toast")).toContainText("已复制：MBTI 1 项");

  await drawer.getByRole("tab", { name: "生效预览" }).click();
  await expect(drawer.getByText("INTJ", { exact: true })).toBeVisible();

  await drawer.getByRole("tab", { name: "重置模块" }).click();
  await drawer.getByTestId("config-reset-mbti").click();
  const confirm = page.getByRole("dialog", { name: "重置MBTI？" });
  await confirm.getByTestId("config-reset-confirm").click();
  await expect(page.getByTestId("toast")).toContainText("已重置 MBTI（清理 1 项）");

  await page.keyboard.press("Escape");
  await expect(drawer).toBeHidden();
  const targetNow = await page.request.get(`/api/v1/agents/${target.agentId}`);
  expect(((await targetNow.json()) as { mbti?: string | null }).mbti ?? "")
    .toBe("");

  for (const agent of created) {
    await page.request.delete(`/api/v1/agents/${agent.agentId}`);
  }
});

test("personalization: expert selector uses horizontal scroll for many experts", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const created: string[] = [];
  try {
    for (let index = 0; index < 10; index += 1) {
      const response = await page.request.post("/api/v1/agents", {
        data: { name: `滚动专家 ${stamp}-${index}` },
      });
      expect(response.ok()).toBe(true);
      created.push((await response.json()).agentId as string);
    }
    await page.goto(`/personalization?tab=skills&agent=${created[0]}`);
    const rail = page.getByTestId("personalization-expert-rail");
    await expect(rail).toBeVisible();
    await expect.poll(async () => (
      rail.evaluate((node) => node.scrollWidth > node.clientWidth)
    )).toBe(true);
    const right = page.getByTestId("expert-scroll-right");
    await expect(right).toBeVisible();
    await right.click();
    await expect(page.getByTestId("expert-scroll-left")).toBeVisible();
  } finally {
    for (const agentId of created) {
      await page.request.delete(`/api/v1/agents/${agentId}`);
    }
  }
});

test("personalization: runtime plugin can be enabled per expert", async ({ page }) => {
  await login(page);
  await page.request.delete("/api/v1/plugins/unit-convert");
  const installed = await page.request.post(
    "/api/v1/plugins/market/unit-convert/install",
  );
  expect(installed.ok()).toBe(true);
  const created = await page.request.post("/api/v1/agents", {
    data: { name: `插件开关 ${Date.now()}` },
  });
  const agentId = (await created.json()).agentId as string;

  await page.goto(`/personalization?tab=plugins&agent=${agentId}`);
  const card = page.getByTestId("personalization-plugin-card")
    .filter({ hasText: "单位换算" });
  await expect(card).toBeVisible();
  await expect(card).toContainText("plugin.unit-convert.convert");
  const toggle = card.getByTestId("personalization-plugin-toggle");
  await expect(toggle).not.toBeChecked();
  await toggle.click();
  await expect(toggle).toBeChecked();

  await page.request.delete(`/api/v1/agents/${agentId}`);
  await page.request.delete("/api/v1/plugins/unit-convert");
});

test("personalization: memory tree rebuild, rename and delete", async ({ page }) => {
  await login(page);
  const created = await page.request.post("/api/v1/agents", {
    data: { name: `记忆树 ${Date.now()}` },
  });
  const agentId = (await created.json()).agentId as string;
  for (const text of ["我喜欢先给结论", "我喜欢用中文回答"]) {
    const response = await page.request.post("/api/v1/memories", {
      data: { kind: "preference", text, agentId },
    });
    expect(response.status()).toBe(201);
  }

  await page.goto(`/personalization?tab=memory&agent=${agentId}`);
  await page.getByTestId("memory-tab-tree").click();
  await expect(page.getByText("还没有构建记忆树")).toBeVisible();
  await page.getByTestId("memory-tree-rebuild").click();
  await page.getByTestId("memory-tree-rebuild-confirm").click();
  await expect(page.getByText("已重建 1 个主题")).toBeVisible();

  const topic = page.getByTestId("memory-topic").filter({ hasText: "偏好与沟通" });
  await expect(topic).toBeVisible();
  await expect(topic).toContainText("2 条");
  await topic.getByTestId("memory-topic-edit").click();
  const editor = page.getByRole("dialog", { name: "编辑主题" });
  await editor.getByTestId("memory-topic-title").fill("回答风格");
  await editor.getByTestId("memory-topic-summary").fill("先结论，再用中文");
  await editor.getByTestId("memory-topic-save").click();
  await expect(page.getByText("已更新主题")).toBeVisible();
  await expect(page.getByTestId("memory-topic")).toContainText("回答风格");

  await page.getByTestId("memory-topic-delete").click();
  await page.getByRole("dialog", { name: "删除主题" })
    .getByTestId("memory-topic-delete-confirm").click();
  await expect(page.getByText("已删除主题，原子记忆仍保留")).toBeVisible();
  await expect(page.getByTestId("memory-topic")).toHaveCount(0);

  await page.request.delete(`/api/v1/agents/${agentId}`);
});

test("personalization: proactive care settings and manual run", async ({ page }) => {
  await login(page);
  const created = await page.request.post("/api/v1/agents", {
    data: { name: `主动关怀 ${Date.now()}` },
  });
  const agentId = (await created.json()).agentId as string;

  await page.goto(`/personalization?tab=memory&agent=${agentId}`);
  await page.getByTestId("memory-tab-care").click();
  await expect(page.getByTestId("proactive-enabled")).not.toBeChecked();
  await expect(page.getByText("还没有发送过主动关怀")).toBeVisible();

  await page.getByTestId("proactive-run").click();
  await expect(page.getByText("已发送一条主动关怀")).toBeVisible();
  const event = page.getByTestId("proactive-event").first();
  await expect(event).toContainText("手动触发");
  await expect(event).toContainText("已发送");
  await expect(event.getByRole("link", { name: "打开会话" })).toBeVisible();

  await page.getByTestId("proactive-enabled").click();
  await page.getByTestId("proactive-idle-hours").fill("6");
  await page.getByTestId("proactive-save").click();
  await expect(page.getByText("已保存主动关怀设置")).toBeVisible();

  const saved = await page.request.get(
    `/api/v1/proactive/settings?agentId=${agentId}`,
  );
  const settings = await saved.json() as {
    enabled: boolean; idleHours: number; dailyTime: string;
  };
  expect(settings.enabled).toBe(true);
  expect(settings.idleHours).toBe(6);

  const notifications = await page.request.get(
    "/api/v1/notifications?unreadOnly=1",
  );
  expect(JSON.stringify(await notifications.json())).toContain("主动关怀");

  const href = await event.getByRole("link", { name: "打开会话" })
    .getAttribute("href");
  expect(href).toContain("threadId=");
  await page.goto(href as string);
  await expect(page.getByTestId("markdown-view")
    .getByText(/这是一次主动关怀测试/)).toBeVisible();

  await page.request.delete(`/api/v1/agents/${agentId}`);
});
