import { render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { CAPABILITIES, PLANNED_ROUTES } from "@/lib/capabilities.gen";
import { ComingSoonPage } from "@/routes/ComingSoonPage";
import { NAV_ITEMS } from "./nav";
import { appRoutes } from "./router";

vi.mock("@/features/notifications/NotificationBell", () => ({
  NotificationBell: () => null,
}));

describe("capability manifest", () => {
  it("marks every planned capability as unimplemented", () => {
    const planned = CAPABILITIES.filter((item) => item.status === "planned");
    expect(planned.length).toBeGreaterThan(0);
    for (const item of planned) {
      expect(item.implemented).toBe(false);
      expect(item.reason).toBeTruthy();
    }
    for (const item of CAPABILITIES.filter((entry) => entry.status === "implemented")) {
      expect(item.implemented).toBe(true);
    }
  });

  it("drives nav soon flags and ComingSoon routes from planned pages", () => {
    const pages = CAPABILITIES.filter(
      (item) => item.kind === "page" && item.status === "planned",
    );
    const soon = NAV_ITEMS.filter((item) => item.soon);
    expect(soon.map((item) => item.path).sort()).toEqual(
      pages.map((page) => page.route!).sort(),
    );
    expect([...PLANNED_ROUTES].sort()).toEqual(pages.map((page) => page.route!).sort());

    for (const page of pages) {
      const nav = NAV_ITEMS.find((item) => item.path === page.route);
      expect(nav?.label).toBe(page.title);
      expect(nav?.milestone).toBe(page.milestone);
      expect(page.note).toBeTruthy();
    }

    const root = appRoutes.find((route) => route.path === "/");
    const children = root?.children ?? [];
    for (const page of pages) {
      const route = children.find(
        (child) => child.path === page.route!.replace(/^\//, ""),
      );
      expect(route, `route missing for ${page.route}`).toBeDefined();
      const element = route?.element as ReactElement<{
        title: string;
        milestone: string;
        note?: string;
      }>;
      expect(element.props.title).toBe(page.title);
      expect(element.props.milestone).toBe(page.milestone);
      expect(element.props.note).toBe(page.note);
    }
  });

  it("renders the planned capability title, milestone and honest note", () => {
    const page = CAPABILITIES.find((item) => item.id === "ui-bridge")!;
    render(
      <ComingSoonPage
        title={page.title}
        milestone={page.milestone}
        note={page.note}
      />,
    );
    expect(screen.getByRole("heading", { name: page.title })).toBeInTheDocument();
    expect(screen.getByText(page.milestone)).toBeInTheDocument();
    expect(screen.getByText(page.note!)).toBeInTheDocument();
  });
});
