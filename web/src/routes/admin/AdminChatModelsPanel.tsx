/** Admin → 模型配置 · 对话模型：可用模型池 + 供应商卡片 + 右侧配置抽屉。 */

import { useEffect, useState } from "react";
import { Button, Dialog, Drawer, Empty, ErrorState, Loading, Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import type {
  ProviderModelCaps,
  ProviderModelRow,
  ProviderRow,
} from "@/lib/api/wire";
import {
  useCreateProvider,
  useDeleteProvider,
  useFetchProviderModels,
  useProbeProvider,
  useProbeProviderConfig,
  useProbeProviderModel,
  useProviders,
  useRevealProviderKey,
  useUpdateProvider,
  useUpdateProviderModel,
  useUpdateProviderModels,
} from "@/features/admin/api";
import styles from "./AdminConfig.module.css";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
}

function kindLabel(kind: string): string {
  if (kind === "openai_compat" || kind === "openai") return "OpenAI 兼容";
  return kind || "OpenAI 兼容";
}

function providerStatus(row: ProviderRow): { label: string; tone: string } {
  if (!row.enabled) return { label: "未激活", tone: styles.badgeNeutral };
  if (row.status === "authorized") return { label: "可用", tone: styles.badgeGreen };
  if (row.status === "error") return { label: "连接失败", tone: styles.badgeRed };
  if (!row.configured) return { label: "未配置", tone: styles.badgeNeutral };
  return { label: "待测试", tone: styles.badgeAmber };
}

type EffortValue = NonNullable<ProviderModelCaps["reasoning_effort"]>;
type ReasoningLevel = "low" | "medium" | "high" | "max";

const REASONING_LEVELS: ReasoningLevel[] = ["low", "medium", "high", "max"];

const EFFORT_OPTIONS: Array<{ value: EffortValue; label: string }> = [
  { value: "auto", label: "自动" },
  { value: "off", label: "关闭" },
  { value: "low", label: "low" },
  { value: "medium", label: "medium" },
  { value: "high", label: "high" },
  { value: "max", label: "max" },
];

const CONTEXT_PRESETS = [
  { label: "8K", value: 8192 },
  { label: "32K", value: 32768 },
  { label: "64K", value: 65536 },
  { label: "128K", value: 131072 },
  { label: "200K", value: 200000 },
  { label: "1M", value: 1000000 },
];

const OUTPUT_PRESETS = [
  { label: "4K", value: 4096 },
  { label: "8K", value: 8192 },
  { label: "16K", value: 16384 },
  { label: "32K", value: 32768 },
  { label: "64K", value: 65536 },
];

