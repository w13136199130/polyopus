import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Skill, SkillUsageList } from "@/lib/api/wire";
import { SkillDetailMeta } from "./SkillDetailMeta";

const usage: SkillUsageList = {
  skillId: "sk_1",
  total: 2,
  lastUsedAt: 1_700_000_000,
  items: [{
    usageId: 2,
    skillId: "sk_1",
    skillName: "发布手册",
    skillVersion: "1.2.0",
    contentHash: "hash",
    threadId: "th_1",
    turnId: "tu_2",
    runId: "run_1",
    agentId: "ag_1",
    reason: "skill.read",
    createdAt: 1_700_000_000,
  }],
};

vi.mock("./api", () => ({
  useSkillUsage: () => ({
    data: usage,
    isLoading: false,
    isError: false,
  }),
}));

const skill: Skill = {
  skillId: "sk_1",
  packId: "kp_1",
  packName: "发布包",
  name: "发布手册",
  description: "上线检查",
  emoji: "",
  version: "2.1.0",
  dependencies: ["skill:sk_2", "tool:web.search"],
  allowedTools: ["fs.read"],
  whenToUse: "准备上线时",
  dependencyStatus: {
    ok: false,
    missingDependencies: ["skill:sk_2"],
    issues: [{
      dependency: "skill:sk_2", kind: "skill",
      target: "sk_2", reason: "not_found",
    }],
  },
  updatedAt: 0,
  path: "/skills/发布手册/SKILL.md",
};

describe("SkillDetailMeta", () => {
  it("shows version, dependencies, missing hint and recent usage", () => {
    render(<SkillDetailMeta skill={skill} />);
    expect(screen.getByTestId("skill-detail-version")).toHaveTextContent("2.1.0");
    expect(screen.getByTestId("skill-detail-allowed-tools")).toHaveTextContent("fs.read");
    expect(screen.getByTestId("skill-detail-when-to-use")).toHaveTextContent("准备上线时");
    expect(screen.getByTestId("skill-detail-dependencies")).toHaveTextContent("skill:sk_2");
    expect(screen.getByTestId("skill-detail-dependencies")).toHaveTextContent("tool:web.search");
    expect(screen.getByTestId("skill-dependency-warning")).toHaveTextContent("skill:sk_2");
    expect(screen.getByTestId("skill-dependency-warning")).toHaveTextContent("not_found");
    expect(screen.getByTestId("skill-detail-usage")).toHaveTextContent("共 2 次");
    const row = screen.getByTestId("skill-usage-row");
    expect(row).toHaveTextContent("按需读取");
    expect(row).toHaveTextContent("tu_2");
    expect(row).toHaveTextContent("th_1");
  });
});
