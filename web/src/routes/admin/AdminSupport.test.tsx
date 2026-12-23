import { describe, expect, it } from "vitest";
import { appTabVisible, securityTabVisible } from "./adminTabs";

const unsupported = {
  observability: { supported: false },
  https: { supported: false },
  captcha: { supported: false },
  passkeys: { supported: false },
  update: { supported: false },
};

describe("admin unsupported config tabs (O-25)", () => {
  it("hides Langfuse/HTTPS/captcha/passkeys/update entries", () => {
    expect(appTabVisible("observability", unsupported)).toBe(false);
    expect(appTabVisible("https", unsupported)).toBe(false);
    expect(appTabVisible("captcha", unsupported)).toBe(false);
    expect(appTabVisible("passkeys", unsupported)).toBe(false);
    expect(appTabVisible("updates", unsupported)).toBe(false);
    expect(appTabVisible("env", unsupported)).toBe(true);
    expect(appTabVisible("backup", unsupported)).toBe(true);
    expect(appTabVisible("appconfig", unsupported)).toBe(true);
  });

  it("shows an entry only when the backend reports supported", () => {
    expect(appTabVisible("observability", {
      ...unsupported,
      observability: { supported: true },
    })).toBe(true);
    expect(appTabVisible("observability")).toBe(false);
  });

  it("hides skill scan tab until supported and keeps audit permission gate", () => {
    const snapshot = { security: { skillScan: { supported: false } } };
    expect(securityTabVisible("skill", snapshot, true)).toBe(false);
    expect(securityTabVisible("approval", snapshot, false)).toBe(true);
    expect(securityTabVisible("audit", snapshot, false)).toBe(false);
    expect(securityTabVisible("audit", snapshot, true)).toBe(true);
    expect(securityTabVisible("skill", {
      security: { skillScan: { supported: true } },
    }, true)).toBe(true);
  });
});
