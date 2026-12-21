import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MbtiPanel } from "./MbtiPanel";

const personality = { mbti: null as string | null };
const refetch = vi.fn();
const mutateUser = vi.fn().mockResolvedValue({ mbti: "INTJ" });
const mutateAgent = vi.fn().mockResolvedValue({});

vi.mock("@/features/personality/api", () => ({
  usePersonality: () => ({
    data: personality, isLoading: false, isError: false, refetch,
  }),
  useSetPersonality: () => ({
    isPending: false,
    mutateAsync: mutateUser,
  }),
}));

vi.mock("@/features/agents/api", () => ({
  useUpdateAgent: () => ({
    isPending: false,
    mutateAsync: mutateAgent,
  }),
}));

describe("MbtiPanel", () => {
  it("shows fixed style profiles without fake percentages or quiz", async () => {
    const { container } = render(<MbtiPanel />);
    expect(screen.getByTestId("mbti-fixed-style-note"))
      .toHaveTextContent("不是心理测评");
    expect(screen.getByTestId("mbti-current"))
      .toHaveTextContent("尚未选择风格偏好");
    expect(screen.getAllByTestId(/^mbti-card-/)).toHaveLength(16);
    expect(screen.getByTestId("mbti-traits-INTJ"))
      .toHaveTextContent("结论先行");
    expect(screen.queryByText(/测一测/)).not.toBeInTheDocument();
    expect(container.textContent).not.toContain("%");

    await userEvent.click(screen.getByTestId("mbti-card-INTJ"));
    expect(screen.getByTestId("mbti-card-INTJ"))
      .toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("mbti-save")).toBeInTheDocument();
  });
});
