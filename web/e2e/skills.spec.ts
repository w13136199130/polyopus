import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("skills: create, toggle, edit from catalog and expert drawer", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const expertName = `技能专家 ${stamp}`;
  const created = await page.request.post("/api/v1/agents", {
    data: { name: expertName },
  });
  const agentId = (await created.json()).agentId as string;

  await page.goto("/skills");
  await expect(page.getByRole("heading", { name: "技能包", level: 1 })).toBeVisible();
  await page.getByTestId("skill-new").click();
  const drawer = page.getByRole("dialog", { name: "新建技能" });
  await drawer.getByTestId("skill-agent").selectOption({ label: expertName });
  await drawer.getByTestId("skill-slug").fill("log-triage");
  await drawer.getByTestId("skill-name").fill("日志排查");
  await drawer.getByTestId("skill-description").fill("先看错误日志");
  await drawer.getByTestId("skill-content").fill("## 何时使用\n\n- 线上报错");
  await drawer.getByTestId("skill-save").click();
  await expect(page.getByText("日志排查")).toBeVisible();

  const row = page.getByTestId("skill-row").filter({ hasText: "日志排查" });
  await expect(row.getByTestId("skill-status")).toHaveText("已启用");
  await row.getByTestId("skill-toggle").click();
  await expect(row.getByTestId("skill-status")).toHaveText("已停用");
  await row.getByTestId("skill-toggle").click();
  await expect(row.getByTestId("skill-status")).toHaveText("已启用");

  await row.getByTestId("skill-edit").click();
  const edit = page.getByRole("dialog", { name: "编辑技能" });
  await expect(edit.getByTestId("skill-content")).toHaveValue(/线上报错/);
  await edit.getByTestId("skill-name").fill("日志排查 v2");
  await edit.getByTestId("skill-save").click();
  await expect(page.getByText("日志排查 v2")).toBeVisible();

  // expert drawer exposes the same skills with a link to the catalog
  await page.goto(`/agents?agent=${encodeURIComponent(agentId)}`);
  const agentDrawer = page.getByRole("dialog", { name: new RegExp("编辑专家") });
  await agentDrawer.getByTestId("agent-section-skills").click();
  await expect(agentDrawer.getByTestId("agent-skills")).toContainText("日志排查 v2");
  await page.keyboard.press("Escape");

  await page.goto("/skills");
  const finalRow = page.getByTestId("skill-row").filter({ hasText: "日志排查 v2" });
  await finalRow.getByTestId("skill-delete").click();
  await page.getByTestId("skill-delete-confirm").click();
  await expect(page.getByText("日志排查 v2")).toHaveCount(0);
});
