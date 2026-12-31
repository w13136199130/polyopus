import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReportAttachmentStatus } from "./ReportAttachmentStatus";

const mocks = vi.hoisted(() => ({
  runs: [] as Array<Record<string, unknown>>,
}));

vi.mock("@/features/reports/api", () => ({
  useReportRuns: () => ({ data: mocks.runs }),
}));

describe("ReportAttachmentStatus", () => {
  beforeEach(() => {
    mocks.runs = [];
  });

  it("shows an idle report saved while the agent chooses an extraction tool", () => {
    render(<ReportAttachmentStatus reportId="rp_1" />);
    const card = screen.getByTestId("report-attachment-status");
    expect(card).toHaveAttribute("data-report-status", "idle");
    expect(card).toHaveTextContent("洪评报告");
    expect(card).toHaveTextContent("已保存，等待提取");
    expect(screen.queryByTestId("report-download-md")).toBeNull();
  });

  it("shows extraction progress while the report job is running", () => {
    mocks.runs = [{
      runId: "rx_1", reportId: "rp_1", status: "running",
      progress: 42, stage: "extracting", templateId: "v1",
      errorCode: "", errorText: "", createdAt: 1, updatedAt: 2,
    }];
    render(<ReportAttachmentStatus reportId="rp_1" />);
    const card = screen.getByTestId("report-attachment-status");
    expect(card).toHaveAttribute("data-report-status", "running");
    expect(card).toHaveTextContent("提取中 42%");
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow", "42",
    );
    expect(screen.queryByTestId("report-download-md")).toBeNull();
  });

  it("delivers Markdown, DOCX and JSON links after extraction", () => {
    mocks.runs = [{
      runId: "rx_1", reportId: "rp_1", status: "done",
      progress: 100, stage: "done", templateId: "v1",
      errorCode: "", errorText: "", createdAt: 1, updatedAt: 2,
    }];
    render(<ReportAttachmentStatus reportId="rp_1" />);
    const card = screen.getByTestId("report-attachment-status");
    expect(card).toHaveAttribute("data-report-status", "done");
    expect(card).toHaveTextContent("已完成");
    expect(screen.getByTestId("report-download-md")).toHaveAttribute(
      "href", "/api/v1/reports/extractions/rx_1/download?format=md",
    );
    expect(screen.getByTestId("report-download-docx")).toHaveAttribute(
      "href", "/api/v1/reports/extractions/rx_1/download?format=docx",
    );
    expect(screen.getByTestId("report-download-json")).toHaveAttribute(
      "href", "/api/v1/reports/extractions/rx_1/download?format=json",
    );
  });
});
