/** Admin → 对话模型：共享类型、表单辅助与能力字段组件。 */

import { useState } from "react";
import { Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import { apiErrorMessage } from "@/lib/api/client";
import { adminModelsText, useAdminModelsT } from "@/lib/adminModelsI18n";
import type {
  ProviderModelCaps,
  ProviderModelRow,
  ProviderRow,
} from "@/lib/api/wire";
import styles from "./AdminConfig.module.css";

export function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

export function kindLabel(kind: string): string {
  if (kind === "openai_compat" || kind === "openai") return adminModelsText("OpenAI 兼容");
  return kind || adminModelsText("OpenAI 兼容");
}

export function providerStatus(row: ProviderRow): { label: string; tone: string } {
  if (!row.enabled) return { label: adminModelsText("未激活"), tone: styles.badgeNeutral };
  if (row.status === "authorized") return { label: adminModelsText("可用"), tone: styles.badgeGreen };
  if (row.status === "error") return { label: adminModelsText("连接失败"), tone: styles.badgeRed };
  if (!row.configured) return { label: adminModelsText("未配置"), tone: styles.badgeNeutral };
  return { label: adminModelsText("待测试"), tone: styles.badgeAmber };
}

export type EffortValue = NonNullable<ProviderModelCaps["reasoning_effort"]>;
export type ReasoningLevel = "low" | "medium" | "high" | "max";

export const REASONING_LEVELS: ReasoningLevel[] = ["low", "medium", "high", "max"];

export const EFFORT_OPTIONS: Array<{ value: EffortValue; label: string }> = [
  { value: "auto", label: "自动" },
  { value: "off", label: "关闭" },
  { value: "low", label: "low" },
  { value: "medium", label: "medium" },
  { value: "high", label: "high" },
  { value: "max", label: "max" },
];

export const CONTEXT_PRESETS = [
  { label: "8K", value: 8192 },
  { label: "32K", value: 32768 },
  { label: "64K", value: 65536 },
  { label: "128K", value: 131072 },
  { label: "200K", value: 200000 },
  { label: "1M", value: 1000000 },
];

export const OUTPUT_PRESETS = [
  { label: "4K", value: 4096 },
  { label: "8K", value: 8192 },
  { label: "16K", value: 16384 },
  { label: "32K", value: 32768 },
  { label: "64K", value: 65536 },
];

export const PROTOCOL_OPTIONS = [
  { value: "auto", label: "自动" },
  { value: "mark_only", label: "仅标记（始终推理）" },
  { value: "openai", label: "OpenAI / Gemini / Groq" },
  { value: "anthropic_adaptive", label: "Anthropic Adaptive" },
  { value: "anthropic_token", label: "Anthropic Token 预算" },
  { value: "deepseek", label: "DeepSeek / GLM / Kimi" },
  { value: "tokenhub", label: "TokenHub 嵌套强度" },
  { value: "dashscope", label: "DashScope / 阿里云" },
  { value: "openrouter", label: "OpenRouter" },
];

export function formatContextTokens(tokens: number | undefined): string {
  if (!tokens || tokens <= 0) return "";
  if (tokens >= 1_000_000 && tokens % 1_000_000 === 0) {
    return `${tokens / 1_000_000}M`;
  }
  if (tokens >= 1024 && tokens % 1024 === 0) return `${tokens / 1024}K`;
  if (tokens >= 1000 && tokens % 1000 === 0) return `${tokens / 1000}K`;
  return String(tokens);
}

export interface ModelTag {
  key: string;
  label: string;
  tone: "reasoning" | "text" | "vision" | "context" | "effort";
}

export function modelTags(caps: ProviderModelCaps): ModelTag[] {
  const tags: ModelTag[] = [];
  if (caps.supports_reasoning) {
    tags.push({ key: "reasoning", label: adminModelsText("推理"), tone: "reasoning" });
  }
  tags.push({ key: "text", label: adminModelsText("文本"), tone: "text" });
  if (caps.supports_vision) {
    tags.push({ key: "vision", label: adminModelsText("图像"), tone: "vision" });
  }
  if (caps.supports_audio) {
    tags.push({ key: "audio", label: adminModelsText("音频"), tone: "text" });
  }
  if (caps.max_input_tokens) {
    tags.push({
      key: "context",
      label: adminModelsText("上下文 {tokens}", {
        tokens: formatContextTokens(caps.max_input_tokens),
      }),
      tone: "context",
    });
  }
  const effort = caps.reasoning_effort;
  if (effort === "auto") {
    tags.push({ key: "effort", label: adminModelsText("自动"), tone: "effort" });
  } else if (effort && effort !== "off") {
    const label = EFFORT_OPTIONS.find((item) => item.value === effort)?.label ?? effort;
    tags.push({
      key: "effort",
      label: adminModelsText("思考 {label}", { label: adminModelsText(label) }),
      tone: "effort",
    });
  }
  return tags;
}

export interface PoolModel {
  modelId: string;
  name: string;
  displayName: string | null;
  providerId: string;
  caps: ProviderModelCaps;
  enabled: boolean;
  isDefault: boolean;
}

export interface PoolGroup {
  provider: string;
  providerId: string;
  kind: string;
  configured: boolean;
  env: boolean;
  models: PoolModel[];
}

export interface ModelFormState {
  enabled: boolean;
  displayName: string;
  supports_reasoning: boolean;
  supports_tools: boolean;
  supports_vision: boolean;
  supports_audio: boolean;
  allow_disable_reasoning: boolean;
  max_input_tokens: number;
  max_output_tokens: number;
  reasoning_effort: EffortValue;
  reasoning_levels: ReasoningLevel[];
  reasoning_protocol: string;
  reasoning_strength_type: "effort" | "token";
}

export function isReasoningLevel(value: string): value is ReasoningLevel {
  return (REASONING_LEVELS as string[]).includes(value);
}

export function emptyModelForm(): ModelFormState {
  return {
    enabled: true,
    displayName: "",
    supports_reasoning: false,
    supports_tools: true,
    supports_vision: false,
    supports_audio: false,
    allow_disable_reasoning: true,
    max_input_tokens: 0,
    max_output_tokens: 0,
    reasoning_effort: "off",
    reasoning_levels: [],
    reasoning_protocol: "auto",
    reasoning_strength_type: "effort",
  };
}

export function modelFormOf(row: ProviderModelRow): ModelFormState {
  const caps = row.caps ?? {};
  const levels = Array.isArray(caps.reasoning_levels)
    ? caps.reasoning_levels.filter(isReasoningLevel)
    : [];
  const supportsReasoning = Boolean(caps.supports_reasoning);
  return {
    enabled: row.enabled,
    displayName: row.displayName ?? "",
    supports_reasoning: supportsReasoning,
    // P1-08 compatibility: older rows used caps_json={} and historically
    // received tools; only an explicit false disables tool calling.
    supports_tools: caps.supports_tools !== false,
    supports_vision: Boolean(caps.supports_vision),
    supports_audio: Boolean(caps.supports_audio),
    allow_disable_reasoning: caps.allow_disable_reasoning ?? true,
    max_input_tokens: caps.max_input_tokens ?? 0,
    max_output_tokens: caps.max_output_tokens ?? 0,
    reasoning_effort: caps.reasoning_effort
      ?? (supportsReasoning ? "auto" : "off"),
    reasoning_levels: levels,
    reasoning_protocol: caps.reasoning_protocol ?? "auto",
    reasoning_strength_type: caps.reasoning_strength_type ?? "effort",
  };
}

export function modelCapsPayload(form: ModelFormState): Record<string, unknown> {
  return {
    supports_reasoning: form.supports_reasoning,
    supports_tools: form.supports_tools,
    supports_vision: form.supports_vision,
    supports_audio: form.supports_audio,
    allow_disable_reasoning: form.allow_disable_reasoning,
    max_input_tokens: Math.max(0, Math.round(form.max_input_tokens)),
    max_output_tokens: Math.max(0, Math.round(form.max_output_tokens)),
    reasoning_effort: form.supports_reasoning
      ? form.reasoning_effort
      : "off",
    reasoning_levels: form.reasoning_levels,
    reasoning_protocol: form.reasoning_protocol,
    reasoning_strength_type: form.reasoning_strength_type,
  };
}

export interface ProviderPreset {
  key: string;
  name: string;
  initial: string;
  tone: string;
  description: string;
  baseUrl: string;
  models: string[];
}

export const PROVIDER_PRESETS: readonly ProviderPreset[] = [
  {
    key: "deepseek", name: "DeepSeek", initial: "D", tone: "icon0",
    description: "DeepSeek 官方 API", baseUrl: "https://api.deepseek.com/v1",
    models: ["deepseek-chat", "deepseek-reasoner"],
  },
  {
    key: "qwen", name: "通义千问", initial: "通", tone: "icon1",
    description: "阿里云百炼 · 通义千问",
    baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    models: ["qwen-max", "qwen-plus", "qwen-turbo"],
  },
  {
    key: "glm", name: "智谱 GLM", initial: "G", tone: "icon3",
    description: "智谱开放平台 GLM", baseUrl: "https://open.bigmodel.cn/api/paas/v4",
    models: ["glm-4-plus", "glm-4-flash"],
  },
  {
    key: "doubao", name: "豆包 / 火山方舟", initial: "豆", tone: "icon2",
    description: "火山引擎方舟模型服务",
    baseUrl: "https://ark.cn-beijing.volces.com/api/v3",
    models: ["doubao-pro-32k", "doubao-lite-32k"],
  },
  {
    key: "kimi", name: "Kimi (Moonshot)", initial: "K", tone: "icon0",
    description: "Moonshot Kimi 模型", baseUrl: "https://api.moonshot.cn/v1",
    models: ["kimi-k2", "moonshot-v1-8k"],
  },
  {
    key: "siliconflow", name: "SiliconFlow", initial: "S", tone: "icon1",
    description: "SiliconFlow 模型托管", baseUrl: "https://api.siliconflow.cn/v1",
    models: ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"],
  },
  {
    key: "minimax", name: "MiniMax", initial: "M", tone: "icon3",
    description: "MiniMax 开放平台", baseUrl: "https://api.minimax.cn/v1",
    models: ["MiniMax-Text-01", "abab6.5s-chat"],
  },
  {
    key: "hunyuan", name: "腾讯云", initial: "腾", tone: "icon2",
    description: "腾讯混元大模型", baseUrl: "https://api.hunyuan.cloud.tencent.com/v1",
    models: ["hunyuan-turbos-latest", "hunyuan-large"],
  },
  {
    key: "spark", name: "讯飞星火", initial: "讯", tone: "icon0",
    description: "讯飞星火开放平台", baseUrl: "https://spark-api-open.xf-yun.com/v1",
    models: ["4.0Ultra", "generalv3.5"],
  },
  {
    key: "modelscope", name: "ModelScope", initial: "魔", tone: "icon1",
    description: "魔搭社区模型服务", baseUrl: "https://api-inference.modelscope.cn/v1",
    models: ["Qwen/Qwen2.5-72B-Instruct"],
  },
  {
    key: "mimo", name: "小米 MiMo", initial: "米", tone: "icon3",
    description: "小米 MiMo 模型服务", baseUrl: "https://api.xiaomimimo.com/v1",
    models: ["mimo-v2-flash"],
  },
  {
    key: "openai", name: "OpenAI", initial: "O", tone: "icon2",
    description: "OpenAI 官方 API", baseUrl: "https://api.openai.com/v1",
    models: ["gpt-4o", "gpt-4o-mini"],
  },
];

export function normalizeUrl(value: string): string {
  return value.trim().replace(/\/+$/, "").toLowerCase();
}

export function presetProviderOf(
  providers: ProviderRow[], preset: ProviderPreset,
): ProviderRow | undefined {
  return providers.find((row) => (
    row.name === preset.name
    || row.name.toLowerCase() === preset.key
    || normalizeUrl(row.baseUrl) === normalizeUrl(preset.baseUrl)
  ));
}

export interface FormState {
  providerId: string | null;
  name: string;
  baseUrl: string;
  apiKey: string;
  models: string[];
  defaultModel: string;
  note: string;
}

export function formOf(row: ProviderRow | null): FormState {
  return {
    providerId: row?.providerId ?? null,
    name: row?.name ?? "",
    baseUrl: row?.baseUrl ?? "",
    apiKey: "",
    models: row ? row.models.map((model) => model.name) : [],
    defaultModel: row?.defaultModel ?? "",
    note: row?.note ?? "",
  };
}

export function apiKeyConsoleUrl(name: string, baseUrl: string): string | null {
  const haystack = `${name} ${baseUrl}`.toLowerCase();
  const links: Array<[string, string]> = [
    ["deepseek", "https://platform.deepseek.com/api_keys"],
    ["dashscope", "https://bailian.console.aliyun.com/?apiKey=1"],
    ["bigmodel", "https://open.bigmodel.cn/usercenter/apikeys"],
    ["volces", "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey"],
    ["moonshot", "https://platform.moonshot.cn/console/api-keys"],
    ["siliconflow", "https://cloud.siliconflow.cn/account/ak"],
    ["minimax", "https://platform.minimaxi.com/user-center/basic-information/interface-key"],
    ["hunyuan", "https://console.cloud.tencent.com/lkeap/api-key"],
    ["xf-yun", "https://console.xfyun.cn/services/cbm"],
    ["modelscope", "https://modelscope.cn/my/myaccesstoken"],
    ["xiaomimimo", "https://platform.xiaomimimo.com"],
    ["openai.com", "https://platform.openai.com/api-keys"],
  ];
  for (const [needle, url] of links) {
    if (haystack.includes(needle)) return url;
  }
  return null;
}

export function Icon({ path, size = 15 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export function SearchIcon() {
  return <Icon path={icons.search} size={14} />;
}

export function ModelCapabilityFields({
  value,
  onChange,
  prefix,
}: {
  value: ModelFormState;
  onChange: (next: ModelFormState) => void;
  prefix: string;
}) {
  const ct = useAdminModelsT();
  const [capOpen, setCapOpen] = useState(true);
  const [protocolOpen, setProtocolOpen] = useState(true);
  const set = (patch: Partial<ModelFormState>) => onChange({ ...value, ...patch });
  const toggleLevel = (level: ReasoningLevel) => {
    set({
      reasoning_levels: value.reasoning_levels.includes(level)
        ? value.reasoning_levels.filter((item) => item !== level)
        : REASONING_LEVELS.filter(
          (item) => item === level || value.reasoning_levels.includes(item),
        ),
    });
  };
  const specificStrength = value.reasoning_effort !== "auto"
    && value.reasoning_effort !== "off";
  return (
    <>
      <div className={styles.field}>
        <span>{ct("支持的输入类型")}</span>
        <div className={styles.multiSelectBox}>
          <span className={styles.multiChip}>{ct("文本")}</span>
          <button
            type="button"
            className={`${styles.multiChipToggle} ${
              value.supports_tools ? styles.multiChipOn : ""
            }`}
            data-testid={`${prefix}-tools`}
            aria-pressed={value.supports_tools}
            onClick={() => set({ supports_tools: !value.supports_tools })}
          >
            {ct("工具调用")}{value.supports_tools ? <span>×</span> : null}
          </button>
          <button
            type="button"
            className={`${styles.multiChipToggle} ${
              value.supports_vision ? styles.multiChipOn : ""
            }`}
            data-testid={`${prefix}-vision`}
            aria-pressed={value.supports_vision}
            onClick={() => set({ supports_vision: !value.supports_vision })}
          >
            {ct("图像")}{value.supports_vision ? <span>×</span> : null}
          </button>
          <button
            type="button"
            className={`${styles.multiChipToggle} ${
              value.supports_audio ? styles.multiChipOn : ""
            }`}
            data-testid={`${prefix}-audio`}
            aria-pressed={value.supports_audio}
            onClick={() => set({ supports_audio: !value.supports_audio })}
          >
            {ct("音频")}{value.supports_audio ? <span>×</span> : null}
          </button>
          <span className={styles.multiArrow}>⌄</span>
        </div>
      </div>

      <div className={styles.modelFieldGrid}>
        <div className={styles.field}>
          <span>{ct("上下文窗口（Token 数）")}</span>
          <input
            type="number"
            min={0}
            max={10000000}
            step={1024}
            placeholder={ct("如 16000（16K）")}
            data-testid={`${prefix}-context`}
            value={value.max_input_tokens || ""}
            onChange={(event) => set({
              max_input_tokens: Number(event.target.value) || 0,
            })}
          />
          <div className={styles.quickChips}>
            <span className={styles.quickLabel}>{ct("快速填写")}</span>
            {CONTEXT_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className={`${styles.quickChip} ${
                  value.max_input_tokens === preset.value ? styles.quickChipOn : ""
                }`}
                onClick={() => set({ max_input_tokens: preset.value })}
              >
                {preset.label}
              </button>
            ))}
            {value.max_input_tokens ? (
              <button
                type="button"
                className={styles.quickChip}
                onClick={() => set({ max_input_tokens: 0 })}
              >
                {ct("清除")}
              </button>
            ) : null}
          </div>
          <p className={styles.hint}>
            {value.max_input_tokens
              ? ct("约 {tokens} tokens（{count}），用于上下文占用提示，不影响能不能聊。", {
                tokens: formatContextTokens(value.max_input_tokens),
                count: value.max_input_tokens.toLocaleString(),
              })
              : ct("留空时不会推断上下文，也不显示上下文标签。")}
          </p>
        </div>
        <div className={styles.field}>
          <span>{ct("最大输出 Token")}</span>
          <input
            type="number"
            min={0}
            max={1000000}
            step={1024}
            placeholder={ct("如 16000（16K）")}
            data-testid={`${prefix}-max-output`}
            value={value.max_output_tokens || ""}
            onChange={(event) => set({
              max_output_tokens: Number(event.target.value) || 0,
            })}
          />
          <div className={styles.quickChips}>
            <span className={styles.quickLabel}>{ct("快速填写")}</span>
            {OUTPUT_PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                className={`${styles.quickChip} ${
                  value.max_output_tokens === preset.value ? styles.quickChipOn : ""
                }`}
                onClick={() => set({ max_output_tokens: preset.value })}
              >
                {preset.label}
              </button>
            ))}
            {value.max_output_tokens ? (
              <button
                type="button"
                className={styles.quickChip}
                onClick={() => set({ max_output_tokens: 0 })}
              >
                {ct("清除")}
              </button>
            ) : null}
          </div>
          <p className={styles.hint}>
            {value.max_output_tokens
              ? ct("约 {tokens} tokens。", {
                tokens: formatContextTokens(value.max_output_tokens),
              })
              : ct("留空使用默认输出上限。")}
          </p>
        </div>
      </div>

      <button
        type="button"
        className={styles.collapseLink}
        onClick={() => setCapOpen((open) => !open)}
      >
        <span aria-hidden="true">{capOpen ? "⌃" : "⌄"}</span>
        {capOpen ? ct("收起模型能力") : ct("展开模型能力")}
      </button>
      {capOpen ? (
        <div className={styles.modelCapPanel}>
          <div className={styles.capSwitchBlock}>
            <span className={styles.capFieldLabel}>{ct("支持推理")}</span>
            <Switch
              checked={value.supports_reasoning}
              label={ct("支持推理")}
              testId={`${prefix}-reasoning`}
              onChange={(next) => set({
                supports_reasoning: next,
                reasoning_effort: next
                  ? (value.reasoning_effort === "off" ? "auto" : value.reasoning_effort)
                  : "off",
              })}
            />
          </div>
          {value.supports_reasoning ? (
            <>
              <div className={styles.modelFieldGrid}>
                <div className={styles.field}>
                  <span>{ct("允许在对话里关闭思考")}</span>
                  <Switch
                    checked={value.allow_disable_reasoning}
                    label={ct("允许在对话里关闭思考")}
                    testId={`${prefix}-allow-disable`}
                    onChange={(next) => set({ allow_disable_reasoning: next })}
                  />
                  <p className={styles.hint}>
                    {ct("关闭后不能在对话里关掉推理，只走「默认思考」。")}
                  </p>
                </div>
                <label className={styles.field}>
                  <span>{ct("默认思考")}</span>
                  <select
                    data-testid={`${prefix}-effort`}
                    value={value.reasoning_effort}
                    onChange={(event) => set({
                      reasoning_effort: event.target.value as EffortValue,
                    })}
                  >
                    {EFFORT_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {ct(option.label)}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <button
                type="button"
                className={styles.collapseLink}
                onClick={() => setProtocolOpen((open) => !open)}
              >
                <span aria-hidden="true">{protocolOpen ? "⌃" : "⌄"}</span>
                {protocolOpen ? ct("收起推理协议") : ct("展开推理协议")}
              </button>
              {protocolOpen ? (
                <div className={styles.reasoningPanel}>
                  <div className={styles.field}>
                    <span>{ct("支持的思考强度")}</span>
                    <div className={styles.multiSelectBox}>
                      {REASONING_LEVELS.map((level) => {
                        const on = value.reasoning_levels.includes(level);
                        return (
                          <button
                            key={level}
                            type="button"
                            className={`${styles.multiChipToggle} ${
                              on ? styles.multiChipOn : ""
                            }`}
                            data-testid={`${prefix}-level-${level}`}
                            aria-pressed={on}
                            onClick={() => toggleLevel(level)}
                          >
                            {level}{on ? <span>×</span> : null}
                          </button>
                        );
                      })}
                      <span className={styles.multiArrow}>⌄</span>
                    </div>
                    <p className={styles.hint}>
                      {ct("可选 low / medium / high / max；未勾选时使用默认思考。")}
                    </p>
                  </div>
                  <div className={styles.modelFieldGrid}>
                    <label className={styles.field}>
                      <span>{ct("默认强度")}</span>
                      <select
                        data-testid={`${prefix}-default-strength`}
                        value={specificStrength ? value.reasoning_effort : ""}
                        onChange={(event) => {
                          const valueOrEmpty = event.target.value;
                          set({
                            reasoning_effort: valueOrEmpty
                              ? valueOrEmpty as EffortValue
                              : "auto",
                          });
                        }}
                      >
                        <option value="">{ct("跟随默认思考")}</option>
                        {REASONING_LEVELS.map((level) => (
                          <option key={level} value={level}>{level}</option>
                        ))}
                      </select>
                    </label>
                    <label className={styles.field}>
                      <span>{ct("强度类型")}</span>
                      <select
                        data-testid={`${prefix}-strength-type`}
                        value={value.reasoning_strength_type}
                        onChange={(event) => set({
                          reasoning_strength_type: event.target.value as
                            "effort" | "token",
                        })}
                      >
                        <option value="effort">{ct("强度档位")}</option>
                        <option value="token">{ct("Token 预算")}</option>
                      </select>
                    </label>
                  </div>
                  <label className={styles.field}>
                    <span>{ct("推理协议")}</span>
                    <select
                      data-testid={`${prefix}-protocol`}
                      value={value.reasoning_protocol}
                      onChange={(event) => set({
                        reasoning_protocol: event.target.value,
                      })}
                    >
                      {PROTOCOL_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>
                          {ct(option.label)}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              ) : null}
            </>
          ) : null}
        </div>
      ) : null}
    </>
  );
}

export function PresetProviderCard({
  preset, provider, probePending, onProbe, onConfigure, onDelete, onToggle,
  onCreatePreset,
}: {
  preset: ProviderPreset;
  provider: ProviderRow | undefined;
  probePending: boolean;
  onProbe: (row: ProviderRow) => void;
  onConfigure: (row: ProviderRow) => void;
  onDelete: (row: ProviderRow) => void;
  onToggle: (row: ProviderRow, next: boolean) => void;
  onCreatePreset: (preset: ProviderPreset) => void;
}) {
  const ct = useAdminModelsT();
  const status = provider ? providerStatus(provider) : null;
  return (
    <article
      className={`${styles.providerCard} ${
        provider
          ? !provider.enabled
            ? styles.providerCardOff
            : provider.status === "authorized" ? styles.providerCardReady : ""
          : styles.presetCard
      }`}
      data-testid="provider-preset-row"
      data-preset-key={preset.key}
      onClick={() => {
        if (provider) onConfigure(provider);
        else onCreatePreset(preset);
      }}
    >
      <div className={styles.providerCardHead}>
        <span className={`${styles.providerLogo} ${styles[preset.tone]}`}>
          {ct(preset.initial)}
        </span>
        <div className={styles.providerTitle}>
          <b title={ct(preset.name)}>{ct(preset.name)}</b>
          <span>{ct(preset.description)}</span>
        </div>
        {status ? (
          <span className={`${styles.badge} ${status.tone}`}>{status.label}</span>
        ) : (
          <span className={`${styles.badge} ${styles.badgeNeutral}`}>{ct("未配置")}</span>
        )}
      </div>
      <dl className={styles.providerInfoList}>
        <div>
          <dt>Base URL</dt>
          <dd title={provider?.baseUrl || preset.baseUrl}>
            {provider?.baseUrl || preset.baseUrl}
          </dd>
        </div>
        <div>
          <dt>{ct("模型")}</dt>
          <dd>
            {provider
              ? provider.models.length
                ? ct("{n} 个模型", { n: provider.models.length })
                : ct("暂无模型")
              : ct("预设 {n} 个模型", { n: preset.models.length })}
          </dd>
        </div>
        {provider?.configured ? (
          <div><dt>API Key</dt><dd>{ct("已配置")}</dd></div>
        ) : null}
        {provider?.note ? (
          <div><dt>{ct("备注")}</dt><dd title={provider.note}>{provider.note}</dd></div>
        ) : null}
      </dl>
      <div className={styles.providerCardFoot}>
        <span className={styles.kindPill}>openai</span>
        <span className={styles.spacer} />
        {provider ? (
          <div
            className={styles.iconActions}
            onClick={(event) => event.stopPropagation()}
          >
            <Switch
              checked={provider.enabled}
              label={ct("激活 {name}", { name: provider.name })}
              testId="provider-toggle"
              onChange={(next) => onToggle(provider, next)}
            />
            <button
              type="button"
              className={styles.iconBtn}
              data-testid="provider-probe"
              aria-label={ct("测试连接")}
              title={ct("测试连接")}
              disabled={probePending}
              onClick={() => onProbe(provider)}
            >
              <Icon path={icons.spark} size={14} />
            </button>
            <button
              type="button"
              className={styles.iconBtn}
              aria-label={ct("配置")}
              title={ct("配置")}
              onClick={() => onConfigure(provider)}
            >
              <Icon path={icons.edit} size={14} />
            </button>
            <button
              type="button"
              className={`${styles.iconBtn} ${styles.iconDanger}`}
              data-testid="provider-delete"
              aria-label={ct("删除")}
              title={ct("删除")}
              onClick={() => onDelete(provider)}
            >
              <Icon path={icons.trash} size={14} />
            </button>
          </div>
        ) : (
          <button
            type="button"
            className={styles.presetConfigureBtn}
            data-testid={`provider-preset-${preset.key}`}
            onClick={(event) => {
              event.stopPropagation();
              onCreatePreset(preset);
            }}
          >
            {ct("配置 {name}", { name: ct(preset.name) })}
          </button>
        )}
      </div>
    </article>
  );
}
