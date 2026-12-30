import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReportReviewDrawer } from "./ReportReviewDrawer";

const mocks = vi.hoisted(() => ({
  review: vi.fn().mockResolvedValue({}),
  start: vi.fn().mockResolvedValue({}),
  cancel: vi.fn().mockResolvedValue({}),
}));

const run = {
  runId: "rx_1", reportId: "rp_1", jobId: "job_1", status: "partial",
  stage: "partial", progress: 100, templateId: "flood_impact_v1",
  model: "m1", errorCode: "CRITICAL_GROUPS_FAILED",
  errorText: "存在未验证字段", createdAt: 100, updatedAt: 120, finishedAt: 120,
};

const field = {
  fieldKey: "/报告公共信息/0/字段/0",
  fieldName: "阻水比",
  group: "阻水分析",
  categoryCode: "",
  objectIndex: null,
  value: "6.2%",
  valueNormalized: "0.062",
  unit: "%",
  status: "conflict",
  confidence: 0.7,
  pages: [2],
  quote: "阻水比 6.2%",
  anchor: { tableId: "t1", row: 2, col: 3 },
  conflict: true,
  conflicts: [
    { 值: "6.2%", 依据页码: [2], 依据原文: "阻水比 6.2%" },
    { 值: "6.5%", 依据页码: [3], 依据原文: "阻水比 6.5%" },
  ],
  reviewedBy: null,
  reviewedAt: null,
  reviewNote: "",
};

const review = {
  runId: "rx_1",
  review: { status: "reviewed", editCount: 1 },
  fields: [field],
  edits: [{
    editId: "re_1",
    fieldKey: field.fieldKey,
    fieldName: "阻水比",
    action: "correct",
    value: "6.0%",
    note: "第一次复核",
    actorId: "u_1",
    before: { 值: "5.8%" },
    after: { 值: "6.0%" },
    createdAt: 110,
  }],
  result: {},
};

vi.mock("./api", () => ({
  useReportDocuments: () => ({
    data: [{
      reportId: "rp_1", filename: "洪评报告.md", mime: "text/markdown",
      size: 10, parseStatus: "parsed", createdAt: 1, latestRun: run,
    }],
    isLoading: false, isError: false, error: null,
  }),
  useReportRuns: () => ({
    data: [run], isLoading: false, isError: false, error: null,
  }),
  useReportReview: () => ({
    data: review, isLoading: false, isError: false, error: null,
  }),
  useReportReviewAction: () => ({
    mutateAsync: mocks.review, isPending: false,
  }),
  useStartReportExtraction: () => ({
    mutateAsync: mocks.start, isPending: false,
  }),
  useCancelReportExtraction: () => ({
    mutateAsync: mocks.cancel, isPending: false,
  }),
}));

describe("ReportReviewDrawer", () => {
  beforeEach(() => {
    mocks.review.mockClear();
    mocks.start.mockClear();
    mocks.cancel.mockClear();
  });

  it("shows evidence and edits, accepts and corrects a partial run", async () => {
    const user = userEvent.setup();
    render(
      <ReportReviewDrawer open onClose={() => {}} canWrite />,
    );
    expect(screen.getByTestId("report-review-drawer")).toBeInTheDocument();
    expect(screen.getByTestId("report-select")).toHaveValue("rp_1");
    expect(screen.getByTestId("report-run-select")).toHaveValue("rx_1");
    expect(screen.getAllByText("阻水比").length).toBeGreaterThan(0);
    expect(screen.getByText("阻水比 6.2%")).toBeInTheDocument();
    expect(screen.getByTestId("report-review-edit")).toHaveTextContent("第一次复核");
    expect(screen.getByTestId("report-review-edit")).toHaveTextContent("5.8% → 6.0%");
    expect(screen.getByTestId("report-review-summary"))
      .toHaveTextContent("人工修订 1 次");

    await user.click(screen.getByRole("button", { name: "接受" }));
    await waitFor(() => expect(mocks.review).toHaveBeenCalledWith({
      reportId: "rp_1",
      runId: "rx_1",
      fieldKey: field.fieldKey,
      action: "accept",
      note: "",
    }));

    await user.click(screen.getByRole("button", { name: "修正" }));
    const valueInput = screen.getByTestId("review-value-input");
    await user.clear(valueInput);
    await user.type(valueInput, "6.4%");
    await user.type(screen.getByTestId("review-note-input"), "人工核对");
    await user.click(screen.getByTestId("review-save-edit"));
    await waitFor(() => expect(mocks.review).toHaveBeenLastCalledWith({
      reportId: "rp_1",
      runId: "rx_1",
      fieldKey: field.fieldKey,
      action: "correct",
      value: "6.4%",
      note: "人工核对",
    }));
  });

  it("resolves a conflict by adopting a candidate value", async () => {
    const user = userEvent.setup();
    render(
      <ReportReviewDrawer open onClose={() => {}} canWrite />,
    );
    await user.click(screen.getByTestId("review-resolve-conflict"));
    expect(screen.getByTestId("review-value-input")).toHaveValue("6.2%");
    await user.click(screen.getByRole("button", { name: "采用 6.5%" }));
    expect(screen.getByTestId("review-value-input")).toHaveValue("6.5%");
    await user.type(screen.getByTestId("review-note-input"), "采用第 3 页");
    await user.click(screen.getByTestId("review-save-edit"));
    await waitFor(() => expect(mocks.review).toHaveBeenCalledWith({
      reportId: "rp_1",
      runId: "rx_1",
      fieldKey: field.fieldKey,
      action: "resolve_conflict",
      value: "6.5%",
      note: "采用第 3 页",
    }));
  });
});
