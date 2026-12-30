/**
 * Chat stream store (docs/49 §4.3): the single home for the ACTIVE turn's
 * streamed text. Server snapshots live in TanStack Query; once a turn
 * finishes, this store clears and the messages projection takes over.
 *
 * Paint rules: text deltas coalesce on a 50ms timer; status changes
 * (approval requested, finished, connection state) notify immediately.
 */

import type { EventFrame, StreamTransport, TransportState } from "@/lib/stream/transport";
import { chatText } from "@/lib/chatI18n";

export type TurnStatus =
  | "idle" // nothing running
  | "optimistic" // sent, waiting for server ack
  | "streaming" // deltas arriving
  | "waiting_approval" // paused at the policy gate
  | "error" // retryable stream error; generated text is kept
  | "failed" // non-retryable turn failure; message marked failed
  | "finished"; // turn.finished seen; messages query supersedes us

export interface StreamError {
  code?: string;
  message: string;
  retryable: boolean;
}

export interface ChatStreamSnapshot {
  turnId: string | null;
  status: TurnStatus;
  /** Assistant text accumulated for the active turn (may be ""). */
  text: string;
  /** Thinking-model reasoning, rendered separately and collapsed at rest. */
  reasoning: string;
  /** finish_reason of the assistant message (e.g. "stop", "length"). */
  finishReason?: string;
  /** Server user-message id; the inflight cache merges on this. */
  userMessageId: string | null;
  /** Connection health, surfaced by StreamConnectingIndicator. */
  connection: TransportState;
  /** Optimistic user message not yet confirmed by the server. */
  pendingUser: { id: string; content: string } | null;
  /** D-16 error/failed state detail (null while healthy). */
  error?: StreamError | null;
  lastEventSeq: number;
}

const PAINT_MS = 50;