const PROTOCOL_OPTIONS = [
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

function formatContextTokens(tokens: number | undefined): string {
  if (!tokens || tokens <= 0) return "";
  if (tokens >= 1_000_000 && tokens % 1_000_000 === 0) {
    return `${tokens / 1_000_000}M`;
  }
  if (tokens >= 1024 && tokens % 1024 === 0) return `${tokens / 1024}K`;
  if (tokens >= 1000 && tokens % 1000 === 0) return `${tokens / 1000}K`;
  return String(tokens);
}

interface ModelTag {
  key: string;
  label: string;
  tone: "reasoning" | "text" | "vision" | "context" | "effort";
}

function modelTags(caps: ProviderModelCaps): ModelTag[] {
  const tags: ModelTag[] = [];
  if (caps.supports_reasoning) {
    tags.push({ key: "reasoning", label: "推理", tone: "reasoning" });
  }
  tags.push({ key: "text", label: "文本", tone: "text" });
  if (caps.supports_vision) {
    tags.push({ key: "vision", label: "图像", tone: "vision" });
  }
  if (caps.supports_audio) {
    tags.push({ key: "audio", label: "音频", tone: "text" });
  }
  if (caps.max_input_tokens) {
    tags.push({
      key: "context",
      label: `上下文 ${formatContextTokens(caps.max_input_tokens)}`,
      tone: "context",
    });
  }
  const effort = caps.reasoning_effort;
  if (effort === "auto") {
    tags.push({ key: "effort", label: "自动", tone: "effort" });
  } else if (effort && effort !== "off") {
    const label = EFFORT_OPTIONS.find((item) => item.value === effort)?.label ?? effort;
    tags.push({ key: "effort", label: `思考 ${label}`, tone: "effort" });
  }
  return tags;
}

interface PoolModel {
  modelId: string;
  name: string;
  displayName: string | null;
  providerId: string;
  caps: ProviderModelCaps;
  enabled: boolean;
  isDefault: boolean;
}

interface PoolGroup {
  provider: string;
  providerId: string;
  kind: string;
  configured: boolean;
  env: boolean;
  models: PoolModel[];
}

interface ModelFormState {
  enabled: boolean;
  displayName: string;
  supports_reasoning: boolean;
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

function isReasoningLevel(value: string): value is ReasoningLevel {
  return (REASONING_LEVELS as string[]).includes(value);
}

function emptyModelForm(): ModelFormState {
  return {
    enabled: true,
    displayName: "",
    supports_reasoning: false,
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

function modelFormOf(row: ProviderModelRow): ModelFormState {
  const caps = row.caps ?? {};
  const levels = Array.isArray(caps.reasoning_levels)
    ? caps.reasoning_levels.filter(isReasoningLevel)
    : [];
  const supportsReasoning = Boolean(caps.supports_reasoning);
  return {
    enabled: row.enabled,
    displayName: row.displayName ?? "",
    supports_reasoning: supportsReasoning,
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

function modelCapsPayload(form: ModelFormState): Record<string, unknown> {
  return {
    supports_reasoning: form.supports_reasoning,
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

interface ProviderPreset {
  key: string;
  name: string;
  initial: string;
  tone: string;
  description: string;
  baseUrl: string;
  models: string[];
}

const PROVIDER_PRESETS: readonly ProviderPreset[] = [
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

function normalizeUrl(value: string): string {
  return value.trim().replace(/\/+$/, "").toLowerCase();
}

function presetProviderOf(
  providers: ProviderRow[], preset: ProviderPreset,
): ProviderRow | undefined {
  return providers.find((row) => (
    row.name === preset.name
    || row.name.toLowerCase() === preset.key
    || normalizeUrl(row.baseUrl) === normalizeUrl(preset.baseUrl)
  ));
}

interface FormState {
  providerId: string | null;
  name: string;
  baseUrl: string;
  apiKey: string;
  models: string[];
  defaultModel: string;
  note: string;
}

function formOf(row: ProviderRow | null): FormState {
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

function apiKeyConsoleUrl(name: string, baseUrl: string): string | null {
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

function Icon({ path, size = 15 }: { path: string; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

function SearchIcon() {
  return <Icon path={icons.search} size={14} />;
}

function ModelCapabilityFields({
  value,
  onChange,
  prefix,
}: {
  value: ModelFormState;
  onChange: (next: ModelFormState) => void;
  prefix: string;
}) {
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
        <span>支持的输入类型</span>
        <div className={styles.multiSelectBox}>
          <span className={styles.multiChip}>文本</span>
          <button
            type="button"
            className={`${styles.multiChipToggle} ${
              value.supports_vision ? styles.multiChipOn : ""
            }`}
            data-testid={`${prefix}-vision`}
            aria-pressed={value.supports_vision}
            onClick={() => set({ supports_vision: !value.supports_vision })}
          >
            图像{value.supports_vision ? <span>×</span> : null}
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
            音频{value.supports_audio ? <span>×</span> : null}
          </button>
          <span className={styles.multiArrow}>⌄</span>
        </div>
      </div>

      <div className={styles.modelFieldGrid}>
        <div className={styles.field}>
          <span>上下文窗口（Token 数）</span>
          <input
            type="number"
            min={0}
            max={10000000}
            step={1024}
            placeholder="如 16000（16K）"
            data-testid={`${prefix}-context`}
            value={value.max_input_tokens || ""}
            onChange={(event) => set({
              max_input_tokens: Number(event.target.value) || 0,
            })}
          />
          <div className={styles.quickChips}>
            <span className={styles.quickLabel}>快速填写</span>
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
                清除
              </button>
            ) : null}
          </div>
          <p className={styles.hint}>
            {value.max_input_tokens
              ? `约 ${formatContextTokens(value.max_input_tokens)} tokens（${
                value.max_input_tokens.toLocaleString()
              }），用于上下文占用提示，不影响能不能聊。`
              : "留空时不会推断上下文，也不显示上下文标签。"}
          </p>
        </div>
        <div className={styles.field}>
          <span>最大输出 Token</span>
          <input
            type="number"
            min={0}
            max={1000000}
            step={1024}
            placeholder="如 16000（16K）"
            data-testid={`${prefix}-max-output`}
            value={value.max_output_tokens || ""}
            onChange={(event) => set({
              max_output_tokens: Number(event.target.value) || 0,
            })}
          />
          <div className={styles.quickChips}>
            <span className={styles.quickLabel}>快速填写</span>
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
                清除
              </button>
            ) : null}
          </div>
          <p className={styles.hint}>
            {value.max_output_tokens
              ? `约 ${formatContextTokens(value.max_output_tokens)} tokens。`
              : "留空使用默认输出上限。"}
          </p>
        </div>
      </div>

      <button
        type="button"
        className={styles.collapseLink}
        onClick={() => setCapOpen((open) => !open)}
      >
        <span aria-hidden="true">{capOpen ? "⌃" : "⌄"}</span>
        {capOpen ? "收起模型能力" : "展开模型能力"}
      </button>
      {capOpen ? (
        <div className={styles.modelCapPanel}>
          <div className={styles.capSwitchBlock}>
            <span className={styles.capFieldLabel}>支持推理</span>
            <Switch
              checked={value.supports_reasoning}
              label="支持推理"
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
                  <span>允许在对话里关闭思考</span>
                  <Switch
                    checked={value.allow_disable_reasoning}
                    label="允许在对话里关闭思考"
                    testId={`${prefix}-allow-disable`}
                    onChange={(next) => set({ allow_disable_reasoning: next })}
                  />
                  <p className={styles.hint}>
                    关闭后不能在对话里关掉推理，只走「默认思考」。
                  </p>
                </div>
                <label className={styles.field}>
                  <span>默认思考</span>
                  <select
                    data-testid={`${prefix}-effort`}
                    value={value.reasoning_effort}
                    onChange={(event) => set({
                      reasoning_effort: event.target.value as EffortValue,
                    })}
                  >
                    {EFFORT_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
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
                {protocolOpen ? "收起推理协议" : "展开推理协议"}
              </button>
              {protocolOpen ? (
                <div className={styles.reasoningPanel}>
                  <div className={styles.field}>
                    <span>支持的思考强度</span>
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
                      可选 low / medium / high / max；未勾选时使用默认思考。
                    </p>
                  </div>
                  <div className={styles.modelFieldGrid}>
                    <label className={styles.field}>
                      <span>默认强度</span>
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
                        <option value="">跟随默认思考</option>
                        {REASONING_LEVELS.map((level) => (
                          <option key={level} value={level}>{level}</option>
                        ))}
                      </select>
                    </label>
                    <label className={styles.field}>
                      <span>强度类型</span>
                      <select
                        data-testid={`${prefix}-strength-type`}
                        value={value.reasoning_strength_type}
                        onChange={(event) => set({
                          reasoning_strength_type: event.target.value as
                            "effort" | "token",
                        })}
                      >
                        <option value="effort">强度档位</option>
                        <option value="token">Token 预算</option>
                      </select>
                    </label>
                  </div>
                  <label className={styles.field}>
                    <span>推理协议</span>
                    <select
                      data-testid={`${prefix}-protocol`}
                      value={value.reasoning_protocol}
                      onChange={(event) => set({
                        reasoning_protocol: event.target.value,
                      })}
                    >
                      {PROTOCOL_OPTIONS.map((option) => (
                        <option key={option.value} value={option.value}>
                          {option.label}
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

function PresetProviderCard({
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
          {preset.initial}
        </span>
        <div className={styles.providerTitle}>
          <b title={preset.name}>{preset.name}</b>
          <span>{preset.description}</span>
        </div>
        {status ? (
          <span className={`${styles.badge} ${status.tone}`}>{status.label}</span>
        ) : (
          <span className={`${styles.badge} ${styles.badgeNeutral}`}>未配置</span>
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
          <dt>模型</dt>
          <dd>
            {provider
              ? provider.models.length
                ? `${provider.models.length} 个模型`
                : "暂无模型"
              : `预设 ${preset.models.length} 个模型`}
          </dd>
        </div>
        {provider?.configured ? (
          <div><dt>API Key</dt><dd>已配置</dd></div>
        ) : null}
        {provider?.note ? (
          <div><dt>备注</dt><dd title={provider.note}>{provider.note}</dd></div>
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
              label={`激活 ${provider.name}`}
              testId="provider-toggle"
              onChange={(next) => onToggle(provider, next)}
            />
            <button
              type="button"
              className={styles.iconBtn}
              data-testid="provider-probe"
              aria-label="测试连接"
              title="测试连接"
              disabled={probePending}
              onClick={() => onProbe(provider)}
            >
              <Icon path={icons.spark} size={14} />
            </button>
            <button
              type="button"
              className={styles.iconBtn}
              aria-label="配置"
              title="配置"
              onClick={() => onConfigure(provider)}
            >
              <Icon path={icons.edit} size={14} />
            </button>
            <button
              type="button"
              className={`${styles.iconBtn} ${styles.iconDanger}`}
              data-testid="provider-delete"
              aria-label="删除"
              title="删除"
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
            配置 {preset.name}
          </button>
        )}
      </div>
    </article>
  );
}

export function AdminChatModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const query = useProviders();
  const create = useCreateProvider();
  const update = useUpdateProvider();
  const remove = useDeleteProvider();
  const probe = useProbeProvider();
  const probeConfig = useProbeProviderConfig();
  const fetchModels = useFetchProviderModels();
  const revealKey = useRevealProviderKey();
  const updateModel = useUpdateProviderModel();
  const updateModels = useUpdateProviderModels();
  const probeModel = useProbeProviderModel();
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState<ProviderRow | null>(null);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState<FormState>(formOf(null));
  const [deleting, setDeleting] = useState<ProviderRow | null>(null);
  const [presetName, setPresetName] = useState<string | null>(null);
  const [showKey, setShowKey] = useState(false);
  const [modelEditing, setModelEditing] = useState<{
    provider: ProviderRow;
    model: ProviderModelRow;
  } | null>(null);
  const [modelForm, setModelForm] = useState<ModelFormState>(emptyModelForm);
  const [modelSearch, setModelSearch] = useState("");
  const [addingModel, setAddingModel] = useState(false);
  const [newModelName, setNewModelName] = useState("");
  const [inlineModelName, setInlineModelName] = useState<string | null>(null);
  const [inlineModelForm, setInlineModelForm] = useState<ModelFormState>(emptyModelForm);
  const [revoking, setRevoking] = useState(false);
  const [disabledDraftModels, setDisabledDraftModels] = useState<Set<string>>(
    () => new Set(),
  );

  useEffect(() => {
    setShowKey(false);
  }, [creating, editing]);

  const env = query.data?.env;
  const providers = query.data?.items ?? [];
  const currentEditing = editing
    ? providers.find((row) => row.providerId === editing.providerId) ?? editing
    : null;
  const presetEntries = PROVIDER_PRESETS.map((preset) => ({
    preset,
    provider: presetProviderOf(providers, preset),
  }));
  const presetProviderIds = new Set(
    presetEntries
      .map((entry) => entry.provider?.providerId)
      .filter((id): id is string => Boolean(id)),
  );
  const customProviders = providers.filter(
    (row) => !presetProviderIds.has(row.providerId),
  );
  const needle = search.trim().toLowerCase();
  const filtered = customProviders.filter((row) => {
    if (!needle) return true;
    return [row.name, row.kind, row.baseUrl, ...row.models.map((model) => model.name)]
      .some((value) => value.toLowerCase().includes(needle));
  });

  // Mirrors /models + Registry: configured database providers win; env is
  // the fallback when no usable database provider/model is enabled.
  const dbPoolProviders = providers.filter(
    (row) =>
      row.enabled
      && row.status !== "error"
      && row.models.length > 0,
  );
  const dbPool: PoolGroup[] = dbPoolProviders.map((row) => ({
    provider: row.name,
    providerId: row.providerId,
    kind: row.kind,
    configured: row.configured,
    env: false,
    models: row.models.map((model) => ({
      modelId: model.modelId,
      name: model.name,
      displayName: model.displayName,
      providerId: row.providerId,
      caps: model.caps ?? {},
      enabled: model.enabled,
      isDefault: Boolean(model.isDefault),
    })),
  })).filter((group) => group.models.length > 0);
  const dbActive = dbPool.some((group) =>
    group.models.some((model) => model.enabled));
  const envFallbackActive = Boolean(env?.configured) && !dbActive;
  const activeDbModels = dbPool
    .flatMap((group) => group.models)
    .filter((model) => model.enabled);
  const defaultModelId = dbActive
    ? (activeDbModels.find((model) => model.isDefault) ?? activeDbModels[0])?.modelId
    : env?.configured
      ? "env"
      : undefined;

  const pool: PoolGroup[] = dbPool.length > 0
    ? dbPool
    : env?.configured
      ? [{
        provider: "环境变量",
        providerId: "env",
        kind: "openai_compat",
        configured: true,
        env: true,
        models: [{
          modelId: "env",
          name: env.modelName ?? "环境默认模型",
          displayName: null,
          providerId: "env",
          caps: {},
          enabled: true,
          isDefault: true,
        }],
      }]
      : [];
  const poolCount = pool.reduce(
    (sum, group) => sum + group.models.filter((model) => model.enabled).length,
    0,
  );
  const probingModel = probeModel.isPending
    ? `${probeModel.variables?.providerId}:${probeModel.variables?.modelId}`
    : null;

  function resetDrawerLocals() {
    setModelSearch("");
    setAddingModel(false);
    setNewModelName("");
    setInlineModelName(null);
    setRevoking(false);
    setDisabledDraftModels(new Set());
  }

  function openCreate() {
    setForm(formOf(null));
    setPresetName(null);
    resetDrawerLocals();
    setCreating(true);
  }

  function openPreset(preset: ProviderPreset) {
    setForm({
      providerId: null,
      name: preset.name,
      baseUrl: preset.baseUrl,
      apiKey: "",
      models: [...preset.models],
      defaultModel: "",
      note: "",
    });
    setPresetName(preset.name);
    resetDrawerLocals();
    setCreating(true);
  }

  function openEdit(row: ProviderRow) {
    setForm(formOf(row));
    setPresetName(null);
    resetDrawerLocals();
    setEditing(row);
    if (row.configured) {
      revealKey.mutate(row.providerId, {
        onSuccess: (result) => {
          setForm((prev) => (
            prev.providerId === row.providerId && !prev.apiKey
              ? { ...prev, apiKey: result.apiKey ?? "" }
              : prev
          ));
        },
      });
    }
  }

  function closeDrawer() {
    setCreating(false);
    setEditing(null);
    setPresetName(null);
    resetDrawerLocals();
  }

  function save() {
    onError("");
    if (!form.name.trim() || !form.baseUrl.trim()) {
      onError("名称与 Base URL 不能为空");
      return;
    }
    const models = form.models
      .map((item) => item.trim())
      .filter(Boolean);
    const disabledModels = Array.from(disabledDraftModels)
      .filter((name) => models.includes(name));
    const defaultModel = form.defaultModel.trim() || null;
    if (defaultModel && !models.includes(defaultModel)) {
      onError("默认模型必须在模型列表中");
      return;
    }
    if (editing) {
      update.mutate(
        {
          providerId: editing.providerId,
          name: form.name.trim(),
          baseUrl: form.baseUrl.trim(),
          models,
          disabledModels,
          note: form.note,
          defaultModel,
          ...(form.apiKey ? { apiKey: form.apiKey } : {}),
        },
        {
          onSuccess: () => {
            setEditing(null);
            onNotice(`已保存供应商「${form.name.trim()}」`);
          },
          onError: (error) => onError(messageOf(error)),
        },
      );
    } else {
      create.mutate(
        {
          name: form.name.trim(),
          baseUrl: form.baseUrl.trim(),
          apiKey: form.apiKey,
          models,
          disabledModels,
          note: form.note,
          defaultModel,
        },
        {
          onSuccess: () => {
            setCreating(false);
            setPresetName(null);
            resetDrawerLocals();
            onNotice(`已创建供应商「${form.name.trim()}」`);
          },
          onError: (error) => onError(messageOf(error)),
        },
      );
    }
  }

  function probeRow(row: ProviderRow) {
    probe.mutate(row.providerId, {
      onSuccess: (result) =>
        result.ok
          ? onNotice(`${row.name} 连接正常 · ${result.detail}`)
          : onError(`${row.name}: ${result.detail}`),
      onError: (error) => onError(messageOf(error)),
    });
  }

  async function toggleProviderKeyVisibility() {
    if (showKey) {
      setShowKey(false);
      return;
    }
    if (!form.apiKey && currentEditing?.configured) {
      try {
        const result = await revealKey.mutateAsync(currentEditing.providerId);
        setForm((prev) => ({ ...prev, apiKey: result.apiKey ?? "" }));
      } catch (error) {
        onError(messageOf(error));
        return;
      }
    }
    setShowKey(true);
  }

  function toggleProvider(row: ProviderRow, next: boolean) {
    update.mutate(
      { providerId: row.providerId, enabled: next },
      {
        onSuccess: () =>
          onNotice(`${next ? "已激活" : "已停用"}供应商「${row.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function openModelConfig(model: PoolModel) {
    if (model.providerId === "env") return;
    const provider = providers.find((row) => row.providerId === model.providerId);
    const row = provider?.models.find((item) => item.modelId === model.modelId);
    if (!provider || !row) return;
    setModelForm(modelFormOf(row));
    setModelEditing({ provider, model: row });
  }

  function saveModel() {
    if (!modelEditing) return;
    onError("");
    if (!Number.isFinite(modelForm.max_input_tokens)
      || (modelForm.max_input_tokens !== 0 && modelForm.max_input_tokens < 256)) {
      onError("上下文窗口留空，或填写不小于 256 的整数");
      return;
    }
    if (!Number.isFinite(modelForm.max_output_tokens)
      || (modelForm.max_output_tokens !== 0 && modelForm.max_output_tokens < 1)) {
      onError("最大输出 Token 留空，或填写大于 0 的整数");
      return;
    }
    updateModel.mutate(
      {
        providerId: modelEditing.provider.providerId,
        modelId: modelEditing.model.modelId,
        enabled: modelForm.enabled,
        displayName: modelForm.displayName.trim() || null,
        caps: modelCapsPayload(modelForm),
      },
      {
        onSuccess: () => {
          onNotice(`已保存模型「${modelEditing.model.name}」`);
          setModelEditing(null);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function probePoolModel(model: PoolModel) {
    probeModel.mutate(
      { providerId: model.providerId, modelId: model.modelId },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(`模型「${model.name}」测试正常 · ${result.detail}`)
            : onError(`模型「${model.name}」测试失败：${result.detail}`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testProviderForm(modelName?: string) {
    if (!form.baseUrl.trim()) {
      onError("请填写 Base URL");
      return;
    }
    const target = (modelName || form.defaultModel || form.models[0] || "").trim();
    if (!target) {
      onError("请先添加模型或选择默认模型");
      return;
    }
    probeConfig.mutate(
      {
        providerId: currentEditing?.providerId,
        baseUrl: form.baseUrl.trim(),
        apiKey: form.apiKey,
        model: target,
      },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(`连接正常 · ${result.detail}`)
            : onError(`连接失败：${result.detail}`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function fetchRemoteModels() {
    if (!form.baseUrl.trim()) {
      onError("请填写 Base URL");
      return;
    }
    fetchModels.mutate(
      {
        providerId: currentEditing?.providerId,
        baseUrl: form.baseUrl.trim(),
        apiKey: form.apiKey,
      },
      {
        onSuccess: (result) => {
          if (!result.ok) {
            onError(`获取模型列表失败：${result.detail}`);
            return;
          }
          if (result.items.length === 0) {
            onError("未获取到模型");
            return;
          }
          const additions = result.items.filter(
            (item) => !form.models.includes(item),
          );
          setForm((prev) => {
            const models = [...prev.models];
            for (const item of result.items) {
              if (!models.includes(item)) models.push(item);
            }
            return { ...prev, models };
          });
          if (additions.length > 0) {
            setDisabledDraftModels((prev) => new Set([...prev, ...additions]));
          }
          onNotice(
            `获取到 ${result.items.length} 个模型${
              additions.length > 0 ? "（新模型默认关闭，保存后可按需激活）" : ""
            }`,
          );
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function addModelToForm() {
    const value = newModelName.trim();
    if (!value) {
      onError("请输入模型 ID");
      return;
    }
    if (form.models.includes(value)) {
      onError("模型已在列表中");
      return;
    }
    setForm({ ...form, models: [...form.models, value] });
    setNewModelName("");
    setAddingModel(false);
  }

  function removeModelFromForm(name: string) {
    setForm({
      ...form,
      models: form.models.filter((item) => item !== name),
      defaultModel: form.defaultModel === name ? "" : form.defaultModel,
    });
    setDisabledDraftModels((prev) => {
      if (!prev.has(name)) return prev;
      const next = new Set(prev);
      next.delete(name);
      return next;
    });
    if (inlineModelName === name) setInlineModelName(null);
    onNotice(`已从列表移除模型「${name}」，保存供应商后生效`);
  }

  function toggleDrawerModel(row: ProviderModelRow, next: boolean) {
    if (!currentEditing) return;
    updateModel.mutate(
      {
        providerId: currentEditing.providerId,
        modelId: row.modelId,
        enabled: next,
      },
      {
        onSuccess: () =>
          onNotice(`${next ? "已激活" : "已停用"}模型「${row.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function togglePoolModel(model: PoolModel, next: boolean) {
    if (model.providerId === "env") return;
    updateModel.mutate(
      {
        providerId: model.providerId,
        modelId: model.modelId,
        enabled: next,
      },
      {
        onSuccess: () =>
          onNotice(`${next ? "已激活" : "已停用"}模型「${model.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function setPoolDefaultModel(model: PoolModel) {
    if (model.providerId === "env" || !model.enabled) return;
    updateModel.mutate(
      {
        providerId: model.providerId,
        modelId: model.modelId,
        isDefault: true,
      },
      {
        onSuccess: () => onNotice(`已设为默认模型「${model.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function setProviderModelsEnabled(
    providerId: string, providerName: string, enabled: boolean,
  ) {
    updateModels.mutate(
      { providerId, enabled },
      {
        onSuccess: () =>
          onNotice(`${enabled ? "已激活" : "已停用"}「${providerName}」的全部模型`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function setDrawerModelsEnabled(enabled: boolean) {
    if (!currentEditing) return;
    setProviderModelsEnabled(currentEditing.providerId, currentEditing.name, enabled);
  }

  function openInlineModel(row: ProviderModelRow) {
    setInlineModelName(row.name);
    setInlineModelForm(modelFormOf(row));
  }

  function saveInlineModel(row: ProviderModelRow) {
    if (!currentEditing) return;
    if (!Number.isFinite(inlineModelForm.max_input_tokens)
      || (inlineModelForm.max_input_tokens !== 0
        && inlineModelForm.max_input_tokens < 256)) {
      onError("上下文窗口留空，或填写不小于 256 的整数");
      return;
    }
    if (!Number.isFinite(inlineModelForm.max_output_tokens)
      || (inlineModelForm.max_output_tokens !== 0
        && inlineModelForm.max_output_tokens < 1)) {
      onError("最大输出 Token 留空，或填写大于 0 的整数");
      return;
    }
    updateModel.mutate(
      {
        providerId: currentEditing.providerId,
        modelId: row.modelId,
        enabled: inlineModelForm.enabled,
        displayName: inlineModelForm.displayName.trim() || null,
        caps: modelCapsPayload(inlineModelForm),
      },
      {
        onSuccess: () => {
          onNotice(`已保存模型「${row.name}」`);
          setInlineModelName(null);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function revokeProviderAuthorization() {
    if (!currentEditing) return;
    update.mutate(
      { providerId: currentEditing.providerId, clearApiKey: true },
      {
        onSuccess: () => {
          setRevoking(false);
          onNotice(`已撤销供应商「${currentEditing.name}」的授权`);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  const drawerModelRows = form.models.map((name) => ({
    name,
    model: currentEditing?.models.find((item) => item.name === name),
  }));
  const drawerNeedle = modelSearch.trim().toLowerCase();
  const visibleDrawerModels = drawerModelRows.filter((row) =>
    !drawerNeedle || row.name.toLowerCase().includes(drawerNeedle));
  const apiKeyUrl = apiKeyConsoleUrl(form.name, form.baseUrl);

  return (
    <div className={styles.modelsPage}>
      <section className={styles.poolSection} data-testid="model-pool">
        <div className={styles.poolHeader}>
          <div className={styles.poolTitleRow}>
            <h3>可用模型池</h3>
            <span
              className={styles.poolInfo}
              title="默认模型优先取数据库供应商的启用模型；无可用数据库供应商时使用环境变量模型"
            >
              i
            </span>
          </div>
          <span className={`${styles.badge} ${styles.badgeGreen}`}>
            {poolCount} 个可用
          </span>
        </div>
        <p className={styles.poolDesc}>
          模型标签与上下文由下方模型配置决定；只有已激活的模型会被对话使用。数据库供应商优先，未配置可用模型时使用环境变量兜底。
        </p>
        {pool.length === 0 ? (
          <div className={styles.poolEmpty}>
            暂无可用模型。请在下方添加供应商并配置模型。
          </div>
        ) : (
          <div className={styles.poolList}>
            {pool.map((group) => {
              const activeCount = group.models.filter((model) => model.enabled).length;
              const allActive = activeCount === group.models.length;
              return (
                <div key={group.provider} className={styles.poolGroup}>
                  <div className={styles.poolGroupHead}>
                    <b>{group.provider}</b>
                    <span className={styles.kindPill}>{kindLabel(group.kind)}</span>
                    {!group.configured ? (
                      <span className={styles.poolWarn}>未配置凭证</span>
                    ) : null}
                    <span className={styles.spacer} />
                    <span className={styles.poolGroupCount}>
                      {activeCount}/{group.models.length} 已激活
                    </span>
                    {group.env ? null : (
                      <button
                        type="button"
                        className={styles.poolBulkBtn}
                        data-testid={`pool-toggle-all-${group.providerId}`}
                        onClick={() => setProviderModelsEnabled(
                          group.providerId, group.provider, !allActive,
                        )}
                      >
                        {allActive ? "全部停用" : "全部激活"}
                      </button>
                    )}
                  </div>
                  <div className={styles.poolModels}>
                    {group.models.map((model) => {
                      const isDefault = model.enabled
                        && model.modelId === defaultModelId;
                      return (
                        <div
                          key={model.modelId}
                          className={`${styles.poolModelRow} ${
                            model.enabled ? "" : styles.poolModelRowOff
                          } ${isDefault ? styles.poolModelRowDefault : ""}`}
                          data-testid={`pool-model-${model.modelId}`}
                        >
                          <div className={styles.poolModelTree}>
                            <button
                              type="button"
                              className={`${styles.poolStarBtn} ${
                                isDefault ? styles.poolStarOn : ""
                              }`}
                              data-testid={`model-default-${model.modelId}`}
                              aria-label={isDefault
                                ? `当前默认模型 ${model.name}`
                                : `设为默认模型 ${model.name}`}
                              title={group.env
                                ? "环境变量兜底模型"
                                : !model.enabled
                                  ? "请先激活模型"
                                  : isDefault
                                    ? "当前默认模型"
                                    : "设为默认模型"}
                              disabled={group.env || !model.enabled || updateModel.isPending}
                              onClick={() => setPoolDefaultModel(model)}
                            >
                              {isDefault ? "★" : "☆"}
                            </button>
                            <b className={styles.poolModelName} title={model.name}>
                              {group.provider} / {model.displayName || model.name}
                            </b>
                            {model.enabled ? null : (
                              <span className={styles.poolModelState}>未激活</span>
                            )}
                          </div>
                          <div className={styles.poolModelMeta}>
                            <div className={styles.poolTags}>
                              {modelTags(model.caps).map((tag) => (
                                <span
                                  key={tag.key}
                                  className={`${styles.tag} ${styles[`tag_${tag.tone}`]}`}
                                >
                                  {tag.label}
                                </span>
                              ))}
                            </div>
                            {group.env ? null : (
                              <Switch
                                checked={model.enabled}
                                label={`激活模型 ${model.name}`}
                                testId={`model-activate-${model.modelId}`}
                                onChange={(next) => togglePoolModel(model, next)}
                              />
                            )}
                            <div className={styles.poolModelActions}>
                              <button
                                type="button"
                                className={styles.iconBtn}
                                data-testid={`model-probe-${model.modelId}`}
                                aria-label={`测试模型 ${model.name}`}
                                title="测试模型"
                                disabled={probingModel === `${model.providerId}:${model.modelId}`}
                                onClick={() => probePoolModel(model)}
                              >
                                <Icon path={icons.spark} size={14} />
                              </button>
                              {group.env ? null : (
                                <button
                                  type="button"
                                  className={styles.iconBtn}
                                  data-testid={`model-config-${model.modelId}`}
                                  aria-label={`配置模型 ${model.name}`}
                                  title="配置模型"
                                  onClick={() => openModelConfig(model)}
                                >
                                  <Icon path={icons.edit} size={14} />
                                </button>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {env?.configured && envFallbackActive ? (
        <div className={`${styles.alert} ${styles.alertWarn}`} data-testid="provider-env-warning">
          当前没有可用的数据库供应商，使用环境变量供应商兜底（{env.modelName ?? "默认模型"}）。配置并启用下方供应商后将自动切换。
        </div>
      ) : env?.configured && dbActive ? (
        <p className={styles.envNote} data-testid="provider-env-note">
          环境变量供应商已配置（{env.modelName ?? "默认模型"}）；当前优先使用数据库供应商。
        </p>
      ) : env?.note ? (
        <p className={styles.envNote}>{env.note}</p>
      ) : null}

      <section className={styles.providerSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>预置供应商</h2>
            <p>常用模型厂商一键配置；未配置的卡片会自动填入官方地址与常用模型。</p>
          </div>
        </div>
        <div className={styles.providerGrid}>
          {env?.configured ? (
            <article
              className={`${styles.providerCard} ${
                envFallbackActive ? styles.providerCardReady : ""
              }`}
              data-testid="provider-env-card"
            >
              <div className={styles.providerCardHead}>
                <span className={`${styles.providerLogo} ${styles.icon0}`}>环</span>
                <div className={styles.providerTitle}>
                  <b>环境变量</b>
                  <span>OpenAI 兼容 · 兜底供应商</span>
                </div>
                <span className={`${styles.badge} ${
                  envFallbackActive ? styles.badgeGreen : styles.badgeNeutral
                }`}>
                  {envFallbackActive ? "当前使用" : "备用"}
                </span>
              </div>
              <dl className={styles.providerInfoList}>
                <div><dt>Base URL</dt><dd title={env.baseUrl ?? ""}>{env.baseUrl || "未设置"}</dd></div>
                <div><dt>模型</dt><dd>{env.modelName ?? "环境默认模型"}</dd></div>
                <div><dt>管理方式</dt><dd>由环境变量管理</dd></div>
              </dl>
              <div className={styles.providerCardFoot}>
                <span className={styles.kindPill}>openai</span>
                <span className={styles.spacer} />
                <span className={styles.envReadonly}>
                  {envFallbackActive ? "环境变量兜底生效" : "数据库供应商优先"}
                </span>
              </div>
            </article>
          ) : null}
          {presetEntries.map(({ preset, provider }) => (
            <PresetProviderCard
              key={preset.key}
              preset={preset}
              provider={provider}
              probePending={probe.isPending}
              onProbe={probeRow}
              onConfigure={openEdit}
              onDelete={setDeleting}
              onToggle={toggleProvider}
              onCreatePreset={openPreset}
            />
          ))}
        </div>
      </section>

      <section className={styles.providerSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>自定义供应商</h2>
            <p>接入其他 OpenAI 兼容模型服务；保存后模型会进入可用模型池。</p>
          </div>
          <Button size="sm" data-testid="provider-new" onClick={openCreate}>
            <Icon path={icons.plus} size={13} />
            自定义供应商
          </Button>
        </div>
        {customProviders.length > 0 ? (
          <div className={styles.providerToolbar}>
            <div className={styles.search}>
              <SearchIcon />
              <input
                data-testid="provider-search"
                placeholder="搜索自定义供应商或模型"
                aria-label="搜索自定义供应商或模型"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </div>
            <span className={styles.count}>共 {filtered.length} 个</span>
          </div>
        ) : null}

        {query.isLoading ? <Loading label="载入供应商…" /> : query.isError ? (
          <ErrorState message="供应商加载失败" onRetry={() => void query.refetch()} />
        ) : customProviders.length === 0 ? (
          <div className={styles.providerEmpty} data-testid="provider-empty">
            <span className={styles.providerEmptyIcon}><Icon path={icons.package} size={26} /></span>
            <b>暂无自定义供应商</b>
            <p>点击右上角「自定义供应商」添加，或直接在上方配置预置供应商。</p>
          </div>
        ) : filtered.length === 0 ? (
          <Empty
            title="没有匹配的供应商"
            hint="换个关键词试试。"
            action={{ label: "清除搜索", onClick: () => setSearch("") }}
          />
        ) : (
          <div className={styles.providerGrid}>
            {filtered.map((row, index) => {
              const status = providerStatus(row);
              return (
                <article
                  key={row.providerId}
                  className={`${styles.providerCard} ${
                    !row.enabled
                      ? styles.providerCardOff
                      : row.status === "authorized" ? styles.providerCardReady : ""
                  }`}
                  data-testid="provider-row"
                  onClick={() => openEdit(row)}
                >
                  <div className={styles.providerCardHead}>
                    <span className={`${styles.providerLogo} ${styles[`icon${index % 4}`]}`}>
                      {row.name.slice(0, 1).toUpperCase()}
                    </span>
                    <div className={styles.providerTitle}>
                      <b title={row.name}>{row.name}</b>
                      <span>{kindLabel(row.kind)}</span>
                    </div>
                    <span className={`${styles.badge} ${status.tone}`}>{status.label}</span>
                  </div>
                  <dl className={styles.providerInfoList}>
                    <div>
                      <dt>Base URL</dt>
                      <dd title={row.baseUrl}>{row.baseUrl || "未设置"}</dd>
                    </div>
                    <div>
                      <dt>API Key</dt>
                      <dd className={row.configured ? "" : styles.infoEmpty}>
                        {row.configured ? "已配置" : "未配置"}
                      </dd>
                    </div>
                    <div>
                      <dt>模型</dt>
                      <dd>
                        {row.models.length ? `${row.models.length} 个模型` : "暂无模型"}
                      </dd>
                    </div>
                    {row.note ? (
                      <div>
                        <dt>备注</dt>
                        <dd title={row.note}>{row.note}</dd>
                      </div>
                    ) : null}
                  </dl>
                  <div className={styles.providerCardFoot}>
                    <span className={styles.kindPill}>openai</span>
                    <span className={styles.spacer} />
                    <div
                      className={styles.iconActions}
                      onClick={(event) => event.stopPropagation()}
                    >
                      <Switch
                        checked={row.enabled}
                        label={`激活 ${row.name}`}
                        testId="provider-toggle"
                        onChange={(next) => toggleProvider(row, next)}
                      />
                      <button
                        type="button"
                        className={styles.iconBtn}
                        data-testid="provider-probe"
                        aria-label="测试连接"
                        title="测试连接"
                        disabled={probe.isPending}
                        onClick={() => probeRow(row)}
                      >
                        <Icon path={icons.spark} size={14} />
                      </button>
                      <button
                        type="button"
                        className={styles.iconBtn}
                        aria-label="配置"
                        title="配置"
                        onClick={() => openEdit(row)}
                      >
                        <Icon path={icons.edit} size={14} />
                      </button>
                      <button
                        type="button"
                        className={`${styles.iconBtn} ${styles.iconDanger}`}
                        data-testid="provider-delete"
                        aria-label="删除"
                        title="删除"
                        onClick={() => setDeleting(row)}
                      >
                        <Icon path={icons.trash} size={14} />
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <Drawer
        open={modelEditing !== null}
        onOpenChange={(open) => { if (!open) setModelEditing(null); }}
        title="配置模型"
        description={modelEditing
          ? `${modelEditing.provider.name} · ${modelEditing.model.name}`
          : undefined}
        width={560}
      >
        {modelEditing ? (
          <div className={`${styles.providerDrawerForm} ${styles.modelConfigPanel}`}>
            <label className={styles.field}>
              <span>模型 ID <em className={styles.requiredMark}>*</em></span>
              <input
                className={styles.mono}
                value={modelEditing.model.name}
                readOnly
                disabled
              />
            </label>
            <label className={styles.field}>
              <span>模型名称</span>
              <input
                data-testid="model-config-display-name"
                value={modelForm.displayName}
                placeholder={modelEditing.model.name}
                onChange={(event) => setModelForm({
                  ...modelForm,
                  displayName: event.target.value,
                })}
              />
            </label>
            <label className={styles.field}>
              <span>OpenAI API 模式</span>
              <select value="chat_completions" onChange={() => undefined}>
                <option value="chat_completions">
                  Chat Completions (/v1/chat/completions)
                </option>
              </select>
              <p className={styles.hint}>
                请选择该模型提供商支持的生成端点；当前版本支持 Chat Completions。
              </p>
            </label>
            <div className={`${styles.modelSwitchRow} ${styles.activationRow}`}>
              <Switch
                checked={modelForm.enabled}
                label="激活模型"
                testId="model-config-enabled"
                onChange={(next) => setModelForm({ ...modelForm, enabled: next })}
              />
              <div>
                <b>激活模型</b>
                <p className={styles.hint}>未激活的模型不会出现在对话模型选择中。</p>
              </div>
            </div>
            <ModelCapabilityFields
              value={modelForm}
              onChange={setModelForm}
              prefix="model-config"
            />
            <div className={styles.modelFormActions}>
              <Button
                variant="outline"
                data-testid="model-config-probe"
                loading={probingModel === `${modelEditing.provider.providerId}:${modelEditing.model.modelId}`}
                onClick={() => probePoolModel({
                  modelId: modelEditing.model.modelId,
                  name: modelEditing.model.name,
                  providerId: modelEditing.provider.providerId,
                  displayName: modelEditing.model.displayName,
                  caps: modelEditing.model.caps,
                  enabled: modelEditing.model.enabled,
                  isDefault: modelEditing.model.isDefault,
                })}
              >
                <Icon path={icons.spark} size={13} />
                测试连接
              </Button>
              <Button variant="secondary" onClick={() => setModelEditing(null)}>取消</Button>
              <Button
                data-testid="model-config-save"
                loading={updateModel.isPending}
                onClick={saveModel}
              >
                保存修改
              </Button>
            </div>
          </div>
        ) : null}
      </Drawer>

      <Drawer
        open={creating || editing !== null}
        onOpenChange={(open) => { if (!open) closeDrawer(); }}
        title={editing ? "编辑供应商" : presetName ? `配置 ${presetName}` : "自定义供应商"}
        description={editing
          ? "修改供应商配置；API Key 留空保持原值。"
          : presetName
            ? "已预填官方 Base URL 与常用模型；填写 API Key 后保存即可使用。"
            : "添加 OpenAI 兼容模型服务；保存后模型进入可用模型池。"}
        width={620}
        footer={(
          <div className={styles.drawerFooter}>
            {currentEditing?.configured ? (
              <Button
                variant="outline"
                className={styles.revokeBtn}
                data-testid="provider-revoke"
                onClick={() => setRevoking(true)}
              >
                撤销授权
              </Button>
            ) : null}
            <span className={styles.spacer} />
            <Button variant="secondary" onClick={closeDrawer}>取消</Button>
            <Button
              data-testid="provider-save"
              loading={create.isPending || update.isPending}
              onClick={save}
            >
              {editing ? "保存" : "创建"}
            </Button>
          </div>
        )}
      >
        <div className={styles.providerDrawerForm}>
          <label className={styles.field}>
            <span>名称 <em className={styles.requiredMark}>*</em></span>
            <input
              data-testid="provider-name"
              value={form.name}
              placeholder="例如：my-openai"
              onChange={(event) => setForm({ ...form, name: event.target.value })}
            />
          </label>
          <label className={styles.field}>
            <span>类型 <em className={styles.requiredMark}>*</em></span>
            <select value="openai_compat" disabled>
              <option value="openai_compat">openai</option>
            </select>
            <p className={styles.hint}>当前版本仅支持 OpenAI 兼容接口。</p>
          </label>
          <label className={styles.field}>
            <span>Base URL <em className={styles.requiredMark}>*</em></span>
            <input
              data-testid="provider-base"
              className={styles.mono}
              value={form.baseUrl}
              placeholder="https://api.openai.com/v1"
              onChange={(event) => setForm({ ...form, baseUrl: event.target.value })}
            />
            <p className={styles.hint}>OpenAI 兼容 endpoint 的 base URL。</p>
          </label>
          <div className={styles.field}>
            <span>API Key</span>
            <div className={styles.secretInput}>
              <input
                data-testid="provider-key"
                type={showKey ? "text" : "password"}
                value={form.apiKey}
                placeholder={editing?.configured ? "留空保持原 key" : "sk-…"}
                onChange={(event) => setForm({ ...form, apiKey: event.target.value })}
              />
              <button
                type="button"
                className={styles.secretToggle}
                aria-label={showKey ? "隐藏 API Key" : "显示 API Key"}
                title={showKey ? "隐藏 API Key" : "显示 API Key"}
                disabled={revealKey.isPending}
                onClick={() => void toggleProviderKeyVisibility()}
              >
                <Icon path={showKey ? icons.eyeOff : icons.eye} size={15} />
              </button>
            </div>
            <p className={styles.hint}>
              {editing?.configured
                ? "已配置 API Key，留空表示保持原值。"
                : "API Key 只写不读，保存后不会回显。"}
              {apiKeyUrl ? (
                <>
                  {" "}
                  <a
                    className={styles.apiKeyLink}
                    href={apiKeyUrl}
                    target="_blank"
                    rel="noreferrer"
                  >
                    ↗ 获取 API Key
                  </a>
                </>
              ) : null}
            </p>
          </div>
          <label className={styles.field}>
            <span>测试连接默认模型</span>
            <select
              data-testid="provider-default-model"
              value={form.defaultModel}
              onChange={(event) => setForm({
                ...form,
                defaultModel: event.target.value,
              })}
            >
              <option value="">留空（使用第一个已激活的模型）</option>
              {form.models.map((name) => (
                <option key={name} value={name}>{name}</option>
              ))}
            </select>
            <p className={styles.hint}>
              仅用于测试连接；留空则使用第一个已激活的模型。对话使用的默认模型在可用模型池的星标中设置。
            </p>
          </label>
          <label className={styles.field}>
            <span>备注（可选）</span>
            <textarea
              data-testid="provider-note"
              rows={3}
              value={form.note}
              placeholder="自定义说明，仅在仪表盘可见"
              onChange={(event) => setForm({ ...form, note: event.target.value })}
            />
          </label>

          <div className={styles.providerCompatSection}>
            <div className={styles.providerCompatHead}>
              <span className={styles.compatChevron}>⌄</span>
              <span>兼容性</span>
            </div>
            <div className={styles.providerTestRow}>
              <Button
                size="sm"
                variant="outline"
                data-testid="provider-test"
                loading={probeConfig.isPending}
                onClick={() => testProviderForm()}
              >
                <Icon path={icons.spark} size={13} />
                测试连接
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="provider-fetch-models"
                loading={fetchModels.isPending}
                onClick={fetchRemoteModels}
              >
                <Icon path={icons.refresh} size={13} />
                获取模型列表
              </Button>
            </div>
            <p className={styles.hint}>
              测试连接会使用当前填写的配置发送一次最小请求；若聊天失败，请检查模型与 API Key。
            </p>
          </div>

          <div className={styles.drawerDivider}><span>管理模型</span></div>
          <div className={styles.providerModelsBlock}>
            <div className={styles.search}>
              <SearchIcon />
              <input
                data-testid="provider-model-search"
                placeholder="搜索模型 ID 或名称"
                aria-label="搜索模型 ID 或名称"
                value={modelSearch}
                onChange={(event) => setModelSearch(event.target.value)}
              />
            </div>
            {currentEditing ? (
              <div className={styles.providerModelBulk}>
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="provider-models-activate-all"
                  loading={updateModels.isPending}
                  onClick={() => setDrawerModelsEnabled(true)}
                >
                  全部激活
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  data-testid="provider-models-deactivate-all"
                  loading={updateModels.isPending}
                  onClick={() => setDrawerModelsEnabled(false)}
                >
                  全部停用
                </Button>
              </div>
            ) : null}
            {form.models.length === 0 ? (
              <div className={styles.providerModelsEmpty}>
                暂无模型，点击下方「添加模型」或「获取模型列表」。
              </div>
            ) : visibleDrawerModels.length === 0 ? (
              <div className={styles.providerModelsEmpty}>没有匹配的模型</div>
            ) : (
              <div className={styles.providerModelList} data-testid="provider-model-list">
                {visibleDrawerModels.map(({ name, model }) => {
                  const row = model;
                  const editingThis = row?.name === inlineModelName;
                  return (
                    <div
                      key={name}
                      className={styles.providerModelRow}
                      data-testid={`provider-model-row-${name}`}
                    >
                      <div className={styles.providerModelMain}>
                        <Switch
                          checked={row
                            ? row.enabled
                            : !disabledDraftModels.has(name)}
                          disabled={!row || updateModel.isPending}
                          label={`激活模型 ${name}`}
                          testId={`provider-model-toggle-${name}`}
                          onChange={(next) => {
                            if (row) toggleDrawerModel(row, next);
                          }}
                        />
                        <div className={styles.providerModelInfo}>
                          <b title={name}>{name}</b>
                          <div className={styles.poolTags}>
                            {modelTags(row?.caps ?? {}).map((tag) => (
                              <span
                                key={tag.key}
                                className={`${styles.tag} ${styles[`tag_${tag.tone}`]}`}
                              >
                                {tag.label}
                              </span>
                            ))}
                          </div>
                        </div>
                      </div>
                      <div className={styles.providerModelActions}>
                        <button
                          type="button"
                          className={styles.iconBtn}
                          data-testid={`provider-model-test-${name}`}
                          aria-label={`测试模型 ${name}`}
                          title="测试模型"
                          disabled={probeConfig.isPending}
                          onClick={() => testProviderForm(name)}
                        >
                          <Icon path={icons.spark} size={14} />
                        </button>
                        {row ? (
                          <button
                            type="button"
                            className={styles.iconBtn}
                            data-testid={`provider-model-edit-${name}`}
                            aria-label={`编辑模型 ${name}`}
                            title="编辑模型"
                            onClick={() => openInlineModel(row)}
                          >
                            <Icon path={icons.edit} size={14} />
                          </button>
                        ) : null}
                        <button
                          type="button"
                          className={`${styles.iconBtn} ${styles.iconDanger}`}
                          data-testid={`provider-model-remove-${name}`}
                          aria-label={`移除模型 ${name}`}
                          title="移除模型"
                          onClick={() => removeModelFromForm(name)}
                        >
                          <Icon path={icons.trash} size={14} />
                        </button>
                      </div>
                      {row && editingThis ? (
                        <div
                          className={styles.inlineModelEditor}
                          data-testid="provider-model-inline-editor"
                        >
                          <label className={styles.field}>
                            <span>模型名称</span>
                            <input
                              data-testid="provider-inline-display-name"
                              value={inlineModelForm.displayName}
                              placeholder={name}
                              onChange={(event) => setInlineModelForm({
                                ...inlineModelForm,
                                displayName: event.target.value,
                              })}
                            />
                          </label>
                          <ModelCapabilityFields
                            value={inlineModelForm}
                            onChange={setInlineModelForm}
                            prefix="provider-inline"
                          />
                          <div className={styles.inlineModelActions}>
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => setInlineModelName(null)}
                            >
                              取消
                            </Button>
                            <Button
                              size="sm"
                              data-testid="provider-inline-save"
                              loading={updateModel.isPending}
                              onClick={() => saveInlineModel(row)}
                            >
                              保存模型
                            </Button>
                          </div>
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            )}
            {addingModel ? (
              <div className={styles.addModelRow}>
                <input
                  autoFocus
                  data-testid="provider-model-new-input"
                  placeholder="输入模型 ID，例如 deepseek-chat"
                  value={newModelName}
                  onChange={(event) => setNewModelName(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      addModelToForm();
                    }
                  }}
                />
                <Button
                  size="sm"
                  data-testid="provider-model-add-confirm"
                  onClick={addModelToForm}
                >
                  添加
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => {
                    setAddingModel(false);
                    setNewModelName("");
                  }}
                >
                  取消
                </Button>
              </div>
            ) : (
              <button
                type="button"
                className={styles.addModelBtn}
                data-testid="provider-add-model"
                onClick={() => setAddingModel(true)}
              >
                <Icon path={icons.plus} size={14} />
                添加模型
              </button>
            )}
          </div>
        </div>
      </Drawer>

      <Dialog
        open={revoking}
        onOpenChange={setRevoking}
        title="撤销授权"
        description="清除该供应商保存的 API Key，并标记为未配置；模型配置会保留。"
        footer={(
          <>
            <Button variant="secondary" onClick={() => setRevoking(false)}>取消</Button>
            <Button
              variant="danger"
              data-testid="provider-revoke-confirm"
              loading={update.isPending}
              onClick={revokeProviderAuthorization}
            >
              撤销授权
            </Button>
          </>
        )}
      >
        <p className={styles.muted}>
          确定撤销「{currentEditing?.name}」的 API Key 授权？撤销后需要重新填写 Key 才能调用。
        </p>
      </Dialog>

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) setDeleting(null); }}
        title="删除供应商"
        description="该供应商下的模型配置会一并删除；进行中的会话不受影响。"
        footer={
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>取消</Button>
            <Button
              variant="danger"
              loading={remove.isPending}
              onClick={() => {
                if (!deleting) return;
                remove.mutate(deleting.providerId, {
                  onSuccess: () => {
                    onNotice(`已删除供应商「${deleting.name}」`);
                    setDeleting(null);
                    setEditing(null);
                  },
                  onError: (error) => onError(messageOf(error)),
                });
              }}
            >
              删除
            </Button>
          </>
        }
      >
        <p className={styles.muted}>确定删除「{deleting?.name}」？</p>
      </Dialog>
    </div>
  );
}
