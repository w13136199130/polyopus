import { expect, test } from "@playwright/test";

/** Session/action/composer/Dock parity with the prototype chat screen. */

const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

async function newThread(page: import("@playwright/test").Page) {
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  return new URL(page.url()).searchParams.get("threadId")!;
}

async function openTools(page: import("@playwright/test").Page) {
  await page.getByTestId("composer-plus").click();
  await expect(page.getByRole("dialog", { name: "输入选项" })).toBeVisible();
}

test("chat: rail groups conversations by expert and creates with the selection", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const nameA = `阿排序专家 ${stamp}`;
  const nameZ = `周排序专家 ${stamp}`;
  let agentZ = "";
  for (const name of [nameA, nameZ]) {
    const created = await page.request.post("/api/v1/agents", { data: { name } });
    const agentId = (await created.json()).agentId as string;
    await page.request.post(`/api/v1/agents/${agentId}/publish`);
    if (name === nameZ) agentZ = agentId;
  }
  const threadTitle = `专家会话 ${stamp}`;
  const thread = await page.request.post("/api/v1/threads", {
    data: { title: threadTitle, agentId: agentZ },
  });
  expect(thread.status()).toBe(201);

  await page.goto("/chat");
  await expect(page.getByTestId("rail-tab-expert")).toBeVisible();
  const picks = page.getByTestId("expert-pick");
  const groupZ = picks.filter({ hasText: nameZ });
  await expect(groupZ).toBeVisible();
  // the expert's conversation is nested under its own group
  const groupBox = page.getByTestId("new-chat-agent");
  await expect(groupBox.getByText(threadTitle)).toBeVisible();

  // A new conversation must not hoist that expert: order stays by name.
  const labels = await picks.allTextContents();
  const indexA = labels.findIndex((text) => text.includes(nameA));
  const indexZ = labels.findIndex((text) => text.includes(nameZ));
  expect(indexA).toBeGreaterThanOrEqual(0);
  expect(indexZ).toBeGreaterThan(indexA);

  await groupZ.click();
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  await expect(page.getByTestId("chat-agent-chip")).toHaveText(nameZ);

  await page.getByTestId("rail-tab-team").click();
  await expect(page.getByTestId("rail-team-open")).toBeVisible();
  await page.getByTestId("rail-tab-cloud").click();
  await expect(page.getByText("云端协同随 v1.1 提供")).toBeVisible();

  // 创建专家 deep link opens the create drawer on the experts page
  await page.getByTestId("rail-tab-expert").click();
  await page.getByTestId("rail-create-expert").click();
  await expect(page.getByRole("dialog", { name: "新建专家" })).toBeVisible();
});

test("chat: session menu renames, pins, branches and deletes", async ({ page }) => {
  await login(page);
  const threadId = await newThread(page);
  const header = page.getByTestId("chat-header");

  // rename through the header ⋯ menu
  await header.getByTestId("thread-menu").click();
  await page.getByRole("menuitem", { name: "重命名" }).click();
  const dialog = page.getByRole("dialog", { name: "重命名会话" });
  await dialog.getByLabel("会话名称").fill("周报数据核对");
  await dialog.getByRole("button", { name: "保存" }).click();
  await expect(header).toContainText("周报数据核对");

  // pin: API truth + 置顶 group label in the rail
  await header.getByTestId("thread-menu").click();
  await page.getByRole("menuitem", { name: "置顶" }).click();
  await expect
    .poll(async () => {
      const body = await (await page.request.get("/api/v1/threads")).json();
      return body.items.find((item: { threadId: string }) => item.threadId === threadId)
        ?.pinned;
    })
    .toBe(true);
  await expect(page.getByText("置顶", { exact: true }).first()).toBeVisible();

  // branch: a new URL, a 分支 title, and branchOf on the wire
  await header.getByTestId("thread-menu").click();
  await page.getByRole("menuitem", { name: "创建分支" }).click();
  await page.waitForFunction(
    (source) =>
      new URL(window.location.href).searchParams.get("threadId") !== source,
    threadId,
  );
  const branchId = new URL(page.url()).searchParams.get("threadId")!;
  await expect(header).toContainText("（分支）");
  const branch = await (await page.request.get("/api/v1/threads")).json();
  const clone = branch.items.find(
    (item: { threadId: string }) => item.threadId === branchId,
  );
  expect(clone.branchOf).toBe(threadId);

  // delete: dialog confirm, URL clears, list drops it
  await header.getByTestId("thread-menu").click();
  await page.getByRole("menuitem", { name: "删除会话" }).click();
  const confirm = page.getByRole("dialog", { name: "删除这段会话？" });
  await expect(confirm.getByRole("button", { name: "删除并整理" })).toBeVisible();
  await confirm.getByRole("button", { name: "只删除" }).click();
  await expect(page).not.toHaveURL(/threadId=/);
  const after = await (await page.request.get("/api/v1/threads")).json();
  expect(after.items.some((item: { threadId: string }) => item.threadId === branchId))
    .toBe(false);
});

