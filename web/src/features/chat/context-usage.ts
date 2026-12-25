/** Context-window usage helpers shared by the header ring and budget dialog. */

export interface ContextUsageLike {
  used: number;
  window: number;
}

export function contextPercent(usage: ContextUsageLike | null | undefined): number {
  if (!usage || usage.window <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((usage.used / usage.window) * 100)));
}

export function contextHot(percent: number): boolean {
  return percent >= 85;
}
