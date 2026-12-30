import { describe, expect, it } from "vitest";
import type { ConnectorInstanceRow } from "@/lib/api/openapi.gen";
import {
  defaultConnectorIds,
  effectiveConnectorIds,
  toggleConnectorSelection,
} from "./selection";

function connector(
  instanceId: string,
  values: Partial<ConnectorInstanceRow> = {},
): ConnectorInstanceRow {
  return {
    instanceId,
    displayName: instanceId,
    status: "active",
    defaultOpen: false,
    ...values,
  } as ConnectorInstanceRow;
}

describe("connector selection parity with runtime", () => {
  it("uses active default-open instances, else all active instances", () => {
    const rows = [
      connector("a", { defaultOpen: true }),
      connector("b"),
      connector("c", { status: "disabled", defaultOpen: true }),
    ];
    expect(defaultConnectorIds(rows)).toEqual(["a"]);
    expect(defaultConnectorIds([connector("b")])).toEqual(["b"]);
    expect(
      defaultConnectorIds([
        connector("b"),
        connector("c", { status: "error" }),
      ]),
    ).toEqual(["b"]);
  });

  it("explicit selection (including empty) wins over defaults", () => {
    const rows = [connector("a", { defaultOpen: true }), connector("b")];
    expect(effectiveConnectorIds(rows, undefined)).toEqual(["a"]);
    expect(effectiveConnectorIds(rows, null)).toEqual(["a"]);
    expect(effectiveConnectorIds(rows, [])).toEqual([]);
    expect(effectiveConnectorIds(rows, ["b"])).toEqual(["b"]);
  });

  it("toggling an implicit default starts from the effective list", () => {
    const rows = [connector("a", { defaultOpen: true }), connector("b")];
    expect(toggleConnectorSelection(rows, undefined, "a")).toEqual([]);
    expect(toggleConnectorSelection(rows, undefined, "b")).toEqual(["a", "b"]);
  });
});