test("chat: composer KB/approval/attachment/@// menus work and persist", async ({ page }) => {
  await login(page);
  const kbName = `E2E 会话知识库 ${Date.now()}`;
  const created = await page.request.post("/api/v1/knowledge-bases", {
    data: { name: kbName },
  });
  expect(created.ok()).toBe(true);
  // the chat page already fetched its KB list before this API-only create
  await page.reload();
  await page.waitForURL("**/chat");

  const threadId = await newThread(page);

  // knowledge base -> checkbox -> count, persists across reload
  await openTools(page);
  await page.getByTestId("composer-kb").click();
  const popover = page.getByRole("dialog", { name: "输入选项" });
  await expect(popover).toBeVisible();
  await popover.getByRole("checkbox").first().click();
  await expect(page.getByTestId("composer-kb")).toContainText("1 个");
  await page.keyboard.press("Escape"); // close popover

  // approval policy -> auto-approve asks (explicit denies still win)
  await openTools(page);
  await page.getByTestId("composer-approval").click();
  await page.getByRole("dialog", { name: "输入选项" })
    .getByRole("button", { name: /自动放行可审批工具/ })
    .click();
  // the assertion above is optimistic; wait for the PATCH before reload
  await expect
    .poll(async () => {
      const body = await (await page.request.get("/api/v1/threads")).json();
      return body.items.find(
        (item: { threadId: string }) => item.threadId === threadId,
      )?.settings?.approvalPolicy;
    })
    .toBe("auto");

  await page.reload();
  await openTools(page);
  await expect(page.getByTestId("composer-kb")).toContainText("1 个");
  await expect(page.getByTestId("composer-approval")).toContainText("自动放行");
  await page.keyboard.press("Escape");

  // attachment: uploaded to the CAS, shown as a removable chip
  await page.getByTestId("composer-file").setInputFiles({
    name: "笔记.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("附件里的内容"),
  });
  await expect(page.getByText("笔记.txt")).toBeVisible();
  await page.getByRole("button", { name: "移除附件 笔记.txt" }).click();
  await expect(page.getByText("笔记.txt")).toHaveCount(0);

  // re-attach and send: the message references the attachment and uploads are
  // mirrored into the chat workspace as P1-08/P1-11 document-backed files.
  await page.getByTestId("composer-file").setInputFiles({
    name: "笔记.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("附件里的内容"),
  });
  await expect(page.getByText("笔记.txt")).toBeVisible();
  await page.getByLabel("消息输入框").fill("看看附件");
  await page.getByLabel("消息输入框").press("Enter");
  const lastUser = page.getByTestId("bubble-user").last();
  await expect(lastUser).toContainText("看看附件");
  const attachmentChip = lastUser.getByTestId("message-attachments").getByRole("link");
  await expect(attachmentChip).toContainText("笔记.txt");
  const href = await attachmentChip.getAttribute("href");
  expect(href).toMatch(/\/api\/v1\/attachments\/af_/);
  const download = await page.request.get(href!);
  expect(download.ok()).toBe(true);
  expect(await download.text()).toBe("附件里的内容");
  const meta = await (await page.request.get(`${href}?meta=true`)).json() as {
    name: string; mime: string; sha256: string;
  };
  expect(meta.name).toBe("笔记.txt");
  expect(meta.mime).toBe("text/plain");
  expect(meta.sha256).toHaveLength(64);

  const tree = await (await page.request.get("/api/v1/workspace/tree")).json() as {
    items: Array<{ name: string; children?: unknown[] }>;
  };
  const uploads = tree.items.find((item) => item.name === "uploads");
  expect(JSON.stringify(uploads)).toContain("笔记.txt");
  expect(JSON.stringify(uploads)).toContain("documentId");

  await page.getByTestId("dock-toggle").click();
  await page.getByTestId("dock-workspace").click();
  const dock = page.getByRole("complementary", { name: "会话 Dock" });
  await expect(dock.getByRole("button", { name: "uploads" })).toBeVisible();
  await page.getByRole("button", { name: "关闭 Dock" }).click();

  // @ menu inserts a reference at the caret
  await page.getByRole("button", { name: "提及" }).click();
  await page.getByRole("dialog", { name: "输入选项" })
    .getByRole("button", { name: new RegExp(kbName) })
    .click();
  await expect(page.getByLabel("消息输入框")).toHaveValue(new RegExp(`@${kbName}`));

  // /plan switches the composer into Plan mode
  await page.getByRole("button", { name: "命令" }).click();
  await page.getByRole("dialog", { name: "输入选项" })
    .getByRole("button", { name: /\/plan/ })
    .click();
  await openTools(page);
  await expect(page.getByTestId("composer-mode")).toContainText("Plan");
  await page.keyboard.press("Escape");
});

