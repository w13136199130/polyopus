/** Memory hooks for 个性化 · 记忆. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { memories } from "@/lib/api/endpoints";
import type { MemoryAtom } from "@/lib/api/wire";
import { getLocale, type Locale } from "@/lib/i18n";
import { personalizationMemoryText } from "@/lib/personalizationMemoryI18n";
import { workspaceKeys } from "@/features/workspace/api";

export const memoryKeys = {
  list: (filters: {
    kind?: string; status?: string; source?: string; agentId?: string;
  }) =>
    ["memories", filters.kind ?? "", filters.status ?? "",
     filters.source ?? "", filters.agentId ?? ""] as const,
  pause: ["memories", "pause"] as const,
  search: (query: string) => ["memories", "search", query] as const,
  extractionJobs: (status?: string) =>
    ["memories", "extraction-jobs", status ?? ""] as const,
  summary: (agentId?: string) => ["memories", "summary", agentId ?? ""] as const,
  events: (agentId?: string) => ["memories", "events", agentId ?? ""] as const,
  emotions: (agentId?: string) => ["memories", "emotions", agentId ?? ""] as const,
  settings: (agentId?: string) => ["memories", "settings", agentId ?? ""] as const,
  topics: (agentId?: string) => ["memory-topics", agentId ?? ""] as const,
};

export function useMemories(filters: {
  kind?: string; status?: string; source?: string; agentId?: string;
}) {
  return useQuery({
    queryKey: memoryKeys.list(filters),
    queryFn: () => memories.list({ ...filters, limit: 100 }),
  });
}

export function useMemoryPause() {
  return useQuery({ queryKey: memoryKeys.pause, queryFn: memories.getPause });
}

export function useMemorySummary(agentId?: string) {
  return useQuery({
    queryKey: memoryKeys.summary(agentId),
    queryFn: () => memories.summary(agentId),
  });
}

export function useMemoryEvents(agentId?: string) {
  return useQuery({
    queryKey: memoryKeys.events(agentId),
    queryFn: () => memories.events(agentId),
  });
}

export function useMemorySettings(agentId?: string) {
  return useQuery({
    queryKey: memoryKeys.settings(agentId),
    queryFn: () => memories.settings(agentId),
  });
}

export function useSetMemorySettings(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      enabled: boolean;
      captureMode: "turn_end" | "idle" | "interval";
      idleMinutes: number;
      intervalMinutes: number;
      extractorModel?: string;
    }) => memories.setSettings({ ...body, agentId }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: memoryKeys.settings(agentId) });
    },
  });
}

export function useMemoryTopics(agentId?: string) {
  return useQuery({
    queryKey: memoryKeys.topics(agentId),
    queryFn: () => memories.topics(agentId),
  });
}

export function useRebuildTopics(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => memories.rebuildTopics(agentId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: memoryKeys.topics(agentId) });
    },
  });
}

export function useUpdateTopic(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      topicId: string; body: { title?: string; summary?: string };
    }) => memories.updateTopic(input.topicId, input.body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: memoryKeys.topics(agentId) });
    },
  });
}

export function useDeleteTopic(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (topicId: string) => memories.removeTopic(topicId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: memoryKeys.topics(agentId) });
    },
  });
}

export function useResolveConflict() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { atomId: string; keep: "new" | "old" }) =>
      memories.resolve(input.atomId, input.keep),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["memories"] });
      void client.invalidateQueries({ queryKey: workspaceKeys.docs("user") });
    },
  });
}

export function useEmotionDiary(agentId?: string) {
  return useQuery({
    queryKey: memoryKeys.emotions(agentId),
    queryFn: () => memories.emotions(agentId),
  });
}

export function useCreateEmotion(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { mood: string; note: string; agentId?: string }) =>
      memories.createEmotion(body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: memoryKeys.emotions(agentId) });
    },
  });
}

export function useDeleteEmotion(agentId?: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (entryId: string) => memories.removeEmotion(entryId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: memoryKeys.emotions(agentId) });
    },
  });
}

export function useSetMemoryPause() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { paused: boolean; until?: string }) => memories.setPause(body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["memories"] });
    },
  });
}

export function useCreateMemory() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      kind: string; text: string; confidence?: number;
      evidence?: Record<string, unknown>; agentId?: string;
    }) => memories.create(body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["memories"] });
      void client.invalidateQueries({ queryKey: workspaceKeys.docs("user") });
    },
  });
}

export function useUpdateMemory() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { atomId: string; text?: string; status?: string; reason?: string }) =>
      memories.update(input.atomId, {
        ...(input.text !== undefined ? { text: input.text } : {}),
        ...(input.status !== undefined ? { status: input.status } : {}),
        ...(input.reason !== undefined ? { reason: input.reason } : {}),
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["memories"] });
      void client.invalidateQueries({ queryKey: workspaceKeys.docs("user") });
    },
  });
}

export function useDeleteMemory() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (atomId: string) => memories.remove(atomId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["memories"] });
      void client.invalidateQueries({ queryKey: workspaceKeys.docs("user") });
    },
  });
}

export function useSearchMemories() {
  return useMutation({
    mutationFn: (input: string | { query: string; agentId?: string }) => {
      if (typeof input === "string") return memories.search(input);
      return memories.search(input.query, 20, input.agentId);
    },
  });
}

export function useExtractionJobs(status?: string) {
  return useQuery({
    queryKey: memoryKeys.extractionJobs(status),
    queryFn: () => memories.extractionJobs(status),
  });
}

export function useRetryExtractionJob() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) => memories.retryExtractionJob(jobId),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["memories"] });
      void client.invalidateQueries({ queryKey: workspaceKeys.docs("user") });
    },
  });
}

export function useMemoryExport() {
  return useMutation({ mutationFn: (format: "jsonl" | "json") => memories.export(format) });
}

export function memoryKindLabel(
  kind: string,
  locale: Locale = getLocale(),
): string {
  if (kind === "preference") return personalizationMemoryText("偏好", undefined, locale);
  if (kind === "fact") return personalizationMemoryText("事实", undefined, locale);
  if (kind === "episode") return personalizationMemoryText("情节", undefined, locale);
  if (kind === "profile") return personalizationMemoryText("画像", undefined, locale);
  if (kind === "skill") return personalizationMemoryText("技能", undefined, locale);
  return kind;
}

export function memoryStatusLabel(
  status: string,
  locale: Locale = getLocale(),
): string {
  if (status === "active") return personalizationMemoryText("生效中", undefined, locale);
  if (status === "pending_review") return personalizationMemoryText("待复核", undefined, locale);
  if (status === "retired") return personalizationMemoryText("已退休", undefined, locale);
  if (status === "candidate") return personalizationMemoryText("候选", undefined, locale);
  return status;
}

export type { MemoryAtom };
