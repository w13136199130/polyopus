# 29 · API 与错误码总表

> 目的：把 `contracts/spec/api.py` 从"工单/Attention 两个域"扩展到全产品，形成可生成的 API 契约与稳定错误码。
> 参考 Octop：
> - `ErrorCode(StrEnum)` + `OctopError` 统一异常，5xx 记日志、4xx 本地化；
> - 每个域一个 router，Pydantic body，权限 dependency；
> - 稳定错误码 + `traceId`，前端按 code 分支，不解析 message；
> - 批量操作返回逐项结果，不用一个 500 掩盖部分失败。
>
> 我们额外强化：幂等键、版本冲突（409）、游标分页、SSE 断线恢复、租户隔离。

---

## 1. 基本约定

### 1.1 Base URL

- 当前：`/api`
- 破坏性升级：`/api/v2`
- 非破坏性字段只增不删；删除字段先标 `deprecated` 至少一个 minor。
- 前端通过 `generated/ts/src/api.gen.ts` 使用，不手写 URL。

### 1.2 认证

| 项 | 约定 |
|---|---|
| 登录态 | HttpOnly Cookie `poly_session` 或 `Authorization: Bearer <token>` |
| query token | **禁止**；`?access_token=` 返回 `TOKEN_IN_QUERY` |
| 刷新 | 浏览器 `POST /auth/refresh` 只依赖 HttpOnly Cookie 并旋转 refresh token；CLI/API 用 `/auth/token` + `/auth/token/refresh` 取 JSON token |
| CSRF | Cookie 模式必须带 `X-CSRF-Token` |
| 租户 | `X-Tenant-Id`；缺省用当前用户 default tenant |
| 请求追踪 | 服务端生成 `traceId`，响应头 `X-Trace-Id` |
| 客户端版本 | `X-Client-Version`（可选，用于兼容提示） |

### 1.3 响应包络

成功：直接返回资源或列表，不额外包 `data`。

```json
{ "items": [], "nextCursor": "..." }
```

失败：统一错误信封。

```json
{
  "error": {
    "code": "TURN_ACTIVE",
    "message": "当前会话正在生成，请先停止",
    "details": { "turnId": "tn_01..." },
    "traceId": "tr_01..."
  }
}
```

规则：

- `code` 稳定、英文、UPPER_SNAKE；前端只按 code 分支。
- `message` 可本地化，仅用于展示/日志，不用于判断。
- `details` 是结构化补充，不包含密钥。
- `traceId` 必须回传响应头，便于日志关联。

### 1.4 HTTP 状态映射

| HTTP | 语义 | 典型 code |
|---:|---|---|
| 200 | 成功 | — |
| 201 | 创建成功 | — |
| 202 | 已接受（异步） | `TURN_QUEUED` |
| 204 | 无内容 | — |
| 400 | 参数/格式错误 | `VALIDATION_FAILED` |
| 401 | 未认证/过期 | `AUTH_FAILED` / `TOKEN_EXPIRED` |
| 403 | 无权限 | `FORBIDDEN` / `MANDATE_SCOPE_VIOLATION` |
| 404 | 不存在或不可见 | `NOT_FOUND` / `*_NOT_FOUND` |
| 409 | 冲突/重复/版本 | `CONFLICT` / `VERSION_CONFLICT` / `*_TAKEN` |
| 413 | 负载过大 | `PAYLOAD_TOO_LARGE` |
| 415 | 类型不支持 | `UNSUPPORTED_MEDIA_TYPE` |
| 422 | 语义校验失败 | `VALIDATION_FAILED` |
| 429 | 限流 | `RATE_LIMITED` |
| 500 | 内部错误 | `INTERNAL_ERROR` |
| 503 | 依赖不可用 | `SERVICE_UNAVAILABLE` |

> 安全：资源存在但无权访问时统一 404 还是 403？
> - 管理端：403（明确权限）
> - 用户资源：404（不泄露存在性）
> - 由 `details.reason=hidden` 标记，不返回资源字段。

---

## 2. 错误码目录

### 2.1 通用

| code | HTTP | 说明 | 前端动作 |
|---|---:|---|---|
| `VALIDATION_FAILED` | 400/422 | 字段校验失败，details.fields | 字段级错误 |
| `NOT_FOUND` | 404 | 资源不存在 | 空态/返回列表 |
| `FORBIDDEN` | 403 | 无权限 | 403 页/请求访问 |
| `UNAUTHORIZED` | 401 | 未登录 | 跳登录 |
| `TOKEN_EXPIRED` | 401 | 登录过期 | 刷新或登录 |
| `CONFLICT` | 409 | 通用冲突 | 提示刷新 |
| `VERSION_CONFLICT` | 409 | 乐观锁冲突，details.currentVersion | 刷新/覆盖 |
| `IDEMPOTENCY_CONFLICT` | 409 | 保留错误码；通用幂等表/请求体哈希语义未落，当前无端点返回 | 提示重试 |
| `RATE_LIMITED` | 429 | 限流，Retry-After | 倒计时 |
| `QUEUE_FULL` | 429 | 队列准入已满（pending turn 超过租户/全局上限），带 Retry-After | 稍后重试 |
| `PAYLOAD_TOO_LARGE` | 413 | 请求体/上传超限 | 提示大小 |
| `UNSUPPORTED_MEDIA_TYPE` | 415 | 类型不支持 | 提示格式 |
| `SERVICE_UNAVAILABLE` | 503 | 依赖不可用 | 重试 |
| `INTERNAL_ERROR` | 500 | 未预期错误 | 重试/反馈 |

> **Retry-After 对齐（O-28）**：响应头由 `AppError.retry_after` 统一写入；实际落点为
> `LOGIN_LOCKED`（423）、`RATE_LIMITED`（429 全局限流）与 `QUEUE_FULL`（429 turn/团队准入）。
> 普通 `409 CONFLICT` / `VERSION_CONFLICT` 不设置 `Retry-After`。

### 2.2 认证 / 租户

| code | HTTP | 说明 |
|---|---:|---|
| `AUTH_FAILED` | 401 | 账号或密码错误（不区分账号是否存在） |
| `LOGIN_LOCKED` | 423 | 登录锁定（5 次失败/15 分钟；带 `Retry-After` 秒数） |
| `USER_DISABLED` | 403 | 用户已禁用 |
| `SETUP_REQUIRED` | 409 | 尚未初始化 |
| `SETUP_ALREADY_DONE` | 409 | 已初始化 |
| `MFA_REQUIRED` | 401 | 需要二次验证 |
| `MFA_INVALID` | 401 | 验证码错误 |
| `EMAIL_INVALID` | 400 | 邮箱格式错误 |
| `USERNAME_TAKEN` | 409 | 用户名占用 |
| `EMAIL_TAKEN` | 409 | 邮箱占用 |
| `TENANT_NOT_FOUND` | 404 | 租户不存在 |
| `TENANT_MISMATCH` | 403 | 资源不属于当前租户 |
| `MEMBERSHIP_REQUIRED` | 403 | 不是租户成员 |
| `INVITE_INVALID` | 400 | 邀请无效 |
| `INVITE_EXPIRED` | 410 | 邀请过期 |
| `INVITE_USED` | 409 | 邀请已使用 |
| `SSO_NOT_ALLOWED` | 403 | 邮箱域/组不在 allowlist，不建号 |
| `SSO_PROVIDER_DISABLED` | 403 | provider 已停用 |
| `TOKEN_IN_QUERY` | 400 | 禁止用 query 传 access token |
| `REAUTH_REQUIRED` | 401 | 敏感操作需要 step-up |

### 2.3 对话 / Turn

| code | HTTP | 说明 |
|---|---:|---|
| `THREAD_NOT_FOUND` | 404 | 会话不存在/不可见 |
| `THREAD_TURN_ACTIVE` | 409 | 已有进行中 Turn |
| `TURN_NOT_FOUND` | 404 | Turn 不存在 |
| `TURN_NOT_CANCELLABLE` | 409 | 已结束/不可停止 |
| `TURN_BUDGET_EXCEEDED` | 402/409 | Token/成本/时长超限 |
| `MESSAGE_NOT_FOUND` | 404 | 消息不存在 |
| `MESSAGE_NOT_EDITABLE` | 409 | 非用户消息/已锁定 |
| `STEER_NOT_FOUND` | 404 | 插话已消费/撤回 |
| `STEER_REJECTED` | 409 | 当前阶段不可插入 |
| `ATTACHMENT_TOO_LARGE` | 413 | 附件超限 |
| `ATTACHMENT_UNSUPPORTED_TYPE` | 415 | 附件类型不支持 |
| `CONTEXT_OVERFLOW` | 409 | 上下文超限，需压缩 |
| `MODEL_NOT_AVAILABLE` | 503 | 模型不可用 |
| `MODEL_NOT_CONFIGURED` | 503 | 尚未配置可用模型（AI 润色等） |
| `POLISH_STRUCTURE_CHANGED` | 409 | AI 润色改动了 Markdown 结构，拒绝写入 |
| `MODEL_RATE_LIMITED` | 429 | 上游限流 |

### 2.4 审批 / Attention

| code | HTTP | 说明 |
|---|---:|---|
| `ATTENTION_NOT_FOUND` | 404 | 待决项不存在 |
| `ATTENTION_ALREADY_RESOLVED` | 409 | 已被处理 |
| `ATTENTION_EXPIRED` | 410 | 已过期 |
| `ATTENTION_FORBIDDEN` | 403 | 无权处理 |
| `DECISION_INVALID` | 400 | decision 不合法 |

### 2.5 任务 / Intake

