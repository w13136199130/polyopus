import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

async function openTools(page: import("@playwright/test").Page) {
  await page.getByTestId("composer-plus").click();
  await expect(page.getByRole("dialog", { name: "输入选项" })).toBeVisible();
}

async function createExpert(
  page: import("@playwright/test").Page, name: string,
): Promise<string> {
  const created = await page.request.post("/api/v1/agents", {
    data: { name, systemPrompt: "你负责分派任务。" },
  });
  expect(created.ok()).toBe(true);
  const row = await created.json() as { agentId: string };
  const published = await page.request.post(
    `/api/v1/agents/${row.agentId}/publish`,
  );
  expect(published.ok()).toBe(true);
  return row.agentId;
}

async function createSubagent(
  page: import("@playwright/test").Page,
  agentId: string,
  data: {
    slug: string; name: string; description: string; instructions: string;
    capabilities?: Record<string, unknown>;
  },
): Promise<void> {
  const response = await page.request.post(
    `/api/v1/agents/${agentId}/subagents`,
    { data },
  );
  expect(response.ok()).toBe(true);
  // CAP-14: new threads pin the published snapshot, so a definition added
  // after publish must be published again before delegation can see it.
  const published = await page.request.post(`/api/v1/agents/${agentId}/publish`);
  expect(published.ok()).toBe(true);
}

test("subagents: create, edit and delete a definition per expert", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const expertName = `E2E 子智能体专家 ${stamp}`;
  const agentId = await createExpert(page, expertName);

  await page.goto(`/personalization?tab=subagents&agent=${agentId}`);
  await expect(page.getByTestId("subagents-panel")).toBeVisible();
  await page.getByTestId("subagent-new").click();

  await page.getByTestId("subagent-slug").fill("research-bot");
  await page.getByTestId("subagent-name").fill("研究小助手");
  await page.getByTestId("subagent-description").fill("做只读调查并给出结论。");
  await page.getByTestId("subagent-instructions").fill(
    "# 研究小助手\n\n先列问题，再给依据。",
  );
  await page.getByTestId("subagent-save").click();
  await expect(page.getByTestId("subagent-notice")).toContainText("已创建");

  const card = page.getByTestId("subagent-card").filter({ hasText: "研究小助手" });
  await expect(card).toBeVisible();
  await expect(card).toContainText("research-bot");

  const stored = await page.request.get(
    `/api/v1/agents/${agentId}/subagents`,
  );
  const items = (await stored.json()).items as Array<{ subagentId: string }>;
  expect(items.map((item) => item.subagentId)).toContain("research-bot");

  await page.getByTestId("subagent-edit-research-bot").click();
  await page.getByTestId("subagent-name").fill("研究小助手 v2");
  await page.getByTestId("subagent-save").click();
  await expect(page.getByTestId("subagent-notice")).toContainText("已保存");
  await expect(page.getByTestId("subagent-card")
    .filter({ hasText: "研究小助手 v2" })).toBeVisible();

  await page.getByTestId("subagent-delete-research-bot").click();
  await page.getByTestId("subagent-delete-confirm").click();
  await expect(page.getByTestId("subagent-notice")).toContainText("已删除");
  await expect(page.getByTestId("subagent-card").filter({ hasText: "研究小助手" }))
    .toHaveCount(0);
  // Every expert keeps the built-in 通用子智能体 unless it is deleted too.
  await expect(page.getByTestId("subagent-card")
    .filter({ hasText: "通用子智能体" })).toBeVisible();

  await page.request.delete(`/api/v1/agents/${agentId}`);
});

test("subagents: catalog install, inherit into a chat and delegate", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const expertName = `E2E 目录专家 ${stamp}`;
  const agentId = await createExpert(page, expertName);

  await page.goto(`/personalization?tab=subagents&agent=${agentId}`);
  await page.getByTestId("subagent-tab-all").click();
  await page.getByTestId("subagent-tab-engineering").click();
  const catalogCard = page.locator(
    '[data-testid="subagent-catalog-card"][data-slug="code-reviewer"]',
  );
  await expect(catalogCard).toBeVisible();
  await catalogCard.getByTestId("subagent-view-code-reviewer").click();
  const detail = page.getByRole("dialog", { name: "查看子智能体" });
  await expect(detail.getByTestId("subagent-view-instructions"))
    .toContainText("审查");
  await detail.getByTestId("subagent-view-close").click();
  await catalogCard.getByRole("button", { name: "安装" }).click();
  await expect(page.getByTestId("subagent-notice")).toContainText("已安装");

  await page.getByTestId("subagent-tab-installed").click();
  await expect(page.locator(
    '[data-testid="subagent-card"][data-slug="code-reviewer"]',
  )).toBeVisible();
  // CAP-14: publish so the next chat's pinned snapshot includes it.
  const published = await page.request.post(`/api/v1/agents/${agentId}/publish`);
  expect(published.ok()).toBe(true);

  await page.goto("/chat");
  await page.getByTestId("expert-pick").filter({ hasText: expertName }).click();
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  await openTools(page);
  await expect(page.getByTestId("composer-subagents")).toContainText("2");
  await page.keyboard.press("Escape");

  await page.getByLabel("消息输入框").fill("请委派子智能体读一下说明");
  await page.getByLabel("消息输入框").press("Enter");

  const card = page.getByTestId("tool-card").filter({ hasText: "代码审查" });
  await expect(card).toBeVisible({ timeout: 20_000 });
  await expect(card).toContainText("子智能体");

  await page.request.delete(`/api/v1/agents/${agentId}`);
});

