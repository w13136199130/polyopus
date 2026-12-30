/** P1-02 plan projections and mutations. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { plans as plansApi } from "@/lib/api/endpoints";

export type PlanTaskStatus =
  | "pending" | "running" | "done" | "failed" | "skipped"
  | "needs_approval";

export type PlanStatus =
  | "pending_confirmation" | "confirmed" | "executing" | "completed"
  | "failed" | "cancelled" | "superseded";

export interface PlanTask {
  taskId: string;
  seq: number;
  description: string;
  deps: string[];
  assignee: string;
  acceptance: unknown[];
  budget: Record<string, unknown>;
  expectedArtifacts: unknown[];
  priority: number;
  status: PlanTaskStatus;
  executionId: string | null;
  turnId: string | null;
  runId: string | null;
  result: { status?: string; summary?: string; runId?: string } | null;
  error: { code?: string; message?: string } | null;
  artifacts: unknown[];
  usage: Record<string, unknown>;
  startedAt: number | null;
  endedAt: number | null;
  updatedAt: number;
}

export interface PlanExecution {
  executionId: string;
  planId: string;
  revision: number;
  threadId: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  createdBy: string;
  createdAt: number;
  updatedAt: number;
  endedAt: number | null;
}

export interface PlanRevisionMeta {
  revision: number;
  status: PlanStatus;
  title: string;
  summary: string;
  createdAt: number;
  confirmedBy: string | null;
  confirmedAt: number | null;
}

export interface PlanView {
  planId: string;
  threadId: string;
  currentRevision: number;
  revision: number;
  status: PlanStatus;
  planStatus: PlanStatus;
  title: string;
  summary: string;
  budget: Record<string, unknown>;
  sourceTurnId: string | null;
  createdBy: string;
  createdAt: number;
  updatedAt: number;
  confirmedBy: string | null;
  confirmedAt: number | null;
  tasks: PlanTask[];
  executions: PlanExecution[];
  revisions: PlanRevisionMeta[];
}

export interface PlanTaskInput {
  id?: string;
  task: string;
  dependsOn?: string[];
  assignee?: string;
  acceptance?: unknown[];
  budget?: Record<string, unknown>;
  expectedArtifacts?: unknown[];
  priority?: number;
}

export interface PlanPayloadInput {
  title?: string;
  summary?: string;
  budget?: Record<string, unknown>;
  tasks: PlanTaskInput[];
}

export interface PlanListResponse {
  items: PlanView[];
  nextCursor: string | null;
}

export interface PlanExecuteResponse {
  plan: PlanView;
  execution: PlanExecution | null;
}

export const planKeys = {
  all: ["plans"] as const,
  thread: (threadId: string) => ["plans", threadId] as const,
  detail: (planId: string) => ["plan", planId] as const,
};

export function useThreadPlans(threadId: string | null) {
  return useQuery({
    queryKey: planKeys.thread(threadId ?? "none"),
    queryFn: async () =>
      (await plansApi.list(threadId as string)) as unknown as PlanListResponse,
    enabled: threadId !== null,
    staleTime: 2_000,
    refetchInterval: 5_000,
  });
}

export function usePlan(planId: string | null, revision?: number) {
  return useQuery({
    queryKey: [...planKeys.detail(planId ?? "none"), revision ?? "latest"],
    queryFn: async () =>
      (await plansApi.get(planId as string, revision)) as unknown as PlanView,
    enabled: planId !== null,
    staleTime: 2_000,
    refetchInterval: 5_000,
  });
}

function useInvalidatePlans() {
  const client = useQueryClient();
  return (planId: string) => {
    void client.invalidateQueries({ queryKey: planKeys.all });
    void client.invalidateQueries({ queryKey: planKeys.detail(planId) });
  };
}

export function useExecutePlan() {
  const invalidate = useInvalidatePlans();
  return useMutation({
    mutationFn: async (input: { planId: string; revision: number }) =>
      (await plansApi.execute(
        input.planId, input.revision,
      )) as unknown as PlanExecuteResponse,
    onSuccess: (_data, input) => invalidate(input.planId),
  });
}

export function useRevisePlan() {
  const invalidate = useInvalidatePlans();
  return useMutation({
    mutationFn: async (input: {
      planId: string;
      baseRevision: number;
      payload: PlanPayloadInput;
    }) => (await plansApi.revise(input.planId, {
      baseRevision: input.baseRevision,
      ...input.payload,
    } as never)) as unknown as PlanView,
    onSuccess: (_data, input) => invalidate(input.planId),
  });
}

export function useCancelPlan() {
  const invalidate = useInvalidatePlans();
  return useMutation({
    mutationFn: async (input: { planId: string; revision?: number }) =>
      (await plansApi.cancel(
        input.planId, input.revision,
      )) as unknown as PlanView,
    onSuccess: (_data, input) => invalidate(input.planId),
  });
}