| code | HTTP | 说明 |
|---|---:|---|
| `TICKET_NOT_FOUND` | 404 | 任务不存在 |
| `TICKET_ENDED` | 409 | 已结束 |
| `ASSIGNMENT_NOT_RUNNING` | 409 | 没有运行中的 Assignment |
| `ASSIGNMENT_LEASE_LOST` | 409 | 租约失效 |
| `BUDGET_EXCEEDED` | 402/409 | 预算超限 |
| `MERGE_SELF` | 400 | 不能合并到自己 |
| `MERGE_CONFLICT` | 409 | 合并目标状态不允许 |
| `MANDATE_SCOPE_VIOLATION` | 403 | 超出 Mandate |
| `SOURCE_NOT_FOUND` | 404 | Source 不存在 |
| `SOURCE_PAUSED` | 409 | Source 已暂停 |
| `TRIGGER_DUPLICATE` | 409 | 重复 Trigger（幂等返回已有 Ticket） |
| `GATE_FILTERED` | 200 | 被 Gate 过滤（记录 disposition，不报错） |
| `ASSESSMENT_UNAVAILABLE` | 503 | Assessment 暂不可用，已重排 |

### 2.6 专家 / 能力

| code | HTTP | 说明 |
|---|---:|---|
| `AGENT_NOT_FOUND` | 404 | 专家不存在 |
| `AGENT_NAME_TAKEN` | 409 | 名称占用 |
| `AGENT_ID_INVALID` | 400 | ID 格式非法 |
| `AGENT_ID_TAKEN` | 409 | ID 占用 |
| `AGENT_BUSY` | 409 | 运行中不可改 |
| `AGENT_NOT_RUNNING` | 409 | 未运行，无法停止 |
| `AGENT_VERSION_LOCKED` | 409 | 版本已发布不可改 |
| `EXPERT_TEMPLATE_NOT_FOUND` | 404 | 模板不存在 |
| `TOOL_NOT_ALLOWED` | 403 | 工具不在 Mandate |
| `TOOL_APPROVAL_REQUIRED` | 409 | 需要审批 |
| `TOOL_RATE_LIMITED` | 429 | 工具触发每分钟限速（`tool.failed` 事件 retryable=true，可按提示重试） |
| `TOOL_COST_CAP` | 402 | 单次或当日工具成本超过策略/上限配置 |

### 2.7 连接器 / 扩展

| code | HTTP | 说明 |
|---|---:|---|
| `CONNECTOR_NOT_FOUND` | 404 | 实例不存在 |
| `CONNECTOR_NAME_TAKEN` | 409 | 名称占用 |
| `CONNECTOR_INVALID_CREDENTIALS` | 400 | 凭证无效 |
| `CONNECTOR_OAUTH_HTTPS_REQUIRED` | 400 | OAuth 必须 HTTPS |
| `CONNECTOR_OAUTH_STATE_INVALID` | 400 | state 无效/过期 |
| `CONNECTOR_OAUTH_DENIED` | 403 | 用户拒绝授权 |
| `CONNECTOR_NOT_BOUND` | 409 | 未绑定 |
| `CONNECTOR_ALREADY_BOUND` | 409 | 已绑定 |
| `CONNECTOR_MCP_URL_INVALID` | 400 | MCP URL 非法 |
| `CONNECTOR_MCP_LOAD_FAILED` | 502 | MCP 加载失败 |
| `CONNECTOR_NETWORK_BLOCKED` | 400 | Webhook/连接器目标为回环/私网/保留地址且未显式允许 |
| `CONNECTOR_EXECUTION_FAILED` | 502 | Webhook/连接器远端执行失败或超时；探测失败不能启用时 details.reason=probe_failed |
| `CONNECTOR_REFERENCED` | 409 | 被专家引用，不能删 |
| `OPENAPI_SPEC_INVALID` | 400 | OpenAPI/Swagger 文档无法解析、版本不支持、缺少 paths/baseUrl 或无可用操作 |
| `OPENAPI_IMPORT_FAILED` | 502 | 拉取 OpenAPI 文档失败、超限或远端返回错误 |
| `PLUGIN_INVALID_ARCHIVE` | 400 | 插件包/manifest 损坏或缺少 runtime |
| `PLUGIN_ALREADY_EXISTS` | 409 | 已安装 |
| `PLUGIN_INSTALL_FAILED` | 500 | 安装失败 |
| `PLUGIN_RUNTIME_UNAVAILABLE` | 503 | 插件运行时未就绪 |
| `PLUGIN_CALL_FAILED` | 502 | 插件工具调用失败 |
| `PLUGIN_SIGNATURE_INVALID` | 403 | 签名校验失败 |
| `PLUGIN_REVOKED` | 403 | 插件/版本已被撤销 |
| `PLUGIN_DEPENDENCY_MISSING` | 409 | 插件依赖缺失或版本不满足 |
| `SKILL_ALREADY_EXISTS` | 409 | 技能已存在 |
| `SKILL_IMPORT_FAILED` | 400 | 技能导入失败 |
| `SKILL_DISABLED` | 403 | 技能已禁用，不可读取或使用 |
| `SKILL_DEPENDENCY_MISSING` | 409 | 技能依赖缺失、被禁用或未随专家装配，details 带 missingDependencies/issues |
| `SKILL_PACKAGE_NOT_FOUND` | 404 | 技能包不存在 |
| `SKILL_PACKAGE_LOCKED` | 409 | 被引用不可删 |
| `SKILL_HUB_UPSTREAM_FAILED` | 502 | SkillHub 上游请求失败 |
| `SKILL_HUB_TIMEOUT` | 504 | SkillHub 请求超时 |
| `SKILL_HUB_PACKAGE_INVALID` | 502 | SkillHub 技能包无效 |
| `EXPERT_MARKET_FAILED` | 502 | 专家市场请求或专家包无效 |
| `EXPERT_MARKET_TIMEOUT` | 504 | 专家市场请求超时 |

### 2.8 知识库

| code | HTTP | 说明 |
|---|---:|---|
| `KB_NOT_FOUND` | 404 | 知识库不存在 |
| `KB_FORBIDDEN` | 403 | 无权限 |
| `KB_NAME_TAKEN` | 409 | 名称占用 |
| `KB_NAME_INVALID` | 400 | 名称非法 |
| `KB_PREREQUISITES_FAILED` | 503 | 向量/OCR 依赖不可用 |
| `KB_NOT_READY` | 409 | embedding 后端/凭证/维度未就绪（返回缺什么），开启与建库前校验 |
| `KB_DOC_LIMIT` | 409 | 文档数超限 |
| `KB_DOC_TOO_LARGE` | 413 | 单文件超限 |
| `KB_UNSUPPORTED_TYPE` | 415 | 类型不支持 |
| `KB_DOC_PARSE_FAILED` | 500 | 解析失败；内存超限时 `details.errorCode=RESOURCE` 且文档行标 `failed(RESOURCE)` |
| `KB_REINDEX_IN_PROGRESS` | 409 | 正在重建 |
| `KB_SEARCH_FAILED` | 503 | 检索失败 |

### 2.9 用量 / 管理 / 运维

| code | HTTP | 说明 |
|---|---:|---|
| `QUOTA_EXCEEDED` | 402 | 配额超限 |
| `EXPERT_ACCESS_DENIED` | 403 | 无权调用该专家（用户×专家额度为 0） |
| `TOKEN_QUOTA_EXCEEDED` | 402 | Token 配额超限 |
| `PROVIDER_NAME_TAKEN` | 409 | 提供商名占用 |
| `PROVIDER_INVALID` | 400 | 配置无效 |
| `PROVIDER_REFERENCED` | 409 | 被模型引用 |
| `STORAGE_BACKEND_NAME_TAKEN` | 409 | 存储名占用 |
| `STORAGE_BACKEND_REFERENCED` | 409 | 被专家引用 |
| `STORAGE_BACKEND_UNAVAILABLE` | 503 | 存储后端不可用 |
| `STORAGE_PROBE_FAILED` | 502 | 探测失败 |
| `STORAGE_IO_FAILED` | 502 | 存储读写失败 |
| `USER_ROLE_IN_USE` | 409 | 角色被使用 |
| `USER_ROLE_ID_TAKEN` | 409 | 角色 ID 占用 |
| `ENV_INVALID` | 400 | 环境变量格式错误 |
| `ENV_KEY_TAKEN` | 409 | 变量重复 |
| `BACKUP_IN_PROGRESS` | 409 | 备份进行中 |
| `BACKUP_SCHEMA_INCOMPATIBLE` | 409 | 备份版本不兼容 |
| `TLS_DOMAIN_MISMATCH` | 400 | 证书域名不匹配 |
| `UPDATE_TARGET_NOT_NEWER` | 409 | 目标版本不更新 |
| `AUDIT_READONLY` | 403 | 审计日志不可改 |

### 2.10 记忆 / 通知

| 错误码 | HTTP | 说明 |
|---|---|---|
| `MEMORY_NOT_FOUND` | 404 | 记忆不存在 |
| `MEMORY_CONFLICT` | 409 | 与现有记忆冲突，需复核 |
| `MEMORY_WRITE_PAUSED` | 409 | 用户暂停了记忆写入 |
| `MEMORY_EXPORT_FAILED` | 500 | 导出失败 |
| `NOTIFICATION_NOT_FOUND` | 404 | 通知不存在 |
| `NOTIFICATION_ALREADY_READ` | 200/幂等 | 已读重复操作，返回当前状态 |

### 2.11 渠道 / 控制面

| 错误码 | HTTP | 说明 |
|---|---|---|
| `CHANNEL_AUTH_FAILED` | 401 | 渠道凭证无效 |
| `CHANNEL_PROBE_FAILED` | 502 | 探测失败（上游不可达） |
| `CHANNEL_DUPLICATE` | 409 | 渠道名/外部键重复 |
| `CONTROL_SESSION_NOT_FOUND` | 404 | 会话不存在 |
| `CONTROL_TERMINAL_DISABLED` | 403 | 终端未启用 |
| `CONTROL_SESSION_UNAVAILABLE` | 409 | 会话已关闭/不可接管 |

### 2.12 团队 / 云主机

| 错误码 | HTTP | 说明 |
|---|---|---|
| `TEAM_MEMBER_BUSY` | 409 | 成员有在途派工，不能移除 |
| `DELEGATION_CONFLICT` | 409 | dedupe_key 冲突 |
| `CLOUD_NOT_AUTHORIZED` | 401 | 未授权云账号 |
| `CLOUD_CREDENTIAL_EXPIRED` | 401 | 云凭证过期 |
| `CLOUD_PROVIDER_UNSUPPORTED` | 400 | 不支持的云厂商 |
| `CLOUD_ACTION_FAILED` | 502 | 云侧操作失败 |

