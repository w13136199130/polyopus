/** Turn trace -> chat message decorations (steps / tool cards / files /
 * citations). The raw events come from GET /threads/{id}/trace, so a reload
 * renders exactly what happened without another schema. */

import type { TraceEvent } from "@/lib/api/wire";
import { TOOL_LABELS, TOOL_LABELS_EN } from "@/features/tools/meta";
import { parseToolUi, type ToolUiSpec } from "@/features/tools/renderer";
import { chatText } from "@/lib/chatI18n";
import { getLocale, type Locale } from "@/lib/i18n";

function tr(locale: Locale, source: string, params?: Record<string, string | number>): string {
  return chatText(source, params, locale);
}

export interface SubagentMeta {
  name: string;
  model?: string;
  rounds?: number;
  inputTokens?: number;
  outputTokens?: number;
}

export interface ToolStep {
  id: string;
  name: string;
  args: string;
  status: "running" | "ok" | "failed" | "indeterminate";
  durationMs?: number;
  output?: string;
  /** Run that executed the call — where its step (and retry) lives. */
  runId?: string;
  /** FE-2 custom renderer descriptor (validated host contract). */
  ui?: ToolUiSpec;
  /** Child tool calls made by a delegated subagent. */
  children?: ToolStep[];
  /** v1.1 delegation metadata from subagent.* events. */
  subagent?: SubagentMeta;
}

export interface FileChange {
  path: string;
  bytes?: number;
}

export interface Citation {
  kb: string;
  doc: string;
  heading?: string;
  score?: number;
  /** Locating fields (G-CHAT-04): where in the knowledge base this passage
   *  is. Absent on turns recorded before they existed — then the chip is
   *  plain text instead of a jump. */
  kbId?: string;
  docId?: string;
  chunkId?: string;
  span?: [number, number];
}

/** Where a citation points inside the knowledge base. */
export interface CitationTarget {
  docId: string;
  chunkId: string;
}

/** A citation can be jumped to only when it says which chunk it came from. */
export function citationTarget(item: Citation): CitationTarget | null {
  return item.docId && item.chunkId ? { docId: item.docId, chunkId: item.chunkId } : null;
}

/** `/knowledge` deep link for a citation (survives a reload; the page opens
 *  the document at the chunk). */
export function citationKnowledgeUrl(item: Citation): string | null {
  const target = citationTarget(item);
  if (!target) return item.kbId ? `/knowledge?kb=${encodeURIComponent(item.kbId)}` : null;
  const params = new URLSearchParams({
    kb: item.kbId ?? "",
    doc: target.docId,
    chunk: target.chunkId,
  });
  return `/knowledge?${params.toString()}`;
}

export interface TurnTrace {
  model?: string;
  mode?: "act" | "ask" | "plan";
  finished?: boolean;
  durationMs?: number;
  steps: ToolStep[];
  files: FileChange[];
  citations: Citation[];
}

type Payload = Record<string, unknown>;
const EMPTY: TurnTrace = { steps: [], files: [], citations: [] };

function payloadOf(event: TraceEvent): Payload {
  return event.payload ?? {};
}

function turnOf(event: TraceEvent): string | null {
  const payload = payloadOf(event);
  return event.turnId ?? (typeof payload.turn_id === "string" ? payload.turn_id : null);
}

function compact(value: unknown, max = 600): string {
  if (value == null) return "";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

/** Human-readable tool name; unknown/plugin/MCP tools keep a clear prefix. */
export function toolLabel(name: string, locale: "zh" | "en" = "zh"): string {
  if (!name) return locale === "en" ? "Tool" : "工具";
  const labels = locale === "en" ? TOOL_LABELS_EN : TOOL_LABELS;
  if (labels[name]) return labels[name];
  if (name.startsWith("子智能体")) return name;
  if (name.startsWith("mcp__") || name.startsWith("mcp.")) {
    return `${locale === "en" ? "MCP tool" : "MCP 工具"} · ${name.replace(/^mcp[._]+/, "")}`;
  }
  if (name.startsWith("plugin.")) {
    return `${locale === "en" ? "Plugin tool" : "插件工具"} · ${name.slice(7)}`;
  }
  return name;
}

function parseObject(raw: unknown): Record<string, unknown> | null {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return raw as Record<string, unknown>;
  }
  if (typeof raw !== "string" || !raw.trim()) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : null;
  } catch {
    /* args_preview may be truncated: callers fall back to regex/excerpt */
    return null;
  }
}

