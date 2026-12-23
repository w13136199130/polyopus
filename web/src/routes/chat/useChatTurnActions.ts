/**
 * Message-level turn actions for the chat page: stop, regenerate, edit,
 * branch, server-turn tracking and follow-up clipboard helpers.
 */

import { useToast } from "@/components/ui";
import {
  useBranchMessage,
  useEditTurn,
  useRegenerateTurn,
  useStopTurn,
} from "@/features/chat/api";
import type { UseChatStream } from "@/features/chat/useChatStream";
import type { Message } from "@/lib/api/wire";

export interface UseChatTurnActionsOptions {
  threadId: string | null;
  turnId: string | null;
  messages: Message[] | undefined;
  trackTurn: UseChatStream["trackTurn"];
  store: UseChatStream["store"];
  refetchMessages: () => Promise<unknown>;
  onSelectThread: (threadId: string) => void;
  onOpenTrace: () => void;
}

export interface ChatTurnActions {
  handleStop: () => void;
  handleRegenerate: (turnId: string) => void;
  handleEditMessage: (message: Message, content: string) => void;
  handleBranchMessage: (message: Message) => void;
  handleFollowUp: (action: "trace" | "share") => void;
}

export function useChatTurnActions({
  threadId,
  turnId,
  messages,
  trackTurn,
  store,
  refetchMessages,
  onSelectThread,
  onOpenTrace,
}: UseChatTurnActionsOptions): ChatTurnActions {
  const toast = useToast();
  const branchMessage = useBranchMessage();
  const stopTurn = useStopTurn();
  const regenerateTurn = useRegenerateTurn();
  const editTurn = useEditTurn();

  function handleStop() {
    if (!threadId || !turnId) return;
    stopTurn.mutate({ threadId, turnId });
  }

  /**
   * A server-started turn (regenerate/edit) may finish before the SSE client
   * is tracking it. Track it for live painting; only fall back to the
   * projection when that projection already has the completed answer (a
   * thinking model can take seconds before its first text delta).
   */
  function trackServerTurn(targetTurnId: string, afterSeq?: number) {
    trackTurn(targetTurnId, afterSeq);
    window.setTimeout(() => {
      void refetchMessages().then((result) => {
        const snap = store.getSnapshot();
        if (
          snap.turnId !== targetTurnId
          || snap.status !== "streaming"
          || snap.text
        ) {
          return;
        }
        const items = (
          result as { data?: { items?: Message[] } } | null | undefined
        )?.data?.items ?? [];
        const assistant = [...items].reverse().find(
          (item) => item.turnId === targetTurnId && item.role === "assistant",
        );
        if (assistant?.status === "completed") {
          store.resetToIdle();
        }
      });
    }, 1_500);
  }

  function handleRegenerate(targetTurnId: string) {
    if (!threadId) return;
    regenerateTurn.mutate(
      { threadId, turnId: targetTurnId },
      {
        onSuccess: (result) => trackServerTurn(result.turnId, result.eventSeq),
        onError: (error) => toast.error(`重新生成失败：${error instanceof Error ? error.message : "请稍后重试"}`),
      },
    );
  }

  function handleEditMessage(message: Message, content: string) {
    if (!threadId || !message.turnId) return;
    editTurn.mutate(
      { threadId, turnId: message.turnId, content },
      {
        onSuccess: (result) => trackServerTurn(result.turnId, result.eventSeq),
        onError: (error) => toast.error(`编辑失败：${error instanceof Error ? error.message : "请稍后重试"}`),
      },
    );
  }

  function handleBranchMessage(message: Message) {
    if (!threadId) return;
    branchMessage.mutate(
      { threadId, messageId: message.messageId },
      {
        onSuccess: (clone) => {
          onSelectThread(clone.threadId);
          toast.success("已从该回答创建分支。");
        },
        onError: (error) => toast.error(
          "创建分支失败：" + (error instanceof Error ? error.message : "请稍后重试"),
        ),
      },
    );
  }

  function handleFollowUp(action: "trace" | "share") {
    if (action === "trace") {
      onOpenTrace();
      return;
    }
    const last = [...(messages ?? [])]
      .reverse()
      .find((message) => message.role === "assistant");
    if (!last) return;
    if (!navigator.clipboard) {
      toast.warning("当前环境不支持剪贴板。");
      return;
    }
    void navigator.clipboard
      .writeText(last.content)
      .then(() => toast.success("结论已复制到剪贴板。"))
      .catch(() => toast.error("复制失败，请手动选择文本。"));
  }

  return {
    handleStop,
    handleRegenerate,
    handleEditMessage,
    handleBranchMessage,
    handleFollowUp,
  };
}
