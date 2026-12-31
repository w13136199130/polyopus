import { memo, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import type { ChatStreamSnapshot } from "../streamStore";
import { mergeHistory } from "../merge-history";
import {
  citationTarget, summarizeTrace, toolLabel, traceFor,
  type Citation, type ToolStep, type TurnTrace,
} from "../message-trace";
import type {
  AttentionItem, Message, SkillUsageEntry, TraceEvent,
} from "@/lib/api/wire";
import { ApprovalCard } from "@/components/attention/ApprovalCard";
import { ChatTaskCard } from "./ChatTaskCard";
import { MarkdownView } from "@/components/markdown/MarkdownView";
import { workspaceDownloadUrl } from "@/lib/api/endpoints";
import icons, { type IconName } from "@/layouts/icons";
import { formatAnswers, parseAskContent, type AskQuestion } from "../ask-format";
import { followUpPrompts } from "./nextPrompts";
import { skillUsageReasonLabel } from "@/features/skills/display";
import { ToolResultRenderer } from "@/features/tools/ToolResultRenderer";
import { getLocale, useLocale } from "@/lib/i18n";
import { chatText, useChatT } from "@/lib/chatI18n";
import { ConversationScrollRail } from "./ConversationScrollRail";
import styles from "./MessageList.module.css";

interface Props {
  messages: Message[] | undefined;
  snapshot: ChatStreamSnapshot;
  onScrollRef: (node: HTMLDivElement | null) => void;
  /** Welcome quick-start card was clicked (prototype 欢迎页). */
  onQuickPrompt?: (prompt: string) => void;
  /** Event tail for tool steps, file changes and KB citations. */
  trace?: TraceEvent[];
  agentName?: string;
  onFollowUp?: (action: "trace" | "share") => void;
  onNotice?: (message: string) => void;
  onRegenerate?: (turnId: string) => void;
  /** Continue a length-truncated answer from where it stopped. */
  onContinue?: (turnId: string) => void;
  /** Single-step retry: re-run one failed tool call of the newest turn and
   *  continue the answer from its result (G-CHAT-04). */
  onRetryStep?: (step: ToolStep) => void;
  /** A knowledge citation chip was clicked: open its source chunk. */
  onOpenCitation?: (citation: Citation) => void;
  onBranch?: (message: Message) => void;
  onEditMessage?: (message: Message, content: string) => void;
  /** A turn is still running: hide edit/regenerate/branch until it ends. */
  turnActive?: boolean;
  /** Editing/regenerating only makes sense for the newest turn. */
  latestTurnId?: string | null;
  /** Shared conversation: approvals are visible but not answerable here. */
  readOnly?: boolean;
  /** Pending approvals for this turn live inside the scroll flow. */
  approvals?: AttentionItem[];
  approvalBusy?: boolean;
  onApprovalAnswer?: (
    attentionId: string,
    decision: "approve" | "approve_session" | "deny",
  ) => void;
  /** Ask/Plan cards: skip clarification or execute the plan in Act mode. */
  onModeAction?: (
    action: "skip_ask" | "create_ticket" | "answer_ask",
    payload?: string,
  ) => void;
  /** turnId → ticketId persisted in thread settings. */
  taskCards?: Record<string, string>;
  /** Workspace scope for file preview/download from the file card. */
  workspaceScope?: string;
  onPreviewFile?: (path: string) => void;
  /** Turns whose "建议创建任务" card the user ignored (thread settings). */
  dismissedTaskTurns?: string[];
  onDismissTaskCard?: (turnId: string) => void;
  onCreateTask?: (turnId: string, title: string, content: string) => Promise<void>;
  onOpenTicket?: (ticketId: string) => void;
}

const QUICK_PROMPTS: Array<[string, string, IconName]> = [
  ["排查一个登录超时", "从问题描述开始，先读代码再改", "shield"],
  ["整理本周发布记录", "从来源消息和工单汇总", "inbox"],
  ["回答发布流程问题", "先查知识库运维手册再回答", "book"],
  ["写一个导出接口", "从一句话需求创建任务", "puzzle"],
];

const SIDE_EFFECT_TOOLS = new Set([
  "fs.write", "fs.delete", "shell.exec", "git.push", "http.post",
]);

interface BubbleAttachment {
  attachmentId: string;
  name: string;
  mime: string;
  size: number;
  url: string;
  displayUrl: string;
  width?: number | null;
  height?: number | null;
  resized?: boolean;
}

interface Bubble {
  key: string;
  role: "user" | "assistant" | "system";
  content: string;
  finishReason?: string;
  streaming?: boolean;
  turnId?: string | null;
  createdAt?: number;
  reasoning?: string;
  attachments?: BubbleAttachment[];
  usedSkills?: SkillUsageEntry[];
}

function attachmentsOf(blocks?: Message["blocks"]): BubbleAttachment[] {
  if (!blocks?.length) return [];
  return blocks
    .filter((block) => block.type === "file" && block.attachmentId)
    .map((block) => {
      const url = String(block.url ?? `/api/v1/attachments/${block.attachmentId}`);
      return {
        attachmentId: String(block.attachmentId),
        name: String(block.name ?? block.filename ?? chatText("附件")),
        mime: String(block.mime ?? "application/octet-stream"),
        size: Number(block.size ?? 0),
        url,
        displayUrl: String(block.displayUrl ?? url),
        width: typeof block.width === "number" ? block.width : null,
        height: typeof block.height === "number" ? block.height : null,
        resized: Boolean(block.resized),
      };
    });
}

function buildBubbles(
  messages: Message[] | undefined,
  snapshot: ChatStreamSnapshot,
): Bubble[] {
  const merged = mergeHistory(messages ?? [], {
    turnId: snapshot.turnId,
    userMessageId: snapshot.userMessageId,
    text: snapshot.text,
    status: snapshot.status,
  });
  const liveActive = Boolean(
    snapshot.turnId &&
    (snapshot.status === "streaming" || snapshot.status === "waiting_approval"
      || snapshot.status === "error" || snapshot.status === "failed"),
  );
  const bubbles: Bubble[] = merged.messages
    .map((message) => {
      const projectionReasoning = message.blocks
        ?.filter((block) => block.type === "reasoning")
        .map((block) => block.text ?? "")
        .join("") ?? "";
      // The projection row for the active turn can arrive before (or without)
      // blocks: keep rendering it as live so reasoning and the pending cursor
      // are never hidden until message.completed.
      const liveAssistant = Boolean(
        liveActive &&
        snapshot.turnId &&
        message.role === "assistant" &&
        message.turnId === snapshot.turnId,
      );
      return {
        key: message.messageId,
        role: message.role === "assistant"
          ? ("assistant" as const)
          : message.role === "system"
            ? ("system" as const)
            : ("user" as const),
        content: message.content,
        finishReason: message.role === "assistant"
          && message.turnId === snapshot.turnId
          && snapshot.finishReason
          ? snapshot.finishReason
          : message.finishReason,
        turnId: message.turnId,
        createdAt: message.createdAt,
        streaming: liveAssistant && snapshot.status === "streaming"
          ? true : undefined,
        reasoning: liveAssistant && snapshot.reasoning
          ? snapshot.reasoning
          : projectionReasoning,
        attachments: attachmentsOf(message.blocks),
        usedSkills: message.usedSkills ?? [],
      };
    });

  // optimistic user bubble until the projection confirms it
  if (snapshot.pendingUser) {
    bubbles.push({
      key: snapshot.pendingUser.id,
      role: "user",
      content: snapshot.pendingUser.content,
    });
    // Immediate assistant reaction: the turn POST / worker / model TTFT can
    // take seconds; show a live placeholder as soon as the user hits send.
    if (snapshot.status === "optimistic") {
      bubbles.push({
        key: "optimistic-assistant",
        role: "assistant",
        content: "",
        streaming: true,
        turnId: null,
      });
    }
  }

  // Live tail: mergeHistory drops this when the same turn already has a
  // projected assistant row (richer side wins), so two streaming bubbles can
  // never render for one turn.
  if (snapshot.turnId && liveActive) {
    const hasAssistantRow = merged.messages.some(
      (message) =>
        message.turnId === snapshot.turnId && message.role === "assistant",
    );
    if (
      (snapshot.status === "streaming" || snapshot.status === "error"
        || snapshot.status === "failed")
      && !hasAssistantRow
      && (merged.liveText || snapshot.reasoning
        || snapshot.status === "streaming")
    ) {
      bubbles.push({
        key: `${snapshot.turnId}-live`,
        role: "assistant",
        content: merged.liveText,
        finishReason: snapshot.finishReason,
        streaming: snapshot.status === "streaming" ? true : undefined,
        turnId: snapshot.turnId,
        reasoning: snapshot.reasoning,
      });
    } else if (
      snapshot.status === "waiting_approval" &&
      !hasAssistantRow
    ) {
      bubbles.push({
        key: `${snapshot.turnId ?? "waiting"}-placeholder`,
        role: "assistant",
        content: chatText("已暂停，等待审批…"),
        turnId: snapshot.turnId,
      });
    }
  }

  return bubbles;
}

function clock(ts?: number): string {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString(
    getLocale() === "en-US" ? "en-US" : "zh-CN",
    {
    hour: "2-digit",
    minute: "2-digit",
    },
  );
}

function duration(ms?: number): string {
  if (!ms) return "";
  return ms < 1000 ? "<1s" : `${(ms / 1000).toFixed(1)}s`;
}

async function copyText(text: string, onNotice?: (message: string) => void) {
  try {
    await navigator.clipboard.writeText(text);
    onNotice?.(chatText("已复制到剪贴板。"));
  } catch {
    onNotice?.(chatText("复制失败，请手动选择文本。"));
  }
}

function Steps({ trace }: { trace: TurnTrace }) {
  const ct = useChatT();
  const locale = getLocale() === "en-US" ? "en" : "zh";
  if (!trace.model && !trace.steps.length) return null;
  return (
    <div className={styles.process}>
      {trace.model ? (
        <div className={styles.step}>
          <span
            className={`${styles.stepIcon} ${
              trace.finished ? styles.stepOk : styles.stepRun
            }`}
            aria-hidden="true"
          >
            {trace.finished ? "✓" : "◌"}
          </span>
          <b>{ct("模型")}</b>
          <span className={styles.stepArg}>{trace.model}</span>
          {trace.durationMs ? (
            <span className={styles.stepTime}>{duration(trace.durationMs)}</span>
          ) : null}
        </div>
      ) : null}
      {trace.steps.map((step) => (
        <div key={step.id} className={styles.step}>
          <span
            className={`${styles.stepIcon} ${
              step.status === "failed"
                ? styles.stepFail
                : step.status === "running" || step.status === "indeterminate"
                  ? styles.stepRun
                  : styles.stepOk
            }`}
            aria-hidden="true"
          >
            {step.status === "failed"
              ? "×"
              : step.status === "running"
                ? "◌"
                : step.status === "indeterminate" ? "?" : "✓"}
          </span>
          <b>{toolLabel(step.name, locale)}</b>
          <span className={styles.stepArg}>{step.args}</span>
          {step.durationMs ? (
            <span className={styles.stepTime}>{duration(step.durationMs)}</span>
          ) : null}
        </div>
      ))}
    </div>
  );
}

/** One compact row per tool call (prototype tool row), each expandable. */
function ToolCard({
  trace, onRetry,
}: {
  trace: TurnTrace;
  /** Offered for a failed call when the turn can still be re-run. */
  onRetry?: (step: ToolStep) => void;
}) {
  const ct = useChatT();
  if (!trace.steps.length) return null;
  const locale = getLocale() === "en-US" ? "en" : "zh";
  return (
    <div className={styles.toolList} data-testid="tool-card">
      {trace.steps.map((step) => (
        <details key={step.id} className={styles.toolCard}>
          <summary className={styles.toolHead}>
            <span className={styles.toolIcon} aria-hidden="true">▸</span>
            <b title={step.name === toolLabel(step.name, locale) ? undefined : ct("工具：{name}", { name: step.name })}>
              {toolLabel(step.name, locale)}
            </b>
            <span className={styles.toolArg}>{step.args}</span>
            <span className={styles.spacer} />
            {step.status === "failed" && onRetry ? (
              <button
                type="button"
                className={styles.toolRetry}
                data-testid="step-retry"
                title={ct("只重跑这一步，并从它的结果继续回答")}
                // Inside <summary>: keep the click from toggling the details.
                onClick={(event) => {
                  event.preventDefault();
                  event.stopPropagation();
                  onRetry(step);
                }}
              >
                {ct("重试此步")}
              </button>
            ) : null}
            {step.durationMs ? (
              <span className={styles.toolTime}>{duration(step.durationMs)}</span>
            ) : null}
            <span
              className={`${styles.toolStatus} ${
                step.status === "failed"
                  ? styles.toolBad
                  : step.status === "running" || step.status === "indeterminate"
                    ? styles.toolRun : styles.toolOk
              }`}
            >
              {step.status === "failed"
                ? ct("失败")
                : step.status === "running"
                  ? ct("运行中")
                  : step.status === "indeterminate" ? ct("结果未知") : ct("完成")}
            </span>
          </summary>
          {step.subagent ? (
            <div className={styles.toolSubMeta}>
              <span>{step.subagent.name}</span>
              {step.subagent.model ? <span>· {step.subagent.model}</span> : null}
              {step.subagent.rounds ? <span>· {ct("{n} 轮", { n: step.subagent.rounds })}</span> : null}
              {(step.subagent.inputTokens || step.subagent.outputTokens) ? (
                <span>
                  · {(step.subagent.inputTokens ?? 0) + (step.subagent.outputTokens ?? 0)} tokens
                </span>
              ) : null}
            </div>
          ) : null}
          {step.children?.length ? (
            <div className={styles.toolChildren}>
              {step.children.map((child) => (
                <details key={child.id} className={styles.toolChild}>
                  <summary className={styles.toolChildHead}>
                    <b title={child.name === toolLabel(child.name, locale) ? undefined : ct("工具：{name}", { name: child.name })}>
                      {toolLabel(child.name, locale)}
                    </b>
                    <span>{child.args}</span>
                    <span className={styles.spacer} />
                    {child.durationMs ? <span>{duration(child.durationMs)}</span> : null}
                    <span
                      className={`${styles.toolStatus} ${
                        child.status === "failed"
                          ? styles.toolBad
                          : child.status === "running" || child.status === "indeterminate"
                            ? styles.toolRun : styles.toolOk
                      }`}
                    >
                      {child.status === "failed"
                        ? ct("失败")
                        : child.status === "running"
                          ? ct("运行中")
                          : child.status === "indeterminate" ? ct("结果未知") : ct("完成")}
                    </span>
                  </summary>
                  <ToolResultRenderer
                    spec={child.ui}
                    callId={child.id}
                    toolName={child.name}
                    className={styles.toolRenderer}
                    fallback={
                      <pre className={styles.toolBody}>{child.output || ct("（无输出）")}</pre>
                    }
                  />
                </details>
              ))}
            </div>
          ) : null}
          <ToolResultRenderer
            spec={step.ui}
            callId={step.id}
            toolName={step.name}
            className={styles.toolRenderer}
            fallback={
              <pre className={styles.toolBody}>{step.output || ct("（无输出）")}</pre>
            }
          />
        </details>
      ))}
    </div>
  );
}

function FileCard({
  trace, scope, onPreview,
}: {
  trace: TurnTrace;
  scope?: string;
  onPreview?: (path: string) => void;
}) {
  const ct = useChatT();
  if (!trace.files.length) return null;
  return (
    <div className={styles.fileCard} data-testid="file-card">
      <div className={styles.fileHead}>
        <b>{ct("文件改动 · {n} 个文件", { n: trace.files.length })}</b>
        <span className={styles.spacer} />
        <span className={styles.hint}>{ct("已写入工作区")}</span>
      </div>
      {trace.files.map((file) => (
        <div key={file.path} className={styles.fileRow}>
          <span className={styles.fileBadge}>W</span>
          <span className={styles.fileName}>{file.path}</span>
          <span className={styles.spacer} />
          {file.bytes ? <span className={styles.hint}>{file.bytes} B</span> : null}
          <button
            type="button"
            className={styles.fileAction}
            title={ct("预览")}
            aria-label={ct("预览 {path}", { path: file.path })}
            onClick={() => onPreview?.(file.path)}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
              <circle cx="12" cy="12" r="3" />
            </svg>
          </button>
          {scope ? (
            <a
              className={styles.fileAction}
              href={workspaceDownloadUrl(scope, file.path)}
              download
              title={ct("下载")}
              aria-label={ct("下载 {path}", { path: file.path })}
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M12 3v12M7 10l5 5 5-5M5 21h14" />
              </svg>
            </a>
          ) : null}
        </div>
      ))}
    </div>
  );
}

function SkillUsage({ skills }: { skills?: SkillUsageEntry[] }) {
  const ct = useChatT();
  if (!skills?.length) return null;
  return (
    <div className={styles.skillUsage} data-testid="message-skills">
      <span className={styles.hint}>{ct("本轮技能")}</span>
      {skills.map((skill) => (
        <Link
          key={skill.skillId}
          className={styles.skillChip}
          to={`/personalization?tab=skills&skill=${encodeURIComponent(skill.skillId)}`}
          title={`${skill.skillName} · ${skillUsageReasonLabel(skill.reason)}`}
          data-testid="message-skill-chip"
        >
          ✧ {skill.skillName}
        </Link>
      ))}
    </div>
  );
}

function Citations({
  trace, onOpen,
}: {
  trace: TurnTrace;
  /** Chips that know their chunk jump to it; older ones stay plain text. */
  onOpen?: (citation: Citation) => void;
}) {
  const ct = useChatT();
  if (!trace.citations.length) return null;
  return (
    <div className={styles.citations} data-testid="citations">
      <span className={styles.hint}>{ct("引用")}</span>
      {trace.citations.map((item) => {
        const label = (
          <>
            ◇ {item.kb}
            {item.doc ? ` · ${item.doc}` : ""}
            {item.heading ? ` · ${item.heading}` : ""}
          </>
        );
        const score = item.score !== undefined ? `score ${item.score}` : undefined;
        const key = `${item.kb}-${item.doc}-${item.heading ?? ""}-${item.chunkId ?? ""}`;
        if (onOpen && citationTarget(item)) {
          return (
            <button
              key={key}
              type="button"
              className={styles.citeButton}
              data-testid="citation-chip"
              title={score ? ct("查看原文 · {score}", { score }) : ct("查看原文")}
              onClick={() => onOpen(item)}
            >
              {label}
            </button>
          );
        }
        return (
          <span key={key} className={styles.citeTag} title={score}>
            {label}
          </span>
        );
      })}
    </div>
  );
}

function AskQuestions({
  questions, onSubmit, onSkip,
}: {
  questions: AskQuestion[];
  onSubmit: (text: string) => void;
  onSkip: () => void;
}) {
  const ct = useChatT();
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const any = Object.values(answers).some((value) => value.trim());
  return (
    <div className={styles.askCard} data-testid="ask-questions">
      <div className={styles.askHead}>
        <b>{ct("请确认")}</b>
        <span>{ct("回答后继续；也可以跳过直接执行")}</span>
      </div>
      {questions.map((question) => (
        <div key={question.id} className={styles.askQuestion}>
          <span className={styles.askLabel}>{question.question}</span>
          {question.options.length ? (
            <div className={styles.askOptions}>
              {question.options.map((option) => (
                <button
                  key={option}
                  type="button"
                  className={`${styles.askOption} ${
                    answers[question.id] === option ? styles.askOptionOn : ""
                  }`}
                  onClick={() =>
                    setAnswers((current) => ({ ...current, [question.id]: option }))}
                >
                  {option}
                </button>
              ))}
            </div>
          ) : null}
          <input
            className={styles.askInput}
            aria-label={ct("回答：{question}", { question: question.question })}
            placeholder={ct("其他补充…")}
            value={answers[question.id] ?? ""}
            onChange={(event) =>
              setAnswers((current) => ({
                ...current, [question.id]: event.target.value,
              }))}
          />
        </div>
      ))}
      <div className={styles.askActions}>
        <button type="button" className={styles.modeActionSecondary} onClick={onSkip}>
          {ct("跳过并执行")}
        </button>
        <button
          type="button"
          className={styles.modeAction}
          disabled={!any}
          data-testid="ask-submit"
          onClick={() => onSubmit(formatAnswers(questions, answers))}
        >
          {ct("提交回答")}
        </button>
      </div>
    </div>
  );
}

function ModeCard({
  mode, content, onAction,
}: {
  mode: "ask" | "plan";
  content: string;
  onAction?: (
    action: "skip_ask" | "create_ticket",
    payload?: string,
  ) => void;
}) {
  const ct = useChatT();
  return (
    <div className={styles.modeCard} data-testid={`mode-card-${mode}`}>
      <span className={styles.modeIcon} aria-hidden="true">
        {mode === "plan" ? "◇" : "?"}
      </span>
      <div className={styles.modeText}>
        <b>{mode === "plan" ? ct("计划已生成") : ct("需要先澄清")}</b>
        <span>
          {mode === "plan"
            ? ct("Plan 模式仅用只读工具收集证据；请在计划卡确认 plan_id 与 revision 后执行。")
            : ct("Ask 模式先向你确认需求，未执行工具；可直接在输入框补充。")}
        </span>
      </div>
      {mode === "plan" ? (
        <button
          type="button"
          className={styles.modeActionSecondary}
          data-testid="mode-ticket"
          onClick={() => onAction?.("create_ticket", content)}
        >
          {ct("转为任务")}
        </button>
      ) : null}
      {mode === "plan" ? null : (
        <button
          type="button"
          className={styles.modeAction}
          data-testid="mode-skip"
          onClick={() => onAction?.("skip_ask", content)}
        >
          {ct("跳过并执行")}
        </button>
      )}
    </div>
  );
}

function Thinking({ text, streaming }: { text?: string; streaming?: boolean }) {
  const ct = useChatT();
  if (!text?.trim()) return null;
  return (
    <details className={styles.thinking} open={streaming || undefined}>
      <summary>
        <span className={styles.thinkingDot} aria-hidden="true" />
        {streaming ? ct("思考中…") : ct("思考过程")}
      </summary>
      <pre className={styles.thinkingBody}>{text}</pre>
    </details>
  );
}

/** Immediate "working" feedback while waiting for the first token. */
function Generating() {
  const ct = useChatT();
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(
      () => setSeconds((value) => value + 1),
      1000,
    );
    return () => window.clearInterval(timer);
  }, []);
  return (
    <span
      className={styles.generating}
      role="status"
      aria-live="polite"
      data-testid="generating-indicator"
    >
      <span className={styles.generatingDots} aria-hidden="true">
        <i /><i /><i />
      </span>
      <span>{ct("生成中 · {seconds}s", { seconds })}</span>
    </span>
  );
}

