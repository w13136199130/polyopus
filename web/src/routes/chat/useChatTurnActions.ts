/**
 * Message-level turn actions for the chat page: stop, regenerate, edit,
 * branch, server-turn tracking and follow-up clipboard helpers.
 */

import { useToast } from "@/components/ui";
import {
  useBranchMessage,
  useEditTurn,
  useRegenerateTurn,
  useRetryStep,
  useStopTurn,
} from "@/features/chat/api";
import type { ToolStep } from "@/features/chat/message-trace";
import type { UseChatStream } from "@/features/chat/useChatStream";
import { runs } from "@/lib/api/endpoints";
import type { Message } from "@/lib/api/wire";
import { chatText } from "@/lib/chatI18n";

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
  /** Re-run one failed tool step of the newest turn (G-CHAT-04). */
  handleRetryStep: (step: ToolStep) => void;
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
  const retryStep = useRetryStep();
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
        onError: (error) => toast.error(chatText("重新生成失败：{error}", {
          error: error instanceof Error ? error.message : chatText("请稍后重试"),
        })),
      },
    );
  }

  function handleEditMessage(message: Message, content: string) {
    if (!threadId || !message.turnId) return;
    editTurn.mutate(
      { threadId, turnId: message.turnId, content },
      {
        onSuccess: (result) => trackServerTurn(result.turnId, result.eventSeq),
        onError: (error) => toast.error(chatText("编辑失败：{error}", {
          error: error instanceof Error ? error.message : chatText("请稍后重试"),
        })),
      },
    );
  }

  /**
   * The trace knows a step by its tool call id; the retry endpoint wants the
   * step that recorded it, so look it up first. Then it behaves like
   * regenerate: the turn is re-queued and tracked live from the requeue.
   */
  async function handleRetryStep(step: ToolStep) {
    if (!threadId || !step.runId) return;
    try {
      const { items } = await runs.steps(step.runId);
      const target = items.find((item) => item.toolCallId === step.id);
      if (!target) {
        toast.error(chatText("这一步没有可重试的记录。"));
        return;
      }
      if (!target.retryable) {
        toast.error(
          target.status === "failed"
            ? chatText("这一步所在的回合已不能重试，请改用“重新生成”。")
            : chatText("只有失败的步骤才能重试。"),
        );
        return;
      }
      const result = await retryStep.mutateAsync({
        threadId, runId: step.runId, stepId: target.id,
      });
      toast.info(chatText("已从这一步继续执行。"));
      trackServerTurn(result.turnId, result.eventSeq);
    } catch (error) {
      toast.error(chatText("重试失败：{error}", {
        error: error instanceof Error ? error.message : chatText("请稍后重试"),
      }));
    }
  }

  function handleBranchMessage(message: Message) {
    if (!threadId) return;
    branchMessage.mutate(
      { threadId, messageId: message.messageId },
      {
        onSuccess: (clone) => {
          onSelectThread(clone.threadId);
          toast.success(chatText("已从该回答创建分支。"));
        },
        onError: (error) => toast.error(chatText("创建分支失败：{error}", {
          error: error instanceof Error ? error.message : chatText("请稍后重试"),
        })),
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
      toast.warning(chatText("当前环境不支持剪贴板。"));
      return;
    }
    void navigator.clipboard
      .writeText(last.content)
      .then(() => toast.success(chatText("结论已复制到剪贴板。")))
      .catch(() => toast.error(chatText("复制失败，请手动选择文本。")));
  }

  return {
    handleStop,
    handleRegenerate,
    handleRetryStep,
    handleEditMessage,
    handleBranchMessage,
    handleFollowUp,
  };
}
