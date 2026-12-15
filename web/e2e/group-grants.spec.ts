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

async function loginAs(
  page: import("@playwright/test").Page,
  username: string,
  password: string,
) {
  await page.goto("/");
  await page.getByLabel("用户名").fill(username);
  await page.getByLabel("密码").fill(password);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

async function makeMemberAndGroup(
  page: import("@playwright/test").Page,
  stamp: number,
) {
  const username = `share_member_${stamp}`;
  const password = `${username}-password`;
  const user = await page.request.post("/api/v1/users", {
    data: { username, password, roles: ["member"] },
  });
  expect(user.ok()).toBeTruthy();
  const userId = (await user.json()).userId as string;
  const groupName = `共享对象组 ${stamp}`;
  const group = await page.request.post("/api/v1/groups", {
    data: { name: groupName, userIds: [userId] },
  });
  expect(group.ok()).toBeTruthy();
  return {
    username,
    password,
    userId,
    groupName,
    groupId: (await group.json()).groupId as string,
  };
}

test("group grants share a conversation read-only", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const member = await makeMemberAndGroup(page, stamp);
  const created = await page.request.post("/api/v1/threads", {
    data: { title: `共享会话 ${stamp}` },
  });
  expect(created.ok()).toBeTruthy();
  const threadId = (await created.json()).threadId as string;

  await page.goto(`/chat?threadId=${encodeURIComponent(threadId)}`);
  await page.getByTestId("thread-share-open").click();
  const drawer = page.getByRole("dialog", { name: "共享会话" });
  await expect(drawer).toBeVisible();
  await drawer.getByTestId("group-grant-mode-groups").click();
  await drawer.getByTestId(`group-grant-${member.groupId}`).check();
  await drawer.getByTestId("group-grant-save").click();
  await expect(page.getByText("已保存分组共享（只读）")).toBeVisible();
  await drawer.getByRole("button", { name: "关闭" }).click();

  await page.request.post("/api/v1/auth/logout");
  await loginAs(page, member.username, member.password);
  await page.goto(`/chat?threadId=${encodeURIComponent(threadId)}`);
  await expect(page.getByTestId("thread-readonly-banner")).toBeVisible();
  await expect(page.getByTestId("thread-readonly-tag").first()).toBeVisible();
  await expect(page.getByTestId("thread-menu")).toHaveCount(0);
  const denied = await page.request.patch(
    `/api/v1/threads/${encodeURIComponent(threadId)}`,
    { data: { title: "hijacked" } },
  );
  expect(denied.status()).toBe(404);
});

test("group grants share a task read-only", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const member = await makeMemberAndGroup(page, stamp + 1);
  const created = await page.request.post("/api/v1/tickets", {
    data: { title: `共享任务 ${stamp}` },
  });
  expect(created.ok()).toBeTruthy();
  const ticketId = (await created.json()).ticketId as string;

  await page.goto(`/tasks?ticketId=${encodeURIComponent(ticketId)}`);
  const sharing = page.getByTestId("ticket-sharing");
  await expect(sharing).toBeVisible();
  await sharing.getByTestId("group-grant-mode-groups").click();
  await sharing.getByTestId(`group-grant-${member.groupId}`).check();
  await sharing.getByTestId("group-grant-save").click();
  await expect(page.getByText("已保存分组共享（只读）")).toBeVisible();

  await page.request.post("/api/v1/auth/logout");
  await loginAs(page, member.username, member.password);
  await page.goto(`/tasks?ticketId=${encodeURIComponent(ticketId)}`);
  const detail = page.getByTestId("ticket-detail");
  await expect(detail).toBeVisible();
  await expect(detail.getByTestId("ticket-readonly-tag")).toBeVisible();
  await expect(page.getByTestId("ticket-sharing")).toHaveCount(0);
  const action = detail.getByTestId("detail-rerun").or(detail.getByTestId("drawer-stop"));
  await expect(action).toBeVisible();
  await expect(action).toBeDisabled();
  const denied = await page.request.patch(
    `/api/v1/tickets/${encodeURIComponent(ticketId)}`,
    { data: { title: "hijacked" } },
  );
  expect(denied.status()).toBe(404);
});

