/**
 * Composer queue + mid-turn steer state for the chat page. Local queued
 * messages flush one-by-one after the active turn finishes; steers are
 * persisted server-side and reconciled through stream frames.
 */

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useToast } from "@/components/ui";
import type { SteerItem } from "@/lib/api/wire";
import { threads as threadsApi } from "@/lib/api/endpoints";
import type { UseChatStream } from "@/features/chat/useChatStream";
import type { ChatStreamSnapshot } from "@/features/chat/streamStore";
import type { ComposerQueuedItem } from "@/features/chat/components/Composer";
import { chatText } from "@/lib/chatI18n";

interface QueuedItem {
  text: string;
  attachmentIds?: string[];
}

interface SteerEntry {
  key: string;
  clientPendingId?: string;
  steerId?: string;
  text: string;
  status: string;
}

export interface UseChatSteerQueueOptions {
  threadId: string | null;
  activeSteerTurnId: string | null;
  status: ChatStreamSnapshot["status"];
  modelUnavailable: boolean;
  threadReadOnly: boolean;
  mode: "act" | "ask" | "plan";
  send: UseChatStream["send"];
  transport: UseChatStream["transport"];
  setRestored: (content: string) => void;
}

export interface ChatSteerQueueState {
  enqueue: (content: string, attachmentIds?: string[]) => void;
  handleQueue: (content: string, attachmentIds?: string[]) => Promise<void>;
  handleRemoveQueued: (index: number) => void;
  composerQueued: ComposerQueuedItem[];
}

export function useChatSteerQueue({
  threadId,
  activeSteerTurnId,
  status,
  modelUnavailable,
  threadReadOnly,
  mode,
  send,
  transport,
  setRestored,
}: UseChatSteerQueueOptions): ChatSteerQueueState {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [queued, setQueued] = useState<QueuedItem[]>([]);
  const [steers, setSteers] = useState<SteerEntry[]>([]);

  function enqueue(content: string, attachmentIds?: string[]) {
    setQueued((current) => [
      ...current.slice(-4), { text: content, attachmentIds },
    ]);
  }

  // flush the fallback queue one message at a time once the active turn ends
  useEffect(() => {
    if (!threadId || queued.length === 0 || modelUnavailable) return;
    if (threadReadOnly) return;
    if (status !== "finished" && status !== "idle") return;
    const [next, ...rest] = queued;
    setQueued(rest);
    void send(next.text, mode, next.attachmentIds).then((ok) => {
      if (!ok) setRestored(next.text);
    });
  }, [threadId, queued, status, send, modelUnavailable, mode, threadReadOnly, setRestored]);

  useEffect(() => {
    setSteers([]);
  }, [threadId]);

  // Persisted steer queue survives refresh: reload queued items for the turn.
  useEffect(() => {
    if (!activeSteerTurnId) return;
    let cancelled = false;
    void threadsApi.steers(activeSteerTurnId, "queued").then((res) => {
      if (cancelled) return;
      setSteers(res.items
        .filter((item: SteerItem) => item.status === "queued")
        .map((item: SteerItem) => ({
          key: item.clientPendingId ?? item.id,
          clientPendingId: item.clientPendingId ?? undefined,
          steerId: item.id,
          text: item.text
            ?? (typeof item.content === "string" ? item.content : chatText("插话")),
          status: item.status,
        })));
    }).catch(() => undefined);
    return () => { cancelled = true; };
  }, [activeSteerTurnId]);

  useEffect(() => {
    if (status === "finished" || status === "idle" || status === "failed"
      || status === "error") {
      setSteers([]);
    }
  }, [status]);

  // ack / drained / removed / rejected settle the optimistic queue rows.
  useEffect(() => {
    const off = transport.onFrame((frame) => {
      if (!frame.type.startsWith("steer.")) return;
      const payload = (frame.payload ?? {}) as Record<string, unknown>;
      const sid = String(payload.steer_id ?? payload.steerId ?? "");
      const cpid = String(payload.clientPendingId ?? "");
      if (frame.type === "steer.queued") {
        setSteers((current) => current.map((item) =>
          (cpid && item.clientPendingId === cpid) || (sid && item.steerId === sid)
            ? { ...item, steerId: sid || item.steerId, status: "queued" }
            : item));
        return;
      }
      setSteers((current) => current.filter((item) =>
        !((sid && item.steerId === sid) || (cpid && item.clientPendingId === cpid))));
      if (frame.type === "steer.drained" && threadId) {
        void queryClient.invalidateQueries({ queryKey: ["messages", threadId] });
      }
    });
    return off;
  }, [transport, threadId, queryClient]);

  async function handleQueue(content: string, attachmentIds?: string[]) {
    if (
      attachmentIds?.length
      || !activeSteerTurnId
      || status !== "streaming"
    ) {
      enqueue(content, attachmentIds);
      return;
    }
    const clientPendingId = `steer-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
    setSteers((current) => [...current, {
      key: clientPendingId,
      clientPendingId,
      text: content,
      status: "pending",
    }]);
    try {
      const ack = await threadsApi.steerTurn(
        activeSteerTurnId, content, clientPendingId,
      );
      setSteers((current) => current.map((item) =>
        item.clientPendingId === clientPendingId
          ? { ...item, steerId: ack.id, status: "queued" }
          : item));
    } catch (error) {
      setSteers((current) =>
        current.filter((item) => item.clientPendingId !== clientPendingId));
      setRestored(content);
      toast.error(
        error instanceof Error
          ? chatText("插话失败：{error}", { error: error.message })
          : chatText("插话失败，已恢复输入。"),
      );
    }
  }

  function handleRemoveQueued(index: number) {
    if (index < steers.length) {
      const target = steers[index];
      setSteers((current) => current.filter((_, i) => i !== index));
      if (target.steerId && activeSteerTurnId) {
        void threadsApi.removeSteer(activeSteerTurnId, target.steerId).catch((error) => {
          setSteers((current) => [target, ...current]);
          toast.error(
            error instanceof Error
              ? chatText("撤回失败：{error}", { error: error.message })
              : chatText("撤回失败"),
          );
        });
      }
      return;
    }
    const localIndex = index - steers.length;
    setQueued((current) => current.filter((_, i) => i !== localIndex));
  }

  const composerQueued: ComposerQueuedItem[] = [
    ...steers.map((item) => ({
      key: item.key, text: item.text, status: item.status,
    })),
    ...queued.map((item, index) => ({
      key: `local-${index}-${item.text}`, text: item.text,
    })),
  ];

  return {
    enqueue,
    handleQueue,
    handleRemoveQueued,
    composerQueued,
  };
}
