/** Context-window usage helpers shared by the header meter and budget dialog. */

export interface ContextUsageLike {
  used: number;
  window: number;
  estimated?: boolean;
  segments?: Array<{ name: string; tokens: number }>;
}

export function contextPercent(usage: ContextUsageLike | null | undefined): number {
  if (!usage || usage.window <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((usage.used / usage.window) * 100)));
}

export function contextHot(percent: number): boolean {
  return percent >= 85;
}

/**
 * Compact token label for the tight chat header. Full token counts stay in
 * the tooltip and the context budget dialog.
 */
export function formatContextTokens(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0";
  if (value >= 1_000_000) {
    const scaled = value / 1_000_000;
    return `${scaled >= 10 ? scaled.toFixed(0) : scaled.toFixed(1)}M`;
  }
  if (value >= 1000) {
    const scaled = value / 1000;
    return `${scaled >= 100 ? scaled.toFixed(0) : scaled.toFixed(1)}k`;
  }
  return String(Math.round(value));
}
