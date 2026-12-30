import { expect, test } from "@playwright/test";

/**
 * P0-02: browser auth is cookie-first. A rejected access cookie is refreshed
 * transparently (no login redirect), and refresh material never appears in JS
 * storage.
 */
const PASSWORD = "chat-e2e";

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("auth: an invalid access cookie refreshes without leaving the app", async ({
  page,
  context,
}) => {
  await login(page);
  const storage = await page.evaluate(() => JSON.stringify({ ...localStorage }));
  expect(storage).not.toContain("accessToken");
  expect(storage).not.toContain("refreshToken");
  const cookies = await context.cookies();
  expect(cookies.find((item) => item.name === "poly_refresh")?.httpOnly).toBe(true);
  expect(cookies.find((item) => item.name === "poly_session")?.httpOnly).toBe(true);

  // Simulate an expired/malformed access cookie while the refresh cookie stays.
  await context.addCookies([{
    name: "poly_session",
    value: "expired-or-invalid",
    url: new URL(page.url()).origin + "/",
  }]);
  await page.reload();
  await expect(page).toHaveURL(/\/chat/);
  await expect(page.getByTestId("new-chat")).toBeVisible();
});

test("auth: SSE 401 refreshes and resumes the stream", async ({ page }) => {
  await login(page);
  let refreshCalls = 0;
  let eventCalls = 0;
  page.on("request", (request) => {
    if (request.url().includes("/api/v1/auth/refresh")) refreshCalls += 1;
  });
  await page.route("**/api/v1/threads/*/events*", async (route) => {
    eventCalls += 1;
    if (eventCalls === 1) {
      await route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({ error: { code: "UNAUTHORIZED", message: "" } }),
      });
      return;
    }
    await route.continue();
  });

  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  await expect.poll(() => eventCalls).toBeGreaterThan(1);
  await expect.poll(() => refreshCalls).toBeGreaterThan(0);

  const box = page.getByLabel("消息输入框");
  await box.fill("auth stream ping");
  await box.press("Enter");
  await expect(page.getByTestId("bubble-assistant").last())
    .toContainText("echo[", { timeout: 20_000 });
});
