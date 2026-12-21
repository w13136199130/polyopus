import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("skills: packs, skills, and expert assembly", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const packName = `运维技能包 ${stamp}`;
  const expertName = `技能专家 ${stamp}`;

  const createdAgent = await page.request.post("/api/v1/agents", {
    data: { name: expertName },
  });
  const agentId = (await createdAgent.json()).agentId as string;

  await page.goto("/skills");
  await expect(page.getByRole("heading", { name: "技能包", level: 1 })).toBeVisible();

  // Pack + skill are library objects; no expert is chosen here.
  await page.getByTestId("pack-new").click();
  const packDialog = page.getByRole("dialog", { name: "创建技能包" });
  await packDialog.getByTestId("pack-name").fill(packName);
  await packDialog.getByTestId("pack-description").fill("线上排障常用技能");
  await packDialog.getByTestId("pack-save").click();
  await expect(page.getByTestId("pack-title")).toHaveText(packName);

  await page.getByTestId("skill-add").click();
  const form = page.getByRole("dialog", { name: "创建技能" });
  await form.getByTestId("skill-name").fill("日志排查");
  await form.getByTestId("skill-description").fill("先看错误日志");
  await form.getByTestId("skill-content").fill("## 何时使用\n\n- 线上报错");
  await form.getByTestId("skill-save").click();
  await expect(page.getByTestId("skill-card").filter({ hasText: "日志排查" }))
    .toBeVisible();

  // View preview, then edit from the drawer.
  const card = page.getByTestId("skill-card").filter({ hasText: "日志排查" });
  await card.getByTestId("skill-view").click();
  const view = page.getByRole("dialog", { name: "查看技能" });
  await expect(view).toContainText("线上报错");
  await expect(view.getByTestId("skill-detail-version")).toContainText("1.0.0");
  await expect(view.getByTestId("skill-detail-dependencies")).toContainText("无");
  await expect(view.getByTestId("skill-detail-usage")).toContainText("尚未使用");
  await view.getByTestId("skill-edit").click();
  const edit = page.getByRole("dialog", { name: "编辑技能" });
  await expect(edit.getByTestId("skill-content")).toHaveValue(/线上报错/);
  await edit.getByTestId("skill-name").fill("日志排查 v2");
  await edit.getByTestId("skill-save").click();
  await expect(page.getByTestId("skill-card").filter({ hasText: "日志排查 v2" }))
    .toBeVisible();

  // Export downloads a ZIP; importing it creates a second, independent pack.
  const packsBefore = (await (await page.request.get("/api/v1/skill-packs")).json()) as {
    items: Array<{ packId: string; name: string }>;
  };
  const originalId = packsBefore.items.find((pack) => pack.name === packName)?.packId;
  expect(originalId).toBeTruthy();
  if (!originalId) throw new Error("original pack missing");
  const downloadPromise = page.waitForEvent("download");
  await page.getByTestId("pack-export").click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.zip$/);

  const exported = await page.request.get(
    `/api/v1/skill-packs/${originalId}/export`,
  );
  await page.getByTestId("pack-import-input").setInputFiles({
    name: "技能包.zip",
    mimeType: "application/zip",
    buffer: await exported.body(),
  });
  await expect(page.getByTestId("pack-import-note")).toContainText("已导入");
  await expect(page.getByTestId("skill-card").filter({ hasText: "日志排查 v2" }))
    .toBeVisible();
  const packsAfter = (await (await page.request.get("/api/v1/skill-packs")).json()) as {
    items: Array<{ packId: string; name: string }>;
  };
  const importedId = packsAfter.items.find(
    (pack) => pack.name === packName && pack.packId !== originalId,
  )?.packId;
  expect(importedId).toBeTruthy();
  if (!importedId) throw new Error("imported pack missing");
  await page.request.delete(`/api/v1/skill-packs/${importedId}`);

  // Experts assemble skills from the card ⋯ menu.
  await page.goto(`/agents?agent=${encodeURIComponent(agentId)}`);
  await expect(page.getByRole("dialog", { name: /编辑专家/ })).toBeVisible();
  await page.keyboard.press("Escape");
  const expertCard = page.getByTestId("agent-row").filter({ hasText: expertName });
  await expertCard.getByTestId("agent-more").click();
  await page.getByTestId("agent-manage-skills").click();
  const skillsDrawer = page.getByRole("dialog", { name: "技能", exact: true });
  const check = skillsDrawer.getByRole("checkbox", { name: /日志排查 v2/ });
  await check.check();
  await skillsDrawer.getByTestId("agent-skills-save").click();
  await expect.poll(async () => {
    const response = await page.request.get(`/api/v1/agents/${agentId}/skills`);
    const body = await response.json() as { items: Array<{ name: string }> };
    return body.items.map((item) => item.name);
  }).toContain("日志排查 v2");
  await page.keyboard.press("Escape");

  // Clean up the skill, then the pack.
  await page.goto("/skills");
  const packCard = page.getByTestId("pack-card").filter({ hasText: packName });
  await packCard.click();
  await expect(page.getByTestId("pack-title")).toHaveText(packName);
  const finalCard = page.getByTestId("skill-card").filter({ hasText: "日志排查 v2" });
  await finalCard.getByTestId("skill-delete").click();
  await page.getByTestId("skill-delete-confirm").click();
  await expect(page.getByText("日志排查 v2")).toHaveCount(0);

  await packCard.getByLabel("技能包操作").click();
  await page.getByTestId("pack-delete").click();
  await page.getByTestId("pack-delete-confirm").click();
  await expect(page.getByTestId("pack-card").filter({ hasText: packName })).toHaveCount(0);
});

test("skills: install an entry from SkillHub", async ({ page }) => {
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

  await page.goto("/skills");
  await page.getByTestId("market-open").click();
  const drawer = page.getByRole("dialog", { name: "从技能市场导入" });
  await expect(drawer).toBeVisible();
  const card = drawer.getByTestId("market-card").filter({ hasText: "运维排障包" });
  await expect(card).toBeVisible();
  await card.getByTestId("market-install").click();
  await expect(page.getByTestId("toast")).toContainText("已安装");
  await expect(page.getByTestId("pack-card").filter({ hasText: "运维排障包" }))
    .toHaveCount(0);
  await cleanup();
});

test("skills: import an expert package from the market", async ({ page }) => {
  await login(page);
  const cleanup = async () => {
    const data = await (await page.request.get("/api/v1/skill-packs")).json() as {
      items: Array<{ packId: string; name: string }>;
    };
    for (const pack of data.items.filter((item) => item.name === "运维专家")) {
      await page.request.delete(`/api/v1/skill-packs/${pack.packId}`);
    }
  };
  await cleanup();

  await page.goto("/skills");
  await page.getByTestId("expert-market-open").first().click();
  const drawer = page.getByRole("dialog", { name: "从专家市场导入" });
  await expect(drawer).toBeVisible();
  const card = drawer.getByTestId("expert-market-card")
    .filter({ hasText: "运维专家" });
  await expect(card).toBeVisible();
  await card.getByTestId("expert-market-import").click();
  await expect(page.getByTestId("toast")).toContainText("已导入专家包");
  await expect(page.getByTestId("pack-title")).toHaveText("运维专家");
  await expect(page.getByTestId("skill-card").filter({ hasText: "运维排障包" }))
    .toBeVisible();
  await cleanup();
});
