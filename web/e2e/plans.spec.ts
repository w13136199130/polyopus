import { expect, test } from "@playwright/test";

/** P1-02: structured plan card confirms by plan_id + revision and shows real task states. */

const PASSWORD = "chat-e2e";

test.use({ viewport: { width: 1500, height: 900 } });

async function login(page: import("@playwright/test").Page) {
  await page.goto("/");
  await page.getByLabel("用户名").fill("admin");
  await page.getByLabel("密码").fill(PASSWORD);
  await page.getByRole("button", { name: /登录/ }).click();
  await page.waitForURL("**/chat");
}

test("plan: confirm a structured plan and follow task states", async ({ page }) => {
  await login(page);
  await page.getByTestId("new-chat").click();
  await page.waitForURL(/threadId=/);
  const threadId = new URL(page.url()).searchParams.get("threadId")!;
  const created = await page.request.post(
    `/api/v1/threads/${threadId}/plans`,
    {
      data: {
        title: "E2E 发布检查计划",
        summary: "检查发布说明并给出结论。",
        tasks: [
          {
            id: "t1",
            task: "检查发布说明并给出结论",
            assignee: "lead",
            acceptance: ["给出可核验结论"],
            expectedArtifacts: ["check.md"],
          },
        ],
      },
    },
  );
  expect(created.ok()).toBe(true);
  const plan = await created.json() as { planId: string; revision: number };

  await page.reload();
  await expect(page.getByTestId("plan-card")).toContainText("E2E 发布检查计划");
  await expect(page.getByTestId("plan-task-t1"))
    .toHaveAttribute("data-task-status", "pending");
  await page.getByTestId("plan-execute").click();

  await expect(page.getByTestId("plan-task-t1"))
    .toHaveAttribute("data-task-status", "done", { timeout: 20_000 });
  await expect(page.getByTestId("plan-card")).toContainText("已完成");
  await expect(page.getByTestId("run-section-background")).toContainText(
    "后台任务",
  );
  const mainRun = page.locator(
    '[data-testid^="run-row-"][data-run-kind="main"]',
  ).first();
  await expect(mainRun).toHaveAttribute("data-run-state", "completed");
  await mainRun.click();
  await expect(page.getByTestId("run-detail")).toContainText("run_");
  await page.getByTestId("activity-hide").click();
  await expect(page.getByTestId("run-panel")).toHaveCount(0);
  await page.getByTestId("activity-toggle").click();
  await expect(page.getByTestId("run-panel")).toBeVisible();
  // The confirm button is tied to plan_id + revision and is idempotent.
  const replay = await page.request.post(
    `/api/v1/plans/${plan.planId}/execute`,
    { data: { revision: plan.revision } },
  );
  expect(replay.ok()).toBe(true);
  const replayBody = await replay.json() as { execution: { executionId: string } };
  expect(replayBody.execution.executionId).toContain("px_");
});
