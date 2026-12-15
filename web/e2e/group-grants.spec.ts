import { expect, test } from "@playwright/test";

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("group grants share an expert read-only", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const username = `grant_member_${stamp}`;
  const password = `${username}-password`;
  const user = await page.request.post("/api/v1/users", {
    data: { username, password, roles: ["member"] },
  });
  expect(user.ok()).toBeTruthy();
  const userId = (await user.json()).userId as string;

  const group = await page.request.post("/api/v1/groups", {
    data: { name: `共享组 ${stamp}`, userIds: [userId] },
  });
  expect(group.ok()).toBeTruthy();
  const groupId = (await group.json()).groupId as string;

  const sharedName = `分组共享专家 ${stamp}`;
  const shared = await page.request.post("/api/v1/agents", {
    data: { name: sharedName },
  });
  expect(shared.ok()).toBeTruthy();
  const sharedId = (await shared.json()).agentId as string;

  const privateName = `未共享专家 ${stamp}`;
  const privateAgent = await page.request.post("/api/v1/agents", {
    data: { name: privateName },
  });
  expect(privateAgent.ok()).toBeTruthy();

  await page.goto("/agents");
  const card = page.getByTestId("agent-row").filter({ hasText: sharedName });
  await expect(card).toBeVisible();
  await card.getByTestId("agent-open").click();
  const drawer = page.getByRole("dialog", { name: /编辑专家/ });
  await expect(drawer).toBeVisible();
  await drawer.getByTestId("group-grant-mode-groups").click();
  const grant = drawer.getByTestId(`group-grant-${groupId}`);
  await grant.check();
  await drawer.getByTestId("group-grant-save").click();
  await expect(page.getByText("已保存分组共享（只读）")).toBeVisible();
  await drawer.getByRole("button", { name: "关闭" }).click();

  await page.request.post("/api/v1/auth/logout");
  const memberLogin = await page.request.post("/api/v1/auth/login", {
    data: { username, password },
  });
  expect(memberLogin.ok()).toBeTruthy();

  await page.goto("/agents");
  const sharedCard = page.getByTestId("agent-row").filter({ hasText: sharedName });
  await expect(sharedCard).toBeVisible();
  await expect(sharedCard.getByText("共享 · 只读")).toBeVisible();
  await expect(sharedCard.getByTestId("agent-open")).toBeDisabled();
  await expect(page.getByTestId("agent-row").filter({ hasText: privateName }))
    .toHaveCount(0);

  // The grant API is owner-only even for a read-granted member.
  const denied = await page.request.put("/api/v1/resource-grants", {
    data: {
      resourceType: "agent",
      resourceKey: sharedId,
      groupIds: [groupId],
    },
  });
  expect(denied.status()).toBe(404);
});