test("chat: Dock opens files/trace/terminal and persists its state", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const uniqueFile = `DOCK-E2E-${stamp}.txt`;
  const uploaded = await page.request.post("/api/v1/workspace/uploads", {
    data: {
      name: uniqueFile,
      contentBase64: Buffer.from("dock upload").toString("base64"),
      scope: "user",
    },
  });
  expect(uploaded.status()).toBe(201);
  await newThread(page);

  const box = page.getByLabel("消息输入框");
  await box.fill("hello dock parity");
  await box.press("Enter");
  await expect(page.getByTestId("bubble-assistant").first()).toContainText(
    "echo[",
    { timeout: 20_000 },
  );

  await page.getByTestId("dock-toggle").click();
  await expect(page.getByTestId("dock-files")).toHaveAttribute("aria-selected", "true");
  const dockPanel = page.getByRole("complementary", { name: "会话 Dock" });
  const resizer = page.getByRole("separator", { name: "调整 Dock 宽度" });
  const before = (await dockPanel.boundingBox())?.width ?? 0;
  const handle = await resizer.boundingBox();
  if (handle) {
    await page.mouse.move(handle.x + 2, handle.y + 200);
    await page.mouse.down();
    await page.mouse.move(handle.x - 40, handle.y + 200);
    await page.mouse.up();
  }
  expect((await dockPanel.boundingBox())?.width ?? 0).toBeGreaterThan(before);
  await resizer.dblclick();

  // 工作区 is the scoped sandbox: outputs/notes/uploads, no internal agent ids
  await page.getByTestId("dock-workspace").click();
  const dock = page.getByRole("complementary", { name: "会话 Dock" });
  await expect(dock.getByRole("button", { name: "outputs" })).toBeVisible();
  await expect(dock.getByRole("button", { name: "uploads" })).toBeVisible();
  await expect(dock.getByText("ag_")).toHaveCount(0);
  await page.getByTestId("workspace-search").fill(uniqueFile);
  await expect(
    dock.getByRole("button", { name: `预览 ${uniqueFile}`, exact: true }),
  ).toBeVisible();
  await dock.getByRole("button", { name: uniqueFile }).first().click();
  await expect(page.getByText("dock upload")).toBeVisible();
  await expect(page.getByRole("link", { name: "下载" })).toBeVisible();

  await page.getByTestId("workspace-file-edit").click();
  await page.getByTestId("workspace-file-editor").fill("dock upload edited");
  await page.getByTestId("workspace-file-save").click();
  await expect(page.getByText("dock upload edited")).toBeVisible();
  await page.getByRole("button", { name: "关闭预览" }).click();

  await page.getByTestId("dock-trace").click();
  await expect(page.getByTestId("dock-trace")).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("trace-row").first()).toBeVisible();
  await page.getByTestId("trace-row").first().locator("summary").click();
  await expect(page.getByTestId("trace-row").first()).toContainText("seq");

  // full explorer: turn-grouped list + record input/output/raw detail
  await page.getByTestId("trace-open-full").click();
  await expect(page.getByTestId("trace-explorer")).toBeVisible();
  await expect(page.getByTestId("trace-item").first()).toContainText("用户");
  await page.getByTestId("trace-item").last().click();
  await expect(page.getByTestId("trace-detail")).toContainText("概览");
  await page.getByRole("tab", { name: "输出" }).click();
  await expect(page.getByTestId("trace-detail")).toContainText("输出");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("trace-explorer")).toHaveCount(0);

  await page.getByTestId("dock-terminal").click();
  await expect(
    page.getByText(/还没有工具调用|fs\.(read|write)|demo\.sleep/).first(),
  ).toBeVisible();

  await page.getByTestId("dock-browser").click();
  await expect(page.getByText("还没有浏览器会话")).toBeVisible();

  await page.getByRole("button", { name: "关闭 Dock" }).click();
  await expect(page.getByTestId("dock-files")).toHaveCount(0);

  await page.reload();
  await expect(page.getByTestId("dock-files")).toHaveCount(0);
});

