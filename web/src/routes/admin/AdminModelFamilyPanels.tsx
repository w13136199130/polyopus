/** Admin → 模型配置：共享模型服务组件与格式化辅助。 */

import { useState } from "react";
import { Button, ErrorState, Loading, Switch } from "@/components/ui";
import type { ModelServiceFamily, ModelServiceRow } from "@/lib/api/wire";
import { apiErrorMessage } from "@/lib/api/client";
import { adminModelsText, useAdminModelsT } from "@/lib/adminModelsI18n";
import { getLocale } from "@/lib/i18n";
import { useUpdateModelService } from "@/features/admin/api";
import styles from "./AdminConfig.module.css";

export function messageOf(error: unknown): string {
  return apiErrorMessage(error);
}

const KIND_LABEL: Record<string, string> = {
  openai_compat: "OpenAI 兼容",
  local: "本地",
  browser: "浏览器内置",
  edge: "Edge TTS",
  tencent: "腾讯云",
  ark: "火山方舟",
  dashscope: "DashScope",
  minimax: "MiniMax",
  tavily: "Tavily",
  brave: "Brave",
  google: "Google",
  http: "HTTP 接口",
  custom: "自定义",
};

export function kindLabel(kind: string): string {
  const label = KIND_LABEL[kind];
  return label ? adminModelsText(label) : kind;
}

function serviceStatus(service: ModelServiceRow): [string, string] {
  if (service.supported === false) return [adminModelsText("暂不支持"), styles.badgeNeutral];
  if (!service.enabled) return [adminModelsText("未启用"), styles.badgeNeutral];
  if (service.builtin) return [adminModelsText("内置"), styles.badgeBlue];
  if (service.configured) return [adminModelsText("已配置"), styles.badgeGreen];
  return [adminModelsText("未配置"), styles.badgeNeutral];
}

