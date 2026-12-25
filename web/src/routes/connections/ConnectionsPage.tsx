import { useCallback, useState } from "react";
import { Button } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { useT } from "@/lib/i18n";
import { useConnectivityT } from "@/lib/connectivityI18n";
import { ConnectorsTab } from "./ConnectorsTab";

/**
 * Connectors page (docs/52 §2): one rail entry. Channels, bridge and ACP are
 * separate destinations now; this page owns only connector instances.
 */
export function ConnectionsPage() {
  const tr = useT();
  const ct = useConnectivityT();
  // Pending request survives remounts inside the tab; the child clears it once
  // the drawer opens.
  const [mcpPending, setMcpPending] = useState(false);
  const clearMcpPending = useCallback(() => setMcpPending(false), []);

  return (
    <PageShell
      title={tr("page.connections.title")}
      subtitle={tr("page.connections.subtitle")}
      actions={
        <Button
          size="sm"
          data-testid="mcp-new"
          onClick={() => setMcpPending(true)}
        >
          {ct("＋ 添加自定义 MCP")}
        </Button>
      }
    >
      <ConnectorsTab openMcpRequest={mcpPending} onMcpOpened={clearMcpPending} />
    </PageShell>
  );
}
