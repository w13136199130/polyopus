/**
 * P1-10: mirror the runtime connector selection in the composer.
 *
 * - explicit list (including []) always wins;
 * - otherwise active default-open instances win;
 * - if none is default-open, all active instances are available.
 */

import type { ConnectorInstanceRow } from "@/lib/api/openapi.gen";

export function defaultConnectorIds(
  connectors: readonly ConnectorInstanceRow[],
): string[] {
  const active = connectors.filter((item) => item.status === "active");
  const open = active.filter((item) => item.defaultOpen);
  return (open.length ? open : active).map((item) => item.instanceId);
}

export function effectiveConnectorIds(
  connectors: readonly ConnectorInstanceRow[],
  selected: readonly string[] | null | undefined,
): string[] {
  if (Array.isArray(selected)) return [...selected];
  return defaultConnectorIds(connectors);
}

export function toggleConnectorSelection(
  connectors: readonly ConnectorInstanceRow[],
  selected: readonly string[] | null | undefined,
  instanceId: string,
): string[] {
  const current = effectiveConnectorIds(connectors, selected);
  return current.includes(instanceId)
    ? current.filter((item) => item !== instanceId)
    : [...current, instanceId];
}