---

## 3. 端点目录

> 仅列 v1 必需端点。`{id}` 为 ULID；列表默认 `limit=30`，最大 100。

### 3.1 Auth / Tenant / User

| Method | Path | 说明 | 权限 |
|---|---|---|---|
| POST | `/auth/login` | 浏览器密码登录（只写 HttpOnly Cookie，不返回 token） | public |
| POST | `/auth/token` | CLI/API 密码登录，返回 access/refresh token | public |
| POST | `/auth/token/refresh` | CLI/API 刷新 token（JSON 请求体） | refresh token |
| POST | `/auth/refresh` | 浏览器刷新 Cookie（响应不含 token） | refresh Cookie + CSRF |
| POST | `/auth/logout` | 退出 | session |
| GET | `/auth/me` | 当前用户/租户/权限 | session |
| GET/PUT | `/auth/me/personality` | 读取 / 保存或清除 MBTI 偏好 | session |
| POST | `/setup` | 初始化首个管理员 | public（仅空库） |
| POST | `/auth/mfa/totp/enroll` | 开始 TOTP 绑定 | session |
| POST | `/auth/mfa/totp/verify` | 校验并启用 | session |
| DELETE | `/auth/mfa/{method}` | 关闭 TOTP/WebAuthn | session |
| GET | `/auth/mfa/webauthn/challenge` | WebAuthn 注册挑战 | session |
| POST | `/auth/mfa/webauthn/register` | 完成 WebAuthn 注册 | session |
| GET | `/auth/providers` | 可用 SSO provider | public |
| POST | `/auth/sso/start` | 发起 SSO 跳转 | public |
| POST | `/auth/sso/callback` | 换 token | public |
| POST | `/auth/ldap/login` | LDAP/AD 登录 | public |
| POST | `/auth/reauth` | 敏感操作 step-up（5 分钟） | session |
| GET | `/me/api-keys` | 我的 API Key | session |
| POST | `/me/api-keys` | 创建（密钥仅显示一次） | session |
| DELETE | `/me/api-keys/{keyId}` | 撤销 | session |
| GET | `/me/sessions` | 登录设备列表 | session |
| DELETE | `/me/sessions/{sessionId}` | 下线设备 | session |
| POST | `/me/export` | 导出我的数据（异步任务） | session |
| GET | `/me/export/{jobId}` | 导出进度/下载链接 | session |
| GET | `/me/tenants` | 我的租户 | session |
| GET | `/users` | 用户列表 | `user:read` |
| POST | `/users` | 创建用户 | `user:write` |
| PATCH | `/users/{userId}` | 修改角色/状态/昵称/邮箱/头像/权限快照/专家数上限/默认专家 | `user:write` |
| DELETE | `/users/{userId}` | 删除（不可删自己） | `user:write` |
| POST | `/users/{userId}/reset-password` | 重置并返回临时密码 | `user:write` |
| POST | `/users/{userId}/unlock-login` | 解除登录失败锁定 | `user:write` |
| POST | `/users/batch` | 批量启停/删除，返回 `{ok, failed[]}` 逐项结果 | `user:write` |
| POST | `/users/import` | CSV 导入（`csvBase64` + `dryRun`）；返回逐行结果，真实导入为每个新用户生成一次性临时密码 | `user:write` |
| GET | `/invites` | 邀请列表，`status` | `user:invite` |
| POST | `/invites` | 创建邀请（邮箱/角色/有效期） | `user:invite` |
| POST | `/invites/accept` | 接受邀请（public） | public |
| GET | `/invites/{token}` | 邀请预览（public） | public |
| DELETE | `/invites/{inviteId}` | 撤销邀请 | `user:invite` |
| GET | `/roles` | 角色列表 | `role:read` |
| POST | `/roles` | 创建角色 | `role:write` |
| GET | `/roles/{roleId}` | 角色详情/权限矩阵 | `role:read` |
| PATCH | `/roles/{roleId}` | 修改权限 | `role:write` |
| DELETE | `/roles/{roleId}` | 删除自定义角色 | `role:write` |
| GET | `/groups` | 分组列表（含 memberIds） | `user:read` |
| GET | `/groups/options` | 共享选择器用分组下拉 | `settings:read` |
| POST | `/groups` | 创建分组并设置成员 | `user:write` |
| GET | `/groups/{groupId}` | 分组详情 | `user:read` |
| PATCH | `/groups/{groupId}` | 修改名称/描述/成员 | `user:write` |
| DELETE | `/groups/{groupId}` | 删除分组 | `user:write` |
| GET | `/groups/{groupId}/members` | 分组成员用户信息 | `user:read` |
| POST | `/groups/{groupId}/members` | 替换成员集合 | `user:write` |
| GET | `/admin/source-actors` | 外部身份映射列表（`q/sourceKind/status/limit/offset`） | `user:read` |
| POST | `/admin/source-actors` | 新建外部身份映射（`sourceKind/externalId/displayName/kind/linkedUserId/status`） | `user:write` |
| PATCH | `/admin/source-actors/{actorId}` | 修改显示名/关联用户/类型/状态/metadata | `user:write` |
| DELETE | `/admin/source-actors/{actorId}` | 软删除映射（`status=deleted`，历史引用保留） | `user:write` |

### 3.2 对话 / 事件

| Method | Path | 说明 |
|---|---|---|
| GET | `/threads` | 会话列表，`q/sort/cursor`；含真实来源 `source/sourceLabel`（网页/渠道/任务/分支） |
| POST | `/threads` | 新建会话 |
| GET | `/threads/{id}` | 会话详情 |
| PATCH | `/threads/{id}` | 重命名/置顶/归档（`status=active\|archived`） |
| POST | `/threads/bulk` | 批量会话管理：`{action: archive\|unarchive\|delete, threadIds: [...]}`，逐项返回 `affected/failed` |
| DELETE | `/threads/{id}?compact=` | 删除；默认软删保留审计，`compact=true` 立即清理内容并 VACUUM |
| POST | `/threads/{id}/read` | 清除未读（幂等） |
| POST | `/threads/{id}/upgrade-agent-version` | D-12：显式把会话升级到专家最新已发布版本；旧 Turn 保持各自 `agent_version_id` 快照，新 Turn 使用新版本；无已发布版本返回 409 `CONFLICT`（`agent_not_published`），重复升级幂等；需会话 owner + `chat:write` |
| GET | `/threads/{id}/messages` | 历史消息，`before/after/limit` |
| POST | `/threads/{id}/turns` | 发送消息，幂等键 |
| GET | `/threads/{id}/events` | SSE，`after_seq`/Last-Event-ID |
| GET | `/threads/{id}/capabilities` | 导出会话解析出的能力清单与 `capabilitiesHash`（重放/审计） |
| GET | `/threads/{threadId}/export` | 对话导出（`format=markdown\|json`，附件下载，`Cache-Control: no-store`；工具参数/输出经租户密钥脱敏，写 `thread.export` 审计） |
| GET | `/turns/{turnId}/runs` | 执行尝试列表（从旧到新，`cursor/limit`） |
| GET | `/runs/{runId}/steps` | Run 的步骤（含 `toolCallId/toolKey/error/retryable`） |
| POST | `/runs/{runId}/steps/{stepId}/retry` | 单步重试：仅最新 Turn 的最新 Run 中失败且可重试的步骤；以新尝试重新排队，审批门禁仍生效，保留失败 Run 历史 |
| GET | `/threads/{threadId}/trace` | 会话轨迹回放 |
| GET | `/slash/commands` | Slash 命令注册表（`locale` 查询或 `Accept-Language`，返回 `locale + items[name/usage/title/description/action/mode]`，需 `chat:read`） |
| POST | `/text-assist` | 输入增强（`action=polish\|shorten\|expand\|formal\|casual`，`text` 1..20000；经模型网关改写返回 `{text, action}`；未配置模型 503 `MODEL_NOT_CONFIGURED`；需 `chat:write`） |
| POST | `/threads/{threadId}/turns/{turnId}/stop` | 停止 |
| GET | `/turns/{id}/steer` | 插话队列列表（`status` 过滤） |
| POST | `/turns/{id}/steer` | 插话（持久化 `steer_queue`，`kind=text|image|file`） |
| DELETE | `/turns/{id}/steer/{steerId}` | 撤回插话（仅 `queued` 可撤回） |
| POST | `/threads/{threadId}/turns/{turnId}/edit` | 编辑并重发该 Turn |
| POST | `/threads/{threadId}/turns/{turnId}/regenerate` | 重新生成（requeue） |
| POST | `/attachments` | 上传（multipart 或 JSON base64；CAS + artifacts，大小/类型校验） |
| GET | `/attachments/{id}` | 下载（权限校验；`?meta=true` 返回元数据） |

### 3.3 Ticket / Attention / Intake

| Method | Path | 说明 |
|---|---|---|
| GET | `/tickets` | 列表，bucket/source/executor/q/sort/cursor |
| GET | `/tickets/counts` | 各 bucket 计数 |
| GET | `/tickets/{id}` | 详情 |
| POST | `/tickets/{id}/stop` | 停止 |
| POST | `/tickets/{id}/messages` | 人工消息：暂停票恢复 / ended 只记录（V05-11） |
| POST | `/tickets/{id}/reassign` | 改派（重新派工）；可选 body `{executor: builtin\|codex\|claude_code\|dsh, note?}` 指定下一执行器（默认沿用当前/hint） |
| POST | `/tickets/{id}/budget` | 调预算 |
| POST | `/tickets/{id}/merge` | 合并 |
| GET | `/tickets/{id}/reports` | 报告 |
| GET | `/tickets/{id}/timeline` | 时间线（仅持久化 trigger/timeline/event 记录，无 synthetic Gate/Eval 假事件） |
| GET | `/attentions` | 待决列表（`includeSnoozed` 可选）；`includeResolved=1` 返回待决 + 已处理历史（含 `resolvedAt`、`decision`、`threadId`），`limit` 默认 100、最大 300 |
| POST | `/attentions/{id}/read` | 单条已读 |
| POST | `/attentions/read-all` | 全部已读 |
| POST | `/attentions/{id}/snooze` | 稍后提醒，`{until}` |
| POST | `/attentions/{id}/answer` | 回答/批准/拒绝/提问回答 |
| POST | `/attentions/answer-batch` | 批量批准/拒绝（仅同类 action；V05-16） |
| GET | `/sources` | 来源列表 |
| POST | `/sources` | 新建来源 |
| POST | `/sources/{id}/pause` | 暂停 |
| POST | `/sources/{id}/resume` | 恢复（V05-20） |
| DELETE | `/sources/{id}` | 删除来源（含定时任务；V05-20） |
| POST | `/sources/{id}/test-reply` | 测试回调（同步单次，HMAC 同正式回复；V05-08） |
| GET | `/outbox` | 出站发送状态 status=pending/sent/failed/topic/limit（V05-08） |
| GET | `/triggers` | 触发记录调试列表，`sourceId/status/cursor/limit` |
| POST | `/cron-jobs` | 定时任务 |

