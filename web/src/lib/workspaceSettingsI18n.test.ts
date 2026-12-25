import { afterEach, describe, expect, it } from "vitest";
import {
  WORKSPACE_SETTINGS_EN,
  workspaceSettingsText,
} from "./workspaceSettingsI18n";
import { setLocale } from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
});

describe("workspace/settings/kit page-body catalog (D-17)", () => {
  it("has non-empty English for every entry with matching placeholders", () => {
    for (const [source, translated] of Object.entries(WORKSPACE_SETTINGS_EN)) {
      expect(translated.trim(), source).not.toBe("");
      const sourceParams = [...source.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      const targetParams = [...translated.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      expect(targetParams, source).toEqual(sourceParams);
    }
  });

  it("keeps Chinese source text for zh-CN and interpolates values", () => {
    expect(workspaceSettingsText("工作区", undefined, "zh-CN")).toBe("工作区");
    expect(workspaceSettingsText("已移动 {n} 项到 {dest}", {
      n: 3,
      dest: "uploads",
    }, "en-US")).toBe("Moved 3 items to uploads");
    expect(workspaceSettingsText("已上传 {name} 到 {dir}", {
      name: "notes.md",
      dir: "uploads",
    }, "en-US")).toBe("Uploaded notes.md to uploads");
    expect(workspaceSettingsText("科技", undefined, "en-US")).toBe("Tech");
  });

  it("falls back to the source string for unknown keys", () => {
    expect(workspaceSettingsText("未翻译短语", undefined, "en-US")).toBe("未翻译短语");
  });
});
