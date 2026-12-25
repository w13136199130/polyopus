import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

/**
 * D-17 page-level acceptance: every core page must pass an axe WCAG A/AA scan
 * with no serious/critical findings, expose the three shared a11y contracts
 * (single main landmark, visible h1, keyboard-reachable controls with no
 * positive tabindex), and serve a localized shell (html lang + no raw keys).
 */
const PASSWORD = "chat-e2e";

interface PageCase {
  path: string;
  heading: RegExp;
}

const PAGE_CASES: PageCase[] = [
  { path: "/chat", heading: /./ },
  { path: "/tasks", heading: /任务/ },
  { path: "/agents", heading: /专家/ },
  { path: "/knowledge", heading: /知识库/ },
  { path: "/skills", heading: /技能包/ },
  { path: "/admin?tab=users", heading: /用户管理/ },
];

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await page.waitForURL("**/chat");
}

async function axeBlocking(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  return results.violations
    .filter((item) => item.impact === "serious" || item.impact === "critical")
    .map((item) => ({
      id: item.id,
      impact: item.impact,
      help: item.help,
      targets: item.nodes.slice(0, 3).map((node) => node.target.join(" ")),
    }));
}

async function expectA11yContracts(page: Page) {
  const violations = await axeBlocking(page);
  expect(violations, JSON.stringify(violations, null, 2)).toEqual([]);

  await expect(page.locator("main")).toHaveCount(1);
  await expect(page.locator("h1").first()).toBeVisible();
  expect(await page.locator("[tabindex]").evaluateAll(
    (nodes) => nodes.filter((node) => Number(node.getAttribute("tabindex")) > 0).length,
  )).toBe(0);

  await page.keyboard.press("Tab");
  const activeTag = await page.evaluate(() => document.activeElement?.tagName ?? "NONE");
  expect(activeTag).not.toBe("BODY");
  expect(activeTag).not.toBe("NONE");
}

async function switchToEnglish(page: Page) {
  await page.evaluate(() => localStorage.setItem("poly:locale", "en-US"));
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "en-US");
  await expect(page.locator("html")).toHaveAttribute("data-locale", "en-US");
  const text = await page.locator("body").innerText();
  expect(text).not.toMatch(/\b(?:nav|login|shell|account|role)\.[a-zA-Z.]+/);
}

test("login page: axe + main landmark + keyboard + English copy", async ({ page }) => {
  await page.goto("/login");
  await expect(page.getByRole("heading", { name: "PolyOpus" })).toBeVisible();
  await expectA11yContracts(page);

  await switchToEnglish(page);
  await expect(page.getByLabel("Username")).toBeVisible();
  await expect(page.getByRole("button", { name: "Sign in", exact: true })).toBeVisible();
});

for (const item of PAGE_CASES) {
  test(`${item.path}: axe + a11y contracts + localized shell`, async ({ page }) => {
    await login(page);
    await page.goto(item.path);
    await expect(page.getByRole("heading", { name: item.heading, level: 1 }).first())
      .toBeVisible();
    await expectA11yContracts(page);

    await switchToEnglish(page);
    await expect(page.getByRole("link", { name: /^Chat/ })).toBeVisible();
    await expect(page.getByRole("link", { name: /^Experts/ })).toBeVisible();
  });
}

test("tasks and inbox page bodies render English copy", async ({ page }) => {
  await login(page);
  await page.goto("/tasks");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Tasks", level: 1 })).toBeVisible();
  await expect(page.getByTestId("new-ticket")).toHaveText("＋ New task");
  await expect(page.getByTestId("bucket-done")).toContainText("Done");

  await page.goto("/inbox");
  await expect(page.getByRole("heading", { name: "Inbox", level: 1 })).toBeVisible();
  await expect(page.getByTestId("inbox-read-all")).toHaveText("Mark all read");
  await expect(page.getByTestId("inbox-search")).toHaveAttribute(
    "placeholder", "Search title, content, requester or source",
  );
});

