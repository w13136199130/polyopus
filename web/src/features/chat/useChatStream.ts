/**
 * useChatStream: one transport + store per chat page mount. Connects to the
 * thread's event stream, feeds the store, invalidates Query caches on
 * terminal events (docs/49 §4.3), reconnects after a mid-turn drop and on
 * each new send after a previous turn closed the stream.
 *
 * LV2-07 stream ownership: every connection gets its own AbortController and
 * generation. Switching threads or unmounting aborts the active controller;
 * late postTurn acks/errors and stale SSE frames from an older thread or turn
 * are discarded instead of painting into the new conversation.
 */

import { useCallback, useLayoutEffect, useMemo, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { createSseTransport } from "@/lib/stream/sseTransport";
import type { StreamTransport } from "@/lib/stream/transport";
import { ChatStreamStore } from "./streamStore";
import {
  clearInflight,
  flushInflight,
  loadInflight,
  saveInflight,
} from "./inflight-cache";
import { chatKeys } from "./api";
import { planKeys } from "@/features/plans/api";
import { runKeys } from "@/features/runs/api";
import { threads as threadsApi } from "@/lib/api/endpoints";
import { chatText } from "@/lib/chatI18n";

const ACK_TIMEOUT_MS = 2_000; // docs/49 §4.4: withdraw + restore on no-ack

export interface UseChatStream {
  store: ChatStreamStore;
  transport: StreamTransport;
  /** Track a server-started turn (regenerate / edit) so deltas keep painting. */
  trackTurn: (turnId: string, afterSeq?: number) => void;
  /**
   * Send with optimistic bubble + 2s ack rollback. Returns false when the
   * optimistic message was withdrawn (caller restores the composer text).
   */
  send: (
    content: string,
    mode?: "act" | "ask" | "plan",
    attachmentIds?: string[],
  ) => Promise<boolean>;
  /** D-16: retry a retryable stream error from the last received seq. */
  retry: () => boolean;
}

export function useChatStream(
  threadId: string | null,
  onRollback: (content: string) => void = () => undefined,
  onSendError: (error: unknown) => void = () => undefined,
): UseChatStream {
  const client = useQueryClient();
  const store = useMemo(() => new ChatStreamStore(), []);
  const transport = useMemo(() => createSseTransport(), []);
  const rollbackRef = useRef(onRollback);
  rollbackRef.current = onRollback;
  const sendErrorRef = useRef(onSendError);
  sendErrorRef.current = onSendError;
  // wiring below is mounted once; read the CURRENT thread through a ref so
  // invalidations don't live in a stale closure from the first render
  const threadIdRef = useRef(threadId);
  threadIdRef.current = threadId;

  // ---- stream / send ownership ---------------------------------------------
  const sessionEpoch = useRef(0);
  const sendSeq = useRef(0);
  const streamController = useRef<AbortController | null>(null);
  const ackTimers = useRef(new Set<ReturnType<typeof setTimeout>>());
  const disposed = useRef(false);

  const clearAckTimers = useCallback(() => {
    for (const timer of ackTimers.current) clearTimeout(timer);
    ackTimers.current.clear();
  }, []);

  const closeStream = useCallback(() => {
    streamController.current?.abort();
    streamController.current = null;
    transport.close();
  }, [transport]);

  const openStream = useCallback(
    (targetThread: string, afterSeq: number, epoch: number) => {
      if (disposed.current || epoch !== sessionEpoch.current) return null;
      // One controller per stream: abort the previous stream before opening
      // the next so a slow/old reader cannot wake up and paint stale deltas.
      streamController.current?.abort();
      const controller = new AbortController();
      streamController.current = controller;
      transport.connect({
        threadId: targetThread,
        afterSeq,
        signal: controller.signal,
      });
      return controller;
    },
    [transport],
  );

  // ---- transport wiring (once) ---------------------------------------------
  useLayoutEffect(() => {
    disposed.current = false;
    const offFrame = transport.onFrame((frame) => {
      // sseTransport stamps threadId; reject frames from a thread we already
      // navigated away from even if they were queued before cleanup ran.
      if (frame.threadId && frame.threadId !== threadIdRef.current) return;
      store.ingest(frame);
      if (frame.type === "turn.finished" || frame.type === "message.completed") {
        const id = threadIdRef.current;
        if (id) void client.invalidateQueries({ queryKey: chatKeys.messages(id) });
        void client.invalidateQueries({ queryKey: chatKeys.threads });
      }
      if (frame.type === "approval.requested" || frame.type === "approval.resolved") {
        void client.invalidateQueries({ queryKey: chatKeys.attentions });
      }
      if (frame.type === "plan.updated") {
        void client.invalidateQueries({ queryKey: planKeys.all });
        const planId = frame.payload?.planId;
        if (typeof planId === "string") {
          void client.invalidateQueries({ queryKey: planKeys.detail(planId) });
        }
      }
    });
    const offGap = transport.onGap(() => {
      // seq hole: rebuild from the projection instead of guessing
      const id = threadIdRef.current;
      if (id) {
        void client.invalidateQueries({ queryKey: chatKeys.messages(id) });
        void client.invalidateQueries({ queryKey: chatKeys.trace(id) });
        void client.invalidateQueries({ queryKey: planKeys.all });
        void client.invalidateQueries({ queryKey: runKeys.all });
      }
    });
    // a mid-turn drop closes the stream; reopen from the last seq while a
    // turn is still in flight (docs/49 §4.5 watchdog, simplified for v0.5)
    const offState = transport.onState((state) => {
      store.setConnection(state);
      if (state === "error") {
        const snapshot = store.getSnapshot();
        if (
          snapshot.status === "optimistic"
          || snapshot.status === "streaming"
          || snapshot.status === "waiting_approval"
        ) {
          store.fail({
            code: "STREAM_ERROR", message: chatText("流式连接中断，可重试"), retryable: true,
          });
        }
        return;
      }
      if (state === "unauthorized") return;
      if (state !== "closed") return;
      const snapshot = store.getSnapshot();
      const status = snapshot.status;
      const active =
        status === "optimistic" || status === "streaming" || status === "waiting_approval";
      const id = threadIdRef.current;
      if (active && id && !disposed.current) {
        openStream(id, snapshot.lastEventSeq, sessionEpoch.current);
      }
    });
    // V05-23: keep the refresh tail cache in sync with the active turn.
    const offPersist = store.subscribe(() => {
      if (disposed.current) return;
      const snapshot = store.getSnapshot();
      const id = threadIdRef.current;
      if (!id) return;
      if (
        snapshot.turnId &&
        (snapshot.status === "streaming" || snapshot.status === "waiting_approval")
      ) {
        saveInflight({
          threadId: id,
          userMessageId: snapshot.userMessageId ?? "",
          turnId: snapshot.turnId,
          text: snapshot.text,
          seq: snapshot.lastEventSeq,
          status: snapshot.status,
        });
      } else if (snapshot.status === "finished" || snapshot.status === "failed") {
        // Only a terminal turn invalidates the cache; resetToIdle also fires
        // on thread switches and StrictMode remounts, where it must survive.
        clearInflight(id);
      }
    });
    return () => {
      disposed.current = true;
      sessionEpoch.current += 1;
      offFrame();
      offGap();
      offState();
      offPersist();
      clearAckTimers();
      streamController.current?.abort();
      streamController.current = null;
      transport.close();
      flushInflight();
      store.flush();
    };
  }, [client, store, transport, clearAckTimers, openStream]);

  // ---- (re)connect when the thread changes ---------------------------------
  useLayoutEffect(() => {
    const epoch = ++sessionEpoch.current;
    // A thread switch supersedes any in-flight optimistic send for the old
    // conversation; its late ack/error is ignored by the epoch/token check.
    sendSeq.current += 1;
    clearAckTimers();
    closeStream();
    if (!threadId) {
      store.resetToIdle();
      return;
    }
    // Load BEFORE resetToIdle: its store notification would clear the cache
    // of the thread we are about to restore.
    const cached = loadInflight(threadId);
    store.resetToIdle();
    if (cached) {
      store.restore({
        turnId: cached.turnId,
        userMessageId: cached.userMessageId,
        text: cached.text,
        seq: cached.seq,
        status: cached.status === "waiting_approval"
          ? "waiting_approval" : "streaming",
      });
    }
    openStream(threadId, cached?.seq ?? 0, epoch);
    return () => {
      if (sessionEpoch.current === epoch) {
        sessionEpoch.current += 1;
        streamController.current?.abort();
        streamController.current = null;
        transport.close();
      }
    };
  }, [threadId, store, transport, clearAckTimers, closeStream, openStream]);

  // ---- send with optimistic rollback ---------------------------------------
  const send = async (
    content: string,
    mode: "act" | "ask" | "plan" = "act",
    attachmentIds?: string[],
  ): Promise<boolean> => {
    const targetThread = threadIdRef.current;
    if (!targetThread) return false;
    const epoch = sessionEpoch.current;
    const token = ++sendSeq.current;
    const pendingId = `pending-${Date.now()}-${token}`;
    store.beginOptimistic(pendingId, content);

    let timer: ReturnType<typeof setTimeout> | null = null;
    const clearTimer = () => {
      if (timer) {
        clearTimeout(timer);
        ackTimers.current.delete(timer);
        timer = null;
      }
    };
    const isCurrent = () =>
      !disposed.current &&
      sessionEpoch.current === epoch &&
      threadIdRef.current === targetThread &&
      sendSeq.current === token;

    timer = setTimeout(() => {
      if (timer) ackTimers.current.delete(timer);
      timer = null;
      if (!isCurrent()) return;
      // no ack in 2s: withdraw the bubble, hand the text back to the composer
      const restored = store.rollback(pendingId);
      if (restored) rollbackRef.current(restored);
    }, ACK_TIMEOUT_MS);
    ackTimers.current.add(timer);

    try {
      const result = await threadsApi.postTurn(
        targetThread, content, pendingId, mode, attachmentIds,
      );
      clearTimer();
      // Thread switched or a newer send superseded this one: discard the
      // stale ack and never reconnect the old stream.
      if (!isCurrent()) return true;
      if (!store.ack(result.turnId, result.messageId, pendingId)) {
        return false;
      }
      // (re)open the stream for this turn with a fresh controller, after the
      // ack so the store knows which turn's frames belong to this bubble.
      openStream(targetThread, store.getSnapshot().lastEventSeq, epoch);
      // pendingUser is cleared on ack; refetch the projection now so the
      // sent bubble does not vanish while the model is still streaming.
      void client.invalidateQueries({ queryKey: chatKeys.messages(targetThread) });
      return true;
    } catch (error) {
      clearTimer();
      if (!isCurrent()) return true;
      const restored = store.rollback(pendingId);
      if (restored) rollbackRef.current(restored);
      sendErrorRef.current(error);
      return false;
    }
  };

  const trackTurn = (turnId: string, afterSeq?: number) => {
    store.beginTracking(turnId, afterSeq);
    const id = threadIdRef.current;
    if (id) {
      openStream(id, store.getSnapshot().lastEventSeq, sessionEpoch.current);
    }
  };

  const retry = () => {
    const snapshot = store.getSnapshot();
    if (!store.retry()) return false;
    const id = threadIdRef.current;
    if (!id) {
      store.fail({
        code: "STREAM_ERROR", message: chatText("当前没有可用会话"), retryable: false,
      });
      return false;
    }
    openStream(id, snapshot.lastEventSeq, sessionEpoch.current);
    return true;
  };

  return {
    store,
    transport,
    send,
    trackTurn,
    retry,
  };
}
