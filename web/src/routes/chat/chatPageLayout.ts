/**
 * Layout constants and persistence helpers for the chat page:
 * resizable session rail, Dock and expanded workspace panels.
 */

import type { DockTab } from "@/features/chat/components/Dock";

export const DOCK_KEY = "poly:chat-dock";
export const DOCK_TAB_KEY = "poly:chat-dock-tab";
export const DOCK_WIDTH_KEY = "poly:chat-dock-width";
export const ACTIVITY_OPEN_KEY = "poly:chat-activity-open";
export const RAIL_OPEN_KEY = "poly:chat-rail-open";
export const RAIL_WIDTH_KEY = "poly:chat-rail-width";
export const WORKSPACE_WIDTH_KEY = "poly:chat-workspace-width";
export const DOCK_MIN = 320;
export const DOCK_MAX = 960;
export const RAIL_MIN = 240;
export const RAIL_MAX = 420;
export const WORKSPACE_MIN = 420;
export const WORKSPACE_MAX = 960;
export const DOCK_DEFAULT = 400;
export const RAIL_DEFAULT = 280;
export const WORKSPACE_DEFAULT = 680;
/** Width of the always-available execution sidebar (子智能体 / 后台任务). */
export const ACTIVITY_WIDTH = 280;
/** Fallback before the chat root has been measured. */
const APP_SIDEBAR = 232;
const CHAT_MIN = 320;
const LAYOUT_GAP = 32;

function availableWidth(rootWidth: number): number {
  return rootWidth > 0
    ? rootWidth
    : Math.max(0, window.innerWidth - APP_SIDEBAR);
}

export function maxDockWidth(
  rootWidth: number, railWidth: number, railOpen: boolean,
  activityOpen = false,
): number {
  const rail = railOpen ? railWidth : 0;
  const activity = activityOpen ? ACTIVITY_WIDTH : 0;
  return Math.max(
    DOCK_MIN,
    Math.min(
      DOCK_MAX,
      availableWidth(rootWidth) - rail - activity - CHAT_MIN - LAYOUT_GAP,
    ),
  );
}

export function maxRailWidth(
  rootWidth: number, dockOpen: boolean, dockWidth: number,
  workspaceOpen = false, workspaceWidth = 0, activityOpen = false,
): number {
  return Math.max(
    RAIL_MIN,
    Math.min(
      RAIL_MAX,
      availableWidth(rootWidth)
        - (dockOpen ? dockWidth : 0)
        - (activityOpen ? ACTIVITY_WIDTH : 0)
        - (workspaceOpen ? workspaceWidth : 0)
        - CHAT_MIN - LAYOUT_GAP,
    ),
  );
}

export function maxWorkspaceWidth(
  rootWidth: number, railWidth: number, railOpen: boolean,
  activityOpen = false,
): number {
  return Math.max(
    WORKSPACE_MIN,
    Math.min(
      WORKSPACE_MAX,
      availableWidth(rootWidth) - (railOpen ? railWidth : 0)
        - (activityOpen ? ACTIVITY_WIDTH : 0)
        - CHAT_MIN - LAYOUT_GAP,
    ),
  );
}

export function readDockWidth(): number {
  try {
    const raw = Number(localStorage.getItem(DOCK_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= DOCK_MIN && raw <= DOCK_MAX) return raw;
  } catch {
    /* private mode */
  }
  return DOCK_DEFAULT;
}

export function readRailWidth(): number {
  try {
    const raw = Number(localStorage.getItem(RAIL_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= RAIL_MIN && raw <= RAIL_MAX) return raw;
  } catch {
    /* private mode */
  }
  return RAIL_DEFAULT;
}

export function readWorkspaceWidth(): number {
  try {
    const raw = Number(localStorage.getItem(WORKSPACE_WIDTH_KEY));
    if (Number.isFinite(raw) && raw >= WORKSPACE_MIN && raw <= WORKSPACE_MAX) {
      return raw;
    }
  } catch {
    /* private mode */
  }
  return WORKSPACE_DEFAULT;
}

export function readBool(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : raw === "1";
  } catch {
    return fallback;
  }
}

export function readTab(): DockTab {
  try {
    const raw = localStorage.getItem(DOCK_TAB_KEY);
    if (
      raw === "files" || raw === "workspace" || raw === "browser"
      || raw === "trace" || raw === "terminal"
    ) {
      return raw;
    }
  } catch {
    /* private mode */
  }
  return "files";
}

export function writeStorage(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* ignore */
  }
}
