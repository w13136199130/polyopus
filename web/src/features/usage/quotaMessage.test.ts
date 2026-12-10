import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api/client";
import { quotaMessage, retryHint } from "./quotaMessage";

const NOW = 1_700_000_000_000;

describe("quotaMessage", () => {
  it("explains a 403 expert access denial", () => {
    const error = new ApiError(403, "EXPERT_ACCESS_DENIED", "denied", undefined, {
      quotaScope: "user_agent",
      subjectId: "us_a",
    });
    expect(quotaMessage(error, NOW)).toContain("无权调用该专家");
    expect(quotaMessage(error, NOW)).toContain("额度设为 0");
  });

  it("adds scope, used/limit and retryAt to a 402", () => {
    const error = new ApiError(402, "QUOTA_EXCEEDED", "quota", undefined, {
      quotaScope: "user_agent",
      metric: "requests",
      used: 3,
      limit: 3,
      retryAt: Math.floor(NOW / 1000) + 2 * 3600,
    });
    const text = quotaMessage(error, NOW);
    expect(text).toContain("用户×专家");
    expect(text).toContain("请求数");
    expect(text).toContain("已用 3 / 上限 3");
    expect(text).toContain("2 小时后重置");
  });

  it("ignores unrelated errors", () => {
    expect(quotaMessage(new ApiError(500, "INTERNAL_ERROR", "boom"), NOW)).toBeNull();
    expect(quotaMessage(new Error("boom"), NOW)).toBeNull();
  });

  it("formats a missing or past retryAt defensively", () => {
    expect(retryHint(undefined, NOW)).toBe("");
    expect(retryHint(Math.floor(NOW / 1000) - 5, NOW)).toContain("即将重置");
  });
});