### 3.4 专家 / 版本 / 工作区

| Method | Path | 说明 |
|---|---|---|
| GET | `/agents` | 列表（含模板与能力档） |
| POST | `/agents` | 创建 |
| POST | `/agents/import-bundle` | 从单专家 bundle 导入并发布 |
| POST | `/agents/import` | 导入 `.poly` 专家包（同 bundle 信封，`{bundle,name?}`；要求 HMAC-SHA256 签名有效，篡改/缺签名 400 `VALIDATION_FAILED`），缺失依赖返回 `details.missing`，写 `agent.import` 审计 |
| GET | `/agents/{id}/export` | 下载 `.poly` 专家包（`application/vnd.polyopus.expert+json` 附件，含 `dependencies` 清单与 `signature{alg,keyId,keyVersion,value}`，`Cache-Control: no-store`，写 `agent.export` 审计；`versionId` 可选） |
| GET | `/agents/{id}/budget` | 专家级预算与实时用量（复用 `quota_limits` `scope=agent`）：`{agentId, limits:[{metric,window,limit,used,remaining,violated}]}`，`limit=0` 表示不限 |
| PUT | `/agents/{id}/budget` | 替换专家级预算（`{limits:[{metric:tokens\|cost\|requests, window:day\|month\|absolute, limit}]}`；空列表清除；写 `agent.budget.update` 审计；需专家 owner + `agent:write`） |
| POST | `/agents/from-template` | 从模板创建草稿专家：`{templateId,name?,description?,model?,storageBackendId?}`；复制模板提示词/描述/模型；模板不存在 404 `EXPERT_TEMPLATE_NOT_FOUND` |
| GET | `/experts/templates` | 专家模板库（持久化 `expert_templates`，支持 `q`/`tag` 过滤；含 `quickPrompts/requiredTools/version/source`） |
| GET | `/experts/templates/{id}/export` | 导出单个模板 JSON 信封（`format=polyopus.expert-template`，`version/template`） |
| POST | `/experts/templates/import` | 导入模板信封/JSON（`{template,templateId?,name?,overwrite?}`，写 `source=import`；内置模板 id 不可覆盖 409 `CONFLICT`） |
| GET | `/agents/{id}/bundle` | 导出单专家 bundle（不含密钥/通道/记忆） |
| GET | `/agents/{id}` | 详情 |
| PATCH | `/agents/{id}` | 更新草稿 |
| DELETE | `/agents/{id}` | 删除 |
| GET | `/agents/{id}/files` | 配置文件列表 |
| GET/PUT/DELETE | `/agents/{id}/files/{name}` | 配置文件读写删 |
| POST | `/agents/{id}/files/{name}/rename` | 配置文件重命名（`{to}`） |
| GET/PUT | `/agents/{id}/skills` | 专家装配的技能列表 / 覆盖装配（`{skillIds}` 或 `{items:[{skillId,enabled}]}`；启用状态按专家；启用项校验技能/工具依赖） |
| GET | `/skills` | 全租户技能目录（跨包） |
| GET | `/skills/{skill_id}` | 技能详情（技能包或内置技能，含 SKILL.md 内容、version/dependencies/allowedTools/whenToUse 与 dependencyStatus） |
| PUT | `/skills/{skill_id}/enabled` | 启用/停用技能（内置或技能包，租户级设置；启用前校验依赖，缺失返回 `SKILL_DEPENDENCY_MISSING`） |
| GET | `/skills/{skill_id}/usage` | 技能使用记录（最近使用轮次/线程/运行 ID/命中原因；`limit` 可选） |
| GET | `/skill-market` | 技能市场搜索/榜单（默认 SkillHub；`category`/`q` 可选；`local` 模式为显式离线） |
| POST | `/skill-market/{entry_id}/install` | 安装 SkillHub `hub:<slug>` 或本地条目；`name` 覆盖展示名，`agent_id` 安装并装配到指定专家 |
| GET | `/expert-market` | 专家包目录（Octop 兼容 `/api/market/experts`；`q`/`scene` 可选） |
| POST | `/expert-market/{slug}/import` | 导入专家包为技能包（技能逐个从 SkillHub 下载） |
| POST | `/expert-market/{slug}/install` | 安装专家包：创建专家、装配技能并发布 |
| DELETE | `/expert-market/installations/{agent_id}` | 卸载专家包：删除专家及其市场技能包 |
| GET/POST | `/skill-packs` | 技能包列表 / 创建 |
| POST | `/skill-packs/import` | 导入技能包 ZIP（base64；重新生成 packId） |
| GET | `/skill-packs/{pack_id}/export` | 导出技能包 ZIP（二进制流，不在 JSON 契约） |
| GET/PATCH/DELETE | `/skill-packs/{pack_id}` | 技能包读取 / 更新 / 删除 |
| GET/POST | `/skill-packs/{pack_id}/skills` | 包内技能列表 / 创建 |
| GET/PUT/DELETE | `/skill-packs/{pack_id}/skills/{skill_id}` | 包内技能读取 / 更新 / 删除 |
| POST | `/skill-packs/{pack_id}/skills/polish` | 使用已配置模型润色技能文本（未配置模型返回错误） |
| GET/POST | `/agents/{id}/subagents` | 专家子智能体列表 / 新建（slug、名称、描述、Emoji、配色、指令） |
| PATCH/DELETE | `/agents/{id}/subagents/{subagent_id}` | 编辑 / 删除子智能体定义 |
| POST | `/agents/{id}/subagents/install` | 从内置目录安装到该专家（`catalogId`，重复安装幂等） |
| GET | `/agents/{id}/subagents/upgrades` | 目录子智能体可升级列表（本地改动/上游更新） |
| POST | `/agents/{id}/subagents/{subagent_id}/upgrade` | 显式升级到当前目录版本 |
| GET | `/subagent-catalog?q=&category=` | 子智能体目录：22 类、70 条（Octop MIT 精选 49 + 自建 21），分类计数 + 搜索 |
| GET/PUT | `/agents/{id}/channels` | 专家通道绑定（一个通道只路由到一个专家） |
| GET | `/workspace/docs?scope=` | 只读语义文档投影：AGENTS（专家配置）/ USER（账号）/ MEMORY（active 记忆）/ BOOTSTRAP、PROACTIVE（未接入空态） |
| GET | `/workspace/tree?scope=` | 作用域目录树；`user` 或 `agent:<id>` |
| GET | `/workspace/file?scope=&path=` | 文本文件预览（二进制/过大拒绝） |
| PUT | `/workspace/file` | 保存作用域内文本文件（`scope`/`path`/`content`） |
| POST | `/workspace/folder` | 新建目录（`scope`/`path`） |
| POST | `/workspace/rename` | 重命名/移动（`scope`/`fromPath`/`toPath`） |
| DELETE | `/workspace/file?scope=&path=` | 删除文件或目录（受管根目录禁止） |
| POST | `/workspace/uploads` | 上传（base64，≤10MB；`targetDir` 默认 `uploads/`，可传当前目录） |
| GET | `/workspace/download?scope=&path=&inline=` | 作用域内原文件下载；`inline=1` 供图片/PDF/音视频内嵌预览（二进制流，不在 JSON 契约） |
| DELETE | `/workspace/uploads?scope=&path=` | 删除作用域内的上传文件 |
| POST | `/workspace/tidy-root?scope=` | 作用域根文件整理到 `outputs/`，同步 artifact ref |
| POST | `/agents/{id}/publish` | 发布版本 |
| GET | `/agents/{id}/versions` | 版本列表 |
| GET | `/agents/{id}/versions/{version}` | 版本快照 |
| POST | `/agents/{id}/rollback` | 回滚到草稿 |
| POST | `/agents/{id}/test` | 试运行 |
| GET | `/agents/{id}/effective` | 解析当前专家的有效能力（可选 `threadId` / `versionId`） |
| GET | `/agents/{id}/explain` | 解释某一能力为什么可用/不可用（`capability`，可选 `item` / `threadId`） |
| GET | `/agents/{id}/publish-diff` | 草稿能力清单与当前发布快照的差异（老版本无快照时标记 `source=live`） |
| POST | `/agents/{id}/config/copy` | 从另一专家复制模块配置（技能/子智能体/工具/插件/MBTI/通道/记忆设置） |
| POST | `/agents/{id}/config/reset` | 重置单个模块为默认（`module`） |

### 3.5 连接器 / 扩展