function firstString(
  obj: Record<string, unknown> | null, keys: string[],
): string {
  if (!obj) return "";
  for (const key of keys) {
    const value = obj[key];
    if (typeof value === "string" && value.trim()) return value;
    if (typeof value === "number") return String(value);
  }
  return "";
}

function pathOf(raw: unknown): string | null {
  const parsed = parseObject(raw);
  if (parsed && typeof parsed.path === "string") return parsed.path;
  const text = typeof raw === "string" ? raw : "";
  const match = text.match(/"path"\s*:\s*"([^"]+)"/);
  return match ? match[1] : null;
}

function pathLabel(path: string | null | undefined, locale: Locale = getLocale()): string {
  const value = (path ?? "").trim();
  return !value || value === "." || value === "./" ? tr(locale, "根目录") : value;
}

/** Human-readable argument label: folder/file tools show paths, search tools
 * show the query, subagent calls show the task, others trim. */
export function formatArgs(_name: string, raw: unknown, locale: Locale = getLocale()): string {
  const args = parseObject(raw);
  const text = typeof raw === "string" ? raw : compact(raw, 80);
  const path = pathOf(raw);
  if (_name === "fs.list") return pathLabel(path, locale);
  if (["fs.read", "fs.write", "fs.edit", "fs.delete"].includes(_name) && path) {
    return path;
  }
  if (_name === "fs.glob") {
    const pattern = firstString(args, ["pattern"]);
    if (pattern) return tr(locale, "匹配 {pattern}", { pattern: compact(pattern, 70) });
  }
  if (_name === "fs.grep") {
    const pattern = firstString(args, ["pattern"]);
    if (pattern) {
      const scope = path && path !== "." && path !== "./" ? ` · ${path}` : "";
      return `“${compact(pattern, 50)}”${scope}`;
    }
  }
  if (_name === "skill.read") {
    const slug = firstString(args, ["slug"]);
    return slug && !slug.startsWith("sk_") ? compact(slug, 80) : tr(locale, "技能详情");
  }
  if (_name === "time.now") {
    const timezone = firstString(args, ["timezone"]);
    return timezone ? tr(locale, "时区 {timezone}", { timezone }) : tr(locale, "本地时间");
  }
  if (_name === "demo.sleep") {
    const seconds = firstString(args, ["seconds"]);
    return seconds ? tr(locale, "等待 {seconds} 秒", { seconds }) : tr(locale, "等待");
  }
  if (_name === "web.search") {
    const query = firstString(args, ["query"]);
    if (query) return compact(query, 80);
  }
  if (_name === "artifact.read") {
    const artifactId = firstString(args, ["artifactId"]);
    if (artifactId) return compact(artifactId, 80);
  }
  if (_name === "shell.exec") {
    const command = firstString(args, ["cmd", "command"]);
    if (command) return compact(command, 80);
  }
  if (_name.startsWith("子智能体")) {
    const task = firstString(args, ["task"]);
    if (task) return compact(task, 80);
    const match = text.match(/"task"\s*:\s*"([^"]*)"/);
    if (match) return compact(match[1], 80);
  }
  if (path) return path;
  const generic = firstString(args, [
    "query", "task", "path", "name", "cmd", "slug", "artifactId",
  ]);
  if (generic) return compact(generic, 80);
  return text.length > 80 ? `${text.slice(0, 80)}…` : text;
}

