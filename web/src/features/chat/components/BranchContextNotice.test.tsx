import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { BranchContextNotice } from "./BranchContextNotice";

describe("BranchContextNotice", () => {
  it("renders cloned context and warns about lost attachments", () => {
    render(
      <BranchContextNotice
        branchMeta={{
          sourceThreadId: "th_source",
          agentVersionId: "12",
          snapshotInherited: false,
          snapshotStatus: "not_inherited_after_cutoff",
          attachmentsCloned: 1,
          attachmentsReferenced: 2,
          toolEvidenceCopied: 3,
          warnings: [
            {
              code: "attachment_not_found",
              name: "lost.txt",
              attachmentId: "af_lost",
            },
            {
              code: "snapshot_not_inherited",
              reason: "snapshot covers messages after the branch cutoff",
            },
          ],
        }}
      />,
    );
    expect(screen.getByTestId("branch-context-notice")).toHaveTextContent(
      "未继承源会话摘要",
    );
    expect(screen.getByTestId("branch-context-notice")).toHaveTextContent(
      "继承附件 1/2 个，工具证据 3 条",
    );
    expect(screen.getAllByTestId("branch-context-warning")).toHaveLength(2);
    expect(screen.getByText(/lost\.txt/)).toBeInTheDocument();
  });

  it("renders nothing for a non-branch thread", () => {
    const { container } = render(<BranchContextNotice branchMeta={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
