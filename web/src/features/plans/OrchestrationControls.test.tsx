import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { OrchestrationControls } from "./OrchestrationControls";

describe("OrchestrationControls", () => {
  it("switches mode and edits the max task budget", async () => {
    const onChange = vi.fn();
    render(
      <OrchestrationControls
        settings={{ orchestrationMode: "auto", orchestrationBudget: { maxTasks: 2 } }}
        onChange={onChange}
      />,
    );
    expect(screen.getByTestId("orchestration-mode")).toHaveValue("auto");
    expect(screen.getByTestId("orchestration-max-tasks")).toHaveValue(2);
    const input = screen.getByTestId("orchestration-max-tasks");
    fireEvent.change(input, { target: { value: "5" } });
    expect(onChange).toHaveBeenCalledWith({
      orchestrationBudget: { maxTasks: 5 },
    });
    await userEvent.selectOptions(screen.getByTestId("orchestration-mode"), "off");
    expect(onChange).toHaveBeenCalledWith({ orchestrationMode: "off" });
  });

  it("defaults to off and hides the budget field", () => {
    render(
      <OrchestrationControls settings={{}} onChange={vi.fn()} />,
    );
    expect(screen.getByTestId("orchestration-mode")).toHaveValue("off");
    expect(screen.queryByTestId("orchestration-max-tasks")).toBeNull();
  });
});