const UserRow = memo(function UserRow({
  bubble, onNotice, onEditMessage, turnActive, latestTurnId,
}: {
  bubble: Bubble;
  onNotice?: (message: string) => void;
  onEditMessage?: (message: Message, content: string) => void;
  /** A turn is still running: hide edit/regenerate/branch until it ends. */
  turnActive?: boolean;
  /** Editing/regenerating only makes sense for the newest turn. */
  latestTurnId?: string | null;
}) {
  const ct = useChatT();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(bubble.content);
  const message: Message = {
    messageId: bubble.key,
    threadId: "",
    turnId: bubble.turnId ?? "",
    role: "user",
    content: bubble.content,
    status: "completed",
    seq: 0,
    createdAt: bubble.createdAt ?? 0,
  };
  return (
    <div className={`${styles.row} ${styles.userRow}`} data-testid="bubble-user">
      <span className={`${styles.avatar} ${styles.avatarUser}`} aria-hidden="true">{ct("我")}</span>
      <div className={styles.body}>
        <div className={styles.meta}>
          <span className={styles.time}>{ct("你")} · {clock(bubble.createdAt)}</span>
        </div>
        {editing ? (
          <div className={styles.editBox}>
            <textarea
              aria-label={ct("编辑消息")}
              value={draft}
              rows={3}
              onChange={(event) => setDraft(event.target.value)}
            />
            <div className={styles.editActions}>
              <button type="button" onClick={() => setEditing(false)}>{ct("取消")}</button>
              <button
                type="button"
                className={styles.editSave}
                disabled={!draft.trim()}
                onClick={() => {
                  onEditMessage?.(message, draft.trim());
                  setEditing(false);
                }}
              >
                {ct("保存并重新发送")}
              </button>
            </div>
          </div>
        ) : bubble.content.trim() ? (
          <div className={styles.userBubble}>{bubble.content}</div>
        ) : null}
        {!editing && bubble.attachments?.length ? (
          <div className={styles.attachments} data-testid="message-attachments">
            {bubble.attachments.map((file) => (
              <a
                key={file.attachmentId}
                className={
                  file.mime.startsWith("image/")
                    ? styles.attachmentImage
                    : styles.attachmentChip
                }
                href={file.url}
                target="_blank"
                rel="noreferrer"
                title={
                  `${file.mime} · ${file.size} B` +
                  (file.width && file.height
                    ? ` · ${file.width}×${file.height}`
                    : "") +
                  (file.resized ? ` · ${ct("缩略图")}` : "")
                }
              >
                {file.mime.startsWith("image/") ? (
                  <img
                    className={styles.attachmentThumb}
                    src={file.displayUrl}
                    alt={file.name}
                    loading="lazy"
                    data-testid="attachment-thumb"
                  />
                ) : (
                  <>▤ {file.name}</>
                )}
              </a>
            ))}
          </div>
        ) : null}
        {!editing ? (
          <div className={styles.msgTools}>
            <button
              type="button"
              title={ct("复制")}
              onClick={() => void copyText(bubble.content, onNotice)}
            >
              ⧉
            </button>
            {onEditMessage && !turnActive && bubble.turnId === latestTurnId ? (
              <button
                type="button"
                title={ct("编辑并重新发送")}
                aria-label={ct("编辑消息")}
                onClick={() => {
                  setDraft(bubble.content);
                  setEditing(true);
                }}
              >
                ✎
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
});

const AssistantRow = memo(function AssistantRow({
  bubble, trace, agentName, onNotice, onRegenerate, onRetryStep, onOpenCitation,
  onBranch, onContinue, turnActive,
  latestTurnId, onModeAction, taskCard, onCreateTask, onDismissTask, onOpenTicket,
  workspaceScope, onPreviewFile,
}: {
  bubble: Bubble;
  trace: TurnTrace;
  agentName: string;
  onNotice?: (message: string) => void;
  onRegenerate?: (turnId: string) => void;
  onContinue?: (turnId: string) => void;
  onRetryStep?: (step: ToolStep) => void;
  onOpenCitation?: (citation: Citation) => void;
  onBranch?: (message: Message) => void;
  turnActive?: boolean;
  latestTurnId?: string | null;
  onModeAction?: (
    action: "skip_ask" | "create_ticket" | "answer_ask",
    payload?: string,
  ) => void;
  taskCard?: {
    ticketId?: string;
    suggested: boolean;
    dismissed?: boolean;
    title: string;
    content: string;
  };
  onCreateTask?: (turnId: string, title: string, content: string) => Promise<void>;
  onDismissTask?: () => void;
  onOpenTicket?: (ticketId: string) => void;
  workspaceScope?: string;
  onPreviewFile?: (path: string) => void;
}) {
  const ct = useChatT();
  const ask = !bubble.streaming && trace.mode === "ask"
    ? parseAskContent(bubble.content)
    : null;
  const body = ask?.questions.length ? ask.cleanText : bubble.content;
  const message: Message = {
    messageId: bubble.key,
    threadId: "",
    turnId: bubble.turnId ?? "",
    role: "assistant",
    content: bubble.content,
    status: bubble.streaming ? "streaming" : "completed",
    seq: 0,
    createdAt: bubble.createdAt ?? 0,
  };
  return (
    <div className={styles.row} data-testid="bubble-assistant">
      <span className={styles.avatar} aria-hidden="true">
        {agentName && agentName !== ct("默认助手")
          ? agentName.slice(0, 1).toUpperCase()
          : "P"}
      </span>
      <div className={styles.body}>
        <div className={styles.meta}>
          <span className={styles.name}>{agentName || ct("助手")}</span>
          <span className={styles.time}>{clock(bubble.createdAt)}</span>
        </div>
        <Thinking text={bubble.reasoning} streaming={bubble.streaming} />
        <Steps trace={trace} />
        <div
          className={`${styles.assistantText} ${bubble.streaming ? styles.streaming : ""}`}
          data-testid="assistant-text"
        >
          {body.trim() ? (
            <MarkdownView content={body} compact />
          ) : bubble.streaming ? (
            <Generating />
          ) : null}
        </div>
        {bubble.finishReason === "length" ? (
          <div
            className={styles.truncated}
            data-testid="truncated-banner"
            role="status"
          >
            <span>{ct("回答已达到输出上限，内容已截断。")}</span>
            {onContinue && bubble.turnId === latestTurnId && !turnActive ? (
              <button
                type="button"
                data-testid="continue-generating"
                onClick={() => onContinue(bubble.turnId as string)}
              >
                {ct("继续生成")}
              </button>
            ) : null}
          </div>
        ) : null}
        {!bubble.streaming && ask?.questions.length ? (
          <AskQuestions
            questions={ask.questions}
            onSubmit={(text) => onModeAction?.("answer_ask", text)}
            onSkip={() => onModeAction?.("skip_ask")}
          />
        ) : !bubble.streaming && trace.mode && trace.mode !== "act" ? (
          <ModeCard
            mode={trace.mode}
            content={bubble.content}
            onAction={onModeAction}
          />
        ) : null}
        <ToolCard
          trace={trace}
          // Like regenerate: only the newest idle turn can be continued.
          onRetry={
            onRetryStep && bubble.turnId === latestTurnId && !turnActive
              ? onRetryStep
              : undefined
          }
        />
        <FileCard
          trace={trace}
          scope={workspaceScope}
          onPreview={onPreviewFile}
        />
        <Citations trace={trace} onOpen={onOpenCitation} />
        <SkillUsage skills={bubble.usedSkills} />
        {taskCard && bubble.turnId && onCreateTask && onOpenTicket ? (
          <ChatTaskCard
            ticketId={taskCard.ticketId}
            suggested={taskCard.suggested}
            dismissed={taskCard.dismissed}
            title={taskCard.title}
            content={taskCard.content}
            onCreate={() => onCreateTask(bubble.turnId as string, taskCard.title, taskCard.content)}
            onDismiss={onDismissTask}
            onOpen={onOpenTicket}
          />
        ) : null}
        {!bubble.streaming ? (
          <div className={styles.msgTools}>
            <button
              type="button"
              title={ct("复制")}
              aria-label={ct("复制回答")}
              onClick={() => void copyText(bubble.content, onNotice)}
            >
              ⧉
            </button>
            {onRegenerate && bubble.turnId === latestTurnId && !turnActive ? (
              <button
                type="button"
                title={ct("重新生成")}
                aria-label={ct("重新生成")}
                onClick={() => onRegenerate(bubble.turnId as string)}
              >
                ↻
              </button>
            ) : null}
            {onBranch && !turnActive ? (
              <button
                type="button"
                title={ct("从这条回答创建分支")}
                aria-label={ct("创建分支")}
                onClick={() => onBranch(message)}
              >
                ⑂
              </button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
});

/** Chat transcript: history + live tail, tool steps, files, citations and
 * hover actions (copy / edit+resend / regenerate / branch). */
export function MessageList({
  messages, snapshot, onScrollRef, onQuickPrompt, trace, agentName,
  onFollowUp, onNotice, onRegenerate, onContinue, onRetryStep, onOpenCitation, onBranch,
  onEditMessage, turnActive,
  latestTurnId, readOnly = false, approvals = [], approvalBusy = false, onApprovalAnswer,
  onModeAction, taskCards = {}, dismissedTaskTurns = [], onDismissTaskCard,
  onCreateTask, onOpenTicket, workspaceScope, onPreviewFile,
}: Props) {
  const ct = useChatT();
  const locale = useLocale();
  const scrollElRef = useRef<HTMLDivElement | null>(null);
  const rawBubbles = buildBubbles(messages, snapshot);
  const dismissedTurns = useMemo(
    () => new Set(dismissedTaskTurns),
    [dismissedTaskTurns],
  );
  const byTurn = useMemo(() => summarizeTrace(trace, locale), [trace, locale]);
  const userByTurn = useMemo(() => {
    const map = new Map<string, string>();
    for (const bubble of rawBubbles) {
      if (bubble.role === "user" && bubble.turnId && !map.has(bubble.turnId)) {
        map.set(bubble.turnId, bubble.content);
      }
    }
    return map;
  }, [rawBubbles]);
  // One turn can project more than one assistant row (paused round + final).
  // Only the last row of a turn carries the steps/file cards.
  const lastAssistantOfTurn = new Map<string, string>();
  for (const bubble of rawBubbles) {
    if (bubble.role === "assistant" && bubble.turnId) {
      lastAssistantOfTurn.set(bubble.turnId, bubble.key);
    }
  }
  // A paused round leaves an empty assistant projection (bare avatar + name):
  // drop it. The only exception is the turn's last row when the turn produced
  // tool steps, files or citations — a tool-only turn would otherwise lose
  // its cards.
  const bubbles = rawBubbles.filter((bubble) => {
    if (bubble.role !== "assistant" || bubble.streaming || bubble.content.trim()) {
      return true;
    }
    if (bubble.turnId && lastAssistantOfTurn.get(bubble.turnId) !== bubble.key) {
      return false;
    }
    const turnTrace = traceFor(byTurn, bubble.turnId);
    return turnTrace.steps.length > 0
      || turnTrace.files.length > 0
      || turnTrace.citations.length > 0;
  });
  const last = bubbles[bubbles.length - 1];
  const showFollowUps =
    !snapshot.turnId || snapshot.status === "finished" || snapshot.status === "idle";
  const hasAssistant = bubbles.some((bubble) => bubble.role === "assistant");
  const lastTrace = last?.turnId ? traceFor(byTurn, last.turnId) : null;
  const contextualFollowUps = last
    ? followUpPrompts(last.content ?? "", lastTrace)
    : [];

  async function copyLastAnswer() {
    if (!last?.content) return;
    try {
      await navigator.clipboard.writeText(last.content);
      onNotice?.(ct("已复制回答"));
    } catch {
      onNotice?.(ct("复制失败，请手动选择文本"));
    }
  }

  return (
    <div className={styles.viewport}>
      <div
        className={styles.scroll}
        ref={(node) => {
          scrollElRef.current = node;
          onScrollRef(node);
        }}
        data-testid="message-scroll"
      >
        <div className={styles.inner}>
          {bubbles.length === 0 ? (
            <div className={styles.welcome}>
              <div className={styles.welcomeLogo}>P</div>
              <h2>{ct("今天想先处理哪件事？")}</h2>
              <p>{ct("从一句话、一个任务或一份文档开始；不确定就直接问。")}</p>
              <div className={styles.quickGrid}>
                {QUICK_PROMPTS.map(([title, hint, icon]) => (
                  <button
                    key={title}
                    type="button"
                    className={styles.quickCard}
                    data-testid="quick-prompt"
                    onClick={() => onQuickPrompt?.(ct(title))}
                  >
                    <span className={styles.quickIc} aria-hidden="true">
                      <svg viewBox="0 0 24 24"><path d={icons[icon]} /></svg>
                    </span>
                    <b>{ct(title)}</b>
                    <span>{ct(hint)}</span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            <>
              {bubbles.map((bubble) => {
                if (bubble.role === "system") {
                  return (
                    <div key={bubble.key} className={styles.system}>
                      {bubble.content}
                    </div>
                  );
                }
                if (bubble.role === "user") {
                  return (
                    <UserRow
                      key={bubble.key}
                      bubble={bubble}
                      onNotice={onNotice}
                      onEditMessage={onEditMessage}
                      turnActive={turnActive}
                      latestTurnId={latestTurnId}
                    />
                  );
                }
                return (
                  <AssistantRow
                    key={bubble.key}
                    bubble={bubble}
                    trace={
                      bubble.turnId && lastAssistantOfTurn.get(bubble.turnId) === bubble.key
                        ? traceFor(byTurn, bubble.turnId)
                        : { steps: [], files: [], citations: [] }
                    }
                    agentName={agentName ?? ct("默认助手")}
                    onNotice={onNotice}
                    onRegenerate={onRegenerate}
                    onContinue={onContinue}
                    onRetryStep={readOnly ? undefined : onRetryStep}
                    onOpenCitation={onOpenCitation}
                    onBranch={onBranch}
                    turnActive={turnActive}
                    latestTurnId={latestTurnId}
                    onModeAction={onModeAction}
                    taskCard={
                      bubble.turnId
                      && lastAssistantOfTurn.get(bubble.turnId) === bubble.key
                        ? {
                            ticketId: taskCards[bubble.turnId],
                            suggested: traceFor(byTurn, bubble.turnId).steps
                              .some((step) => SIDE_EFFECT_TOOLS.has(step.name)),
                            dismissed: dismissedTurns.has(bubble.turnId),
                            title: (userByTurn.get(bubble.turnId) ?? bubble.content)
                              .split("\n").map((line) => line.trim()).find(Boolean)
                              ?.slice(0, 80) ?? ct("对话任务"),
                            content: [
                              userByTurn.get(bubble.turnId) ?? "",
                              bubble.content,
                            ].join("\n\n").slice(0, 4000),
                          }
                        : undefined
                    }
                    onCreateTask={onCreateTask}
                    workspaceScope={workspaceScope}
                    onPreviewFile={onPreviewFile}
                    onDismissTask={
                      bubble.turnId
                        ? () => onDismissTaskCard?.(bubble.turnId as string)
                        : undefined
                    }
                    onOpenTicket={onOpenTicket}
                  />
                );
              })}
              {showFollowUps && last?.role === "assistant" && hasAssistant
                && contextualFollowUps.length > 0 ? (
                <div className={styles.nextCard} data-testid="next-card">
                  <b>{ct("接下来")}</b>
                  {contextualFollowUps.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      className={styles.nextChip}
                      onClick={() => onQuickPrompt?.(prompt)}
                    >
                      {prompt}
                    </button>
                  ))}
                  <button
                    type="button"
                    className={styles.nextChip}
                    onClick={() => void copyLastAnswer()}
                  >
                    {ct("复制回答")}
                  </button>
                  {lastTrace?.steps.length || lastTrace?.files.length ? (
                    <button
                      type="button"
                      className={styles.nextChip}
                      onClick={() => onFollowUp?.("trace")}
                    >
                      {ct("查看运行轨迹")}
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className={styles.nextChip}
                    onClick={() => onFollowUp?.("share")}
                  >
                    {ct("分享结论")}
                  </button>
                </div>
              ) : null}
            </>
          )}

          {approvals.map((attention) => (
            <ApprovalCard
              key={attention.attentionId}
              attention={attention}
              busy={approvalBusy}
              readOnly={readOnly || Boolean(attention.readOnly)}
              onAnswer={(attentionId, decision) =>
                onApprovalAnswer?.(attentionId, decision)}
            />
          ))}
        </div>
      </div>
      <ConversationScrollRail scrollRef={scrollElRef} />
    </div>
  );
}
