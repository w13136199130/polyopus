"""Response schema extensions for the target frontend domains (LV3-01).

FastAPI routes return ``dict[str, object]`` (free-form JSON) so the runtime
OpenAPI document has no response models. This module declares the exact
wire schemas for auth/agents/threads/knowledge/connectors and attaches them
to the matching operations in ``create_app``'s OpenAPI hook. The generated
TypeScript file (``web/src/lib/api/openapi.gen.ts``) is then the single source
for both request and response contracts.
"""

from __future__ import annotations

from typing import Any


def _str() -> dict[str, Any]:
    return {"type": "string"}


def _nstr() -> dict[str, Any]:
    return {"type": ["string", "null"]}


def _int() -> dict[str, Any]:
    return {"type": "integer"}


def _nint() -> dict[str, Any]:
    return {"type": ["integer", "null"]}


def _num() -> dict[str, Any]:
    return {"type": "number"}


def _bool() -> dict[str, Any]:
    return {"type": "boolean"}


def _json() -> dict[str, Any]:
    return {"type": "object", "additionalProperties": True}


def _arr(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


def _ref(name: str) -> dict[str, Any]:
    return {"$ref": f"#/components/schemas/{name}"}


def _nref(name: str) -> dict[str, Any]:
    return {"oneOf": [{"$ref": f"#/components/schemas/{name}"}, {"type": "null"}]}


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _obj(
    properties: dict[str, Any],
    required: tuple[str, ...] = (),
    *,
    extra: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        out["required"] = list(required)
    if extra:
        out["additionalProperties"] = True
    return out


SCHEMAS: dict[str, dict[str, Any]] = {}


def _model(
    name: str,
    properties: dict[str, Any],
    required: tuple[str, ...] = (),
    *,
    extra: bool = False,
) -> None:
    SCHEMAS[name] = _obj(properties, required, extra=extra)


# ---- auth -------------------------------------------------------------------

_model("SessionUser", {
    "userId": _str(), "tenantId": _str(), "username": _str(),
    "displayName": _str(), "isOwner": _bool(),
    "roles": _arr(_str()), "permissions": _arr(_str()),
    "mfaEnabled": _bool(),
    "notificationPrefs": {"type": "object", "additionalProperties": _bool()},
    "mbti": _nstr(), "defaultAgentId": _nstr(),
}, ("userId", "tenantId", "username", "displayName", "isOwner"))

_model("Personality", {"mbti": _nstr()})

_model("UploadLimits", {
    "maxUploadMb": _int(),
}, ("maxUploadMb",))
_model("LoginResponse", {
    "expiresIn": _int(), "user": _ref("SessionUser"),
    "limits": _ref("UploadLimits"),
}, ("expiresIn", "user"))
_model("TokenResponse", {
    "accessToken": _str(), "refreshToken": _str(), "expiresIn": _int(),
    "user": _ref("SessionUser"), "limits": _ref("UploadLimits"),
}, ("accessToken", "refreshToken", "expiresIn", "user"))
_model("TokenRefreshResponse", {
    "accessToken": _str(), "refreshToken": _str(), "expiresIn": _int(),
}, ("accessToken", "refreshToken", "expiresIn"))
_model("RefreshResponse", {"expiresIn": _int()}, ("expiresIn",))

_model("AuthMeResponse", {
    "user": _ref("SessionUser"), "limits": _ref("UploadLimits"),
}, ("user",))
_model("OkResponse", {"ok": _bool()}, ("ok",))

# ---- threads ----------------------------------------------------------------

_model("ThreadSettings", {
    "model": _str(), "kbIds": _arr(_str()), "connectorIds": _arr(_str()),
    "subagentIds": _arr(_str()),
    "mode": _enum("act", "ask", "plan"),
    "approvalPolicy": _enum("ask", "auto"),
    "permissionMode": _enum("read", "workspace", "full"),
    "approvedTools": _arr(_str()),
    "ticketCards": {"type": "object", "additionalProperties": _str()},
    "dismissedTaskTurns": _arr(_str()),
}, extra=True)

_model("Thread", {
    "threadId": _str(), "title": _str(), "status": _str(),
    "lastMessageAt": _nint(), "unreadCount": _int(), "createdAt": _int(),
    "agentId": _nstr(), "agentVersionId": _nstr(), "pinned": _bool(),
    "branchOf": _nstr(), "branchMeta": _json(), "preview": _nstr(),
    "settings": _ref("ThreadSettings"), "ownerId": _str(),
    "visibility": _str(), "source": _str(), "sourceLabel": _str(),
    "readOnly": _bool(),
}, ("threadId", "title", "status", "lastMessageAt", "unreadCount", "createdAt"))

_model("ThreadListResponse", {
    "items": _arr(_ref("Thread")),
}, ("items",))

_model("TraceEvent", {
    "seq": _int(), "type": _str(), "ts": _int(),
    "turnId": _nstr(), "runId": _nstr(), "taskId": _nstr(),
    "planId": _nstr(), "payload": _json(),
}, ("seq", "type", "ts", "payload"))

_model("MessageBlock", {
    "type": _str(), "text": _str(),
}, ("type",), extra=True)

_model("SkillUsageEntry", {
    "usageId": _int(), "skillId": _str(), "skillName": _str(),
    "skillVersion": _str(),
    "contentHash": _str(), "threadId": _str(), "turnId": _str(),
    "runId": _str(), "agentId": _str(), "reason": _str(), "createdAt": _int(),
}, ("usageId", "skillId", "skillName", "skillVersion", "contentHash", "threadId",
    "turnId", "runId", "agentId", "reason", "createdAt"))

_model("Message", {
    "messageId": _str(), "threadId": _str(), "turnId": _str(),
    "role": _enum("user", "assistant", "system", "tool"),
    "content": _str(), "blocks": _arr(_ref("MessageBlock")),
    "usedSkills": _arr(_ref("SkillUsageEntry")),
    "status": _str(), "finishReason": _str(), "seq": _int(), "createdAt": _int(),
}, ("messageId", "threadId", "turnId", "role", "content", "status",
    "seq", "createdAt"))

_model("MessageListResponse", {"items": _arr(_ref("Message"))}, ("items",))

_model("PostTurnResponse", {
    "turnId": _str(), "messageId": _str(), "status": _str(),
}, ("turnId", "messageId", "status"))

_model("AttachmentInfo", {
    "id": _str(), "attachmentId": _str(), "name": _str(),
    "filename": _str(), "mime": _str(), "size": _int(), "sha256": _str(),
    "url": _str(), "displayUrl": _str(), "displayMime": _str(),
    "displaySize": _int(), "displayAvailable": _bool(),
    "width": _nint(), "height": _nint(), "resized": _bool(),
    "threadId": _nstr(), "messageId": _nstr(),
    "status": _str(), "artifactId": _str(), "createdAt": _int(),
    "workspacePath": _nstr(), "workspaceError": _nstr(),
    "deduplicated": _bool(), "retried": _bool(), "reportId": _nstr(),
    "reportRunId": _nstr(), "reportStatus": _nstr(),
    "reportTemplateId": _nstr(), "reportError": _nstr(),
    "reportModel": _nstr(), "reportProvider": _nstr(),
}, ("id", "name", "mime", "size", "createdAt"))

_model("SteerItem", {
    "id": _str(), "steerId": _str(), "turnId": _str(), "kind": _str(),
    "content": {}, "text": _str(),
    "status": _enum("queued", "drained", "removed", "rejected"),
    "clientPendingId": _nstr(), "createdAt": _int(), "drainedAt": _nint(),
}, ("id", "turnId", "kind", "status", "createdAt"))

SCHEMAS["ContextSegmentName"] = _enum(
    "system", "tools", "skills", "memory", "knowledge",
    "summary", "recent", "input", "output",
)
_model("ContextSegment", {
    "name": _ref("ContextSegmentName"), "tokens": _int(), "budget": _int(),
}, ("name", "tokens", "budget"))
_model("ContextDropItem", {
    "name": _str(), "reason": _str(), "count": _int(),
}, ("name", "reason"))
_model("ContextManifestInfo", {
    "manifestId": _str(), "turnId": _str(), "runId": _str(),
    "round": _int(), "kind": _str(), "model": _str(), "provider": _str(),
    "requestedModel": _str(), "parentManifestId": _str(), "createdAt": _int(),
    "notice": _str(), "degradedReason": _str(), "toolsTokens": _int(),
    "messageCount": _int(),
    "scopeKind": _str(), "scopeId": _str(), "parentScopeId": _str(),
    "policyHash": _str(), "replacedManifestId": _str(),
    "retrieval": _json(), "envelope": _json(), "refs": _json(), "usage": _json(),
}, ("manifestId",))
_model("ContextUsage", {
    "threadId": _str(), "window": _int(), "used": _int(),
    "segments": _arr(_ref("ContextSegment")), "compactedAt": _nint(),
    "snapshotCount": _int(),
    "source": _enum("manifest", "estimate"), "estimated": _bool(),
    "inputBudget": _int(), "outputReserve": _int(), "outputLimit": _int(),
    "dropped": _arr(_ref("ContextDropItem")),
    "skipped": _arr(_ref("ContextDropItem")),
    "manifest": _nref("ContextManifestInfo"),
}, ("threadId", "window", "used", "segments"))
_model("CompactResult", {
    "beforeTokens": _int(), "afterTokens": _int(), "strategy": _str(),
    "snapshotRef": _str(), "probesPassed": _bool(),
    "degraded": _bool(), "degradedReason": _str(), "summarySource": _str(),
    "coveredSeqFrom": _int(), "coveredSeqTo": _int(),
    "sourceHash": _str(), "summaryHash": _str(), "previousSnapshotId": _str(),
}, ("beforeTokens", "afterTokens", "strategy", "probesPassed"))

_model("ThreadDeleteResponse", {
    "ok": _bool(), "threadId": _str(), "compact": _bool(), "vacuumed": _bool(),
}, ("ok", "threadId"))
_model("ThreadBulkResponse", {
    "ok": _bool(), "action": _str(), "affected": _arr(_str()),
    "failed": _arr(_ref("ThreadBulkFailure")),
}, ("ok", "action", "affected", "failed"))
_model("ThreadBulkFailure", {
    "threadId": _str(), "reason": _str(),
}, ("threadId", "reason"))
_model("TurnActionResponse", {
    "turnId": _str(), "status": _str(), "eventSeq": _int(),
}, ("turnId", "status"))
_model("ThreadTraceResponse", {
    "items": _arr(_ref("TraceEvent")),
}, ("items",))
_model("SteerListResponse", {
    "turnId": _str(), "items": _arr(_ref("SteerItem")),
}, ("turnId", "items"))
_model("SteerDeleteResponse", {
    "ok": _bool(), "id": _str(), "steerId": _str(), "status": _str(),
}, ("ok", "id", "steerId", "status"))

# ---- agents / subagents -----------------------------------------------------

_model("AgentMarketInfo", {
    "source": _str(), "slug": _str(), "packId": _str(), "name": _str(),
})
_model("AgentRow", {
    "id": _str(), "agentId": _str(), "name": _str(),
    "description": _nstr(),
    "status": _enum("draft", "published", "disabled"),
    "version": _int(), "model": _nstr(), "tools": _arr(_str()),
    "knowledge": _arr(_str()), "systemPrompt": _str(),
    "draftSystemPrompt": _str(), "draftModel": _str(),
    "avatar": _str(), "color": _str(), "tagline": _str(), "mbti": _str(),
    "visibility": _enum("private", "all"), "createdBy": _str(),
    "storageBackendId": _str(), "storageBackend": _str(),
    "storageRoot": _str(), "workspaceDir": _str(),
    "market": {"anyOf": [_ref("AgentMarketInfo"), {"type": "null"}]},
    "createdAt": _int(), "updatedAt": _int(),
}, ("id", "agentId", "name", "description", "status", "version",
    "model", "systemPrompt", "createdAt", "updatedAt"))

_model("AgentTemplate", {
    "id": _str(), "name": _str(), "description": _str(),
    "systemPrompt": _str(), "model": _str(), "emoji": _str(),
    "tags": _arr(_str()), "tier": _str(),
    "version": _str(), "source": _str(),
    "quickPrompts": _arr(_str()), "requiredTools": _arr(_str()),
}, ("id", "name", "description", "systemPrompt", "model", "emoji", "tags"))
_model("AgentTemplateList", {
    "items": _arr(_ref("AgentTemplate")),
}, ("items",))
_model("ExpertTemplateBundle", {
    "format": _str(), "version": _int(), "template": _json(),
}, ("format", "version", "template"))
_model("AgentBudgetLimitView", {
    "metric": _enum("tokens", "cost", "requests"),
    "window": _enum("day", "month", "absolute"),
    "limit": _int(), "used": _int(), "remaining": _nint(),
    "violated": _bool(),
}, ("metric", "window", "limit", "used", "violated"))
_model("AgentBudget", {
    "agentId": _str(), "limits": _arr(_ref("AgentBudgetLimitView")),
}, ("agentId", "limits"))

_model("CapabilityTier", {
    "id": _str(), "name": _str(), "description": _str(), "tools": _str(),
    "maxSubagents": _nint(), "allowKnowledge": _bool(),
    "allowConnectors": _bool(),
}, ("id", "name", "description", "tools", "allowKnowledge",
    "allowConnectors"))

_model("AgentListResponse", {
    "items": _arr(_ref("AgentRow")), "templates": _arr(_ref("AgentTemplate")),
    "tiers": _arr(_ref("CapabilityTier")),
}, ("items", "templates"))

_model("AgentBundleAgent", {
    "name": _str(), "description": _str(), "systemPrompt": _str(),
    "model": _str(), "mbti": _str(),
}, ("name",))
_model("AgentBundle", {
    "format": _str(), "version": _int(), "agent": _ref("AgentBundleAgent"),
    "manifest": _json(), "source": _json(), "external": _arr(_str()),
    "dependencies": _json(),
    "signature": _json(),
}, ("format", "version", "agent", "manifest"))

_model("AgentBundleImportResult", {
    "agentId": _str(), "name": _str(), "versionId": _nstr(),
    "capabilitiesHash": _str(), "sourceHash": _str(),
    "hashMatched": _bool(), "warnings": _arr(_str()),
}, ("agentId", "name", "capabilitiesHash", "sourceHash",
    "hashMatched", "warnings"))

SCHEMAS["CapabilityKey"] = _enum(
    "prompt", "model", "skills", "tools", "connectors",
    "knowledge", "subagents", "channels", "memory",
)
SCHEMAS["CapabilitySource"] = _enum("catalog", "expert", "session")

_model("AgentEffectiveMemory", {
    "enabled": _bool(), "scope": _str(), "captureMode": _str(),
}, ("enabled", "scope"))

_model("AgentEffective", {
    "agentId": _str(), "versionId": _nstr(), "model": _nstr(),
    "promptHash": _str(), "skills": _arr(_str()), "tools": _arr(_str()),
    "connectors": _arr(_str()), "knowledge": _arr(_str()),
    "subagents": _arr(_str()), "channels": _arr(_str()),
    "memory": _ref("AgentEffectiveMemory"),
    "provenance": {"type": "object", "additionalProperties": _ref("CapabilitySource")},
}, ("agentId", "versionId", "model", "promptHash", "skills", "tools",
    "connectors", "knowledge", "subagents", "channels", "memory",
    "provenance"))

_model("AgentExplain", {
    "agentId": _str(), "versionId": _nstr(),
    "capability": _ref("CapabilityKey"), "item": _nstr(),
    "enabled": _bool(), "source": _ref("CapabilitySource"),
    "reason": _str(), "value": _arr(_str()),
    "provenance": {"type": "object", "additionalProperties": _ref("CapabilitySource")},
}, ("agentId", "versionId", "capability", "item", "enabled", "source",
    "reason", "value", "provenance"))

_model("SubagentRow", {
    "subagentId": _str(), "agentId": _str(), "name": _str(),
    "description": _str(), "emoji": _str(), "color": _str(),
    "instructions": _str(), "model": _nstr(),
    "source": _enum("created", "catalog", "migrated"),
    "catalogId": _nstr(), "catalogVersion": _str(), "catalogHash": _str(),
    "catalogLatestVersion": _nstr(), "catalogLatestHash": _nstr(),
    "upgradeAvailable": _bool(), "enabled": _bool(),
    "createdAt": _int(), "updatedAt": _int(),
}, ("subagentId", "agentId", "name", "description", "emoji", "color",
    "instructions", "model", "source", "catalogId", "upgradeAvailable",
    "enabled", "createdAt", "updatedAt"))

_model("SubagentCatalogEntry", {
    "catalogId": _str(), "category": _str(), "slug": _str(), "name": _str(),
    "description": _str(), "emoji": _str(), "color": _str(),
    "instructions": _str(),
}, ("catalogId", "category", "slug", "name", "description", "emoji",
    "color", "instructions"))
_model("SubagentCatalogCategory", {
    "key": _str(), "label": _str(), "count": _int(),
}, ("key", "label", "count"))
_model("SubagentCatalog", {
    "categories": _arr(_ref("SubagentCatalogCategory")),
    "items": _arr(_ref("SubagentCatalogEntry")),
}, ("categories", "items"))

_model("ChannelRow", {
    "channelId": _str(), "kind": _str(), "displayName": _str(),
    "status": _str(), "appId": _nstr(), "sourceId": _nstr(),
    "approvers": _arr(_str()),
    "credentialsSet": _obj({
        "appSecret": _bool(), "verificationToken": _bool(),
        "encryptKey": _bool(),
    }, ("appSecret", "verificationToken", "encryptKey")),
    "webhookPath": _str(), "lastError": _nstr(), "createdBy": _str(),
    "visibility": _enum("owner", "groups", "all"),
    "createdAt": _int(), "updatedAt": _int(),
}, ("channelId", "kind", "displayName", "status", "appId", "sourceId",
    "approvers", "credentialsSet", "webhookPath", "lastError", "createdBy",
    "visibility", "createdAt", "updatedAt"))

SCHEMAS["AgentChannelRow"] = {
    "allOf": [
        _ref("ChannelRow"),
        _obj({
            "enabled": _bool(), "agentId": _nstr(), "boundAgentName": _str(),
        }, ("enabled", "agentId")),
    ],
}

_model("AgentFile", {
    "name": _str(), "content": _str(), "updatedAt": _int(),
}, ("name", "content", "updatedAt"))
_model("AgentFileListResponse", {
    "agentId": _str(), "items": _arr(_ref("AgentFile")),
}, ("agentId", "items"))
_model("AgentVersion", {
    "version": _int(), "publishedAt": _int(), "publishedBy": _nstr(),
    "isCurrent": _bool(), "config": _json(),
    "files": {"type": "object", "additionalProperties": _str()},
}, ("version", "publishedAt", "isCurrent"))
_model("AgentVersionListResponse", {
    "items": _arr(_ref("AgentVersion")),
}, ("items",))
_model("AgentSkillBinding", {
    "skillId": _str(), "packId": _str(), "packName": _str(), "name": _str(),
    "description": _str(), "emoji": _str(), "path": _str(), "enabled": _bool(),
}, ("skillId", "packId", "packName", "name", "description", "emoji",
    "path", "enabled"))
_model("AgentSkillBindingListResponse", {
    "items": _arr(_ref("AgentSkillBinding")),
}, ("items",))
_model("AgentChannelListResponse", {
    "items": _arr(_ref("AgentChannelRow")),
}, ("items",))
_model("SubagentListResponse", {
    "items": _arr(_ref("SubagentRow")),
}, ("items",))
_model("AgentDeleteResponse", {"ok": _bool(), "agentId": _str()},
       ("ok", "agentId"))
_model("AgentTestResponse", {
    "turnId": _str(), "threadId": _str(), "status": _str(),
}, ("turnId", "threadId", "status"))
_model("AgentConfigCopyResult", {
    "sourceAgentId": _str(), "targetAgentId": _str(),
    "modules": _arr(_str()),
    "copied": {"type": "object", "additionalProperties": _int()},
    "skipped": {"type": "object", "additionalProperties": _int()},
    "warnings": _arr(_str()),
}, ("sourceAgentId", "targetAgentId", "modules", "copied", "skipped",
    "warnings"))
_model("AgentConfigResetResult", {
    "agentId": _str(), "module": _str(), "cleared": _int(),
}, ("agentId", "module", "cleared"))
_model("SubagentDeleteResponse", {"ok": _bool(), "subagentId": _str()},
       ("ok", "subagentId"))
_model("AgentFileDeleteResponse", {"ok": _bool(), "name": _str()},
       ("ok", "name"))

# ---- knowledge --------------------------------------------------------------

_model("KnowledgeBaseRow", {
    "kbId": _str(), "name": _str(), "description": _nstr(), "status": _str(),
    "visibility": _enum("private", "tenant", "public"), "ownerId": _str(),
    "docCount": _int(), "chunkCount": _int(),
    "embeddingModel": _nstr(), "embeddingDim": _nint(),
    "embeddingVersion": _nstr(), "createdAt": _int(), "updatedAt": _int(),
}, ("kbId", "name", "description", "status", "docCount", "chunkCount",
    "createdAt", "updatedAt"))
_model("KnowledgeDocRow", {
    "docId": _str(), "kbId": _str(), "filename": _str(), "mime": _str(),
    "size": _int(), "sha256": _str(), "status": _str(),
    "chunkCount": _int(), "createdAt": _int(),
}, ("docId", "kbId", "filename", "mime", "size", "sha256", "status",
    "chunkCount", "createdAt"))
_model("KnowledgeEmbeddingInfo", {
    "provider": _str(), "serviceId": _str(), "model": _str(),
    "strategy": _str(), "semantic": _bool(), "dimension": _int(),
}, ("provider", "serviceId", "model"))
_model("KnowledgeSearchKb", {
    "kbId": _str(), "name": _str(),
}, ("kbId", "name"))
_model("KnowledgeHit", {
    "chunkId": _str(), "docId": _str(), "doc": _str(), "heading": _nstr(),
    "span": {"type": "array", "items": _int()},
    "score": _num(), "content": _str(),
}, ("chunkId", "docId", "doc", "heading", "span", "score", "content"))
_model("KnowledgeSearchResult", {
    "status": _enum("ok", "abstain"), "mode": _str(),
    "kb": _ref("KnowledgeSearchKb"), "hits": _arr(_ref("KnowledgeHit")),
    "reason": _str(), "fallback": _str(),
    "embedding": _ref("KnowledgeEmbeddingInfo"),
    "vectorBackend": _nstr(),
    "components": _obj({
        "lexical": _int(), "embedding": _int(),
    }, ("lexical", "embedding")),
    "latencyMs": _int(), "candidateCount": _int(), "aclFiltered": _int(),
}, ("status", "hits"))
_model("KnowledgeEvalCaseResult", {
    "query": _str(), "expected": _str(), "rank": _nint(),
    "recall": _bool(), "reciprocalRank": _num(), "faithfulness": _num(),
    "durationMs": _int(), "hits": _arr(_ref("KnowledgeHit")),
}, ("query", "expected", "rank", "recall", "reciprocalRank",
    "faithfulness", "durationMs", "hits"))
_model("KnowledgeEvalThresholds", {
    "recallAtK": _num(), "mrr": _num(),
}, ("recallAtK", "mrr"))
_model("KnowledgeEvalResult", {
    "kbId": _str(), "mode": _str(), "k": _int(), "total": _int(),
    "recallAtK": _num(), "mrr": _num(), "faithfulness": _num(),
    "latencyMs": _int(), "thresholds": _ref("KnowledgeEvalThresholds"),
    "passed": _bool(), "cases": _arr(_ref("KnowledgeEvalCaseResult")),
}, ("kbId", "mode", "k", "total", "recallAtK", "mrr", "faithfulness",
    "latencyMs", "thresholds", "passed", "cases"))
_model("KnowledgeRetrievalCheck", {
    "id": _str(), "ok": _bool(), "detail": _str(),
}, ("id", "ok", "detail"))
_model("KnowledgeVectorBackend", {
    "engine": _str(), "available": _bool(), "version": _nstr(),
    "detail": _nstr(),
}, ("engine", "available"))
_model("KnowledgeRetrievalCapabilities", {
    "featureEnabled": _bool(), "prerequisitesOk": _bool(),
    "checks": _arr(_ref("KnowledgeRetrievalCheck")), "reason": _nstr(),
    "embeddingConfigured": _bool(), "embeddingStrategy": _nstr(),
    "embeddingSemantic": _bool(), "embeddingProvider": _nstr(),
    "embeddingModel": _nstr(), "vectorBackend": _ref("KnowledgeVectorBackend"),
    "modes": _arr(_str()), "defaultMode": _str(),
    "notes": {"type": "object", "additionalProperties": _str()},
}, ("embeddingConfigured", "modes", "defaultMode"))
_model("KnowledgeBaseListResponse", {
    "items": _arr(_ref("KnowledgeBaseRow")),
    "retrieval": _ref("KnowledgeRetrievalCapabilities"),
}, ("items",))
_model("KnowledgeDocListResponse", {
    "items": _arr(_ref("KnowledgeDocRow")),
}, ("items",))
_model("KnowledgeDeleteResponse", {
    "ok": _bool(), "kbId": _str(),
}, ("ok", "kbId"))
_model("KnowledgeDocDeleteResponse", {
    "ok": _bool(), "docId": _str(),
}, ("ok", "docId"))
_model("KnowledgePreviewChunk", {
    "chunkId": _str(), "idx": _int(), "heading": _nstr(), "content": _str(),
    "span": {"type": "array", "items": _int()},
}, ("chunkId", "idx", "heading", "content"))
_model("KnowledgePreviewResponse", {
    "doc": _ref("KnowledgeDocRow"),
    # The chunk a citation jump targets; null for a plain top-of-document
    # preview (or when that chunk no longer exists).
    "anchorChunkId": _nstr(), "anchorIdx": _nint(),
    "chunks": _arr(_ref("KnowledgePreviewChunk")),
}, ("doc", "chunks"))

# ---- runs / steps (G-CHAT-04) ------------------------------------------------

_model("RunRow", {
    "id": _str(), "turnId": _str(), "attempt": _int(), "status": _str(),
    "startedAt": _nint(), "endedAt": _nint(),
}, ("id", "turnId", "attempt", "status"))
_model("RunListResponse", {
    "items": _arr(_ref("RunRow")), "nextCursor": _nstr(),
}, ("items",))
_model("StepRow", {
    "id": _str(), "runId": _str(), "idx": _int(),
    "kind": _enum("model", "tool", "approval", "compact", "delegate"),
    "status": _enum("running", "completed", "failed", "skipped", "indeterminate"),
    "startedAt": _nint(), "endedAt": _nint(),
    "toolCallId": _nstr(), "toolKey": _nstr(),
    "error": {
        "type": ["object", "null"],
        "properties": {"code": _str(), "message": _str()},
        "required": ["code", "message"],
    },
    # Only a failed step of the thread's latest completed turn, whose call
    # context is still stored, can be retried.
    "retryable": _bool(),
}, ("id", "runId", "idx", "kind", "status", "retryable"))
_model("StepListResponse", {
    "items": _arr(_ref("StepRow")), "nextCursor": _nstr(),
}, ("items",))
_model("OrchestrationResolution", {
    "decisionId": _str(),
    "decision": _enum("confirmed", "dismissed"),
    "dispatch": _json(),
}, ("decisionId", "decision", "dispatch"))

# ---- connectors -------------------------------------------------------------

_model("ConnectorCatalogRow", {
    "catalogId": _str(), "kind": _str(), "name": _str(), "authKind": _str(),
    "category": _nstr(), "capability": _str(), "executionSupported": _bool(),
    "executionReady": _bool(), "toolExecutionSupported": _bool(),
    "credentialOnly": _bool(), "executionReason": _nstr(),
    "probeMode": _str(), "note": _str(),
}, ("catalogId", "kind", "name", "authKind", "category"))
_model("ConnectorInstanceRow", {
    "instanceId": _str(), "kind": _str(), "displayName": _str(),
    "authKind": _str(), "status": _str(), "ownerId": _str(),
    "shared": _bool(), "defaultOpen": _bool(), "toolsCount": _int(),
    "lastProbeAt": _nint(), "configured": _bool(), "capability": _str(),
    "executionSupported": _bool(), "executionReady": _bool(),
    "toolExecutionSupported": _bool(), "credentialOnly": _bool(),
    "executionReason": _nstr(), "probeMode": _str(),
    "capabilityNote": _str(), "authorized": _bool(),
    "oauthStatus": _str(), "tokenExpiresAt": _nint(),
    "tokenExpired": _bool(), "scopes": _arr(_str()),
    "providerAccount": _nstr(), "lastError": _nstr(),
    "lastRefreshAt": _nint(), "lastDiscoverAt": _nint(),
    "createdAt": _int(), "updatedAt": _int(),
}, ("instanceId", "kind", "displayName", "authKind", "status", "ownerId",
    "shared", "defaultOpen", "toolsCount", "lastProbeAt", "configured",
    "createdAt", "updatedAt"))
_model("ConnectorToolRow", {
    "toolKey": _str(), "wireName": _str(), "server": _str(),
    "toolName": _str(), "description": _str(), "inputSchema": _json(),
    "enabled": _bool(),
}, ("toolKey", "wireName", "server", "toolName", "description",
    "inputSchema"))
_model("OpenApiToolRow", {
    "toolKey": _str(), "source": _str(), "version": _str(),
    "description": _str(), "risk": _str(), "sideEffects": _bool(),
    "idempotent": _bool(), "scopes": _arr(_str()),
    "enabledGlobal": _bool(), "inputSchema": _json(),
    "outputSchema": _json(), "renderer": _nstr(),
    "cacheTtlSeconds": {"type": "number"},
    "rateLimitPerMinute": _int(), "costMicros": _int(),
}, ("toolKey", "source", "version", "description", "risk",
    "sideEffects", "idempotent", "scopes", "enabledGlobal", "inputSchema"))
_model("OpenApiImportResult", {
    "instanceId": _str(),
    "tools": _arr(_ref("OpenApiToolRow")),
    "warnings": _arr(_str()),
}, ("tools", "warnings"))
_model("ConnectorCatalogResponse", {
    "items": _arr(_ref("ConnectorCatalogRow")),
}, ("items",))
_model("ConnectorListResponse", {
    "items": _arr(_ref("ConnectorInstanceRow")),
}, ("items",))
_model("ConnectorDeleteResponse", {
    "ok": _bool(), "instanceId": _str(),
}, ("ok", "instanceId"))
SCHEMAS["ConnectorProbeResult"] = {
    "allOf": [
        _ref("ConnectorInstanceRow"),
        _obj({
            "ok": _bool(), "error": _str(), "mode": _str(),
            "remoteChecked": _bool(), "message": _str(),
        }, ("ok",)),
    ],
}
_model("ConnectorToolListResponse", {
    "items": _arr(_ref("ConnectorToolRow")),
}, ("items",))
_model("ConnectorDiscoverResponse", {
    "items": _arr(_ref("ConnectorToolRow")),
    "errors": _arr(_obj({"server": _str(), "error": _str()},
                        ("server", "error"))),
}, ("items", "errors"))
_model("ConnectorOAuthStartResponse", {
    "stateId": _str(), "authorizeUrl": _str(), "status": _str(),
    "kind": _str(), "instanceId": _str(), "expiresAt": _int(),
    "redirectUri": _str(), "scopes": _arr(_str()),
}, ("stateId", "authorizeUrl", "status"))
_model("ConnectorOAuthPendingResponse", {
    "stateId": _str(), "kind": _str(), "status": _str(),
    "instanceId": _str(), "expiresAt": _int(),
    "redirectUri": _str(), "scopes": _arr(_str()),
}, ("stateId", "kind", "status"))
_model("ConnectorOAuthCallbackResponse", {
    "ok": _bool(), "stateId": _str(), "status": _str(),
}, ("ok", "stateId", "status"))
SCHEMAS["ConnectorOAuthRefreshResult"] = {
    "allOf": [
        _ref("ConnectorInstanceRow"),
        _obj({"refreshed": _bool(), "expiresAt": _int()}, ("refreshed",)),
    ],
}
SCHEMAS["ConnectorOAuthRevokeResult"] = {
    "allOf": [
        _ref("ConnectorInstanceRow"),
        _obj({"revoked": _bool(), "remoteRevoked": _bool()},
             ("revoked", "remoteRevoked")),
    ],
}

# ---- composer helpers (G-CHAT-01 / G-CHAT-02) --------------------------------

_model("SlashCommand", {
    "name": _str(), "usage": _str(), "title": _str(),
    "description": _str(),
    "action": _enum("new_thread", "set_mode", "compact", "export", "help"),
    "mode": _enum("act", "ask", "plan"),
}, ("name", "usage", "title", "description", "action"))
_model("SlashCommandList", {
    "locale": _str(), "items": _arr(_ref("SlashCommand")),
}, ("locale", "items"))
_model("TextAssistResult", {
    "text": _str(),
    "action": _enum("polish", "shorten", "expand", "formal", "casual"),
}, ("text", "action"))

# ---- operation response map -------------------------------------------------

RESPONSES: dict[tuple[str, str], str] = {
    ("POST", "/api/v1/auth/login"): "LoginResponse",
    ("POST", "/api/v1/auth/token"): "TokenResponse",
    ("POST", "/api/v1/auth/token/refresh"): "TokenRefreshResponse",
    ("POST", "/api/v1/auth/refresh"): "RefreshResponse",
    ("GET", "/api/v1/auth/me"): "AuthMeResponse",
    ("PATCH", "/api/v1/auth/me"): "AuthMeResponse",
    ("GET", "/api/v1/auth/me/personality"): "Personality",
    ("PUT", "/api/v1/auth/me/personality"): "Personality",
    ("POST", "/api/v1/auth/logout"): "OkResponse",

    ("GET", "/api/v1/threads"): "ThreadListResponse",
    ("POST", "/api/v1/threads"): "Thread",
    ("POST", "/api/v1/threads/bulk"): "ThreadBulkResponse",
    ("GET", "/api/v1/threads/{thread_id}/messages"): "MessageListResponse",
    ("PATCH", "/api/v1/threads/{thread_id}"): "Thread",
    ("DELETE", "/api/v1/threads/{thread_id}"): "ThreadDeleteResponse",
    ("POST", "/api/v1/threads/{thread_id}/branch"): "Thread",
    ("POST", "/api/v1/threads/{thread_id}/upgrade-agent-version"): "Thread",
    ("POST", "/api/v1/threads/{thread_id}/turns/{turn_id}/stop"): "TurnActionResponse",
    ("POST", "/api/v1/threads/{thread_id}/turns/{turn_id}/regenerate"): "TurnActionResponse",
    ("POST", "/api/v1/threads/{thread_id}/turns/{turn_id}/edit"): "TurnActionResponse",
    ("GET", "/api/v1/turns/{turn_id}/runs"): "RunListResponse",
    ("GET", "/api/v1/runs/{run_id}/steps"): "StepListResponse",
    ("POST", "/api/v1/runs/{run_id}/steps/{step_id}/retry"): "TurnActionResponse",
    ("POST", "/api/v1/threads/{thread_id}/orchestration/decisions/{decision_id}/confirm"):
        "OrchestrationResolution",
    ("POST", "/api/v1/threads/{thread_id}/orchestration/decisions/{decision_id}/dismiss"):
        "OrchestrationResolution",
    ("GET", "/api/v1/slash/commands"): "SlashCommandList",
    ("POST", "/api/v1/text-assist"): "TextAssistResult",
    ("GET", "/api/v1/threads/{thread_id}/trace"): "ThreadTraceResponse",
    ("GET", "/api/v1/threads/{thread_id}/context"): "ContextUsage",
    ("POST", "/api/v1/threads/{thread_id}/compact"): "CompactResult",
    ("POST", "/api/v1/threads/{thread_id}/turns"): "PostTurnResponse",
    ("POST", "/api/v1/threads/{thread_id}/read"): "Thread",
    ("POST", "/api/v1/turns/{turn_id}/steer"): "SteerItem",
    ("GET", "/api/v1/turns/{turn_id}/steer"): "SteerListResponse",
    ("DELETE", "/api/v1/turns/{turn_id}/steer/{steer_id}"): "SteerDeleteResponse",
    ("POST", "/api/v1/attachments"): "AttachmentInfo",
    ("GET", "/api/v1/attachments/{attachment_id}"): "AttachmentInfo",

    ("GET", "/api/v1/knowledge-bases"): "KnowledgeBaseListResponse",
    ("POST", "/api/v1/knowledge-bases"): "KnowledgeBaseRow",
    ("PATCH", "/api/v1/knowledge-bases/{kb_id}"): "KnowledgeBaseRow",
    ("DELETE", "/api/v1/knowledge-bases/{kb_id}"): "KnowledgeDeleteResponse",
    ("GET", "/api/v1/knowledge-bases/{kb_id}/docs"): "KnowledgeDocListResponse",
    ("POST", "/api/v1/knowledge-bases/{kb_id}/docs"): "KnowledgeDocRow",
    ("DELETE", "/api/v1/knowledge-docs/{doc_id}"): "KnowledgeDocDeleteResponse",
    ("GET", "/api/v1/knowledge-docs/{doc_id}/preview"): "KnowledgePreviewResponse",
    ("POST", "/api/v1/knowledge-bases/{kb_id}/search"): "KnowledgeSearchResult",
    ("POST", "/api/v1/knowledge-bases/{kb_id}/eval"): "KnowledgeEvalResult",
    ("POST", "/api/v1/knowledge-bases/{kb_id}/reindex-all"): "KnowledgeBaseRow",
    ("POST", "/api/v1/knowledge-docs/{doc_id}/reindex"): "KnowledgeDocRow",

    ("GET", "/api/v1/agents"): "AgentListResponse",
    ("POST", "/api/v1/agents"): "AgentRow",
    ("POST", "/api/v1/agents/from-template"): "AgentRow",
    ("POST", "/api/v1/agents/import"): "AgentBundleImportResult",
    ("GET", "/api/v1/agents/{agent_id}/export"): "AgentBundle",
    ("GET", "/api/v1/agents/{agent_id}/budget"): "AgentBudget",
    ("PUT", "/api/v1/agents/{agent_id}/budget"): "AgentBudget",
    ("GET", "/api/v1/experts/templates"): "AgentTemplateList",
    ("GET", "/api/v1/experts/templates/{template_id}/export"): "ExpertTemplateBundle",
    ("POST", "/api/v1/experts/templates/import"): "AgentTemplate",
    ("GET", "/api/v1/agents/{agent_id}/bundle"): "AgentBundle",
    ("POST", "/api/v1/agents/import-bundle"): "AgentBundleImportResult",
    ("PATCH", "/api/v1/agents/{agent_id}"): "AgentRow",
    ("DELETE", "/api/v1/agents/{agent_id}"): "AgentDeleteResponse",
    ("POST", "/api/v1/agents/{agent_id}/publish"): "AgentRow",
    ("POST", "/api/v1/agents/{agent_id}/test"): "AgentTestResponse",
    ("GET", "/api/v1/agents/{agent_id}/effective"): "AgentEffective",
    ("GET", "/api/v1/agents/{agent_id}/explain"): "AgentExplain",
    ("POST", "/api/v1/agents/{agent_id}/config/copy"): "AgentConfigCopyResult",
    ("POST", "/api/v1/agents/{agent_id}/config/reset"): "AgentConfigResetResult",
    ("GET", "/api/v1/agents/{agent_id}/subagents"): "SubagentListResponse",
    ("POST", "/api/v1/agents/{agent_id}/subagents"): "SubagentRow",
    ("PATCH", "/api/v1/agents/{agent_id}/subagents/{subagent_id}"): "SubagentRow",
    ("DELETE", "/api/v1/agents/{agent_id}/subagents/{subagent_id}"): "SubagentDeleteResponse",
    ("POST", "/api/v1/agents/{agent_id}/subagents/install"): "SubagentRow",
    ("GET", "/api/v1/agents/{agent_id}/subagents/upgrades"): "SubagentListResponse",
    ("POST", "/api/v1/agents/{agent_id}/subagents/{subagent_id}/upgrade"): "SubagentRow",
    ("GET", "/api/v1/agents/{agent_id}/channels"): "AgentChannelListResponse",
    ("PUT", "/api/v1/agents/{agent_id}/channels"): "AgentChannelListResponse",
    ("GET", "/api/v1/agents/{agent_id}/files"): "AgentFileListResponse",
    ("GET", "/api/v1/agents/{agent_id}/files/{name}"): "AgentFile",
    ("PUT", "/api/v1/agents/{agent_id}/files/{name}"): "AgentFile",
    ("DELETE", "/api/v1/agents/{agent_id}/files/{name}"): "AgentFileDeleteResponse",
    ("POST", "/api/v1/agents/{agent_id}/files/{name}/rename"): "AgentFile",
    ("GET", "/api/v1/agents/{agent_id}/skills"): "AgentSkillBindingListResponse",
    ("PUT", "/api/v1/agents/{agent_id}/skills"): "AgentSkillBindingListResponse",
    ("GET", "/api/v1/agents/{agent_id}/versions"): "AgentVersionListResponse",
    ("GET", "/api/v1/agents/{agent_id}/versions/{version}"): "AgentVersion",
    ("POST", "/api/v1/agents/{agent_id}/rollback"): "AgentRow",
    ("GET", "/api/v1/subagent-catalog"): "SubagentCatalog",

    ("POST", "/api/v1/connectors/openapi/import"): "OpenApiImportResult",
    ("GET", "/api/v1/connectors/catalog"): "ConnectorCatalogResponse",
    ("GET", "/api/v1/connectors/instances"): "ConnectorListResponse",
    ("POST", "/api/v1/connectors/instances"): "ConnectorInstanceRow",
    ("PATCH", "/api/v1/connectors/instances/{instance_id}"): "ConnectorInstanceRow",
    ("DELETE", "/api/v1/connectors/instances/{instance_id}"): "ConnectorDeleteResponse",
    ("POST", "/api/v1/connectors/instances/{instance_id}/probe"): "ConnectorProbeResult",
    ("GET", "/api/v1/connectors/instances/{instance_id}/tools"): "ConnectorToolListResponse",
    ("PATCH", "/api/v1/connectors/instances/{instance_id}/tools"): "ConnectorToolRow",
    ("POST", "/api/v1/connectors/instances/{instance_id}/discover"): "ConnectorDiscoverResponse",
    ("POST", "/api/v1/connectors/oauth/start"): "ConnectorOAuthStartResponse",
    ("GET", "/api/v1/connectors/oauth/pending/{state_id}"): "ConnectorOAuthPendingResponse",
    ("GET", "/api/v1/connectors/oauth/callback"): "ConnectorOAuthCallbackResponse",
    ("POST", "/api/v1/connectors/instances/{instance_id}/oauth/refresh"): "ConnectorOAuthRefreshResult",
    ("POST", "/api/v1/connectors/instances/{instance_id}/oauth/revoke"): "ConnectorOAuthRevokeResult",
}


def apply(doc: dict[str, Any]) -> dict[str, Any]:
    """Attach the shared schemas and typed success responses to an OpenAPI doc."""
    components = doc.setdefault("components", {}).setdefault("schemas", {})
    for name, schema in SCHEMAS.items():
        components.setdefault(name, schema)
    for (method, path), schema_name in RESPONSES.items():
        op = doc.get("paths", {}).get(path, {}).get(method.lower())
        if not isinstance(op, dict):
            continue
        responses = op.setdefault("responses", {})
        success_code = next(
            (code for code in sorted(responses) if str(code).startswith("2")),
            "200",
        )
        responses[success_code] = {
            "description": "Successful Response",
            "content": {
                "application/json": {"schema": _ref(schema_name)},
            },
        }
    return doc


__all__ = ["RESPONSES", "SCHEMAS", "apply"]