| Method | Path | 说明 |
|---|---|---|
| GET | `/connectors/catalog` | 目录，`q/category`；返回能力 `mcp_tools` / `builtin_tools` / `connector_tools` 与 `executionSupported/executionReady/toolExecutionSupported/credentialOnly/executionReason/probeMode`；GitHub/飞书/IMAP 为 `remote_probe`，Webhook/MCP 为 `local_validation` |
| GET | `/connectors/instances` | 实例列表（含能力、授权状态、令牌到期、providerAccount、lastError 等元数据，不返回任何凭证/令牌） |
| POST | `/connectors/instances` | 创建实例；Webhook 自动注册 `webhook.send` 工具；GitHub/飞书/IMAP 初始 `status=pending`，需授权/探测后启用 |
| PATCH | `/connectors/instances/{id}` | 修改；配置变化保留已有 OAuth 令牌（client/app 标识变化时清除）、清空旧工具与校验状态；对原生适配器设为 `active` 会先执行远端探测，失败返回 502 `probe_failed` 且保持 `error` |
| DELETE | `/connectors/instances/{id}` | 删除 |
| POST | `/connectors/instances/{id}/discover` | 发现/刷新工具：MCP 调用 `tools/list`；Webhook 注册静态 `send`；GitHub/飞书/IMAP 校验远端授权并注册静态工具（成功置 `active`，失败置 `error` 且不暴露工具） |
| GET/PATCH | `/connectors/instances/{id}/tools` | 列出/启停实例工具 |
| POST | `/connectors/instances/{id}/probe` | 原生适配器执行远端授权校验 + 工具发现，返回 `mode=remote_probe`、`remoteChecked=true`；Webhook/MCP 保持本地校验（`mode=local_validation`、`remoteChecked=false`）；探测失败不会置为 `active` |
| POST | `/connectors/oauth/start` | 发起真实 OAuth2 + PKCE（state/verifier 加密保存、scope 最小化）：`{kind,instanceId?,redirectUri?,scopes?}`；支持原生适配器与 `auth.type=oauth2` 的 OpenAPI 连接器（从 spec securityScheme 提取 authorize/token URL 与 scopes；无 `instanceId` 时使用该 kind 最近实例）；返回 `stateId/authorizeUrl/expiresAt/scopes/redirectUri` |
| GET | `/connectors/oauth/pending/{state}` | 轮询 OAuth state（`pending/authorized/denied/expired/error`，过期自动标记） |
| GET | `/connectors/oauth/callback` | OAuth 回调：校验 state/过期/归属，用 PKCE verifier 交换令牌并加密写入实例，随后自动发现工具；OpenAPI 通用 OAuth2 支持 `tokenRequestFormat=form/json` 并注入 `Authorization: Bearer`；state 重放返回 400 `CONNECTOR_OAUTH_STATE_INVALID`，用户拒绝返回 403 `CONNECTOR_OAUTH_DENIED` |
| POST | `/connectors/instances/{id}/oauth/refresh` | 强制刷新 OAuth access token（使用 refresh_token，更新加密配置与到期元数据，写脱敏审计） |
| POST | `/connectors/instances/{id}/oauth/revoke` | 调用 provider revoke（若支持）并清除本地加密令牌/工具，实例置 `expired`（需重新授权）；写脱敏审计 |
| GET | `/plugins` | 已安装插件列表（含来源/路径/工具/运行时状态、isolationLevel/sandboxMode、签名/权限与撤销状态） |
| GET | `/plugins/{id}/ui` | 分发插件 manifest `ui` 入口文件（仅允许包内安全相对路径与白名单后缀，≤2MB，`nosniff`） |
| GET | `/plugins/{id}/ui/{assetPath}` | 分发插件 UI 同级静态资源（相对入口目录解析，禁止越界与非白名单后缀） |
| GET | `/plugins/market` | 插件市场目录（22 个可执行 MCP 插件 + 分类；返回 `latestVersion`/`updateAvailable`/安装状态） |
| POST | `/plugins/market/validate` | 原生市场包预检（base64 ZIP + 必填签名/签名者；校验边界、manifest、Ed25519、runtime 文件与沙箱能力，不安装） |
| POST | `/plugins/market/{id}/install` | 从市场安装真实插件（`overwrite=true` 覆盖重装） |
| POST | `/plugins/reload` | 重新验签并发现所有运行时插件工具；验签失败置 failed 并停用工具 |
| POST | `/plugins/install-zip` | 从 base64 ZIP 包安装（`manifest.json` + runtime + 必填 `signature`/`signer`，Ed25519 公钥验签） |
| POST | `/plugins/examples/install` | 兼容入口：安装 3 个市场起步插件 |
| POST | `/plugins/examples/install-runtime` | 兼容入口：安装最小 MCP 运行时示例 |
| POST | `/plugins/{id}/install` | 安装 Ed25519 签名 manifest（v1/v2）；默认拒绝未签名/未知 signer |
| PATCH | `/plugins/{id}` | 启停 / 撤销与解除撤销（`revoked`、`version`、`reason`） |
| DELETE | `/plugins/{id}` | 卸载并清理 `data/plugins/<id>` |

### 3.6 知识库

| Method | Path | 说明 |
|---|---|---|
| GET | `/knowledge-bases` | 列表；返回 `retrieval` 能力说明（`featureEnabled/prerequisitesOk/checks/vectorBackend`、embedding 配置与 local-hash 标注） |
| POST | `/knowledge-bases` | 创建 |
| PATCH | `/knowledge-bases/{id}` | 设置 |
| DELETE | `/knowledge-bases/{id}` | 删除 |
| GET | `/knowledge-bases/{id}/docs` | 文档列表，`q/folder/cursor` |
| POST | `/knowledge-bases/{id}/docs` | 上传文本或文档：JSON `content`（.md/.markdown/.txt）或 `contentBase64`（.pdf 文本层 / .docx），解析并发每实例 ≤2，单文档内存超预算标 `failed(RESOURCE)` 并返回错误；解析后切片入库；扫描件 PDF 按 `POLY_OCR_BACKEND`（`auto/remote/paddleocr/tesseract/none`）走可选 OCR，成功则切片入库，未配置/不可用返回 503 `KB_PREREQUISITES_FAILED` / `ocr_required`，OCR 拒答或空结果返回 `ocr_refused`、后端失败返回 `ocr_failed` |
| GET | `/knowledge-docs/{id}` | 文档详情 |
| GET | `/knowledge-docs/{id}/preview` | 预览 URL |
| POST | `/knowledge-docs/{id}/reindex` | 重建 |
| POST | `/knowledge-bases/{id}/reindex-all` | 全量重建 |
| DELETE | `/knowledge-docs/{id}` | 删除 |
| POST | `/knowledge-bases/{id}/search` | 检索测试；`mode=auto|lexical|dense|hybrid`，可选 `rerank` 开关或 `POLY_RERANK_URL`（门禁后远程重排，失败保留原 lexical/hybrid 顺序并返回 `rerank.applied=false`/`fallback`）；dense/hybrid 需 `featureEnabled && prerequisitesOk`（embedding 服务/模型/可选依赖/sqlite-vec），未就绪返回 503 `KB_PREREQUISITES_FAILED`（缺什么见 `checks`），hybrid 未配置时降级 lexical 并返回 `fallback`；向量命中经 sqlite-vec MATCH；返回 `latencyMs/candidateCount/aclFiltered` 调试元数据（KB 级 ACL 在检索前生效，v1 无逐 chunk 过滤）；`GET /knowledge-bases` 的 `retrieval` 同步返回 `ocr`/`rerank` 能力 |
| POST | `/knowledge-bases/{id}/eval` | 黄金集评测：`{cases:[{query,expected}], topK?, mode?}`（最多 100 条，需 `knowledge:read`）；逐条走同一检索链路，返回 `recallAtK/mrr/faithfulness`（faithfulness 为返回 hit 内容包含期望片段的引用精度代理）、`passed`（recall@k≥0.8 且 MRR≥0.6）、`thresholds`、`latencyMs` 与逐条 `rank/hits/durationMs` |
| GET | `/knowledge-bases/{kb_id}/embedding-jobs` | embedding/重建索引进度（任务列表与 pending/running/done/dead 计数） |
| POST | `/knowledge-bases/{kb_id}/embedding-jobs/{job_id}/retry` | 重试失败/死信 embedding 任务（重置次数并立即处理） |

### 3.7 用量 / 管理 / 运维