test("subagents: child write waits for approval, then writes", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const expertName = `E2E 写入专家 ${stamp}`;
  const agentId = await createExpert(page, expertName);
  await createSubagent(page, agentId, {
    slug: "writer",
    name: `写入助手 ${stamp}`,
    description: "负责写文件。",
    instructions: "你负责写文件；先确认目标路径，再写入。",
    // CAP-15: children are read-only by default; this scenario needs fs.write.
    capabilities: { tools: ["fs.read", "fs.write"], skills: [], knowledge: [] },
  });

  await page.goto("/chat");
  await page.getByTestId("expert-pick").filter({ hasText: expertName }).click();
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);

  const filename = `e2e-subwrite-${stamp}.md`;
  await page.getByLabel("消息输入框").fill(
    `请委派子智能体写一个文件到 ${filename}`,
  );
  await page.getByLabel("消息输入框").press("Enter");

  const approval = page.getByTestId("approval-card").first();
  await expect(approval).toBeVisible({ timeout: 20_000 });
  await expect(approval).toContainText("子智能体");
  await expect(approval).toContainText("fs.write");
  await approval.getByRole("button", { name: "仅本次允许" }).click();

  const card = page.getByTestId("tool-card").filter({ hasText: "写入助手" });
  await expect(card).toBeVisible({ timeout: 20_000 });
  await expect(card).toContainText("子智能体 · fs.write");

  const workspace = path.resolve(process.cwd(), "..", "data", "e2e-chat-ws");
  const find = (dir: string): string | null => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        const nested = find(full);
        if (nested) return nested;
      } else if (entry.name === filename) {
        return full;
      }
    }
    return null;
  };
  await expect.poll(() => find(workspace), { timeout: 20_000 }).not.toBeNull();
  fs.rmSync(find(workspace)!, { force: true });

  await page.request.delete(`/api/v1/agents/${agentId}`);
});

test("subagents: expert drawer manages definitions and new chats inherit", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const expertName = `E2E 抽屉专家 ${stamp}`;
  const agentId = await createExpert(page, expertName);

  await page.goto("/agents");
  const card = page.getByTestId("agent-row").filter({ hasText: expertName });
  await card.getByTestId("agent-more").click();
  await page.getByTestId("agent-manage-subagents").click();
  const drawer = page.getByRole("dialog", {
    name: "子智能体管理", exact: true,
  });
  await expect(drawer.getByTestId("subagents-panel")).toBeVisible();
  await drawer.getByTestId("subagent-new").click();
  await page.getByTestId("subagent-slug").fill("drawer-bot");
  await page.getByTestId("subagent-name").fill("抽屉小助手");
  await page.getByTestId("subagent-description").fill("由专家抽屉创建。");
  await page.getByTestId("subagent-instructions").fill("只做只读调查。");
  await page.getByTestId("subagent-save").click();
  await expect(drawer.getByTestId("subagent-card")
    .filter({ hasText: "抽屉小助手" })).toBeVisible();
  await page.keyboard.press("Escape");

  const saved = await page.request.get(`/api/v1/agents/${agentId}/subagents`);
  const items = (await saved.json()).items as Array<{ subagentId: string }>;
  expect(items.map((item) => item.subagentId)).toContain("drawer-bot");

  await page.goto("/chat");
  await page.getByTestId("expert-pick").filter({ hasText: expertName }).click();
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  await openTools(page);
  await expect(page.getByTestId("composer-subagents")).toContainText("2");
  await page.keyboard.press("Escape");

  await page.request.delete(`/api/v1/agents/${agentId}`);
});