test("chat: edit re-runs, regenerate keeps one answer, branch forks", async ({ page }) => {
  await login(page);
  const threadId = await newThread(page);
  const box = page.getByLabel("消息输入框");
  await box.fill("hello edit parity");
  await box.press("Enter");
  await expect(page.getByTestId("bubble-assistant").last()).toContainText("echo[", {
    timeout: 20_000,
  });
  // wait until the turn is terminal: edit/regenerate actions appear then
  const user = page.getByTestId("bubble-user").last();
  await expect(user.getByRole("button", { name: "编辑消息" })).toBeVisible({
    timeout: 20_000,
  });

  await user.getByRole("button", { name: "编辑消息" }).click();
  await page.getByLabel("编辑消息").fill("hello edited parity");
  await page.getByRole("button", { name: "保存并重新发送" }).click();
  await expect(page.getByTestId("bubble-user").last()).toContainText(
    "hello edited parity",
    { timeout: 20_000 },
  );
  await expect(page.getByTestId("bubble-assistant").last()).toContainText("echo[", {
    timeout: 20_000,
  });

  // regenerate: one answer remains once the new run lands
  const assistant = page.getByTestId("bubble-assistant").last();
  await expect(assistant.getByRole("button", { name: "重新生成" })).toBeVisible({
    timeout: 20_000,
  });
  await assistant.getByRole("button", { name: "重新生成" }).click();
  await expect(page.getByTestId("bubble-assistant")).toHaveCount(1, {
    timeout: 20_000,
  });
  await page.waitForTimeout(1_500);

  // branch at the (fresh) answer -> new thread URL + 分支 title
  await page.reload();
  await page.waitForURL(/threadId=/);
  const branchButton = page.getByTestId("bubble-assistant").last()
    .getByRole("button", { name: "创建分支" });
  await expect(branchButton).toBeVisible({ timeout: 20_000 });
  await branchButton.click();
  await page.waitForFunction(
    (source) =>
      new URL(window.location.href).searchParams.get("threadId") !== source,
    threadId,
  );
  await expect(page.getByTestId("chat-header")).toContainText("（分支）");
});

test("chat: knowledge citations appear on the answer", async ({ page }) => {
  await login(page);
  const name = `引用知识库 ${Date.now()}`;
  const kb = await page.request.post("/api/v1/knowledge-bases", {
    data: { name },
  });
  expect(kb.ok()).toBe(true);
  const kbId = (await kb.json()).kbId as string;
  const doc = await page.request.post(`/api/v1/knowledge-bases/${kbId}/docs`, {
    data: {
      filename: "deploy.md",
      content: "# 发布流程\n\n生产发布必须先走灰度，确认无异常后再全量。",
    },
  });
  expect(doc.ok()).toBe(true);

  await page.reload();
  await page.waitForURL("**/chat");
  await newThread(page);
  await openTools(page);
  await page.getByTestId("composer-kb").click();
  await page.getByRole("dialog", { name: "输入选项" })
    .getByRole("checkbox").first().click();
  await page.keyboard.press("Escape");

  const box = page.getByLabel("消息输入框");
  await box.fill("生产发布流程是什么？");
  await box.press("Enter");
  await expect(page.getByTestId("citations")).toContainText(name, {
    timeout: 30_000,
  });
});

test("chat: switches between conversation, trace and more session views", async ({ page }) => {
  await login(page);
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  const box = page.getByLabel("消息输入框");
  await box.fill("查看会话视图");
  await box.press("Enter");
  await expect(page.getByTestId("bubble-assistant").last()).toContainText("echo[", {
    timeout: 20_000,
  });

  await page.getByTestId("chat-view-trace").click();
  await expect(page.getByTestId("trace-explorer")).toBeVisible();
  await expect(page.getByLabel("消息输入框")).toHaveCount(0);
  await expect(page.getByTestId("chat-view-trace")).toHaveAttribute(
    "aria-selected", "true",
  );

  await page.getByTestId("chat-view-chat").click();
  await expect(page.getByLabel("消息输入框")).toBeVisible();
  await page.getByTestId("chat-more-views").click();
  await expect(page.getByRole("menu", { name: "更多会话视图" })).toBeVisible();
  await expect(page.getByRole("menuitem", { name: "会话文件" })).toBeVisible();
  await page.keyboard.press("Escape");
});