| Method | Path | 说明 |
|---|---|---|
| GET | `/usage/summary` | 总览，`window/granularity/as_user/agent_id` |
| GET | `/usage/export` | CSV/XLSX |
| GET | `/admin/providers` | 提供商 |
| POST | `/admin/providers` | 新增 |
| PATCH | `/admin/providers/{id}` | 修改供应商配置、启停（`enabled`）、默认模型、备注与撤销授权（`clearApiKey`） |
| PATCH | `/admin/providers/{id}/models/{modelId}` | 配置模型激活、默认模型（`isDefault`）、能力标签、上下文与思考维度（`caps`） |
| PATCH | `/admin/providers/{id}/models` | 批量激活/停用该供应商下全部模型（`enabled`） |
| POST | `/admin/providers/{id}/probe` | 测试供应商连通性（优先使用默认模型） |
| POST | `/admin/providers/{id}/models/{modelId}/probe` | 测试单个模型连通性 |
| POST | `/admin/providers/probe` | 测试抽屉当前填写的配置（未保存也可测试） |
| POST | `/admin/providers/fetch-models` | 通过 `/models` 获取远端模型列表 |
| POST | `/admin/providers/{id}/reveal-key` | 查看已保存供应商 API Key（仅管理员） |
| POST | `/search/web` | 使用模型配置中的当前搜索源联网搜索（已适配 Tavily/Brave/Google 与自定义 `/search` 路径）；未配置时返回 `degraded=true` + `degradedReason=search_service_not_configured`；未适配预置（DeepSeek/Moonshot/元宝）返回 `CLOUD_PROVIDER_UNSUPPORTED` 且 `details.supported=false` |
| POST | `/voice/transcribe` | 使用当前 STT 服务（仅 `openai_compat` 预置/自定义）转写 base64 音频；`browser`/`tencent_cloud` 预置 `supported=false` 返回 `CLOUD_PROVIDER_UNSUPPORTED`（浏览器语音采集前端未接入） |
| POST | `/voice/speech` | 使用当前 TTS 服务（仅 `openai_compat` 预置/自定义）合成语音（返回 base64 音频）；`browser`/`edge`/`tencent_cloud` 预置 `supported=false` 返回 `CLOUD_PROVIDER_UNSUPPORTED` |
| POST | `/generation/image` | 按默认生图路由调用生成服务（Volcengine Ark / 自定义 OpenAI 兼容路径）；阿里云百炼/MiniMax 预置 `supported=false` 返回 `CLOUD_PROVIDER_UNSUPPORTED` |
| POST | `/generation/video` | 按默认生视频路由调用生成服务；未适配预置同样显式返回 `CLOUD_PROVIDER_UNSUPPORTED` |
| POST | `/decision/score` | 用决策模型对候选技能/工具/成员打分；统一客户端按 Base URL 以 `/decisions` 结尾走直接决策协议，否则走 OpenAI 兼容 `/chat/completions`；响应 `{enabled,scores,degraded,degradedReason,provider,serviceId,model,mode}`，远端失败/无效响应降级为本地词面分并写明原因（同步写 trace span `model.decision` 与日志） |
| GET | `/admin/model-services/{family}` | 模型族服务目录与设置（embedding/generation/voice_stt/voice_tts/decision/search）；每项含 `supported`/`unsupportedReason`，未适配预置标 `supported=false` 且不可配置/设为默认 |
| POST | `/admin/model-services/{family}` | 新增自定义模型服务 |
| PUT | `/admin/model-services/{family}/settings` | 保存模型族开关、默认服务与配置 |
| PATCH | `/admin/model-services/{serviceId}` | 更新服务配置（密钥只写不读） |
| DELETE | `/admin/model-services/{serviceId}` | 删除自定义服务或清除预置服务配置 |
| POST | `/admin/model-services/fetch-models` | 通过 Base URL 的 `/models` 拉取模型列表（支持使用已保存密钥） |
| POST | `/admin/model-services/{serviceId}/test` | 测试模型服务（当前支持 Embedding 向量化探测） |
| POST | `/admin/model-services/{serviceId}/reveal-key` | 查看已保存模型服务 API Key（仅管理员） |
| GET | `/admin/storage` | 存储数据地图（实例本地快照） |
| GET | `/admin/settings` | 个人设置页读取的实例设置摘要 |
| GET | `/admin/storage/backends` | 存储后端列表 |
| POST | `/admin/storage/backends` | 新增存储后端（保存前探测） |
| PATCH | `/admin/storage/backends/{backendId}` | 修改存储后端 |
| DELETE | `/admin/storage/backends/{backendId}` | 删除后端绑定（不删底层数据） |
| POST | `/admin/storage/backends/{backendId}/probe` | 探测存储后端 |
| GET | `/storage/backends` | 专家可绑定的存储后端选项 |
| GET | `/admin/security` | 安全姿态（`workspaceJail` 探针、`pluginSignature=no_plugins\|verified\|unverified_present`、真实 MFA 用户计数）、工具列表、策略版本与安全设置快照 |
| PUT | `/admin/security/settings` | 保存全部安全设置（工具审批/文件路径/敏感信息/命令防护/技能扫描） |
| PUT | `/admin/security/policy` | 发布策略规则新版本 |
| POST | `/admin/security/policy/rollback` | 回滚到历史策略版本 |
| GET | `/admin/audit` | 审计日志筛选（操作者/操作/结果/时间范围/条数） |
| GET | `/admin/audit/export` | 审计导出 CSV/JSONL/JSON |
| GET/POST | `/admin/sso-providers` | SSO provider 列表/创建（含 allowlist/首登角色） |
| PATCH | `/admin/sso-providers/{providerId}` | 修改 SSO provider |
| GET | `/admin/app` | 应用设置快照（环境变量、可观测/验证码/通行密钥/HTTPS/更新均含 `supported=false`、`effective=false`、`reason/note`；只读配置；前端隐藏这些未接入入口） |
| POST | `/admin/app/env-vars` | 新增环境变量（值加密保存） |
| PATCH | `/admin/app/env-vars/{name}` | 修改环境变量（留空保持原值） |
| DELETE | `/admin/app/env-vars/{name}` | 删除环境变量 |
| POST | `/admin/app/env-vars/{name}/reveal` | 查看环境变量明文（仅管理员） |
| PUT | `/admin/app/config` | 保存 config.json（校验字段并提示重启生效） |
| PUT | `/admin/app/observability` | 未接入：返回 `VALIDATION_FAILED`（`details.supported=false`、`reason=langfuse_trace_export_not_integrated`），不再保存“永远不生效”的配置；OTLP 导出请用 `OTEL_EXPORTER_OTLP_ENDPOINT` |
| POST | `/admin/app/observability/test` | 真实请求 Langfuse 健康检查端点测试连通性（入口已隐藏，仅保留 API 探测能力） |
| POST | `/admin/app/observability/reveal-key` | 查看 Langfuse Secret Key |
| PUT | `/admin/app/captcha` | 未接入：返回 `VALIDATION_FAILED`（`details.supported=false`、`reason=captcha_not_integrated`），前端隐藏入口 |
| PUT | `/admin/app/passkeys` | 未接入：返回 `VALIDATION_FAILED`（`details.supported=false`、`reason=webauthn_not_integrated`），前端隐藏入口 |
| POST | `/admin/app/https/check` | 仅本地 HTTPS 配置检查（`supported=false`、`localCheckSupported=true`、`mode=local_configuration_check`、`acmeIntegrated=false`，不申请/安装证书；前端隐藏入口） |
| GET | `/admin/app/update` | 应用版本信息（`supported=false`、`mode=not_integrated`、`reason=update_not_integrated`、`checked=false`、`latestVersion` 为空；前端隐藏在线检查入口） |
| GET | `/admin/backup` | 备份列表 |
| GET | `/admin/backup/status` | 是否有备份/恢复进行中 |
| GET | `/admin/backup/drills` | 恢复演练历史（读取 `audit_log` 的 `backup.drill`，含状态/耗时/完整性/schema/工作区文件数） |
| POST | `/admin/backup/drills/run` | 立即执行隔离恢复演练（校验密文/明文校验和、SQLite integrity、schema 版本、workspace/artifacts 解密校验；不改动线上库） |
| GET | `/admin/backup/auto` | 自动备份设置 |
| PUT | `/admin/backup/auto` | 修改自动备份（间隔/保留数/包含项） |
| POST | `/admin/backup/auto/run` | 立即运行一次自动备份 |
| POST | `/admin/backup` | 手动创建（含 manifest 可选包含项） |
| POST | `/admin/backup/import` | 上传备份包 |
| DELETE | `/admin/backup/{backupId}` | 删除备份 |
| POST | `/admin/backup/{backupId}/restore` | 恢复（先校验和 + schema 版本检查） |
| GET | `/admin/overview` | 系统概览/队列/错误率/成本 |
| GET | `/admin/quotas` | 三层配额列表 |
| POST | `/admin/quotas` | 新建/覆盖配额上限 |
| PATCH | `/admin/quotas/{quotaId}` | 修改配额上限 |
| GET | `/admin/quotas/matrix` | 用户×专家配额矩阵（分页/搜索） |
| GET | `/admin/quotas/matrix/export` | 导出配额矩阵 CSV |
| POST | `/admin/quotas/matrix/import` | 导入用户×专家配额 CSV |
| POST | `/admin/quotas/batch` | 批量设置配额 |
| GET | `/admin/quotas/explain` | 解释某用户×专家的配额命中层 |
| GET | `/admin/audit` | 审计日志 |
| GET | `/admin/audit/export` | 审计导出 CSV/JSON |
| DELETE | `/admin/tenants/{tenantId}` | 删除租户（二次确认 + 名称校验） |
| GET | `/admin/data-jobs/{jobId}` | 导出/删除任务进度 |
| GET | `/admin/instances` | 实例列表/角色/心跳（v1.1） |
| GET | `/admin/config-versions` | 各 scope 当前版本（v1.1） |
| GET | `/admin/model-prices` | 价格表（每个模型仅返回当前版本，支持 `model/currency` 过滤） |
| PUT | `/admin/model-prices` | 价格 upsert（自动升 version，历史版本保留，记录 `effectiveFrom` 与审计） |
| POST | `/admin/secrets/{secretId}/rotate` | 密钥轮换（双版本） |
| GET | `/tool-labels` | 工具显示名 `LabelMap{locale,entries[{key,label,icon?}]}`；`locale=zh\|zh-CN`/`en` 归一化，未知 locale 回退 en（需 `agent:read`） |
| GET | `/skill-labels` | 当前租户可见技能的显示名 `LabelMap`；按 `display[locale].name` → `display.zh.name` → canonical name 回退（需 `agent:read`） |
| GET | `/healthz` | 健康检查 |

### 3.8 记忆 / 上下文

| Method | Path | 说明 |
|---|---|---|
| GET | `/memories` | 列表，`kind/status/source/cursor` |
| POST | `/memories` | 显式写入（白名单来源） |
| GET | `/memories/search` | 混合/关键词检索，`q/limit/rerank`；返回 `retrieval` 能力（含召回 char/token/耗时预算、10 万原子 p95 预算、FTS5 trigram+有界回退、候选阈值、query embedding 缓存与 rerank 配置）、`rerank` 应用状态（失败保留原顺序 `fallback=lexical`）、每条命中 `score`、`retrievalMode`、`explanation`（词面/向量/新鲜度/置信度分解，可选 rerank 分）、`source` 与 `evidence` |
| GET | `/memories/extraction-jobs` | 记忆提取失败/运行/完成队列（`status=failed|running|done`），含 `stats` 与原始事件 ID；失败计数/队列状态同步到 `/metrics` 的 `poly_memory_extraction_failures_total`、`poly_memory_extraction_jobs{status}` 与 `poly_memory_extraction_oldest_failed_seconds` |
| POST | `/memories/extraction-jobs/{jobId}/retry` | 幂等重试失败的记忆提取任务，成功后标记原始事件已处理 |
| GET | `/memories/summary` | 记忆概览：状态/类型计数、近 7 天增长、最近更新（`agentId` 可选） |
| GET | `/memories/events` | 记忆整理记录（采纳/忽略/删除等事件，`agentId` 可选） |
| GET/POST | `/memories/emotions` | 情绪日记列表 / 新增（`mood/note/agentId`） |
| DELETE | `/memories/emotions/{entryId}` | 删除情绪日记 |
| GET/PUT | `/memories/settings` | 记忆提取设置（启用、回合结束/空闲/间隔、分钟数、提取模型；空=规则提取） |
| GET | `/memories/topics` | 记忆树主题列表（按专家聚合生效记忆，含摘要与原子） |
| POST | `/memories/topics/rebuild` | 按最新生效记忆重建主题聚类（`agentId` 可选） |
| PATCH | `/memories/topics/{topicId}` | 修改主题标题/摘要 |
| DELETE | `/memories/topics/{topicId}` | 删除主题分组，原子记忆保留 |
| GET/PUT | `/proactive/settings` | 主动关怀设置：启停、每日时间、空闲小时、情绪/对话触发、发送间隔、模型生成开关（modelEnabled；未配置/失败/不安全输出回退模板） |
| GET | `/proactive/events` | 主动关怀发送记录（含失败原因、generationSource/generationModel 生成来源与会话链接） |
| POST | `/proactive/run` | 手动发送一条主动关怀（`agentId` 可选） |
| POST | `/memories/{memoryId}/resolve` | 解决冲突：`keep=new|old` |
| GET | `/memories/export` | 导出 JSONL/JSON |
| GET | `/memories/pause` | 读取暂停写入状态 |
| POST | `/memories/pause` | 暂停/恢复写入，`{paused,until}` |
| GET | `/memories/{memoryId}` | 详情（含证据） |
| PATCH | `/memories/{memoryId}` | 纠错/退休，生成新版本 |
| DELETE | `/memories/{memoryId}` | 删除（审计） |
| GET | `/threads/{threadId}/context` | 上下文预算构成 |
| POST | `/threads/{threadId}/compact` | 触发压缩，返回前后 token |
| GET | `/admin/memory-metrics` | 记忆质量探针（`agentId` 可选；`probe=query|expected` 可重复，缺省运行版本化 24 条探针并返回 `probeVersion`）：命中率/矛盾率/陈旧率/污染率与当前召回能力；同一探针集在 CI `poly eval --gate` 中执行 |

