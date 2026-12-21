import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { MemoryStrongTab, MemoryUserFileTab } from "./MemoryProfileTabs";
import { ProfileFilesPanel } from "./ProfileFilesPanel";

const docs = {
  items: [
    {
      name: "USER.md",
      title: "用户档案",
      content: "# USER.md\n\n- 用户名：admin",
      source: "user_profile",
      authority: "profile",
      editable: false,
    },
    {
      name: "MEMORY.md",
      title: "长期记忆",
      content: "# MEMORY.md\n\n- 后端生成的记忆",
      source: "memory",
      authority: "memory",
      editable: false,
    },
  ],
};

vi.mock("@/features/workspace/api", async () => {
  const actual = await vi.importActual<typeof import("@/features/workspace/api")>(
    "@/features/workspace/api",
  );
  return {
    ...actual,
    useWorkspaceDocs: () => ({
      data: docs,
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    }),
  };
});

describe("profile docs single source", () => {
  it("renders backend-generated MEMORY.md and USER.md content", () => {
    render(<MemoryStrongTab setTab={vi.fn()} />);
    expect(screen.getByTestId("profile-file-MEMORY.md"))
      .toHaveTextContent("后端生成的记忆");
  });

  it("renders backend docs in the files panel", () => {
    render(<ProfileFilesPanel />);
    expect(screen.getByTestId("profile-file-USER.md"))
      .toHaveTextContent("admin");
    expect(screen.getByTestId("profile-file-MEMORY.md"))
      .toHaveTextContent("后端生成的记忆");
  });

  it("renders USER.md in the memory user file tab", () => {
    render(<MemoryUserFileTab />);
    expect(screen.getByTestId("profile-file-USER.md"))
      .toHaveTextContent("用户名：admin");
  });
});