export function TitleIcon({ path }: { path: string }) {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export function ServiceCard({
  service,
  current,
  selected,
  canSetCurrent,
  onConfigure,
  onSetCurrent,
  onSelect,
  onNotice,
  onError,
}: {
  service: ModelServiceRow;
  current?: boolean;
  selected?: boolean;
  canSetCurrent?: boolean;
  onConfigure: (service: ModelServiceRow) => void;
  onSetCurrent?: (service: ModelServiceRow) => void;
  onSelect?: (service: ModelServiceRow) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
  const update = useUpdateModelService();
  const [status, tone] = serviceStatus(service);
  const unsupported = service.supported === false;
  const initial = service.name.trim().slice(0, 1).toUpperCase() || "M";
  const activeModels = service.modelItems && service.modelItems.length > 0
    ? service.modelItems
      .filter((item) => item.enabled)
      .map((item) => item.displayName || item.name)
    : service.models;
  const isGeneration = service.family === "generation";
  const isSearch = service.family === "search";
  const imageModel = isGeneration
    ? configString(service.config, "imageModel") || service.models[0] || ""
    : "";
  const videoModel = isGeneration
    ? configString(service.config, "videoModel")
      || service.models[1] || service.models[0] || ""
    : "";

  function toggleService(next: boolean) {
    update.mutate(
      {
        serviceId: service.serviceId,
        family: service.family,
        enabled: next,
      },
      {
        onSuccess: () =>
          onNotice(next
            ? ct("已启用「{name}」", { name: service.name })
            : ct("已停用「{name}」", { name: service.name })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }
  return (
    <article
      className={`${styles.providerCard} ${styles.serviceCard} ${
        selected ? styles.serviceCardSelected : ""
      }`}
      data-testid="model-service-card"
      data-service-key={service.providerKey}
      onClick={onSelect ? () => onSelect(service) : undefined}
    >
      <div className={styles.providerCardHead}>
        <span className={`${styles.providerLogo} ${styles.icon0}`}>{initial}</span>
        <div className={styles.providerTitle}>
          <b title={service.name}>{service.name}</b>
          <span>{kindLabel(service.kind)}</span>
        </div>
        <span className={`${styles.badge} ${tone}`}>{status}</span>
      </div>
      {service.description ? (
        <p className={styles.serviceDesc}>{service.description}</p>
      ) : null}
      {unsupported && service.unsupportedReason ? (
        <p className={styles.serviceDesc} data-testid="model-service-unsupported-reason">
          {service.unsupportedReason}
        </p>
      ) : null}
      <dl className={styles.providerInfoList}>
        {service.baseUrl ? (
          <div>
            <dt>Base URL</dt>
            <dd title={service.baseUrl}>{service.baseUrl}</dd>
          </div>
        ) : null}
        {isGeneration ? (
          <>
            <div>
              <dt>{ct("图片")}</dt>
              <dd title={imageModel}>{imageModel || ct("未配置")}</dd>
            </div>
            <div>
              <dt>{ct("视频")}</dt>
              <dd title={videoModel}>{videoModel || ct("未配置")}</dd>
            </div>
            <div>
              <dt>{ct("路由 ID")}</dt>
              <dd title={service.providerKey}>{service.providerKey || "—"}</dd>
            </div>
          </>
        ) : null}
        {!isGeneration && service.requiresKey ? (
          <div>
            <dt>API Key</dt>
            <dd className={service.hasKey ? "" : styles.infoEmpty}>
              {service.hasKey ? ct("已配置") : ct("未配置")}
            </dd>
          </div>
        ) : null}
        {!isGeneration && !isSearch && activeModels.length > 0 ? (
          <div>
            <dt>{ct("模型")}</dt>
            <dd title={activeModels.join(", ")}>
              {activeModels.slice(0, 2).join(getLocale() === "en-US" ? ", " : "、")}
              {activeModels.length > 2
                ? ct(" 等 {n} 个", { n: activeModels.length })
                : ""}
            </dd>
          </div>
        ) : !isGeneration && !isSearch ? (
          <div>
            <dt>{ct("模型")}</dt>
            <dd className={styles.infoEmpty}>
              {service.modelItems && service.modelItems.length > 0
                ? ct("暂无已激活模型")
                : ct("未填写")}
            </dd>
          </div>
        ) : null}
        {service.note ? (
          <div>
            <dt>{ct("备注")}</dt>
            <dd title={service.note}>{service.note}</dd>
          </div>
        ) : null}
      </dl>
      <div className={styles.providerCardFoot}>
        <span className={styles.kindPill}>{kindLabel(service.kind)}</span>
        {current ? <span className={styles.currentTag}>{ct("当前")}</span> : null}
        {selected ? <span className={styles.currentTag}>{ct("已选择")}</span> : null}
        <span className={styles.spacer} />
        {!unsupported ? (
          <span
            className={styles.serviceToggle}
            onClick={(event) => event.stopPropagation()}
          >
            <span className={styles.serviceEnabledLabel}>
              {service.enabled ? ct("已启用") : ct("未启用")}
            </span>
            <Switch
              checked={service.enabled}
              label={ct("启用 {name}", { name: service.name })}
              testId={`model-service-toggle-${service.providerKey}`}
              onChange={toggleService}
            />
          </span>
        ) : null}
        {canSetCurrent && !unsupported && service.enabled && service.configured && !current && onSetCurrent ? (
          <Button
            size="sm"
            variant="ghost"
            data-testid={`model-service-current-${service.providerKey}`}
            onClick={(event) => {
              event.stopPropagation();
              onSetCurrent(service);
            }}
          >
            {ct("设为当前")}
          </Button>
        ) : null}
        {!service.builtin && !unsupported ? (
          <Button
            size="sm"
            variant="outline"
            data-testid={`model-service-configure-${service.providerKey}`}
            onClick={(event) => {
              event.stopPropagation();
              onConfigure(service);
            }}
          >
            {ct("配置")}
          </Button>
        ) : null}
      </div>
    </article>
  );
}

export interface DrawerState {
  open: boolean;
  creating: boolean;
  family: ModelServiceFamily;
  service: ModelServiceRow | null;
}

export function apiKeyConsoleUrl(name: string, baseUrl: string): string | null {
  const haystack = `${name} ${baseUrl}`.toLowerCase();
  const links: Array<[string, string]> = [
    ["dashscope", "https://bailian.console.aliyun.com/?apiKey=1"],
    ["siliconflow", "https://cloud.siliconflow.cn/account/ak"],
    ["deepseek", "https://platform.deepseek.com/api_keys"],
    ["bigmodel", "https://open.bigmodel.cn/usercenter/apikeys"],
    ["openai.com", "https://platform.openai.com/api-keys"],
    ["volces", "https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey"],
  ];
  for (const [needle, url] of links) {
    if (haystack.includes(needle)) return url;
  }
  return null;
}

export function GenerationModelCombo({
  value,
  onChange,
  options: rawOptions,
  testId,
  placeholder,
}: {
  value: string;
  onChange: (next: string) => void;
  options: string[];
  testId: string;
  placeholder: string;
}) {
  const ct = useAdminModelsT();
  const [open, setOpen] = useState(false);
  const options = Array.from(new Set([
    ...(value ? [value] : []),
    ...rawOptions,
  ]));
  return (
    <div
      className={styles.modelCombo}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setOpen(false);
        }
      }}
    >
      <div className={styles.modelComboControl}>
        <input
          data-testid={testId}
          value={value}
          placeholder={placeholder}
          onChange={(event) => onChange(event.target.value)}
          onFocus={() => setOpen(true)}
        />
        <button
          type="button"
          className={styles.modelComboToggle}
          aria-label={ct("展开模型列表")}
          aria-expanded={open}
          onClick={() => setOpen((current) => !current)}
        >
          ▾
        </button>
      </div>
      {open ? (
        <div className={styles.modelComboMenu} role="listbox">
          {options.length === 0 ? (
            <div className={styles.modelComboEmpty}>
              {ct("暂无可选模型，请点击「获取模型列表」或直接输入模型 ID")}
            </div>
          ) : options.map((option) => (
            <button
              key={option}
              type="button"
              role="option"
              aria-selected={option === value}
              className={`${styles.modelComboOption} ${
                option === value ? styles.modelComboOptionOn : ""
              }`}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                onChange(option);
                setOpen(false);
              }}
            >
              {option}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export interface ModelSettingDraft {
  displayName: string;
  enabled: boolean;
}

export function familyLoadingError(
  query: { isLoading: boolean; isError: boolean; refetch: () => unknown },
  label: string,
) {
  const name = adminModelsText(label);
  if (query.isLoading) {
    return <Loading label={adminModelsText("载入{label}…", { label: name })} />;
  }
  if (query.isError) {
    return (
      <ErrorState
        message={adminModelsText("{label}加载失败", { label: name })}
        onRetry={() => void query.refetch()}
      />
    );
  }
  return null;
}

export function configString(config: Record<string, unknown>, key: string): string {
  const value = config[key];
  return typeof value === "string" ? value : "";
}

export function configBool(config: Record<string, unknown>, key: string, fallback: boolean): boolean {
  const value = config[key];
  return typeof value === "boolean" ? value : fallback;
}

export function configNumber(config: Record<string, unknown>, key: string, fallback: number): number {
  const value = config[key];
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}
