import { afterEach, describe, expect, it } from "vitest";
import { ADMIN_USERS_EN, adminUsersText } from "./adminUsersI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("admin users page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(ADMIN_USERS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(adminUsersText("新建用户", undefined, "zh-CN")).toBe("新建用户");
    expect(adminUsersText("已创建用户 {name}", { name: "alice" }, "en-US"))
      .toBe("Created user alice");
    expect(adminUsersText("共 {n} 个用户", { n: 7 }, "en-US")).toBe("7 users");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(adminUsersText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