### 3.9 渠道（v1.1）

| Method | Path | 说明 |
|---|---|---|
| GET | `/channels` | 账号列表，`kind/status`；返回 `supported` 与 `adapters` 能力元数据（当前仅 `feishu`，含验签/回复/卡片能力声明） |
| POST | `/channels` | 创建账号（凭证加密；未知 kind 返回 `VALIDATION_FAILED`，details 带 `supported`） |
| PATCH | `/channels/{channelId}` | 修改配置/启停 |
| DELETE | `/channels/{channelId}` | 删除 |
| POST | `/channels/{channelId}/probe` | 探测并返回缺失凭证 |
| GET/PUT | `/channels/{channelId}/routes` | 通道路由规则列表 / 整体替换 |
| POST | `/channels/{channelId}/routes/test` | 路由干跑：返回命中专家与规则 |
| GET | `/channel-bindings` | 绑定列表，`channelId/agentId` |
| POST | `/channel-bindings` | 绑定 Agent |
| PATCH | `/channel-bindings/{bindingId}` | 群聊/@ 规则 |
| GET | `/channel-messages` | 入站/出站调试，`channelId/threadId/status/cursor/limit`（按渠道 ACL 过滤） |

### 3.10 工具 / 策略

| Method | Path | 说明 |
|---|---|---|
| GET | `/tools` | 工具注册表，`source/risk/q` |
| PATCH | `/tools/{toolKey}` | 全局启停 |
| GET | `/agents/{agentId}/tools` | 逐 Agent 绑定 |
| PATCH | `/agents/{agentId}/tools` | 替换绑定集合 |
| GET | `/admin/policies` | 策略规则列表 |
| POST | `/admin/policies` | 新建规则 |
| PATCH | `/admin/policies/{ruleId}` | 修改规则 |
| DELETE | `/admin/policies/{ruleId}` | 删除规则 |
| POST | `/admin/policies/evaluate` | 干跑求值（测试用） |
| POST | `/connectors/openapi/import` | OpenAPI → 工具：URL/内联 spec（OpenAPI 3.x + Swagger 2.0），支持根文档内 `$ref` 与相对/绝对外部 `$ref`、multipart 文件上传、bearer/apiKey/basic/headers 与 OAuth2（authorizationCode + PKCE，可从 spec securityScheme 读取端点/scopes；未配置授权时给 warning）；callbacks/webhooks/links 不导入并给 warning；同身份刷新保留已授权 OAuth2 令牌 |

### 3.11 团队 / 派工（v1.1）

| Method | Path | 说明 |
|---|---|---|
| GET | `/teams` | 团队列表，`status/q` |
| POST | `/teams` | 创建团队（负责人 `lead` + 成员；`lead` 仅展示）；可带 `mode=parallel_fanout\|supervisor` 与 `routing`（含预算默认） |
| GET | `/teams/{teamId}` | 团队详情（含成员、模式/能力元数据与 `latestRun`） |
| PATCH | `/teams/{teamId}` | 修改名称/描述/`mode`/`routing` |
| DELETE | `/teams/{teamId}` | 删除团队 |
| POST | `/teams/{teamId}/members` | 添加成员 |
| DELETE | `/teams/{teamId}/members/{agentId}` | 移除成员 |
| POST | `/teams/{teamId}/stop` | `{scope: coordinator\|room}`（`coordinator` 为兼容名：仅停止待派发） |
| GET | `/delegations` | 派工列表，`teamId/state/memberAgentId` |
| POST | `/delegations` | 派工（dedupe_key 幂等） |
| POST | `/delegations/{delegationId}/retry` | 失败/死信重派 |

### 3.12 控制面（终端 / 浏览器，v1.1）

| Method | Path | 说明 |
|---|---|---|
| GET | `/control/sessions` | 会话列表，`kind/status` |
| POST | `/control/sessions` | 新建终端/浏览器会话 |
| GET | `/control/sessions/{sessionId}` | 会话详情 |
| DELETE | `/control/sessions/{sessionId}` | 关闭（终止进程/浏览器） |
| POST | `/control/sessions/{sessionId}/takeover` | 接管浏览器 |
| GET | `/control/sessions/{sessionId}/stream` | 领取实时流 ticket（webrtc/jpeg/ws） |
| POST | `/control/sessions/{sessionId}/input` | 终端输入/尺寸调整 |

### 3.13 定时任务

| Method | Path | 说明 |
|---|---|---|
| GET | `/cron-jobs` | 列表，`enabled/q` |
| POST | `/cron-jobs` | 创建（cron/interval/date） |
| GET | `/cron-jobs/{jobId}` | 详情与下次运行 |
| PATCH | `/cron-jobs/{jobId}` | 修改/启停 |
| DELETE | `/cron-jobs/{jobId}` | 删除 |
| POST | `/cron-jobs/{jobId}/run` | 立即执行一次 |
| GET | `/cron-jobs/{jobId}/runs` | 运行历史 |

### 3.14 云主机（v1.1）

| Method | Path | 说明 |
|---|---|---|
| GET | `/cloud/status` | 授权状态与账号摘要 |
| POST | `/cloud/authorize` | 发起云授权（跳转 URL + state） |
| POST | `/cloud/callback` | 换取凭证 |
| POST | `/cloud/accounts/import` | 从本机 CLI profile 导入 |
| POST | `/cloud/accounts/{accountId}/refresh` | 续期 |
| DELETE | `/cloud/accounts/{accountId}` | 退出授权 |
| GET | `/cloud/regions` | 地域/可用区 |
| GET | `/cloud/instances` | 实例列表，`accountId/region/state/q` |
| GET | `/cloud/instances/{instanceId}/metrics` | 单实例指标 |
| POST | `/cloud/metrics/batch` | 批量指标 |
| POST | `/cloud/metrics/cluster-trend` | 集群趋势 |
| POST | `/cloud/instances/{instanceId}/action` | start/stop/reboot |

> 首版只支持腾讯云 CVM；`provider` 字段保留扩展。所有 action 先写 `cloud_ops` 再调云 API。

### 3.15 资源 ACL

| Method | Path | 说明 |
|---|---|---|
| GET | `/groups/options` | 共享选择器用的分组下拉（不含成员） |
| GET | `/resource-grants/principals` | 共享选择器用的用户 + 分组下拉 |
| GET | `/resource-grants?resourceType=&resourceKey=` | 资源当前可见性（owner/groups/all）与授权项（含 `expiresAt` / `expired`） |
| PUT | `/resource-grants` | 设置可见性并替换用户/分组授权集合；`groups` 可带 `expiresAt` |
| GET | `/resource-grants/access?resourceType=&resourceKey=` | 资源 owner 的访问诊断：所有者/直接授权/分组授权/被指派者等有效用户及来源 |
| POST | `/resource-grants/revoke` | 批量撤销授权 ID；资源 owner 可撤销自己资源，管理员可做租户级授权治理 |
| GET | `/groups/access-summary` | 管理员查看各分组成员与持有的共享授权汇总（含过期状态） |

> 当前授权固定 `permission=view`：用户或分组只扩大读可见性，编辑/删除仍仅 owner。`visibility=owner|groups|all` 由资源 owner 显式设置；`groups` 至少需要一个用户或分组主体。支持 `agent`、`connector`、`skill_pack`、`knowledge_base`、`channel`、`thread`、`ticket`、`source`、`cron_job`。会话、任务、来源与定时任务默认 `owner`；任务写权限仍归创建者/被指派者（共享只读），未归属系统任务由管理员处理；来源与定时任务共享只读，测试、启停、立即执行、编辑和删除仍仅 owner。收件箱 Attention 继承所属任务/会话访问权，并在列表项返回 `readOnly`。`expires_at` 到期自动失效；`PUT` 传入的 `expiresAt` 必须是未来时间，留空永不过期。授权变更、撤销写审计。

### 3.16 通知

| Method | Path | 说明 |
|---|---|---|
| GET | `/notifications` | 我的通知，`unreadOnly/cursor/limit` |
| POST | `/notifications/{notificationId}/read` | 单条已读（幂等） |
| POST | `/notifications/read-all` | 全部已读（幂等） |

> 站内为真相；Web Push 只是投递通道。通知与 Attention 分开：通知只告知，Attention 需要人决策。

---

### 3.17 运行时补充端点（P1-06 对齐）

