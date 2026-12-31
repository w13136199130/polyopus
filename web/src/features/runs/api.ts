/** P1-01/P1-06 run projections and step retry hooks. */

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { agentRuns, runs as runsApi } from "@/lib/api/endpoints";

export type AgentRunState =
  | "pending" | "running" | "waiting_approval" | "waiting_input"
  | "completed" | "failed" | "cancelled";

export interface AgentRunDto {
  runId: string;
  kind: "main" | "subagent" | "team" | "team_member";
  parentRunId: string | null;
  source: string;
  state: AgentRunState;
  sourceState: string;
  threadId: string | null;
  turnId: string | null;
  teamId: string | null;
  taskId: string | null;
  planId: string | null;
  model: string | null;
  usage: {
    inputTokens?: number;
    outputTokens?: number;
    costMicros?: number;
  };
  result: { summary?: string; status?: string } | null;
  error: { code?: string; message?: string; runId?: string; taskId?: string } | null;
  artifacts: Array<{ artifactId?: string; kind?: string; ref?: string; mime?: string }>;
  startedAt: number | null;
  endedAt: number | null;
  updatedAt: number;
  agentId?: string;
  agentName?: string;
  task?: string;
  rounds?: number;
  tools?: string[];
  mode?: string;
  attempt?: number;
}

export interface RunStepDto {
  id: string;
  idx: number;
  status: string;
  toolKey?: string | null;
  toolCallId?: string | null;
  error?: { code?: string; message?: string } | null;
  retryable?: boolean;
  startedAt?: number | null;
  endedAt?: number | null;
}

export interface RunStepList {
  items: RunStepDto[];
  nextCursor?: string | null;
}

export const runKeys = {
  all: ["agent-runs"] as const,
  thread: (threadId: string) => ["agent-runs", threadId] as const,
  steps: (runId: string) => ["run-steps", runId] as const,
};

export function useThreadAgentRuns(
  threadId: string | null, excludeChat = true,
) {
  return useInfiniteQuery({
    queryKey: [...runKeys.thread(threadId ?? "none"), { excludeChat }],
    queryFn: async ({ pageParam }) => {
      const response = await agentRuns.list(
        threadId as string, 50, pageParam, excludeChat,
      );
      return response as unknown as { items: AgentRunDto[]; nextCursor: string | null };
    },
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.nextCursor ?? undefined,
    enabled: threadId !== null,
    staleTime: 1_000,
    refetchInterval: 2_000,
  });
}

export function useRunSteps(runId: string | null) {
  return useQuery({
    queryKey: runKeys.steps(runId ?? "none"),
    queryFn: async () =>
      (await runsApi.steps(runId as string)) as unknown as RunStepList,
    enabled: runId !== null,
    staleTime: 1_000,
    refetchInterval: 2_000,
  });
}

export function useRetryRunStep() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (input: { runId: string; stepId: string }) =>
      runsApi.retryStep(input.runId, input.stepId),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({ queryKey: runKeys.all });
      void client.invalidateQueries({ queryKey: runKeys.steps(input.runId) });
    },
  });
}
