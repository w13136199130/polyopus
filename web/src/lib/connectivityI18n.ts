/**
 * D-17 Connections / Channels / Sources / Extensions page-body copy catalog.
 *
 * Mirrors `chatI18n.ts`/`expertI18n.ts`: Chinese source strings are the ids,
 * `useConnectivityT()` subscribes to locale changes and `connectivityText()`
 * is for non-component helpers (toasts/error mapping/parsers).
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const CONNECTIVITY_EN: Record<string, string> = {
  // Shared punctuation / counts
  "、": ", ",
  "；": "; ",
  "（{names}）": " ({names})",
  "（{n} 条提示）": " ({n} notes)",
  " 个": " total",
  " 个通道适配器{names}，已配置": " channel adapters{names}, configured",
  "{n} 个": "{n}",
  "{n} 个工具": "{n} tools",
  "{n} 工具": "{n} tools",

  // Shared actions / states
  "操作失败": "Operation failed",
  "取消": "Cancel",
  "保存": "Save",
  "编辑": "Edit",
  "删除": "Delete",
  "配置": "Configure",
  "导入": "Import",
  "连接": "Connect",
  "共享": "Shared",
  "仅自己": "Only me",
  "只读": "Read-only",
  "共享只读": "Shared read-only",
  "默认打开": "Open by default",
  "手动选择": "Manual selection",
  "已连接": "Connected",
  "待配置": "Needs configuration",
  "待授权": "Needs authorization",
  "待探测": "Needs probing",
  "待测试": "Not tested",
  "连接失败": "Connection failed",
  "已过期（需重新授权）": "Expired (reauthorize)",
  "已过期": "Expired",
  "已停用": "Disabled",
  "已启用": "Enabled",
  "异常": "Error",
  "仅保存凭证": "Credentials only",
  "本地校验通过 · 仅凭证": "Local validation passed · credentials only",
  "本地校验通过（仅保存凭证）": "Local validation passed (credentials only)",
  "已连接（远端校验通过）": "Connected (remote validation passed)",
  "仅凭证": "Credentials only",
  "可执行工具": "Tools executable",
  "已添加": "Added",
  "未配置": "Not configured",
  "添加实例": "Add instance",
  "工具": "Tools",
  "停用": "Disable",
  "启用": "Enable",
  "确认删除": "Confirm delete",

  // Connectors tab
  "飞书": "Feishu",
  "邮箱": "Email",
  "办公协作": "Office collaboration",
  "开发协作": "Developer collaboration",
  "通讯与效率": "Communication & productivity",
  "自托管 / 扩展": "Self-hosted / extensions",
  "其他": "Other",
  "自定义连接": "Custom connection",
  "OAuth2 授权后读取用户信息并发送文本消息":
    "Read user info and send text messages after OAuth2 authorization",
  "OAuth2 授权后读取用户/仓库/Issue 信息":
    "Read user, repository and issue data after OAuth2 authorization",
  "连接 IMAP 邮箱后读取文件夹与最近邮件":
    "Connect an IMAP mailbox to read folders and recent mail",
  "发送 JSON 事件到配置 URL，支持 HMAC 签名与 SSRF 防护":
    "Send JSON events to a configured URL with HMAC signing and SSRF protection",
  "HTTP / Stdio 自定义服务，可发现并调用工具":
    "Custom HTTP / Stdio service; discovers and calls tools",
  "导入 OpenAPI 3.x / Swagger 2.0 文档为可调用工具（base URL 与鉴权可配）":
    "Import OpenAPI 3.x / Swagger 2.0 documents as callable tools (configurable base URL and auth)",
  "IMAP / 授权码": "IMAP / authorization code",
  "凭证未配置；请先填写配置": "Credentials not configured; fill in the configuration first",
  "自定义 MCP · HTTP / Stdio · 校验仅本地配置":
    "Custom MCP · HTTP / Stdio · validation is local only",
  "等待 OAuth 授权与工具发现": "Waiting for OAuth authorization and tool discovery",
  "等待连接探测与工具发现": "Waiting for connection probe and tool discovery",
  "连接探测失败": "Connection probe failed",
  "{desc} · 仅保存凭证": "{desc} · credentials only",
  "{desc} · 已连接 {account}": "{desc} · connected as {account}",
  "{desc} · {auth}": "{desc} · {auth}",
  "测试连接": "Test connection",
  "校验配置": "Validate configuration",
  "打开": "Open",
  "连接器视图": "Connector views",
  "已启用连接器": "Enabled connectors",
  "内置连接器": "Built-in connectors",
  "自定义连接器": "Custom connectors",
  "载入连接器…": "Loading connectors…",
  "连接器加载失败": "Failed to load connectors",
  "还没有连接器": "No connectors yet",
  "Webhook 可投递事件，自定义 MCP 可发现并调用工具；GitHub/飞书支持 OAuth2 授权，邮箱支持 IMAP 探测与邮件读取。":
    "Webhooks deliver events, custom MCP servers discover and call tools; GitHub/Feishu support OAuth2 authorization and email supports IMAP probing and mail reading.",
  "添加连接器": "Add connector",
  "浏览内置连接器": "Browse built-in connectors",
  "添加连接": "Add connection",
  "从内置连接器或 MCP 开始。": "Start from a built-in connector or MCP.",
  "导入 OpenAPI": "Import OpenAPI",
  "从 URL 或 JSON 文档生成可调用工具。":
    "Generate callable tools from a URL or JSON document.",
  "全部": "All",
  "载入内置连接器…": "Loading built-in connectors…",
  "内置目录加载失败": "Failed to load the built-in catalog",
  "{n} 个实例 · 执行尚未接入": "{n} instance(s) · execution not connected yet",
  "仅保存凭证 · 执行尚未接入": "Credentials only · execution not connected yet",
  "{n} 个实例 · 可调用工具": "{n} instance(s) · tools callable",
  "可执行工具 · 创建后刷新工具": "Tools executable · refresh tools after creation",
  "可视化": "Visual",
  "添加 HTTP Server": "Add HTTP server",
  "添加 Stdio Server": "Add Stdio server",
  "载入自定义连接器…": "Loading custom connectors…",
  "添加 MCP Server": "Add MCP server",
  "支持 HTTP / Stdio、Headers、Args、Env。":
    "Supports HTTP / Stdio, Headers, Args and Env.",
  "MCP 配置 JSON": "MCP configuration JSON",
  "支持 { \"servers\": { ... } } 或 name → server 简写；保存后可在实例里发现工具。":
    "Supports { \"servers\": { ... } } or a shorthand name → server map; after saving, discover tools on the instance.",
  "校验格式": "Validate format",
  "保存 JSON": "Save JSON",
  "取消默认": "Stop defaulting",
  "设为默认": "Set default",
  "还没有 server，保存后可校验配置":
    "No servers yet; save to validate the configuration",
  "内联 OpenAPI 文档不是合法 JSON": "The inline OpenAPI document is not valid JSON",
  "请填写 OpenAPI 文档 URL 或粘贴 JSON 文档":
    "Enter an OpenAPI document URL or paste a JSON document",
  "请填写 Bearer Token": "Enter a Bearer token",
  "请填写 API Key": "Enter an API key",
  "请按 用户名:密码 填写 Basic 凭据": "Enter Basic credentials as username:password",
  "已导入 {n} 个 OpenAPI 工具": "Imported {n} OpenAPI tools",
  "本地配置校验通过；未发起远端连接或认证":
    "Local configuration validation passed; no remote connection or authentication was made",
  "{name} {message}": "{name} {message}",
  "{name}: {error}": "{name}: {error}",
  "配置不完整": "Configuration incomplete",
  "已取消 {name} 的默认打开": "Stopped opening {name} by default",
  "已将 {name} 设为默认打开": "Set {name} to open by default",
  "格式有效（{n} 个 server）；保存后可在实例里校验配置或发现工具":
    "Valid format ({n} servers); after saving, validate configuration or discover tools on the instance",
  "已创建连接 {name}": "Created connection {name}",
  "导入 OpenAPI 工具": "Import OpenAPI tools",
  "支持 OpenAPI 3.x / Swagger 2.0；GET 工具只读，写方法默认高风险需审批。鉴权凭证只写入加密配置，不会回显。":
    "Supports OpenAPI 3.x / Swagger 2.0; GET tools are read-only and write methods are high-risk and require approval by default. Credentials are only written to encrypted config and are never echoed.",
  "OpenAPI 文档 URL（JSON / YAML）": "OpenAPI document URL (JSON / YAML)",
  "或粘贴内联文档（JSON）": "Or paste an inline document (JSON)",
  "显示名称（可选）": "Display name (optional)",
  "Base URL 覆盖（可选）": "Base URL override (optional)",
  "鉴权方式": "Authentication",
  "无鉴权": "No authentication",
  "Basic（用户名:密码）": "Basic (username:password)",
  "用户名:密码": "Username:password",
  "参数位置": "Parameter location",
  "参数名": "Parameter name",
  "允许私网 / 回环目标（仅管理员，慎用）":
    "Allow private network / loopback targets (admins only; use with care)",
  "删除连接器": "Delete connector",
  "删除后对话中不能再选择该实例；历史会话不受影响。":
    "After deletion this instance can no longer be selected in chats; existing chats are unaffected.",
  "已删除 {name}": "Deleted {name}",
  "确定删除「{name}」？": "Delete “{name}”?",

  // Connector drawer
  "回调 URL": "Callback URL",
  "签名 Token": "Signing token",
  "用户名": "Username",
  "授权码 / 密码": "Authorization code / password",
  "OAuth 授权成功，工具列表已刷新":
    "OAuth authorization succeeded; tool list refreshed",
  "OAuth 授权未完成：{status}": "OAuth authorization not completed: {status}",
  "JSON 无法解析，保留当前可视化配置":
    "Cannot parse JSON; keeping the current visual configuration",
  "MCP JSON 配置无法解析": "Cannot parse MCP JSON configuration",
  "{name}: 缺少 URL": "{name}: missing URL",
  "{name}: 缺少 Command": "{name}: missing Command",
  "配置 JSON 无法解析": "Cannot parse configuration JSON",
  "显示名称不能为空": "Display name cannot be empty",
  "已保存连接 {name}": "Saved connection {name}",
  "已刷新 {n} 个 Webhook 工具": "Refreshed {n} Webhook tools",
  "发现 {n} 个工具": "Discovered {n} tools",
  "发现工具": "Discover tools",
  "已打开 OAuth 授权页，请在浏览器中完成授权":
    "OAuth authorization page opened; complete authorization in your browser",
  "已刷新 {name} 的访问令牌": "Refreshed access token for {name}",
  "已撤销 {name} 的授权": "Revoked authorization for {name}",
  "已启用工具 {toolKey}": "Enabled tool {toolKey}",
  "已停用工具 {toolKey}": "Disabled tool {toolKey}",
  "添加{name}": "Add {name}",
  "连接器": "connector",
  "{name} · {auth} · {tools}": "{name} · {auth} · {tools}",
  "凭证加密保存且只写不读；连接测试会校验远端授权并发现工具。":
    "Credentials are stored encrypted and write-only; connection tests validate remote authorization and discover tools.",
  "凭证加密保存且只写不读；校验配置只检查必填字段与 JSON 形状，不发起远端连接。":
    "Credentials are stored encrypted and write-only; validation only checks required fields and JSON shape without making remote connections.",
  "创建连接": "Create connection",
  "连接器类型": "Connector type",
  "显示名称": "Display name",
  "认证方式": "Authentication method",
  "状态": "Status",
  "尚未接入": "Not connected yet",
  "可调用工具": "Callable tools",
  "{total} 个 · {enabled} 启用 · 调用前按策略审批":
    "{total} tools · {enabled} enabled · approval per policy before calls",
  "{total} 个 · 调用前按策略审批": "{total} tools · approval per policy before calls",
  "读取已发现工具…": "Loading discovered tools…",
  "无描述": "No description",
  "已停用：模型看不到该工具": "Disabled: the model cannot see this tool",
  "启用：模型可调用该工具": "Enabled: the model can call this tool",
  "还没有发现工具。保存连接后点击「发现工具」，会把 MCP 的 tools/list 注册到当前租户。":
    "No tools discovered yet. Save the connection, then click \"Discover tools\" to register the MCP tools/list in this tenant.",
  "还没有注册工具。请先完善配置后点击「刷新工具」。":
    "No tools registered yet. Complete the configuration, then click \"Refresh tools\".",
  "MCP 配置视图": "MCP configuration views",
  "配置只写不读；编辑时留空保持原值":
    "Configuration is write-only; leave blank while editing to keep existing values",
  "已保存的配置不会回显；添加 Server 后保存会覆盖原配置，直接保存则保持不变。":
    "Saved configuration is never echoed; adding a server and saving overwrites the previous config, while saving directly keeps it unchanged.",
  "还没有 Server，点下面的按钮添加一个。":
    "No servers yet; click the button below to add one.",
  "Server {n} 名称": "Server {n} name",
  "server 名称": "server name",
  "Server {n} 类型": "Server {n} type",
  "Server {n} URL": "Server {n} URL",
  "Server {n} Command": "Server {n} Command",
  "移除 Server {n}": "Remove server {n}",
  "＋ 添加 Server": "＋ Add server",
  "＋ 添加自定义 MCP": "＋ Add custom MCP",
  "留空保持已保存的配置；填写后保存会覆盖":
    "Leave blank to keep the saved configuration; filling it in and saving overwrites it",
  "粘贴 MCP 配置 JSON": "Paste MCP configuration JSON",
  "支持 HTTP / Stdio；也接受顶层 name→server 的简写。":
    "Supports HTTP / Stdio; also accepts a top-level name→server shorthand.",
  "已保存；留空保持不变": "Saved; leave blank to keep unchanged",
  "配置 JSON（只写）": "Configuration JSON (write-only)",
  "已有凭证已加密保存且不会回显；留空字段保持原值。":
    "Existing credentials are stored encrypted and never echoed; leave fields blank to keep their values.",
  "允许访问本机/内网地址（仅可信联调）":
    "Allow local/private network addresses (trusted debugging only)",
  "调用 webhook.send 会真实 POST 到该 URL；默认阻止回环/私网/保留地址。":
    "Calling webhook.send POSTs to this URL for real; loopback/private/reserved addresses are blocked by default.",
  "对话默认选中": "Selected by default in chats",
  "仅凭证记录（尚未接入工具执行）":
    "Credentials record only (tool execution not connected yet)",
  "当前不会向第三方发起请求，专家也无法调用该连接器的工具。":
    "No requests are sent to third parties and experts cannot call this connector's tools yet.",
  "校验配置只检查本地必填项，不代表远端授权成功。":
    "Configuration validation only checks required local fields and does not mean remote authorization succeeded.",
  "OAuth 已授权": "OAuth authorized",
  "OAuth 尚未授权": "OAuth not authorized",
  "账号 {account} · 令牌到期 {expires} · scopes {scopes}{expired}":
    "Account {account} · token expires {expires} · scopes {scopes}{expired}",
  "未知": "Unknown",
  " · 令牌已过期": " · token expired",
  "使用 OAuth2 + PKCE 授权；完成后自动加密保存令牌并发现工具。":
    "Authorize with OAuth2 + PKCE; the token is encrypted, saved and tools are discovered automatically when done.",
  " · 最近错误：{error}": " · Recent error: {error}",
  "在新窗口打开授权页": "Open authorization page in a new window",
  "授权状态：{status}": "Authorization status: {status}",
  "重新授权": "Reauthorize",
  "OAuth 授权": "OAuth authorization",
  "刷新令牌": "Refresh token",
  "刷新工具": "Refresh tools",
  "撤销授权": "Revoke authorization",
  "删除连接": "Delete connection",
  "删除后对话中将无法再选择该连接器，历史会话不受影响。":
    "After deletion this connector can no longer be selected in chats; existing chats are unaffected.",
  "已删除连接 {name}": "Deleted connection {name}",

  // MCP config parser
  "JSON 无法解析": "Cannot parse JSON",
  "配置需要是 JSON 对象": "Configuration must be a JSON object",
  "至少需要一个 MCP server": "At least one MCP server is required",
  "{name}: server 必须是对象": "{name}: server must be an object",
  "{name}: 缺少 url": "{name}: missing url",
  "{name}: 缺少 command": "{name}: missing command",
  "{name}: 不支持的 transport {transport}":
    "{name}: unsupported transport {transport}",

  // Channels page
  "企业微信": "WeCom",
  "群机器人 / 应用消息": "Group bots / app messages",
  "钉钉": "DingTalk",
  "群机器人与审批": "Group bots and approvals",
  "未接入": "Not connected",
  "已接入": "Connected",
  "载入通道…": "Loading channels…",
  "通道加载失败": "Failed to load channels",
  "飞": "F",
  "群消息自动建单，审批结果回传飞书。":
    "Group messages automatically create tickets, and approval results are sent back to Feishu.",
  "审批人：": "Approvers: ",
  "仅任务创建人": "Task creator only",
  "已创建飞书通道「{name}」": "Created Feishu channel “{name}”",
  "创建通道失败": "Failed to create channel",
  "已更新通道「{name}」": "Updated channel “{name}”",
  "更新通道失败": "Failed to update channel",
  "＋ 新建通道": "＋ New channel",
  "检测": "Test",
  "已检测「{name}」": "Tested “{name}”",
  "检测失败": "Test failed",
  "已停用「{name}」": "Disabled “{name}”",
  "已启用「{name}」": "Enabled “{name}”",
  "状态更新失败": "Failed to update status",
  "添加连接通道": "Add channel connection",
  "尚未实现 ChannelAdapter，当前不可用；不会保存或启用该通道。":
    "ChannelAdapter is not implemented yet; unavailable and the channel will not be saved or enabled.",
  "暂不可用": "Unavailable",
  "删除飞书通道": "Delete Feishu channel",
  "将删除「{name}」及其回调绑定。": "Deletes “{name}” and its callback binding.",
  "已删除通道「{name}」": "Deleted channel “{name}”",
  "删除失败": "Delete failed",
  "已产生的任务不受影响；回调地址立即失效。":
    "Existing tasks are unaffected; the callback URL becomes invalid immediately.",
  "编辑飞书通道": "Edit Feishu channel",
  "添加飞书通道": "Add Feishu channel",
  "凭据加密保存且只写不读；回调地址由系统生成。":
    "Credentials are stored encrypted and write-only; the callback URL is generated by the system.",
  "创建通道": "Create channel",
  "1 创建飞书应用": "1 Create a Feishu app",
  "2 填写凭据": "2 Enter credentials",
  "3 检测连接": "3 Test connection",
  "应用凭据": "App credentials",
  "显示名称 *": "Display name *",
  "例如：研发发布群": "For example: Release announcements",
  "已配置，留空保持不变": "Configured; leave blank to keep unchanged",
  "必填": "Required",
  "App Secret 等凭据已配置，留空保持不变。":
    "App Secret and other credentials are configured; leave blank to keep them unchanged.",
  "审批人（逗号分隔）": "Approvers (comma-separated)",
  "专家路由": "Expert routing",
  "按命令 / @mention / 关键词 / 发送者把同一通道路由到不同专家；普通消息沿用当前专家，显式切换会新建执行线程。":
    "Route the same channel to different experts by command / @mention / keyword / sender; normal messages keep the current expert, and explicit switches start a new run thread.",
  "载入路由规则…": "Loading routing rules…",
  "未配置规则：消息按通道当前绑定的专家处理。":
    "No rules configured: messages go to the channel's currently bound expert.",
  "命令": "Command",
  "关键词": "Keyword",
  "发送者": "Sender",
  "兜底": "Fallback",
  "数据专家": "Data expert",
  "（兜底无需填写）": "(not needed for fallback)",
  "优先级（越小越先）": "Priority (lower runs first)",
  "添加规则": "Add rule",
  "路由规则已保存": "Routing rules saved",
  "保存路由失败": "Failed to save routing rules",
  "保存路由": "Save routing",
  "通道设置": "Channel settings",
  "回复方式": "Reply mode",
  "回复方式随 v1.1 接入": "Reply mode arrives in v1.1",
  "仅最终回复": "Final reply only",
  "显示思考过程": "Show thinking process",
  "显示思考过程（v1.1）": "Show thinking process (v1.1)",
  "显示工具调用提示": "Show tool call hints",
  "显示工具调用提示（v1.1）": "Show tool call hints (v1.1)",
  "这些设置依赖通道配置字段，随 v1.1 接入；当前只保存凭据与审批人。":
    "These settings depend on channel configuration fields and arrive in v1.1; currently only credentials and approvers are saved.",

  // Sources page / tab
  "返回通道": "Back to channels",
  "已创建来源「{name}」": "Created source “{name}”",
  "已创建定时任务「{name}」，下次 {time}":
    "Created scheduled job “{name}”; next run {time}",
  "已触发任务 {id}": "Triggered task {id}",
  "已发送 webhook": "Webhook sent",
  "回调成功（HTTP {status}）": "Callback succeeded (HTTP {status})",
  "回调失败：{error}": "Callback failed: {error}",
  "已删除来源「{name}」": "Deleted source “{name}”",
  "已删除定时任务「{name}」": "Deleted scheduled job “{name}”",
  "密钥只显示一次": "The secret is shown only once",
  "我已保存": "I have saved it",
  "Webhook 来源": "Webhook sources",
  "外部系统向此地址推送事件；Gate 通过后自动建单，密钥只在创建时显示一次。":
    "External systems push events to this URL; tickets are created automatically after the Gate passes, and the secret is shown only once at creation.",
  "名称": "Name",
  "CI 通知": "CI notification",
  "允许 actor": "Allowed actor",
  "显式触发模式": "Explicit trigger pattern",
  "回调 URL（可选）": "Callback URL (optional)",
  "回复风格": "Reply style",
  "structured（webhook JSON）": "structured (webhook JSON)",
  "full（Web Markdown）": "full (Web Markdown)",
  "生成签名 secret": "Generate signing secret",
  "创建来源": "Create source",
  "载入来源…": "Loading sources…",
  "来源加载失败": "Failed to load sources",
  "还没有 webhook 来源": "No webhook sources yet",
  "填上面的表单创建第一个来源。": "Fill in the form above to create your first source.",
  "回调 {url}": "Callback {url}",
  "下次 {time}": "Next {time}",
  "发测试事件": "Send test event",
  "测试回调": "Test callback",
  "来源已暂停": "Source paused",
  "来源已恢复": "Source resumed",
  "暂停": "Pause",
  "恢复": "Resume",
  "定时任务": "Scheduled jobs",
  "cron/interval/once 走同一个 intake 管线；时区显式。":
    "cron/interval/once share one intake pipeline; timezone is explicit.",
  "每日巡检": "Daily checks",
  "时区": "Timezone",
  "触发文本": "Trigger text",
  "创建定时任务": "Create scheduled job",
  "载入定时任务…": "Loading scheduled jobs…",
  "定时任务加载失败": "Failed to load scheduled jobs",
  "还没有定时任务": "No scheduled jobs yet",
  "用 cron/interval/once 创建第一个。": "Create your first one with cron/interval/once.",
  "定时任务已暂停": "Scheduled job paused",
  "定时任务已启用": "Scheduled job enabled",
  "共享 Webhook 来源": "Share webhook source",
  "共享定时任务": "Share scheduled job",
  "仅创建者可设置访问范围；共享后其他成员只读查看，不能修改、启停或删除。":
    "Only the creator can set access scope; shared members can view read-only and cannot edit, toggle or delete.",
  "将删除「{name}」及其配置，历史工单与审计保留。":
    "Deletes “{name}” and its configuration; historical tickets and audit records are kept.",
  "此操作不可撤销。": "This action cannot be undone.",
  "/polyopus 定时任务": "/polyopus scheduled task",

  // Extensions page
  "先在专家页创建一个专家": "Create an expert on the Experts page first",
  "载入专家工具…": "Loading expert tools…",
  "启用 {toolKey}": "Enable {toolKey}",
  "已保存专家工具设置": "Expert tool settings saved",
  "保存专家设置": "Save expert settings",
  "扩展视图": "Extension views",
  "插件": "Plugins",
  "专家工具": "Expert tools",
  "工具注册表": "Tool registry",
  "载入工具…": "Loading tools…",
  "工具加载失败": "Failed to load tools",
  "暂无工具": "No tools yet",
  "说明": "Description",
  "风险": "Risk",
  "来源": "Source",
  "全局启用": "Enabled globally",
  "全局启用 {toolKey}": "Enable {toolKey} globally",
  "{toolKey} 全局启用": "{toolKey} enabled globally",
  "{toolKey} 全局停用": "{toolKey} disabled globally",
  "专家工具设置": "Expert tool settings",
  "只缩小可用集合，不扩大策略": "Only narrows the available set; never widens policy",
};

export function connectivityText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US" ? (CONNECTIVITY_EN[source] ?? source) : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function useConnectivityT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      connectivityText(source, params, locale),
    [locale],
  );
}