export class ChatStreamStore {
  private listeners = new Set<() => void>();
  private snapshot: ChatStreamSnapshot = {
    turnId: null,
    status: "idle",
    text: "",
    reasoning: "",
    finishReason: "",
    userMessageId: null,
    connection: "closed",
    pendingUser: null,
    error: null,
    lastEventSeq: 0,
  };
  private paintTimer: ReturnType<typeof setTimeout> | null = null;
  private dirtyText = false;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): ChatStreamSnapshot => this.snapshot;

  private notify(): void {
    for (const listener of this.listeners) listener();
  }

  /** Immediate notify (status/structure changes). */
  private commit(patch: Partial<ChatStreamSnapshot>): void {
    // The snapshot already carries any buffered delta text, so an immediate
    // paint supersedes the pending coalesced one.
    if (this.paintTimer) {
      clearTimeout(this.paintTimer);
      this.paintTimer = null;
    }
    this.dirtyText = false;
    this.snapshot = { ...this.snapshot, ...patch };
    this.notify();
  }

  /** Coalesced notify for high-frequency streaming deltas. */
  private commitStreaming(patch: Partial<ChatStreamSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...patch };
    this.dirtyText = true;
    if (this.paintTimer) return;
    this.paintTimer = setTimeout(() => {
      this.paintTimer = null;
      this.dirtyText = false;
      this.notify();
    }, PAINT_MS);
  }

  /** Coalesced notify for high-frequency text deltas. */
  private commitText(text: string): void {
    this.commitStreaming({ text });
  }

  /** Flush any pending paint immediately (turn end, unmount). */
  flush(): void {
    if (this.paintTimer) {
      clearTimeout(this.paintTimer);
      this.paintTimer = null;
    }
    if (this.dirtyText) {
      this.dirtyText = false;
      this.notify();
    }
  }

  // ---- lifecycle -----------------------------------------------------------

  /** Optimistic send: remember the bubble; status waits for the ack. */
  beginOptimistic(pendingId: string, content: string): void {
    this.commit({
      turnId: null,
      status: "optimistic",
      text: "",
      reasoning: "",
      finishReason: "",
      userMessageId: null,
      pendingUser: { id: pendingId, content },
      error: null,
    });
  }

  /**
   * Server ack (turn.queued with our turnId + user message id). When a
   * pendingId is supplied, a late ack for an older optimistic send is ignored
   * instead of overwriting a newer turn.
   */
  ack(
    turnId: string,
    userMessageId: string | null = null,
    pendingId?: string,
  ): boolean {
    if (pendingId && this.snapshot.pendingUser?.id !== pendingId) return false;
    this.commit({
      turnId,
      userMessageId,
      status: this.snapshot.status === "optimistic"
        ? "streaming" : this.snapshot.status,
      pendingUser: null,
    });
    return true;
  }

  /** Restore the tail cache before the replay catches up (V05-23). */
  restore(input: {
    turnId: string;
    userMessageId: string;
    text: string;
    seq: number;
    status: "streaming" | "waiting_approval";
  }): void {
    this.commit({
      turnId: input.turnId,
      userMessageId: input.userMessageId || null,
      text: input.text,
      reasoning: "",
      finishReason: "",
      lastEventSeq: input.seq,
      status: input.status,
      pendingUser: null,
      error: null,
      connection: "connecting",
    });
  }

  /** Withdraw the optimistic bubble and restore the composer input. */
  rollback(pendingId?: string): string | null {
    if (pendingId && this.snapshot.pendingUser?.id !== pendingId) return null;
    const content = this.snapshot.pendingUser?.content ?? null;
    this.commit({
      turnId: null, status: "idle", text: "", reasoning: "", userMessageId: null,
      finishReason: "",
      pendingUser: null, error: null,
    });
    return content;
  }

  setConnection(connection: TransportState): void {
    if (connection !== this.snapshot.connection) this.commit({ connection });
  }

  /** D-16: streaming error keeps generated text; retryable -> error else failed. */
  fail(input: { code?: string; message?: string; retryable?: boolean }): void {
    const retryable = input.retryable === true;
    this.flush();
    this.commit({
      status: retryable ? "error" : "failed",
      error: {
        ...(input.code ? { code: input.code } : {}),
        message: input.message || (retryable ? chatText("生成中断，可重试") : chatText("本轮生成失败")),
        retryable,
      },
    });
  }

  /** D-16: retry a retryable error back into streaming (text preserved). */
  retry(): boolean {
    if (this.snapshot.status !== "error" || !this.snapshot.error?.retryable) {
      return false;
    }
    this.commit({ status: "streaming", error: null });
    return true;
  }

  // ---- event ingestion (transport frames) ----------------------------------

  ingest(frame: EventFrame): void {
    const snapshot = this.snapshot;
    if (snapshot.status === "idle" || snapshot.status === "finished") return;
    // Duplicate/replayed seqs (e.g. an old connection racing a reconnect) are
    // never applied twice.
    if (frame.seq <= snapshot.lastEventSeq) return;
    // Before the POST ack arrives we don't know our turnId yet. Frames that
    // arrive in this window may be the new turn's early deltas; drop them but
    // do NOT advance the cursor, so the reconnect after ack() replays them
    // instead of permanently skipping the first tokens.
    if (snapshot.status === "optimistic") return;
    // Optimistic send has no turnId yet: replayed frames belong to an older
    // turn and must not paint into the new bubble. Only advance the cursor.
    if (!snapshot.turnId && frame.turnId) {
      this.trackSeq(frame.seq);
      return;
    }
    // frames from other turns (replayed history) are not ours to paint
    if (snapshot.turnId && frame.turnId && frame.turnId !== snapshot.turnId) {
      this.trackSeq(frame.seq);
      return;
    }

    switch (frame.type) {
      case "message.delta": {
        const text = String((frame.payload as { text?: string })?.text ?? "");
        if (text) this.commitText(this.snapshot.text + text);
        break;
      }
      case "message.reasoning": {
        const text = String((frame.payload as { text?: string })?.text ?? "");
        if (text) {
          this.commitStreaming({ reasoning: this.snapshot.reasoning + text });
        }
        break;
      }
      case "message.completed": {
        // blocks are authoritative: overwrite the accumulated deltas
        const payload = frame.payload as {
          blocks?: Array<{ type?: string; text?: string }>;
          finish_reason?: string;
        };
        const blocks = payload?.blocks;
        const text = (blocks ?? [])
          .filter((block) => block.type === "text")
          .map((block) => block.text ?? "")
          .join("\n");
        const reasoning = (blocks ?? [])
          .filter((block) => block.type === "reasoning")
          .map((block) => block.text ?? "")
          .join("");
        this.commit({
          reasoning,
          finishReason: String(payload?.finish_reason ?? ""),
        });
        this.commitText(text);
        break;
      }
      case "approval.requested":
        this.commit({ status: "waiting_approval" });
        break;
      case "approval.resolved":
      case "turn.resumed":
        this.commit({ status: "streaming" });
        break;
      case "error": {
        const payload = (frame.payload ?? {}) as {
          code?: string; message?: string; retryable?: boolean;
        };
        this.fail(payload);
        break;
      }
      case "turn.finished": {
        const payload = (frame.payload ?? {}) as {
          status?: string;
          error?: { code?: string; message?: string; retryable?: boolean };
          error_code?: string;
          message?: string;
          retryable?: boolean;
          finish_reason?: string;
        };
        if (payload.status === "failed") {
          this.fail({
            code: payload.error?.code ?? payload.error_code,
            message: payload.error?.message ?? payload.message,
            retryable: payload.error?.retryable ?? payload.retryable,
          });
          break;
        }
        this.flush();
        this.commit({
          status: "finished", text: "", reasoning: "", error: null,
          finishReason: String(
            payload.finish_reason ?? this.snapshot.finishReason ?? "",
          ),
        });
        break;
      }
      default:
        break;
    }
    this.trackSeq(frame.seq);
  }

  private trackSeq(seq: number): void {
    if (seq > this.snapshot.lastEventSeq) {
      this.snapshot = { ...this.snapshot, lastEventSeq: seq };
    }
  }

  /** Track a turn started outside this store (regenerate / edit-resend):
   * future deltas paint until its terminal event. `afterSeq` pins the replay
   * cursor to the server's requeue event so earlier attempts of the same
   * turn_id are not replayed into this bubble. */
  beginTracking(turnId: string, afterSeq?: number): void {
    this.flush();
    this.commit({
      turnId,
      status: "streaming",
      text: "",
      reasoning: "",
      finishReason: "",
      userMessageId: null,
      pendingUser: null,
      error: null,
      lastEventSeq: afterSeq ?? this.snapshot.lastEventSeq,
    });
  }

  /** After finished / thread switch: drop the turn so the next send starts clean. */
  resetToIdle(): void {
    this.flush();
    this.commit({
      turnId: null, status: "idle", text: "", reasoning: "", userMessageId: null,
      finishReason: "",
      pendingUser: null, error: null, lastEventSeq: 0,
    });
  }
}

/** Wire a transport into a store; returns cleanup. Frames for other turns are skipped. */
export function bindTransport(
  transport: StreamTransport,
  store: ChatStreamStore,
): () => void {
  const offFrame = transport.onFrame((frame) => store.ingest(frame));
  const offState = transport.onState((state) => store.setConnection(state));
  return () => {
    offFrame();
    offState();
  };
}