test("chat: header and view tabs span the workspace with the session card below", async ({ page }) => {
  await login(page);
  await page.setViewportSize({ width: 1500, height: 900 });
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);

  const header = page.getByTestId("chat-header");
  const viewTabs = page.getByTestId("chat-view-tabs");
  const panel = page.getByTestId("run-panel");
  await expect(viewTabs).toBeVisible();
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("环境");
  const headerBox = await header.boundingBox();
  const tabsBox = await viewTabs.boundingBox();
  const panelBox = await panel.boundingBox();
  expect(headerBox).not.toBeNull();
  expect(tabsBox).not.toBeNull();
  expect(panelBox).not.toBeNull();
  if (headerBox && tabsBox && panelBox) {
    // The top bar spans the whole workspace, including above the card.
    expect(headerBox.x + headerBox.width).toBeCloseTo(1500, 0);
    // The view tabs row spans the full width too; the card starts below it.
    expect(tabsBox.x + tabsBox.width).toBeCloseTo(1500, 0);
    expect(panelBox.y).toBeGreaterThanOrEqual(tabsBox.y + tabsBox.height);
    // The card is anchored to the top-right below the view tabs.
    expect(panelBox.x + panelBox.width).toBeCloseTo(1488, 0);
    expect(panelBox.y - (tabsBox.y + tabsBox.height)).toBeCloseTo(16, 0);
    // A card keeps its content height and never stretches to the viewport bottom.
    expect(panelBox.y + panelBox.height).toBeLessThan(888.5);
  }

  await page.getByTestId("dock-toggle").click();
  const dock = page.getByRole("complementary", { name: "会话 Dock" });
  await expect(dock).toBeVisible();
  await expect(panel).toHaveCount(0);
  const dockBox = await dock.boundingBox();
  const dockHeaderBox = await header.boundingBox();
  const dockTabsBox = await viewTabs.boundingBox();
  expect(dockBox).not.toBeNull();
  expect(dockHeaderBox).not.toBeNull();
  expect(dockTabsBox).not.toBeNull();
  if (dockBox && dockHeaderBox && dockTabsBox) {
    // The Dock starts below the header and view tabs row, then fills the rest.
    expect(dockBox.y).toBeCloseTo(
      dockTabsBox.y + dockTabsBox.height, 0,
    );
    expect(dockBox.x + dockBox.width).toBeCloseTo(1500, 0);
    expect(dockBox.y + dockBox.height).toBeGreaterThanOrEqual(899.5);
  }
});

test("chat: transcript scroll rail sits on the left and follows scrolling", async ({ page }) => {
  await login(page);
  await page.setViewportSize({ width: 1500, height: 900 });
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  const input = page.getByLabel("消息输入框");
  await input.fill(
    `检查左侧滚动刻度：${"这是一段用于生成长对话的测试内容。".repeat(60)}`,
  );
  await input.press("Enter");
  await expect(page.getByTestId("bubble-assistant").last()).toContainText("echo[", {
    timeout: 20_000,
  });

  const rail = page.getByTestId("conversation-scroll-rail");
  const scroller = page.getByTestId("message-scroll");
  await expect(rail).toBeVisible({ timeout: 10_000 });
  await expect(rail).toHaveAttribute("role", "scrollbar");
  await expect(rail).toHaveAttribute("aria-orientation", "vertical");
  const ticks = rail.getByTestId("scroll-rail-tick");
  await expect(ticks).toHaveCount(21);
  expect(await scroller.evaluate((el) => getComputedStyle(el).scrollbarWidth))
    .toBe("none");

  const railBox = await rail.boundingBox();
  const scrollBox = await scroller.boundingBox();
  expect(railBox).not.toBeNull();
  expect(scrollBox).not.toBeNull();
  if (railBox && scrollBox) {
    // The rail lives in the left padding of the transcript, not at the card.
    expect(railBox.x).toBeGreaterThanOrEqual(scrollBox.x);
    expect(railBox.x).toBeLessThan(scrollBox.x + 32);
    expect(railBox.y).toBeGreaterThanOrEqual(scrollBox.y);
    expect(railBox.y + railBox.height).toBeLessThanOrEqual(
      scrollBox.y + scrollBox.height,
    );
    const tickColors = () => ticks.evaluateAll((els) =>
      els.map((el) => getComputedStyle(el).backgroundColor));
    const idleColors = await tickColors();
    await page.mouse.move(
      railBox.x + railBox.width / 2,
      railBox.y + railBox.height * 0.3,
    );
    await expect.poll(async () => {
      const colors = await tickColors();
      return colors.filter((color, index) => color !== idleColors[index]).length;
    }).toBe(1);
    await scroller.evaluate((el) => { el.scrollTop = 0; });
    await expect.poll(() => scroller.evaluate((el) => el.scrollTop)).toBe(0);
    await page.mouse.click(
      railBox.x + railBox.width / 2,
      railBox.y + railBox.height * 0.85,
    );
    await expect.poll(() => scroller.evaluate((el) => el.scrollTop))
      .toBeGreaterThan(0);
    await expect.poll(async () => Number(await rail.getAttribute("aria-valuenow")))
      .toBeGreaterThan(0);
  }
});