test("chat page body renders English copy", async ({ page }) => {
  await login(page);
  await page.goto("/chat");
  await switchToEnglish(page);
  await expect(page.getByRole("complementary", { name: "Chat list" })).toBeVisible();
  await expect(page.getByPlaceholder("Search experts or chats")).toBeVisible();
  await expect(page.getByRole("heading", { level: 2 })).toContainText(
    "What would you like to work on first?",
  );
  await expect(page.getByTestId("new-chat").first()).toContainText("New chat");
});

test("experts page body renders English copy", async ({ page }) => {
  await login(page);
  await page.goto("/agents");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Experts", level: 1 })).toBeVisible();
  await expect(page.getByTestId("agent-new")).toContainText("New expert");
  await expect(page.getByPlaceholder("Search name, ID or model")).toBeVisible();
  await expect(page.getByTestId("agents-filter")).toContainText("All");
});

test("knowledge page body renders English copy", async ({ page }) => {
  await login(page);
  await page.goto("/knowledge");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Knowledge", level: 1 })).toBeVisible();
  await expect(page.getByRole("complementary", { name: "Knowledge base list" })).toBeVisible();
  await expect(page.getByTestId("kb-new")).toContainText("New knowledge base");
  await expect(page.getByText("Select or create a knowledge base")).toBeVisible();
  await page.getByTestId("kb-new").click();
  await expect(page.getByTestId("kb-name")).toHaveAttribute(
    "placeholder", "For example: Operations handbook",
  );
  await expect(page.getByTestId("kb-create")).toContainText("Create knowledge base");
});

test("skills page body renders English copy", async ({ page }) => {
  await login(page);
  await page.goto("/skills");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Skill packs", level: 1 })).toBeVisible();
  await expect(page.getByRole("complementary", { name: "Skill pack list" })).toBeVisible();
  await expect(page.getByTestId("pack-new")).toContainText("Create skill pack");
  await expect(page.getByTestId("market-open")).toContainText("Skill marketplace");
  await expect(page.getByTestId("expert-market-open")).toContainText("Expert marketplace");
  await expect(page.getByTestId("pack-import")).toContainText("Import skills");
});

test("admin users page body renders English copy", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=users");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "User management", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-new-user")).toContainText("New user");
  await expect(page.getByPlaceholder(
    "Search username, display name, email or role name",
  )).toBeVisible();
  await expect(page.getByTestId("admin-subtab-roles")).toContainText("Role management");
});

test("personalization shared panels render English copy", async ({ page }) => {
  await login(page);
  await page.goto("/personalization");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Personalization / Skills", level: 1 }))
    .toBeVisible();
  await expect(page.getByTestId("personalization-tab-skills")).toContainText("Skills");
  await expect(page.getByTestId("personalization-tab-memory")).toContainText("Memory");
  await expect(page.getByTestId("personal-skills-tab-installed"))
    .toContainText("Installed skills");
  await expect(page.getByTestId("personal-skills-tab-builtin"))
    .toContainText("Built-in skills");

  await page.getByTestId("personalization-tab-memory").click();
  await expect(page.getByTestId("memory-tab-overview")).toContainText("Overview");
  await expect(page.getByTestId("memory-tab-longterm")).toContainText("Long-term memory");
  await expect(page.getByTestId("memory-tab-settings")).toContainText("Settings");

  await page.getByTestId("personalization-tab-mbti").click();
  await expect(page.getByTestId("mbti-fixed-style-note")).toContainText("16");
  await expect(page.getByTestId("mbti-card-INTJ")).toContainText("Architect");
});