test("group grants share a source and cron job read-only", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const member = await makeMemberAndGroup(page, stamp + 2);
  const sourceName = `共享来源 ${stamp}`;
  const source = await page.request.post("/api/v1/sources", {
    data: {
      name: sourceName,
      allowActors: ["external-user"],
      explicitPatterns: ["/polyopus"],
      generateSecret: false,
    },
  });
  expect(source.ok()).toBeTruthy();
  const sourceId = (await source.json()).sourceId as string;
  const cronName = `共享定时 ${stamp}`;
  const cron = await page.request.post("/api/v1/cron-jobs", {
    data: {
      name: cronName,
      schedule: "interval:3600",
      timezone: "UTC",
      text: "/polyopus 共享检查",
    },
  });
  expect(cron.ok()).toBeTruthy();
  const jobId = (await cron.json()).cronJobId as string;

  await page.goto("/sources");
  const sourceRow = page.getByTestId("source-row").filter({ hasText: sourceName });
  await expect(sourceRow).toBeVisible();
  await sourceRow.getByTestId("source-share").click();
  const sourceDrawer = page.getByRole("dialog", { name: "共享 Webhook 来源" });
  await expect(sourceDrawer).toBeVisible();
  await sourceDrawer.getByTestId("group-grant-mode-groups").click();
  await sourceDrawer.getByTestId(`group-grant-${member.groupId}`).check();
  await sourceDrawer.getByTestId("group-grant-save").click();
  await expect(page.getByText("已保存分组共享（只读）")).toBeVisible();
  await sourceDrawer.getByRole("button", { name: "关闭" }).click();

  const cronRow = page.getByTestId("cron-row").filter({ hasText: cronName });
  await expect(cronRow).toBeVisible();
  await cronRow.getByTestId("source-cron-share").click();
  const cronDrawer = page.getByRole("dialog", { name: "共享定时任务" });
  await expect(cronDrawer).toBeVisible();
  await cronDrawer.getByTestId("group-grant-mode-groups").click();
  await cronDrawer.getByTestId(`group-grant-${member.groupId}`).check();
  await cronDrawer.getByTestId("group-grant-save").click();
  await expect(page.getByText("已保存分组共享（只读）")).toBeVisible();
  await cronDrawer.getByRole("button", { name: "关闭" }).click();

  await page.request.post("/api/v1/auth/logout");
  await loginAs(page, member.username, member.password);
  await page.goto("/sources");
  const sharedSource = page.getByTestId("source-row").filter({ hasText: sourceName });
  await expect(sharedSource).toBeVisible();
  await expect(sharedSource.getByTestId("source-readonly-tag")).toBeVisible();
  await expect(sharedSource.getByTestId("source-test-webhook")).toBeDisabled();
  await expect(sharedSource.getByTestId("source-toggle")).toBeDisabled();
  await expect(sharedSource.getByTestId("source-share")).toHaveCount(0);
  const sharedCron = page.getByTestId("cron-row").filter({ hasText: cronName });
  await expect(sharedCron).toBeVisible();
  await expect(sharedCron.getByTestId("cron-readonly-tag")).toBeVisible();
  await expect(sharedCron.getByTestId("cron-toggle")).toBeDisabled();
  await expect(sharedCron.getByTestId("cron-delete")).toBeDisabled();
  await expect(sharedCron.getByTestId("source-cron-share")).toHaveCount(0);

  expect((await page.request.post(`/api/v1/sources/${sourceId}/pause`)).status()).toBe(404);
  expect((await page.request.patch(`/api/v1/cron-jobs/${jobId}`, {
    data: { enabled: false },
  })).status()).toBe(404);
  expect((await page.request.post(`/api/v1/cron-jobs/${jobId}/run`)).status()).toBe(404);
});

test("grant governance: expiry, diagnostics, group summary and batch revoke", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const member = await makeMemberAndGroup(page, stamp + 3);
  const agentName = `治理共享专家 ${stamp}`;
  const agent = await page.request.post("/api/v1/agents", { data: { name: agentName } });
  expect(agent.ok()).toBeTruthy();
  const agentId = (await agent.json()).agentId as string;

  await page.goto("/agents");
  const card = page.getByTestId("agent-row").filter({ hasText: agentName });
  await expect(card).toBeVisible();
  await card.getByTestId("agent-open").click();
  const drawer = page.getByRole("dialog", { name: /编辑专家/ });
  await expect(drawer).toBeVisible();
  await drawer.getByTestId("group-grant-mode-groups").click();
  await drawer.getByTestId(`group-grant-${member.groupId}`).check();
  await drawer.getByTestId("group-grant-expires").fill("2030-01-01T00:00");
  await drawer.getByTestId("group-grant-save").click();
  await expect(page.getByText("已保存分组共享（只读）")).toBeVisible();

  const grants = await page.request.get("/api/v1/resource-grants", {
    params: { resourceType: "agent", resourceKey: agentId },
  });
  expect(grants.ok()).toBeTruthy();
  const grantBody = await grants.json();
  expect(grantBody.items[0].expiresAt).toBeTruthy();
  expect(grantBody.items[0].expired).toBe(false);
  const currentGrantId = grantBody.items[0].grantId as string;

  await drawer.getByTestId("group-grant-diagnostics").click();
  const diagnostics = drawer.getByTestId("grant-diagnostics-list");
  await expect(diagnostics).toBeVisible();
  await expect(diagnostics).toContainText(`@${member.username}`);
  await expect(diagnostics).toContainText(`分组「${member.groupName}」`);
  await drawer.getByRole("button", { name: "关闭" }).click();

  await page.goto("/admin?tab=users&sub=groups");
  await page.getByTestId("admin-groups-access").click();
  const summary = page.getByRole("dialog", { name: "分组访问汇总" });
  await expect(summary).toBeVisible();
  const groupCard = summary.getByTestId("group-access-card")
    .filter({ hasText: member.groupName });
  await expect(groupCard).toBeVisible();
  await expect(groupCard).toContainText("agent");
  await expect(groupCard).toContainText(agentId);
  const grantRow = groupCard.getByTestId("group-access-grant");
  await expect(grantRow).toContainText("到期");
  await summary.getByTestId(`group-access-check-${currentGrantId}`).check();
  await summary.getByTestId("group-access-revoke").click();
  await expect(summary.getByTestId("group-access-notice")).toContainText("已撤销 1 项授权");

  const after = await page.request.get("/api/v1/resource-grants", {
    params: { resourceType: "agent", resourceKey: agentId },
  });
  const afterBody = await after.json();
  expect(afterBody.visibility).toBe("owner");
  expect(afterBody.items).toEqual([]);
});