test("chat: 新建 reuses a conversation that never sent a message", async ({ page }) => {
  await login(page);
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  const first = new URL(page.url()).searchParams.get("threadId")!;

  await page.getByTestId("new-chat").click();
  await expect(page.getByText("当前对话还没有发送消息，已沿用这个会话。")).toBeVisible();
  expect(new URL(page.url()).searchParams.get("threadId")).toBe(first);

  const box = page.getByLabel("消息输入框");
  await box.fill("你好");
  await box.press("Enter");
  await expect(page.getByTestId("bubble-assistant")).toBeVisible({ timeout: 20_000 });

  await page.getByTestId("new-chat").click();
  await expect.poll(
    () => new URL(page.url()).searchParams.get("threadId"),
  ).not.toBe(first);
});

test("chat: markdown preview renders and editor exposes formatting tools", async ({ page }) => {
  await login(page);
  const name = `排版-${Date.now()}.md`;
  const uploaded = await page.request.post("/api/v1/workspace/uploads", {
    data: {
      name,
      contentBase64: Buffer.from(`# 标题

正文 **加粗** 和 *斜体*。

| 列 1 | 列 2 |
| --- | --- |
| A | B |
`).toString("base64"),
      scope: "user",
    },
  });
  expect(uploaded.status()).toBe(201);
  await newThread(page);
  await page.getByTestId("dock-toggle").click();
  await page.getByTestId("dock-workspace").click();
  await page.getByTestId("workspace-search").fill(name);
  await page.getByRole("button", { name, exact: true }).click();
  await expect(page.getByTestId("markdown-preview").getByRole("heading", { name: "标题" }))
    .toBeVisible();
  await expect(page.getByTestId("markdown-preview").getByRole("table")).toBeVisible();

  await page.getByTestId("workspace-file-edit").click();
  await expect(page.getByTestId("markdown-toolbar")).toBeVisible();
  await expect(page.getByTestId("markdown-live-preview")
    .getByRole("heading", { name: "标题" })).toBeVisible();
  await expect(page.getByRole("button", { name: "表格", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect(page.getByTestId("markdown-preview")).toBeVisible();
  await page.getByRole("button", { name: "关闭预览" }).click();
});

test("chat: long expert groups collapse and expand", async ({ page }) => {
  await login(page);
  const name = `长列表专家 ${Date.now()}`;
  const created = await page.request.post("/api/v1/agents", { data: { name } });
  const agentId = (await created.json()).agentId as string;
  await page.request.post(`/api/v1/agents/${agentId}/publish`);
  for (let index = 1; index <= 10; index += 1) {
    await page.request.post("/api/v1/threads", {
      data: { title: `批量会话 ${index} ${Date.now()}`, agentId },
    });
  }

  await page.goto("/chat");
  const section = page.getByTestId("expert-group").filter({ hasText: name });
  await expect(section).toBeVisible();
  await expect(section.getByTestId("thread-row")).toHaveCount(8);
  await section.getByTestId("expert-more").click();
  await expect(section.getByTestId("thread-row")).toHaveCount(10);
  await expect(section.getByRole("button", { name: "收起" })).toBeVisible();
});

test("chat: rail sort modes reorder conversations inside an expert", async ({ page }) => {
  await login(page);
  const stamp = Date.now();
  const name = `排序专家 ${stamp}`;
  const created = await page.request.post("/api/v1/agents", { data: { name } });
  const agentId = (await created.json()).agentId as string;
  await page.request.post(`/api/v1/agents/${agentId}/publish`);

  async function createThread(title: string) {
    const response = await page.request.post("/api/v1/threads", {
      data: { title, agentId },
    });
    return (await response.json()).threadId as string;
  }
  await createThread(`最早会话 ${stamp}`);
  await page.waitForTimeout(1_100);
  const middle = await createThread(`中间会话 ${stamp}`);
  await page.waitForTimeout(1_100);
  await createThread(`最新会话 ${stamp}`);
  // make the middle conversation the most recently active one
  await page.request.post(`/api/v1/threads/${middle}/turns`, {
    data: { content: "更新活跃时间" },
    headers: { "Idempotency-Key": `sort-${stamp}` },
  });

  await page.goto("/chat");
  const section = page.getByTestId("expert-group").filter({ hasText: name });
  const rows = section.getByTestId("thread-row");
  await expect(rows).toHaveCount(3);
  const firstTitle = async () => (await rows.allTextContents())[0]?.trim() ?? "";

  // default: 最近对话 (middle has the newest message)
  await expect.poll(firstTitle).toContain("中间会话");
  await page.getByTestId("rail-sort").click();
  await page.getByTestId("rail-sort-created").click();
  await expect.poll(firstTitle).toContain("最新会话");
  await page.getByTestId("rail-sort").click();
  await page.getByTestId("rail-sort-oldest").click();
  await expect.poll(firstTitle).toContain("最早会话");

  // choice survives reload (localStorage)
  await page.reload();
  await expect(rows).toHaveCount(3);
  await expect.poll(firstTitle).toContain("最早会话");
});

test("chat: rail drags with a cap, collapses and restores", async ({ page }) => {
  await login(page);
  const rail = page.getByRole("complementary", { name: "会话列表" });
  const resizer = page.getByRole("separator", { name: "调整会话列表宽度" });
  const before = (await rail.boundingBox())?.width ?? 0;

  const handle = await resizer.boundingBox();
  if (handle) {
    await page.mouse.move(handle.x + 2, handle.y + 200);
    await page.mouse.down();
    await page.mouse.move(handle.x + 90, handle.y + 200);
    await page.mouse.up();
  }
  const grown = (await rail.boundingBox())?.width ?? 0;
  expect(grown).toBeGreaterThan(before);

  // Dragging far right is capped; the chat stays visible.
  const far = await resizer.boundingBox();
  if (far) {
    await page.mouse.move(far.x + 2, far.y + 200);
    await page.mouse.down();
    await page.mouse.move(1200, far.y + 200);
    await page.mouse.up();
  }
  expect((await rail.boundingBox())?.width ?? 0).toBeLessThan(460);
  await expect(page.getByLabel("消息输入框")).toBeVisible();

  await page.getByTestId("nav-chat-rail-toggle").click();
  await expect(page.getByRole("complementary", { name: "会话列表" })).toHaveCount(0);
  await expect(page.getByTestId("chat-header")).toBeVisible();
  await page.getByTestId("rail-toggle").click();
  await expect(page.getByRole("complementary", { name: "会话列表" })).toBeVisible();
  expect((await page.getByRole("complementary", { name: "会话列表" }).boundingBox())?.width ?? 0)
    .toBeGreaterThan(200);
});

test("chat: Dock unexpanded workspace can also drag wide", async ({ page }) => {
  await login(page);
  await page.setViewportSize({ width: 1920, height: 1000 });
  await page.goto("/chat");
  await page.getByTestId("dock-toggle").click();
  await page.getByTestId("dock-workspace").click();
  const dock = page.getByRole("complementary", { name: "会话 Dock" });
  const resizer = page.getByRole("separator", { name: "调整 Dock 宽度" });
  const handle = await resizer.boundingBox();
  if (handle) {
    await page.mouse.move(handle.x + 2, handle.y + 200);
    await page.mouse.down();
    await page.mouse.move(500, handle.y + 200);
    await page.mouse.up();
  }
  expect((await dock.boundingBox())?.width ?? 0).toBeGreaterThan(900);
  await expect(page.getByLabel("消息输入框")).toBeVisible();
});
