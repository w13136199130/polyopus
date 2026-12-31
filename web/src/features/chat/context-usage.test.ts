import { describe, expect, it } from "vitest";
import {
  contextHot,
  contextPercent,
  formatContextTokens,
} from "./context-usage";

describe("context usage helpers", () => {
  it("clamps percentages and flags the hot threshold", () => {
    expect(contextPercent(null)).toBe(0);
    expect(contextPercent({ used: 0, window: 0 })).toBe(0);
    expect(contextPercent({ used: 3500, window: 10000 })).toBe(35);
    expect(contextPercent({ used: 12000, window: 10000 })).toBe(100);
    expect(contextHot(84)).toBe(false);
    expect(contextHot(85)).toBe(true);
  });

  it("formats compact token labels", () => {
    expect(formatContextTokens(0)).toBe("0");
    expect(formatContextTokens(999)).toBe("999");
    expect(formatContextTokens(3500)).toBe("3.5k");
    expect(formatContextTokens(128000)).toBe("128k");
    expect(formatContextTokens(2_000_000)).toBe("2.0M");
  });
});
