import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MarketSkillCard } from "@/features/skills/MarketSkillCard";
import type { SkillMarketEntry } from "@/lib/api/wire";
import { marketCategoriesFor } from "./SkillsPanelParts";

const localEntry: SkillMarketEntry = {
  entryId: "ops-toolkit",
  name: "运维排障包",
  description: "线上排障",
  emoji: "🛠️",
  author: "PolyOpus",
  version: "1.0.0",
  tags: ["运维"],
  featured: true,
  trending: false,
  downloads: 0,
  statsSource: "none",
  publishedAt: "2026-11-28",
  skills: ["日志排查"],
  skillCount: 1,
  source: "local",
};

describe("skill market stats honesty", () => {
  it("hides trending/downloads categories for the local catalog", () => {
    expect(marketCategoriesFor("none").map(([key]) => key)).toEqual([
      "recommended", "newest",
    ]);
    expect(marketCategoriesFor("hub").map(([key]) => key)).toEqual([
      "recommended", "trending", "downloads", "newest",
    ]);
  });

  it("does not render a fabricated download count for local entries", () => {
    render(
      <MarketSkillCard
        entry={localEntry}
        testId="market-card"
        installTestId="market-install"
        installing={false}
        onInstall={() => {}}
      />,
    );
    expect(screen.getByTestId("market-card")).toHaveTextContent("本地");
    expect(screen.queryByText(/次下载/)).toBeNull();
  });
});