| Method | Path | 说明 |
|---|---|---|
| DELETE | `/admin/providers/{id}` | 删除供应商 |
| DELETE | `/tickets/{id}` | 删除已结束工单（保留线程审计） |
| GET | `/admin/data-jobs` | 导出/清理任务列表 |
| GET | `/admin/security/policy/raw` | 策略规则原文快照 |
| GET | `/me/export/{jobId}/download` | 下载个人数据导出包 |
| GET | `/models` | 当前用户可见模型列表 |
| GET | `/readyz` | 就绪探针（DB + 迁移版本） |
| PATCH | `/auth/me` | 更新当前用户资料 |
| PATCH | `/tickets/{id}` | 更新工单标题/说明 |
| POST | `/channels/{kind}/{channelId}/events` | 通道公网回调入口（飞书事件） |
| POST | `/teams/{id}/runs` | 团队运行：默认并行派发（同任务分发 + 确定性汇总），`mode=supervisor` 走 lead 模型规划/依赖/预算/确定性降级；`plan` 可选 `{id,memberAgentId,task,dependsOn,priority}` 手动拆分，`mode`/`budget` 可按次覆盖；返回 `runId/plan/budget/usage/fallbackReason/mode/planner/summaryMode/negotiation` 与持久化 `delegations(taskId/dependsOn/priority)` |
| POST | `/threads/{id}/branch` | 从会话分支创建新线程 |
| POST | `/tickets` | 创建手动工单；可选 `executor`（builtin/codex/claude_code/dsh，外部执行器需先配置对应命令） |
| POST | `/tickets/watchdog/run` | 手动触发工单 watchdog 扫描 |
| POST | `/tickets/{id}/rerun` | 重新运行已结束工单 |
| POST | `/webhooks/{sourceId}` | 来源 Webhook 回调入口 |

## 4. 分页 / 排序 / 搜索

- 游标分页：`cursor` 为 opaque base64；返回 `nextCursor`，末尾为 `null`。
- `limit` 默认 30，最大 100；超过返回 400。
- 排序：`sort=field` 或 `-field`；白名单由端点定义，非法字段 400。
- 搜索：`q` 做 trim，最长 200；禁止把 `%`/`_` 直接拼 SQL。
- 时间：ISO-8601 UTC 字符串；数据库存 epoch ms。
- 空结果返回 `200 {items: [], nextCursor: null}`，不返回 404。

---

## 5. 幂等与并发

### 5.1 幂等键

当前实现（O-28 对齐）：

- `POST /threads/{id}/turns` 接受 `Idempotency-Key` 或 body `clientMessageId`，用 `(tenant, thread, key)` 生成稳定 `message_id`；重复提交返回既有 `{turnId, messageId}`。当前**不**做请求体哈希比对、不占用处理中锁、不返回 `409 IDEMPOTENCY_CONFLICT`。
- 后台/工具幂等使用各自稳定键：JobRuntime `(queue, idempotency_key)`（`tool.call` 用 `tool_call_id`，`knowledge.embed` 用 `job_id`）；工具副作用用 `tool_ledger`；outbox/触发/渠道以事件或来源键去重。
- 尚未落地：`POST /attentions/{id}/answer`、`POST /connectors/oauth/start`、`POST /admin/backup`、批量操作的通用 `Idempotency-Key` 24h 回放/冲突语义与 `idempotency_keys` 表（`contracts/schema_status.json` 标 planned）。

### 5.2 乐观锁

- 资源带 `version`；更新必须 `If-Match: "<version>"` 或 body `version`。
- 不匹配：409 `VERSION_CONFLICT`，`details.currentVersion`。
- 前端弹冲突弹窗：刷新 / 覆盖（覆盖需二次确认）。
- 覆盖 = 重新提交并带 `force=true`，服务端审计记录。

---

## 6. SSE 事件流

`GET /threads/{id}/events?after_seq=123`

```
id: 124
event: message.delta
data: {"seq":124,"type":"message.delta","threadId":"th_...","turnId":"tn_...","delta":"..."}
```

规则：

- `id` 即 `seq`；客户端重连带 `Last-Event-ID`（无 `after_seq` 时作为游标）。
- 心跳每 15s `: ping`；每批最多 200 条事件，服务端阻塞写入形成天然背压，不无限缓冲。
- 事件可重复投递，客户端按 `(threadId, seq)` 去重；前端每条连接独立 AbortController，切换会话/重连时取消旧流并丢弃过期帧与过期 `postTurn` 响应。
- 断线重连从 `after_seq` 回放；超过保留窗口返回 `409 EVENT_GAP`，客户端拉快照。
- 慢消费者（单次 yield 阻塞超过 5s）计入 `poly_sse_slow_consumer_total`，活跃/结束流计入 `poly_sse_streams_active` / `poly_sse_streams_total`。
- 关闭：`event: stream.closed`。

SLO/观测口径（`/metrics`，阈值见 `docs/observability/slo.json` 与 `alerts.yml`）：

- `poly_slo_target_ratio{slo=...}`：turn_success / turn_latency_p95 / first_token_p95 / queue_backlog / queue_freshness / approval_wait_p95 / backup_rto / tool_success / budget_compliance。
- `poly_slo_ratio`、`poly_slo_alert_active{alert,severity,slo}`：每次抓取由 DB + 进程指标计算；告警阈值含 `PolyTurnErrorBudgetBurn ≤0.5%`、`PolyFirstTokenSlow >5s`、`PolyQueueBacklog >100`、`PolyQueueAgeHigh >60s`、`PolyApprovalWaitHigh >300s`、`PolyBackupRtoHigh >1800s`。
- 首 token 直方图 `poly_model_first_token_seconds`；审批等待 `poly_approval_wait_seconds`；备份耗时/恢复 RTO `poly_backup_duration_seconds{operation}` / `poly_backup_rto_seconds`。

---

## 7. 权限作用域

| scope | 覆盖 |
|---|---|
| `chat:read` / `chat:write` | 会话、消息、Turn |
| `ticket:read` / `ticket:write` | 任务、停止、改派、预算、合并 |
| `attention:write` | 审批/提问 |
| `agent:read` / `agent:write` | 专家、版本、发布 |
| `connector:read/write` | 连接器/实例/OAuth |
| `knowledge:read/write` | 知识库/文档/检索 |
| `extension:read/write` | 技能包、工具目录读取、专家级工具绑定 |
| `admin:write` | 全局工具开关、插件安装/启停/卸载、模型/存储/应用设置 |
| `memory:read` / `memory:write` / `memory:export` | 记忆原子、纠错、导出、暂停写入 |
| `channel:read` / `channel:write` | 渠道账号、绑定、探测、消息调试 |
| `tool:read` / `tool:write` | 工具注册表、逐 Agent 绑定 |
| `policy:read` / `policy:write` | 策略规则、干跑求值 |
| `team:read` / `team:write` / `team:stop` | 团队、成员、派工、停止 |
| `control:read` / `control:write` | 终端/浏览器会话、接管、输入 |
| `cron:read` / `cron:write` | 定时任务与运行历史 |
| `cloud:read` / `cloud:write` / `cloud:operate` | 云账号、实例、指标、启停/重启 |
| `group:read` / `group:write` / `group:grant` | 分组、成员、资源授权 |
| `usage:read` | 用量 |
| `admin` | 用户/模型/存储/安全/设置/审计 |
| `audit:read` | 审计 |

只读审计角色：`chat:read,ticket:read,knowledge:read,memory:read,memory:export,usage:read,audit:read`，无 `write`。

---

## 8. 批量与部分失败

批量端点返回逐项结果，HTTP 200：

```json
{
  "results": [
    {"id":"u1","ok":true},
    {"id":"u2","ok":false,"code":"USER_ROLE_IN_USE","message":"..."}
  ],
  "succeeded":1,"failed":1
}
```

- 不允许一个失败导致整批 500。
- 失败项带稳定 code，前端可重试单条。
- 批量删除必须确认，最多 500 条。

---

## 9. 与 Octop 的差异

| 项 | Octop | PolyOpus |
|---|---|---|
| 错误码 | `ErrorCode` + `OctopError` | 保留，增加 `VERSION_CONFLICT`/`IDEMPOTENCY_CONFLICT`/`EVENT_GAP` |
| 分页 | 部分 cursor | 全列表统一 cursor + limit |
| 并发 | 多为 last-write-wins | 乐观锁 + 409 冲突弹窗 |
| 流式 | WS/SSE | SSE 主，保留 WS 适配 |
| 多租户 | 单实例用户 | 全表 tenant_id，X-Tenant-Id |
| 批量 | 部分 batch | 统一逐项结果 |
| 契约 | Pydantic/OpenAPI | 从 `contracts/spec` 生成 OpenAPI/TS/Python |

---

## 10. 生成与校验

当前契约覆盖（2026-12-18）：OpenAPI 共 **311 条路径 / 392 个操作 / 319 个 schema**；后端已实现操作以 `schemas/api/implemented.json` 为准（当前 328 个）。未实现的契约操作与 ComingSoon 页面统一登记在 `contracts/capabilities.json`（单一能力源），由其生成 `contracts/planned_endpoints.json` 与 `web/src/lib/capabilities.gen.ts`；`contracts.check` 校验清单 ↔ OpenAPI ↔ implemented ↔ 生成物一致，阻止“契约有、实现无且未登记计划”的漂移。
Tags：`auth` `agents` `threads` `turns` `attachments` `sources` `health` `memory` `channels` `tools` `teams` `control` `cron` `users` `invites` `roles` `groups` `cloud` `notifications` `admin` `audit` `tickets` `attentions`。
`docs/29` 中其余未进契约的端点仍由 `contracts/coverage_allowlist.json` 明列（连接器/知识库/管理端等）；新增或修改契约端点必须先改 spec，再重生成并跑 `contracts.check`。

```bash
python contracts/generate.py
python contracts/check.py
python contracts/runtime_check.py
```

CI 必须：

1. spec 模型/Ops 引用完整；
2. OpenAPI 可生成且无 broken `$ref`；
3. TS/Python 生成物与 spec 同步；
4. 错误码在本文与 `ErrorCode` 枚举中一致；
5. 每个 `MUST` 端点至少一个契约测试。
