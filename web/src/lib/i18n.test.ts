import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
  MESSAGES,
  apiLocale,
  getLocale,
  installLocale,
  normalizeLocale,
  setLocale,
  shortLocale,
  subscribeLocale,
  t,
  toggleLocale,
  useT,
} from "./i18n";

afterEach(() => {
  setLocale("zh-CN");
  localStorage.clear();
  document.documentElement.removeAttribute("data-locale");
});

describe("i18n locale store (D-17)", () => {
  it("normalizes BCP-47 aliases and rejects unknown locales", () => {
    expect(normalizeLocale("zh")).toBe("zh-CN");
    expect(normalizeLocale("zh-cn")).toBe("zh-CN");
    expect(normalizeLocale("en")).toBe("en-US");
    expect(normalizeLocale("en_GB")).toBe("en-US");
    expect(normalizeLocale("fr-FR")).toBeNull();
    expect(normalizeLocale(null)).toBeNull();
  });

  it("keeps zh-CN and en-US key trees in parity with no empty values", () => {
    expect(Object.keys(MESSAGES["en-US"]).sort()).toEqual(
      Object.keys(MESSAGES["zh-CN"]).sort(),
    );
    for (const [key, value] of Object.entries(MESSAGES["zh-CN"])) {
      expect(value.trim(), key).not.toBe("");
    }
    for (const [key, value] of Object.entries(MESSAGES["en-US"])) {
      expect(value.trim(), key).not.toBe("");
    }
  });

  it("persists locale, updates html lang/data-locale and notifies subscribers", () => {
    const seen: string[] = [];
    const unsubscribe = subscribeLocale(() => seen.push(getLocale()));
    installLocale();
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(document.documentElement.dataset.locale).toBe("zh-CN");

    expect(setLocale("en-US")).toBe("en-US");
    expect(getLocale()).toBe("en-US");
    expect(document.documentElement.lang).toBe("en-US");
    expect(document.documentElement.dataset.locale).toBe("en-US");
    expect(localStorage.getItem("poly:locale")).toBe("en-US");
    expect(t("nav.chat")).toBe("Chat");
    expect(t("nav.pendingCount", "en-US", { n: 3 })).toBe("3 pending decisions");
    expect(shortLocale()).toBe("en");
    expect(apiLocale()).toBe("en");

    expect(toggleLocale()).toBe("zh-CN");
    expect(t("nav.chat")).toBe("对话");
    expect(seen).toEqual(["en-US", "zh-CN"]);
    unsubscribe();
  });

  it("falls back to default locale for invalid explicit values", () => {
    setLocale("not-a-locale");
    expect(getLocale()).toBe("zh-CN");
    expect(t("login.submit", "zh-CN")).toBe("登录");
  });

  it("translates page-body headers and re-renders useT callers on locale change", () => {
    expect(t("page.tasks.title", "zh-CN")).toBe("任务");
    expect(t("page.tasks.title", "en-US")).toBe("Tasks");
    expect(t("page.agents.title", "en-US")).toBe("Experts");
    expect(t("page.knowledge.title", "en-US")).toBe("Knowledge");
    expect(t("page.skills.title", "en-US")).toBe("Skill packs");
    expect(t("page.automation.subtitle", "en-US", { jobs: 3, enabled: 1 }))
      .toBe("3 scheduled jobs · 1 enabled · scheduled in the server timezone");
    expect(t("page.error.title404", "en-US")).toBe("Page not found");
    expect(t("tasks.bucket.queued", "en-US")).toBe("Queued");
    expect(t("detail.ticketIdTitle", "en-US")).toBe("Task ID");
    expect(t("inbox.kind.resolved", "en-US")).toBe("Processed");

    const { result } = renderHook(() => useT());
    expect(result.current("page.tasks.title")).toBe("任务");
    act(() => {
      setLocale("en-US");
    });
    expect(result.current("page.tasks.title")).toBe("Tasks");
    expect(result.current("page.tasks.new")).toBe("＋ New task");
  });
});
