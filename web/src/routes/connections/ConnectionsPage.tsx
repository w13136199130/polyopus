import { useCallback, useState } from "react";
import { Button } from "@/components/ui";
import { PageShell } from "@/layouts/PageShell";
import { ConnectorsTab } from "./ConnectorsTab";

/**
 * Connectors page (docs/52 §2): one rail entry. Channels, bridge and ACP are
 * separate destinations now; this page owns only connector instances.
 */
export function ConnectionsPage() {
  // Pending request survives remounts inside the tab; the child clears it once
  // the drawer opens.
  const [mcpPending, setMcpPending] = useState(false);
  const clearMcpPending = useCallback(() => setMcpPending(false), []);

  return (
    <PageShell
      title="连接器"
      subtitle="Webhook 可投递事件，自定义 MCP 可发现并调用工具，OpenAPI / Swagger 文档可一键导入为工具；GitHub/飞书支持 OAuth2（PKCE/刷新/撤销），邮箱支持 IMAP 探测与邮件读取。"
      actions={
        <Button
          size="sm"
          data-testid="mcp-new"
          onClick={() => setMcpPending(true)}
        >
          ＋ 添加自定义 MCP
        </Button>
      }
    >
      <ConnectorsTab openMcpRequest={mcpPending} onMcpOpened={clearMcpPending} />
    </PageShell>
  );
}
