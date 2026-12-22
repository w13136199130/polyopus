/** Helpers for the admin model service drawer. */

import type { ModelServiceFamily, ModelServiceRow } from "@/lib/api/wire";
import type { ModelSettingDraft } from "./AdminModelFamilyPanels";

export interface ModelServiceFormValues {
  name: string;
  baseUrl: string;
  models: string;
  note: string;
  defaultModel: string;
  modelSettings: Record<string, ModelSettingDraft>;
  imageEnabled: boolean;
  videoEnabled: boolean;
  imageModel: string;
  videoModel: string;
  generationModels: string[];
  secretId: string;
  appId: string;
  realtimeAsr: boolean;
  voiceName: string;
  googleCx: string;
  searchPath: string;
}

export function modelServiceFormValues(
  current: ModelServiceRow | null,
): ModelServiceFormValues {
  const settings: Record<string, ModelSettingDraft> = {};
  for (const item of current?.modelItems ?? []) {
    settings[item.name] = {
      displayName: item.displayName && item.displayName !== item.name
        ? item.displayName
        : "",
      enabled: item.enabled,
    };
  }
  const cfg = current?.config ?? {};
  const serviceModels = current?.models ?? [];
  const storedModels = Array.isArray(cfg.availableModels)
    ? cfg.availableModels.filter((item): item is string => typeof item === "string")
    : [];
  return {
    name: current?.name ?? "",
    baseUrl: current?.baseUrl ?? "",
    models: serviceModels.join("\n"),
    note: current?.note ?? "",
    defaultModel: String(cfg.defaultModel ?? ""),
    modelSettings: settings,
    imageEnabled: typeof cfg.imageEnabled === "boolean" ? cfg.imageEnabled : true,
    videoEnabled: typeof cfg.videoEnabled === "boolean" ? cfg.videoEnabled : true,
    imageModel: typeof cfg.imageModel === "string" && cfg.imageModel
      ? cfg.imageModel
      : serviceModels[0] ?? "",
    videoModel: typeof cfg.videoModel === "string" && cfg.videoModel
      ? cfg.videoModel
      : serviceModels[1] ?? serviceModels[0] ?? "",
    generationModels: Array.from(new Set([...serviceModels, ...storedModels])),
    secretId: typeof cfg.secretId === "string" ? cfg.secretId : "",
    appId: typeof cfg.appId === "string" ? cfg.appId : "",
    realtimeAsr: cfg.realtimeAsr === true,
    voiceName: typeof cfg.voice === "string" && cfg.voice
      ? cfg.voice
      : current?.family === "voice_tts" && current?.providerKey === "xiaomi_mimo"
        ? "冰糖（中文女）"
        : "alloy",
    googleCx: typeof cfg.cx === "string" ? cfg.cx : "",
    searchPath: typeof cfg.searchPath === "string" ? cfg.searchPath : "",
  };
}

export function parseModelNames(models: string): string[] {
  return Array.from(new Set(
    models
      .split(/[,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean),
  ));
}

export function cleanModelSettings(
  names: string[],
  modelSettings: Record<string, ModelSettingDraft>,
): Record<string, ModelSettingDraft> {
  const out: Record<string, ModelSettingDraft> = {};
  for (const modelName of names) {
    const existing = modelSettings[modelName] ?? { displayName: "", enabled: true };
    out[modelName] = {
      displayName: existing.displayName.trim(),
      enabled: existing.enabled,
    };
  }
  return out;
}

export interface ModelServiceConfigInput {
  service: ModelServiceRow | null;
  family: ModelServiceFamily;
  providerKey: string;
  cleanModels: string[];
  cleanSettings: Record<string, ModelSettingDraft>;
  note: string;
  defaultModel: string;
  imageEnabled: boolean;
  videoEnabled: boolean;
  imageModel: string;
  videoModel: string;
  generationModels: string[];
  secretId: string;
  appId: string;
  realtimeAsr: boolean;
  voiceName: string;
  googleCx: string;
  searchPath: string;
}

export function buildModelServiceConfig(
  input: ModelServiceConfigInput,
): Record<string, unknown> {
  const {
    service,
    family,
    providerKey,
    cleanModels,
    cleanSettings,
    note,
    defaultModel,
    imageEnabled,
    videoEnabled,
    imageModel,
    videoModel,
    generationModels,
    secretId,
    appId,
    realtimeAsr,
    voiceName,
    googleCx,
    searchPath,
  } = input;
  const isEmbedding = family === "embedding";
  const isGeneration = family === "generation";
  const isVoice = family === "voice_stt" || family === "voice_tts";
  const isVoiceTts = family === "voice_tts";
  const isSearch = family === "search";
  return {
    ...(service?.config ?? {}),
    models: cleanModels,
    note: note.trim(),
    ...(isEmbedding ? {
      modelSettings: cleanSettings,
      defaultModel: defaultModel || null,
    } : {}),
    ...(isGeneration ? {
      imageEnabled,
      videoEnabled,
      imageModel: imageModel.trim(),
      videoModel: videoModel.trim(),
      availableModels: generationModels,
    } : {}),
    ...(isVoice && providerKey === "tencent_cloud" ? {
      secretId: secretId.trim(),
      appId: appId.trim(),
      realtimeAsr,
    } : {}),
    ...(isVoiceTts ? {
      voice: voiceName,
    } : {}),
    ...(isSearch ? {
      ...(googleCx.trim() ? { cx: googleCx.trim() } : {}),
      ...(searchPath.trim() ? { searchPath: searchPath.trim() } : {}),
    } : {}),
  };
}
