import { afterEach, describe, expect, it } from "vitest";
import { CAPABILITY_EN, capabilityText } from "./capabilityI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("planned capability copy (D-17)", () => {
  it("has non-empty English for every entry", () => {
    for (const [source, translated] of Object.entries(CAPABILITY_EN)) {
      expect(translated.trim(), source).not.toBe("");
    }
  });

  it("keeps Chinese for zh-CN and translates planned pages for en-US", () => {
    expect(capabilityText("云端协同", "zh-CN")).toBe("云端协同");
    expect(capabilityText("云端协同", "en-US")).toBe("Cloud sync");
    expect(capabilityText("未知能力", "en-US")).toBe("未知能力");
  });
});
