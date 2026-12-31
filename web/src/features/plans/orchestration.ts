/** P1-04 ask-mode proposals: query, confirm and dismiss. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { orchestration as orchestrationApi } from "@/lib/api/endpoints";
import { runKeys } from "@/features/runs/api";
import { planKeys } from "./api";

export interface OrchestrationCandidate {
  subagentId: string;
  name?: string;
}

export interface OrchestrationDecision {
  decisionId: string;
  threadId: string;
  turnId: string | null;
  runId: string | null;
  mode: string;
  decision: string;
  reason: string;
  candidates: OrchestrationCandidate[];
  kept: OrchestrationCandidate[];
  dropped: OrchestrationCandidate[];
  planId: string | null;
  executionId: string | null;
  budget: Record<string, unknown>;
  detail: Record<string, unknown>;
  createdAt: number;
}

export interface OrchestrationDecisionList {
  items: OrchestrationDecision[];
  nextCursor: string | null;
}

export function useOrchestrationDecisions(
  threadId: string | null,
  enabled: boolean,
) {
  return useQuery({
    queryKey: ["orchestration-decisions", threadId ?? "none"],
    queryFn: async () =>
      (await orchestrationApi.decisions(threadId as string)) as unknown as
        OrchestrationDecisionList,
    enabled: threadId !== null && enabled,
    staleTime: 1_000,
    refetchInterval: 2_000,
  });
}

function useResolveOrchestration(
  mode: "confirm" | "dismiss",
) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (input: { threadId: string; decisionId: string }) =>
      mode === "confirm"
        ? orchestrationApi.confirm(input.threadId, input.decisionId)
        : orchestrationApi.dismiss(input.threadId, input.decisionId),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({
        queryKey: ["orchestration-decisions", input.threadId],
      });
      void client.invalidateQueries({ queryKey: planKeys.all });
      void client.invalidateQueries({ queryKey: runKeys.all });
    },
  });
}

export function useConfirmOrchestration() {
  return useResolveOrchestration("confirm");
}

export function useDismissOrchestration() {
  return useResolveOrchestration("dismiss");
}