function bytesLabel(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function formatListOutput(obj: Record<string, unknown>, locale: Locale = getLocale()): string {
  const items = Array.isArray(obj.items) ? obj.items : [];
  const lines = [tr(locale, "位置：{path}", { path: pathLabel(String(obj.path ?? ""), locale) })];
  if (!items.length) {
    lines.push(tr(locale, "内容：空文件夹"));
  } else {
    lines.push(tr(locale, "内容（{n} 项）：", { n: items.length }));
    for (const item of items.slice(0, 50)) {
      if (!item || typeof item !== "object") continue;
      const row = item as Record<string, unknown>;
      const isDir = row.type === "dir";
      const name = String(row.name ?? row.path ?? tr(locale, "未命名"));
      lines.push(
        `- ${name}${isDir
          ? tr(locale, "/（文件夹）")
          : tr(locale, "（{size}）", { size: bytesLabel(row.size) || tr(locale, "文件") })}`,
      );
    }
    if (items.length > 50) lines.push(tr(locale, "…另有 {n} 项", { n: items.length - 50 }));
  }
  if (obj.truncated) lines.push(tr(locale, "（结果已截断）"));
  return lines.join("\n");
}

/** Turn a tool result into readable text instead of raw JSON. */
export function formatOutput(name: string, value: unknown, locale: Locale = getLocale()): string {
  if (value == null) return "";
  if (typeof value === "string") return value;
  if (typeof value !== "object" || Array.isArray(value)) return compact(value);
  const obj = value as Record<string, unknown>;
  if (typeof obj.summary === "string") return obj.summary;
  if (name === "fs.list") return formatListOutput(obj, locale);
  if (name === "fs.read" || name === "artifact.read") {
    if (typeof obj.content === "string") return obj.content;
  }
  if (name === "fs.write") {
    const path = String(obj.path ?? "");
    const bytes = bytesLabel(obj.bytes);
    return tr(locale, "已写入 {path}{bytes}", {
      path: path || tr(locale, "文件"),
      bytes: bytes ? tr(locale, "（{size}）", { size: bytes }) : "",
    });
  }
  if (name === "fs.edit") {
    const path = String(obj.path ?? "");
    const count = Number(obj.replacements ?? 1);
    const bytes = bytesLabel(obj.bytes);
    const suffix = bytes ? `，${bytes}` : "";
    return tr(locale, "已修改 {path}（{count} 处{bytes}）", {
      path: path || tr(locale, "文件"), count, bytes: suffix,
    });
  }
  if (name === "fs.glob") {
    const items = Array.isArray(obj.items) ? obj.items : [];
    const pattern = String(obj.pattern ?? "");
    const lines = [pattern ? tr(locale, "匹配模式：{pattern}", { pattern }) : tr(locale, "查找文件")];
    if (!items.length) return `${lines[0]}\n${tr(locale, "没有找到匹配文件")}`;
    lines.push(tr(locale, "找到 {n} 项：", { n: items.length }));
    for (const item of items.slice(0, 30)) {
      if (!item || typeof item !== "object") continue;
      const row = item as Record<string, unknown>;
      const path = String(row.path ?? row.name ?? "");
      lines.push(`- ${path}${row.type === "dir" ? "/" : ""}`);
    }
    if (items.length > 30) lines.push(tr(locale, "…另有 {n} 项", { n: items.length - 30 }));
    return lines.join("\n");
  }
  if (name === "fs.grep") {
    const items = Array.isArray(obj.items) ? obj.items : [];
    const pattern = String(obj.pattern ?? "");
    const lines = [pattern ? tr(locale, "搜索内容：{pattern}", { pattern }) : tr(locale, "搜索文件内容")];
    if (!items.length) return `${lines[0]}\n${tr(locale, "没有找到匹配内容")}`;
    lines.push(tr(locale, "找到 {n} 处匹配：", { n: items.length }));
    for (const item of items.slice(0, 30)) {
      if (!item || typeof item !== "object") continue;
      const row = item as Record<string, unknown>;
      lines.push(`- ${row.path ?? ""}:${row.line ?? ""}  ${row.text ?? ""}`);
    }
    if (items.length > 30) lines.push(tr(locale, "…另有 {n} 处", { n: items.length - 30 }));
    return lines.join("\n");
  }
  if (name === "time.now") {
    const iso = String(obj.iso ?? "");
    const timezone = String(obj.timezone ?? "");
    return timezone ? `${iso}（${timezone}）` : iso;
  }
  if (name === "demo.sleep") {
    return tr(locale, "已等待 {seconds} 秒", { seconds: String(obj.slept_seconds ?? 0) });
  }
  if (name === "web.search") {
    const query = String(obj.query ?? "");
    const results = Array.isArray(obj.results) ? obj.results : [];
    const lines = [query ? tr(locale, "搜索：{query}", { query }) : tr(locale, "网页搜索")];
    if (typeof obj.message === "string" && obj.message) lines.push(obj.message);
    if (results.length) {
      lines.push(tr(locale, "找到 {n} 条结果：", { n: results.length }));
      for (const item of results.slice(0, 8)) {
        if (!item || typeof item !== "object") continue;
        const row = item as Record<string, unknown>;
        const title = String(row.title ?? row.url ?? tr(locale, "未命名结果"));
        lines.push(`- ${title}`);
        if (row.url) lines.push(`  ${String(row.url)}`);
        if (row.snippet) lines.push(`  ${compact(row.snippet, 160)}`);
      }
    } else if (!obj.message) {
      lines.push(tr(locale, "没有找到结果"));
    }
    return lines.join("\n");
  }
  return compact(value);
}

/** Map stable error codes to readable failure reasons for the tool card. */
export function formatToolError(value: unknown, locale: Locale = getLocale()): string {
  const raw = String(value ?? "").trim();
  const labels: Record<string, string> = {
    tool_disabled: tr(locale, "该工具当前未启用"),
    TOOL_PATH_DENIED: tr(locale, "路径不允许访问"),
    TOOL_NOT_FOUND: tr(locale, "未找到目标"),
    TOOL_ARGS_INVALID: tr(locale, "工具参数不正确"),
    TOOL_TIMEOUT: tr(locale, "工具执行超时"),
    TOOL_FAILED: tr(locale, "工具执行失败"),
    TOOL_OUTPUT_TOO_LARGE: tr(locale, "输出内容过大"),
    TOOL_CONTEXT: tr(locale, "缺少执行上下文"),
    VALIDATION_FAILED: tr(locale, "请求参数或地址未通过安全校验"),
    FORBIDDEN: tr(locale, "没有权限执行该操作"),
    NOT_FOUND: tr(locale, "未找到目标"),
  };
  if (labels[raw]) return labels[raw];
  if (raw.startsWith("TOOL_")) return tr(locale, "工具执行失败（{code}）", { code: raw });
  return raw || tr(locale, "工具执行失败");
}

/**
 * Group tool events and KB evidence by turn. Steps keep trace order; a
 * completed/failed event closes the matching started step.
 */
export function summarizeTrace(
  items: TraceEvent[] | undefined,
  locale: Locale = getLocale(),
): Map<string, TurnTrace> {
  const byTurn = new Map<string, TurnTrace>();
  const started = new Map<string, number>();
  const open = new Map<string, { turnId: string; step: ToolStep; startedAt: number }>();
  // delegate call id -> child tool call prefix ("<callId>_sub")
  const childParents = new Map<string, { turnId: string; step: ToolStep }>();

  const ensure = (turnId: string): TurnTrace => {
    let trace = byTurn.get(turnId);
    if (!trace) {
      trace = { steps: [], files: [], citations: [] };
      byTurn.set(turnId, trace);
    }
    return trace;
  };

  /** Edit/regenerate reuses the same turn_id for a new run; old attempts
   * stay in the append-only event log, so discard their decorations before
   * rendering the new attempt. */
  const resetTurn = (turnId: string): TurnTrace => {
    const trace = ensure(turnId);
    trace.model = undefined;
    trace.mode = undefined;
    trace.finished = false;
    trace.durationMs = undefined;
    trace.steps = [];
    trace.files = [];
    trace.citations = [];
    started.delete(turnId);
    for (const [callId, entry] of open) {
      if (entry.turnId === turnId) open.delete(callId);
    }
    for (const [prefix, entry] of childParents) {
      if (entry.turnId === turnId) childParents.delete(prefix);
    }
    return trace;
  };

  for (const event of items ?? []) {
    const turnId = turnOf(event);
    if (!turnId) continue;
    const payload = payloadOf(event);

    if (event.type === "turn.requeued") {
      resetTurn(turnId);
      continue;
    }
    if (event.type === "turn.started") {
      const trace = resetTurn(turnId);
      trace.model = String(payload.model ?? "");
      const mode = String(payload.mode ?? "act");
      if (mode === "ask" || mode === "plan") trace.mode = mode;
      started.set(turnId, event.ts);
      continue;
    }
    if (event.type === "turn.finished") {
      const trace = ensure(turnId);
      trace.finished = true;
      const start = started.get(turnId);
      if (start !== undefined && event.ts > start) {
        trace.durationMs = (event.ts - start) * 1000;
      }
      continue;
    }
    if (event.type === "context.knowledge") {
      const trace = ensure(turnId);
      const citations = Array.isArray(payload.citations) ? payload.citations : [];
      for (const item of citations) {
        if (typeof item !== "object" || item === null) continue;
        const row = item as Record<string, unknown>;
        trace.citations.push({
          kb: String(row.kb ?? ""),
          doc: String(row.doc ?? ""),
          heading: row.heading ? String(row.heading) : undefined,
          score: typeof row.score === "number" ? row.score : undefined,
          kbId: typeof row.kbId === "string" ? row.kbId : undefined,
          docId: typeof row.docId === "string" ? row.docId : undefined,
          chunkId: typeof row.chunkId === "string" ? row.chunkId : undefined,
          span: Array.isArray(row.span)
            && row.span.length === 2
            && row.span.every((value) => typeof value === "number")
            ? [row.span[0] as number, row.span[1] as number]
            : undefined,
        });
      }
      continue;
    }

    if (event.type === "subagent.started") {
      const callId = String(payload.tool_call_id ?? "");
      const entry = open.get(callId);
      if (entry) {
        entry.step.subagent = {
          name: String(payload.agent_name ?? tr(locale, "子智能体")),
          model: payload.model ? String(payload.model) : undefined,
        };
        childParents.set(`${callId}_sub`, { turnId, step: entry.step });
      }
      continue;
    }

    if (event.type === "subagent.completed" || event.type === "subagent.cancelled") {
      const callId = String(payload.tool_call_id ?? "");
      const entry = open.get(callId);
      const step = entry?.step ?? ensure(turnId).steps.find((item) => item.id === callId);
      if (step) {
        const usage = payload.usage;
        const meta = step.subagent ?? { name: String(payload.agent_name ?? tr(locale, "子智能体")) };
        step.subagent = {
          ...meta,
          rounds: typeof payload.rounds === "number" ? payload.rounds : meta.rounds,
          inputTokens: usage && typeof usage === "object"
            ? Number((usage as Record<string, unknown>).input_tokens ?? 0) || undefined
            : meta.inputTokens,
          outputTokens: usage && typeof usage === "object"
            ? Number((usage as Record<string, unknown>).output_tokens ?? 0) || undefined
            : meta.outputTokens,
        };
      }
      continue;
    }

    if (event.type === "tool.started") {
      const callId = String(payload.tool_call_id ?? event.seq);
      const name = String(payload.name ?? "tool");
      const args = String(payload.args_preview ?? "");
      const step: ToolStep = {
        id: callId, name, args: formatArgs(name, args, locale), status: "running",
        runId: event.runId ?? undefined,
      };
      let parent: ToolStep | undefined;
      for (const [prefix, candidate] of childParents) {
        if (callId.startsWith(prefix)) {
          parent = candidate.step;
          break;
        }
      }
      if (parent) {
        parent.children = [...(parent.children ?? []), step];
      } else {
        ensure(turnId).steps.push(step);
      }
      open.set(callId, { turnId, step, startedAt: event.ts });
      continue;
    }

    if (
      event.type === "tool.completed"
      || event.type === "tool.failed"
      || event.type === "tool.indeterminate"
    ) {
      const callId = String(payload.tool_call_id ?? "");
      const entry = open.get(callId);
      if (!entry) continue;
      open.delete(callId);
      const step = entry.step;
      step.status = event.type === "tool.completed"
        ? "ok"
        : event.type === "tool.indeterminate" ? "indeterminate" : "failed";
      step.output = event.type === "tool.completed"
        ? formatOutput(step.name, payload.output, locale)
        : formatToolError(
          payload.message
            ?? payload.code
            ?? tr(
              locale,
              event.type === "tool.indeterminate" ? "工具结果未知" : "工具执行失败",
            ),
          locale,
        );
      if (event.type === "tool.completed") {
        step.ui = parseToolUi(payload.output) ?? undefined;
      }
      const seconds = event.ts - entry.startedAt;
      if (seconds > 0) step.durationMs = seconds * 1000;

      if (step.name === "fs.write" && step.status === "ok") {
        const path = pathOf(step.args) ?? step.args;
        const trace = ensure(entry.turnId);
        let bytes: number | undefined;
        if (typeof payload.output === "object" && payload.output !== null) {
          const value = (payload.output as Record<string, unknown>).bytes;
          if (typeof value === "number") bytes = value;
        }
        if (path) trace.files.push({ path, bytes });
      }
    }
  }
  return byTurn;
}

export function traceFor(
  byTurn: Map<string, TurnTrace>, turnId: string | null | undefined,
): TurnTrace {
  if (!turnId) return EMPTY;
  return byTurn.get(turnId) ?? EMPTY;
}