test("admin model and ops tabs render English body copy", async ({ page }) => {
  await login(page);
  await page.goto("/admin?tab=models");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Models", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-model-sub-chat")).toContainText("Chat models");
  await expect(page.getByTestId("admin-model-sub-embedding"))
    .toContainText("Embedding models");

  await page.goto("/admin?tab=storage");
  await expect(page.getByRole("heading", { name: "Storage", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-storage-tab-mine")).toContainText("My storage");

  await page.goto("/admin?tab=plugins");
  await expect(page.getByRole("heading", { name: "Plugins", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-plugin-tab-installed"))
    .toContainText("Installed plugins");
  await expect(page.getByTestId("admin-plugin-tab-market"))
    .toContainText("Plugin marketplace");

  await page.goto("/admin?tab=security");
  await expect(page.getByRole("heading", { name: "Security", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-subtab-approval")).toContainText("Tool approval");
  await expect(page.getByTestId("admin-subtab-files")).toContainText("File access");

  await page.goto("/admin?tab=app");
  await expect(page.getByRole("heading", { name: "App settings", level: 1 })).toBeVisible();
  await expect(page.getByTestId("admin-subtab-env")).toContainText("Environment variables");
  await page.goto("/admin?tab=app&sub=backup");
  await expect(page.getByTestId("admin-subtab-backup")).toContainText("Backup and restore");
  await expect(page.getByRole("heading", { name: "Backup files" })).toBeVisible();

  await page.goto("/admin?tab=security&sub=audit");
  await expect(page.getByTestId("admin-subtab-audit")).toContainText("Audit log");
});

test("automation, usage and notifications page bodies render English copy", async ({ page }) => {
  await login(page);
  await page.goto("/automation");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Automation", level: 1 })).toBeVisible();
  await expect(page.getByTestId("cron-new")).toContainText("New scheduled task");

  await page.goto("/usage");
  await expect(page.getByRole("heading", { name: "Token usage", level: 1 })).toBeVisible();
  await expect(page.getByTestId("usage-view-overview")).toContainText("Overview");
  await expect(page.getByRole("button", { name: "Export CSV" })).toBeVisible();

  await page.goto("/notifications");
  await expect(page.getByRole("heading", { name: "Notifications", level: 1 })).toBeVisible();
  await expect(page.getByTestId("notifications-read-all")).toContainText("Mark all read");
  await expect(page.getByTestId("notifications-unread-filter")).toContainText("Unread");
});

test("connections, settings, workspace and extensions render English copy", async ({ page }) => {
  await login(page);
  await page.goto("/connections");
  await switchToEnglish(page);
  await expect(page.getByRole("heading", { name: "Connectors", level: 1 })).toBeVisible();
  await expect(page.getByTestId("connector-subtab-enabled"))
    .toContainText("Enabled connectors");
  await expect(page.getByTestId("connector-subtab-builtin"))
    .toContainText("Built-in connectors");

  await page.goto("/channels");
  await expect(page.getByRole("heading", { name: "Channels", level: 1 })).toBeVisible();
  await expect(page.getByTestId("channel-new")).toContainText("New channel");
  await expect(page.getByTestId("channel-supported-summary")).toContainText("Connected");

  await page.goto("/sources");
  await expect(page.getByRole("heading", { name: "Webhook sources", level: 1 })).toBeVisible();
  await expect(page.getByTestId("source-create-submit")).toContainText("Create source");

  await page.goto("/extensions");
  await expect(page.getByRole("heading", { name: "Extensions", level: 1 })).toBeVisible();
  await expect(page.getByTestId("ext-tab-plugins")).toContainText("Plugins");
  await page.getByTestId("ext-tab-tools").click();
  await expect(page.getByRole("heading", { name: "Tool registry" })).toBeVisible();

  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Personal settings", level: 1 }))
    .toBeVisible();
  await expect(page.getByTestId("settings-tab-appearance")).toContainText("Appearance");
  await expect(page.getByTestId("settings-tab-account")).toContainText("Account");
  await expect(page.getByTestId("palette-rose")).toHaveAttribute("aria-label", "Rose");

  await page.goto("/workspace?scope=user&label=My%20files");
  await expect(page.getByRole("heading", { name: "Workspace", level: 1 })).toBeVisible();
  await expect(page.getByTestId("workspace-folder-new")).toContainText("New folder");
});

test("account menu language toggle switches locale without reload", async ({ page }) => {
  await login(page);
  await expect(page.locator("html")).toHaveAttribute("lang", "zh-CN");
  await page.getByTestId("account-menu-trigger").click();
  await page.getByTestId("account-locale-toggle").click();
  await expect(page.locator("html")).toHaveAttribute("lang", "en-US");
  await expect(page.getByRole("link", { name: /^Chat/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /^Tasks/ })).toBeVisible();
  expect(await page.evaluate(() => localStorage.getItem("poly:locale"))).toBe("en-US");
});
