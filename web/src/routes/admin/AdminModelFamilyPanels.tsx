/** Admin → 模型配置：向量 / 生成 / 语音 / 决策 / 搜索模型服务面板。 */

import { useEffect, useMemo, useState } from "react";
import {
  Button,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  Switch,
} from "@/components/ui";
import icons from "@/layouts/icons";
import type {
  ModelServiceFamily,
  ModelServiceRow,
} from "@/lib/api/wire";
import {
  useCreateModelService,
  useDeleteModelService,
  useFetchModelServiceModels,
  useModelServices,
  useRevealModelServiceKey,
  useSaveModelFamilySettings,
  useTestModelService,
  useUpdateModelService,
} from "@/features/admin/api";
import { modelServices } from "@/lib/api/endpoints";
import styles from "./AdminConfig.module.css";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败";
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

function kindLabel(kind: string): string {
  return KIND_LABEL[kind] ?? kind;
}

function serviceStatus(service: ModelServiceRow): [string, string] {
  if (!service.enabled) return ["未启用", styles.badgeNeutral];
  if (service.builtin) return ["内置", styles.badgeBlue];
  if (service.configured) return ["已配置", styles.badgeGreen];
  return ["未配置", styles.badgeNeutral];
}

function TitleIcon({ path }: { path: string }) {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

function ServiceCard({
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
  const update = useUpdateModelService();
  const [status, tone] = serviceStatus(service);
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
          onNotice(`${next ? "已启用" : "已停用"}「${service.name}」`),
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
              <dt>图片</dt>
              <dd title={imageModel}>{imageModel || "未配置"}</dd>
            </div>
            <div>
              <dt>视频</dt>
              <dd title={videoModel}>{videoModel || "未配置"}</dd>
            </div>
            <div>
              <dt>路由 ID</dt>
              <dd title={service.providerKey}>{service.providerKey || "—"}</dd>
            </div>
          </>
        ) : null}
        {!isGeneration && service.requiresKey ? (
          <div>
            <dt>API Key</dt>
            <dd className={service.hasKey ? "" : styles.infoEmpty}>
              {service.hasKey ? "已配置" : "未配置"}
            </dd>
          </div>
        ) : null}
        {!isGeneration && !isSearch && activeModels.length > 0 ? (
          <div>
            <dt>模型</dt>
            <dd title={activeModels.join(", ")}>
              {activeModels.slice(0, 2).join("、")}
              {activeModels.length > 2 ? ` 等 ${activeModels.length} 个` : ""}
            </dd>
          </div>
        ) : !isGeneration && !isSearch ? (
          <div>
            <dt>模型</dt>
            <dd className={styles.infoEmpty}>
              {service.modelItems && service.modelItems.length > 0
                ? "暂无已激活模型"
                : "未填写"}
            </dd>
          </div>
        ) : null}
        {service.note ? (
          <div>
            <dt>备注</dt>
            <dd title={service.note}>{service.note}</dd>
          </div>
        ) : null}
      </dl>
      <div className={styles.providerCardFoot}>
        <span className={styles.kindPill}>{kindLabel(service.kind)}</span>
        {current ? <span className={styles.currentTag}>当前</span> : null}
        {selected ? <span className={styles.currentTag}>已选择</span> : null}
        <span className={styles.spacer} />
        <span
          className={styles.serviceToggle}
          onClick={(event) => event.stopPropagation()}
        >
          <span className={styles.serviceEnabledLabel}>
            {service.enabled ? "已启用" : "未启用"}
          </span>
          <Switch
            checked={service.enabled}
            label={`启用 ${service.name}`}
            testId={`model-service-toggle-${service.providerKey}`}
            onChange={toggleService}
          />
        </span>
        {canSetCurrent && service.enabled && service.configured && !current && onSetCurrent ? (
          <Button
            size="sm"
            variant="ghost"
            data-testid={`model-service-current-${service.providerKey}`}
            onClick={(event) => {
              event.stopPropagation();
              onSetCurrent(service);
            }}
          >
            设为当前
          </Button>
        ) : null}
        {!service.builtin ? (
          <Button
            size="sm"
            variant="outline"
            data-testid={`model-service-configure-${service.providerKey}`}
            onClick={(event) => {
              event.stopPropagation();
              onConfigure(service);
            }}
          >
            配置
          </Button>
        ) : null}
      </div>
    </article>
  );
}

interface DrawerState {
  open: boolean;
  creating: boolean;
  family: ModelServiceFamily;
  service: ModelServiceRow | null;
}

function apiKeyConsoleUrl(name: string, baseUrl: string): string | null {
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

function GenerationModelCombo({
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
          aria-label="展开模型列表"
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
              暂无可选模型，请点击「获取模型列表」或直接输入模型 ID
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

interface ModelSettingDraft {
  displayName: string;
  enabled: boolean;
}

function ModelServiceDrawer({
  state,
  onClose,
  onNotice,
  onError,
}: {
  state: DrawerState;
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const create = useCreateModelService();
  const update = useUpdateModelService();
  const remove = useDeleteModelService();
  const fetchModels = useFetchModelServiceModels();
  const testService = useTestModelService();
  const revealKey = useRevealModelServiceKey();
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [models, setModels] = useState("");
  const [note, setNote] = useState("");
  const [defaultModel, setDefaultModel] = useState("");
  const [modelSettings, setModelSettings] = useState<Record<string, ModelSettingDraft>>({});
  const [modelSearch, setModelSearch] = useState("");
  const [editingModel, setEditingModel] = useState<string | null>(null);
  const [editingDisplayName, setEditingDisplayName] = useState("");
  const [newModelName, setNewModelName] = useState("");
  const [imageEnabled, setImageEnabled] = useState(true);
  const [videoEnabled, setVideoEnabled] = useState(true);
  const [imageModel, setImageModel] = useState("");
  const [videoModel, setVideoModel] = useState("");
  const [generationModels, setGenerationModels] = useState<string[]>([]);
  const [secretId, setSecretId] = useState("");
  const [appId, setAppId] = useState("");
  const [realtimeAsr, setRealtimeAsr] = useState(false);
  const [voiceName, setVoiceName] = useState("alloy");
  const [googleCx, setGoogleCx] = useState("");
  const [searchPath, setSearchPath] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const service = state.service;
  const providerKey = service?.providerKey ?? "";
  const isEmbedding = state.family === "embedding";
  const isGeneration = state.family === "generation";
  const isVoice = state.family === "voice_stt" || state.family === "voice_tts";
  const isVoiceTts = state.family === "voice_tts";
  const isSearch = state.family === "search";
  const modelNames = Array.from(new Set(
    models
      .split(/[,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean),
  ));
  const settingOf = (modelName: string): ModelSettingDraft => (
    modelSettings[modelName] ?? { displayName: "", enabled: true }
  );

  useEffect(() => {
    if (!state.open) return;
    const current = state.service;
    setName(current?.name ?? "");
    setBaseUrl(current?.baseUrl ?? "");
    setApiKey("");
    setModels((current?.models ?? []).join("\n"));
    setNote(current?.note ?? "");
    setDefaultModel(String(current?.config?.defaultModel ?? ""));
    const settings: Record<string, ModelSettingDraft> = {};
    for (const item of current?.modelItems ?? []) {
      settings[item.name] = {
        displayName: item.displayName && item.displayName !== item.name
          ? item.displayName
          : "",
        enabled: item.enabled,
      };
    }
    setModelSettings(settings);
    setModelSearch("");
    setEditingModel(null);
    setEditingDisplayName("");
    setNewModelName("");
    const cfg = current?.config ?? {};
    const serviceModels = current?.models ?? [];
    setImageEnabled(
      typeof cfg.imageEnabled === "boolean" ? cfg.imageEnabled : true,
    );
    setVideoEnabled(
      typeof cfg.videoEnabled === "boolean" ? cfg.videoEnabled : true,
    );
    setImageModel(
      typeof cfg.imageModel === "string" && cfg.imageModel
        ? cfg.imageModel
        : serviceModels[0] ?? "",
    );
    setVideoModel(
      typeof cfg.videoModel === "string" && cfg.videoModel
        ? cfg.videoModel
        : serviceModels[1] ?? serviceModels[0] ?? "",
    );
    const storedModels = Array.isArray(cfg.availableModels)
      ? cfg.availableModels.filter((item): item is string => typeof item === "string")
      : [];
    setGenerationModels(Array.from(new Set([...serviceModels, ...storedModels])));
    setSecretId(typeof cfg.secretId === "string" ? cfg.secretId : "");
    setAppId(typeof cfg.appId === "string" ? cfg.appId : "");
    setRealtimeAsr(cfg.realtimeAsr === true);
    setVoiceName(
      typeof cfg.voice === "string" && cfg.voice
        ? cfg.voice
        : current?.family === "voice_tts" && current?.providerKey === "xiaomi_mimo"
          ? "冰糖（中文女）"
          : "alloy",
    );
    setGoogleCx(typeof cfg.cx === "string" ? cfg.cx : "");
    setSearchPath(typeof cfg.searchPath === "string" ? cfg.searchPath : "");
    setShowKey(false);
    setConfirmDelete(false);
    if (current?.hasKey && !state.creating) {
      let active = true;
      modelServices.revealKey(current.serviceId)
        .then((result) => {
          if (active) setApiKey(result.apiKey ?? "");
        })
        .catch(() => undefined);
      return () => { active = false; };
    }
    return undefined;
  }, [state.open, state.service, state.creating]);

  const canDelete = Boolean(
    service && (service.isCustom || service.updatedAt !== null),
  );
  const busy = create.isPending || update.isPending || remove.isPending;
  const keyUrl = apiKeyConsoleUrl(name, baseUrl);

  function cleanModelSettings(names: string[]): Record<string, ModelSettingDraft> {
    const out: Record<string, ModelSettingDraft> = {};
    for (const modelName of names) {
      const existing = settingOf(modelName);
      out[modelName] = {
        displayName: existing.displayName.trim(),
        enabled: existing.enabled,
      };
    }
    return out;
  }

  async function save() {
    if (!name.trim()) {
      onError("名称不能为空");
      return;
    }
    const cleanModels = isGeneration
      ? Array.from(new Set(
        [imageModel.trim(), videoModel.trim()].filter(Boolean),
      ))
      : modelNames;
    const cleanSettings = cleanModelSettings(cleanModels);
    const baseConfig = {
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
    try {
      if (state.creating) {
        await create.mutateAsync({
          family: state.family,
          name: name.trim(),
          kind: "openai_compat",
          baseUrl: baseUrl.trim(),
          apiKey: apiKey.trim(),
          config: baseConfig,
        });
        onNotice(`已创建服务「${name.trim()}」`);
      } else if (service) {
        await update.mutateAsync({
          serviceId: service.serviceId,
          family: state.family,
          name: name.trim(),
          baseUrl: baseUrl.trim(),
          ...(apiKey.trim() ? { apiKey: apiKey.trim() } : {}),
          config: baseConfig,
        });
        onNotice(`已保存「${name.trim()}」`);
      }
      onClose();
    } catch (error) {
      onError(messageOf(error));
    }
  }

  function fetchRemoteModels() {
    if (!baseUrl.trim()) {
      onError("请填写 Base URL");
      return;
    }
    fetchModels.mutate(
      {
        serviceId: service?.serviceId,
        baseUrl: baseUrl.trim(),
        apiKey: apiKey.trim(),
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
          const merged = [...modelNames];
          for (const item of result.items) {
            if (!merged.includes(item)) merged.push(item);
          }
          setModels(merged.join("\n"));
          setModelSettings((prev) => {
            const next = { ...prev };
            for (const item of result.items) {
              if (!next[item]) next[item] = { displayName: "", enabled: false };
            }
            return next;
          });
          onNotice(`获取到 ${result.items.length} 个模型（新模型默认关闭）`);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function probeVoiceService() {
    if (!service || state.creating) {
      onError("请先保存服务后再探测");
      return;
    }
    testService.mutate(
      { serviceId: service.serviceId, capability: state.family },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(`探测通过 · ${result.detail}`)
            : onError(`探测失败：${result.detail}`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function verifyGenerationCredentials() {
    if (!baseUrl.trim()) {
      onError("请填写 API 地址");
      return;
    }
    fetchModels.mutate(
      {
        serviceId: service?.serviceId,
        baseUrl: baseUrl.trim(),
        apiKey: apiKey.trim(),
      },
      {
        onSuccess: (result) => {
          if (!result.ok) {
            onError(`凭证验证失败：${result.detail}`);
            return;
          }
          if (result.items.length > 0) {
            setGenerationModels((prev) =>
              Array.from(new Set([...prev, ...result.items])));
          }
          onNotice(`凭证验证通过 · ${result.detail}`);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function fetchGenerationModels() {
    if (!baseUrl.trim()) {
      onError("请填写 API 地址");
      return;
    }
    fetchModels.mutate(
      {
        serviceId: service?.serviceId,
        baseUrl: baseUrl.trim(),
        apiKey: apiKey.trim(),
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
          setGenerationModels((prev) =>
            Array.from(new Set([...prev, ...result.items])));
          onNotice(`获取到 ${result.items.length} 个模型`);
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testGeneration(capability: "image" | "video") {
    if (!service || state.creating) {
      onError("请先保存服务商后再测试");
      return;
    }
    const targetModel = capability === "image"
      ? imageModel.trim()
      : videoModel.trim();
    testService.mutate(
      {
        serviceId: service.serviceId,
        model: targetModel || undefined,
        capability,
        input: capability === "image"
          ? "一只橘猫坐在窗台上"
          : "一只小猫在草地上奔跑",
      },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(
              `${capability === "image" ? "图片" : "视频"}模型测试通过 · ${result.detail}`,
            )
            : onError(`测试失败：${result.detail}`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  async function toggleKeyVisibility() {
    if (showKey) {
      setShowKey(false);
      return;
    }
    if (!apiKey && service?.hasKey && !state.creating) {
      try {
        const result = await revealKey.mutateAsync(service.serviceId);
        setApiKey(result.apiKey ?? "");
      } catch (error) {
        onError(messageOf(error));
        return;
      }
    }
    setShowKey(true);
  }

  function testEmbeddingModel(modelName?: string) {
    if (!service || state.creating) {
      onError("请先保存服务后再测试连接");
      return;
    }
    const target = modelName
      || defaultModel
      || modelNames.find((item) => settingOf(item).enabled)
      || modelNames[0]
      || undefined;
    testService.mutate(
      { serviceId: service.serviceId, model: target },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(`连接正常 · ${result.detail}`)
            : onError(`连接失败：${result.detail}`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function addModel() {
    const value = newModelName.trim();
    if (!value) {
      onError("请输入模型 ID");
      return;
    }
    if (modelNames.includes(value)) {
      onError("模型已在列表中");
      return;
    }
    setModels([...modelNames, value].join("\n"));
    setModelSettings((prev) => ({
      ...prev,
      [value]: { displayName: "", enabled: true },
    }));
    setNewModelName("");
  }

  function removeModel(modelName: string) {
    setModels(modelNames.filter((item) => item !== modelName).join("\n"));
    setModelSettings((prev) => {
      const next = { ...prev };
      delete next[modelName];
      return next;
    });
    if (defaultModel === modelName) setDefaultModel("");
    if (editingModel === modelName) setEditingModel(null);
    onNotice(`已从列表移除「${modelName}」，保存服务后生效`);
  }

  function openModelEditor(modelName: string) {
    setEditingModel(modelName);
    setEditingDisplayName(settingOf(modelName).displayName);
  }

  async function saveInlineModel() {
    if (!editingModel) return;
    const nextSettings = {
      ...modelSettings,
      [editingModel]: {
        displayName: editingDisplayName.trim(),
        enabled: settingOf(editingModel).enabled,
      },
    };
    setModelSettings(nextSettings);
    if (service && !state.creating) {
      try {
        await update.mutateAsync({
          serviceId: service.serviceId,
          family: state.family,
          config: {
            ...(service.config ?? {}),
            models: modelNames,
            modelSettings: nextSettings,
            defaultModel: defaultModel || null,
            note: note.trim(),
          },
        });
        onNotice(`已保存模型「${editingDisplayName.trim() || editingModel}」`);
        setEditingModel(null);
      } catch (error) {
        onError(messageOf(error));
      }
    } else {
      onNotice("已更新模型信息，保存服务后生效");
      setEditingModel(null);
    }
  }

  function revokeAuthorization() {
    if (!service) return;
    update.mutate(
      {
        serviceId: service.serviceId,
        family: state.family,
        clearApiKey: true,
      },
      {
        onSuccess: () => onNotice(`已撤销「${service.name}」的授权`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  async function confirmRemove() {
    if (!service) return;
    try {
      await remove.mutateAsync({
        serviceId: service.serviceId,
        family: state.family,
      });
      onNotice(
        service.isCustom
          ? `已删除服务「${service.name}」`
          : `已清除「${service.name}」配置`,
      );
      setConfirmDelete(false);
      onClose();
    } catch (error) {
      onError(messageOf(error));
    }
  }

  const filteredModels = modelNames.filter((modelName) => {
    const needle = modelSearch.trim().toLowerCase();
    if (!needle) return true;
    return modelName.toLowerCase().includes(needle)
      || settingOf(modelName).displayName.toLowerCase().includes(needle);
  });

  return (
    <>
      <Drawer
        open={state.open}
        onOpenChange={(open) => { if (!open) onClose(); }}
        title={state.creating ? "添加自定义服务" : `配置 ${service?.name ?? ""}`}
        description={state.creating
          ? "接入 OpenAI 兼容模型服务；保存后可在下方卡片中管理。"
          : "API Key 只写不读；留空表示保持已保存的值。"}
        width={600}
        footer={(
          <>
            {!isVoice && service?.hasKey && !state.creating ? (
              <Button
                variant="outline"
                className={styles.revokeBtn}
                data-testid="model-service-revoke"
                onClick={revokeAuthorization}
              >
                撤销授权
              </Button>
            ) : null}
            {!isVoice && canDelete ? (
              <Button
                variant="ghost"
                className={styles.danger}
                data-testid="model-service-delete"
                onClick={() => setConfirmDelete(true)}
              >
                {service?.isCustom ? "删除服务" : "清除配置"}
              </Button>
            ) : null}
            <span className={styles.spacer} />
            <Button variant="secondary" onClick={onClose}>取消</Button>
            {isVoice ? (
              <Button
                variant="outline"
                data-testid="model-service-probe"
                loading={testService.isPending}
                onClick={probeVoiceService}
              >
                <TitleIcon path={icons.spark} />
                探测
              </Button>
            ) : null}
            <Button
              data-testid="model-service-save"
              loading={busy}
              onClick={() => void save()}
            >
              {state.creating ? "创建" : "保存"}
            </Button>
          </>
        )}
      >
        <div className={styles.providerDrawerForm}>
          {isVoice ? null : isGeneration ? (
            <div className={styles.modelFieldGrid}>
              <label className={styles.field}>
                <span>路由 ID</span>
                <input
                  className={styles.mono}
                  value={state.creating ? "保存后生成" : service?.providerKey ?? ""}
                  readOnly
                  disabled
                />
              </label>
              <label className={styles.field}>
                <span>显示名称 <em className={styles.requiredMark}>*</em></span>
                <input
                  data-testid="model-service-name"
                  value={name}
                  placeholder="例如：Volcengine Ark"
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
            </div>
          ) : (
            <>
              <label className={styles.field}>
                <span>名称 <em className={styles.requiredMark}>*</em></span>
                <input
                  data-testid="model-service-name"
                  value={name}
                  placeholder="例如：my-service"
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              <label className={styles.field}>
                <span>类型</span>
                <select
                  value={state.creating ? "openai_compat" : service?.kind ?? "custom"}
                  disabled
                >
                  <option value={state.creating ? "openai_compat" : service?.kind ?? "custom"}>
                    {kindLabel(state.creating ? "openai_compat" : service?.kind ?? "custom")}
                  </option>
                </select>
                <p className={styles.hint}>当前版本统一使用 OpenAI 兼容协议。</p>
              </label>
            </>
          )}
          {isVoice ? null : (
          <label className={styles.field}>
            <span>{isGeneration ? "API 地址" : "Base URL"}</span>
            <input
              data-testid="model-service-base"
              className={styles.mono}
              value={baseUrl}
              placeholder={isGeneration
                ? "https://ark.cn-beijing.volces.com/api/v3"
                : "https://api.example.com/v1"}
              onChange={(event) => setBaseUrl(event.target.value)}
            />
            <p className={styles.hint}>
              {isGeneration
                ? "服务商 API 根地址，例如方舟 API 地址。"
                : `OpenAI 兼容 endpoint 的 base URL${
                  isEmbedding ? "，留空则使用官方默认。" : "。"}`}
            </p>
          </label>
          )}
          {isVoice ? (
            <>
              <div className={styles.voiceInfoBanner}>
                {providerKey === "tencent_cloud"
                  ? "在腾讯云控制台创建 SecretId / SecretKey，语音识别与合成都享有免费试用额度。"
                  : providerKey === "openai"
                    ? "使用 OpenAI Whisper 识别、OpenAI TTS 朗读。"
                    : "小米 MiMo 语音识别与合成。选择接入点并填写对应的 API Key。"}
              </div>
              {providerKey === "tencent_cloud" ? (
                <label className={styles.field}>
                  <span>SecretId <em className={styles.requiredMark}>*</em></span>
                  <input
                    data-testid="voice-secret-id"
                    value={secretId}
                    placeholder="SecretId"
                    onChange={(event) => setSecretId(event.target.value)}
                  />
                </label>
              ) : providerKey === "xiaomi_mimo" ? (
                <label className={styles.field}>
                  <span>API 接入点 <em className={styles.requiredMark}>*</em></span>
                  <select
                    data-testid="voice-api-endpoint"
                    value={baseUrl}
                    onChange={(event) => setBaseUrl(event.target.value)}
                  >
                    <option value="https://api.xiaomimimo.com/v1">
                      按量付费 API (sk-...)
                    </option>
                    {baseUrl && baseUrl !== "https://api.xiaomimimo.com/v1" ? (
                      <option value={baseUrl}>{baseUrl}</option>
                    ) : null}
                  </select>
                </label>
              ) : null}
            </>
          ) : null}
          <div className={styles.field}>
            <span>
              {isVoice
                ? (providerKey === "tencent_cloud" ? "SecretKey" : "API Key")
                : "API Key"}
              {isVoice ? <em className={styles.requiredMark}>*</em> : null}
            </span>
            <div className={styles.secretInput}>
              <input
                data-testid="model-service-key"
                type={showKey ? "text" : "password"}
                value={apiKey}
                placeholder={service?.hasKey ? "已保存；留空保持不变" : "sk-…"}
                onChange={(event) => setApiKey(event.target.value)}
              />
              <button
                type="button"
                className={styles.secretToggle}
                aria-label={showKey ? "隐藏 API Key" : "显示 API Key"}
                disabled={revealKey.isPending}
                onClick={() => void toggleKeyVisibility()}
              >
                <TitleIcon path={showKey ? icons.eyeOff : icons.eye} />
              </button>
            </div>
            {!isVoice ? (
              <p className={styles.hint}>
                {service?.hasKey
                  ? "已配置 API Key，留空表示保持原值。"
                  : "凭证加密保存且不会回显。"}
                {keyUrl ? (
                  <>
                    {" "}
                    <a
                      className={styles.apiKeyLink}
                      href={keyUrl}
                      target="_blank"
                      rel="noreferrer"
                    >
                      ↗ 获取 API Key
                    </a>
                  </>
                ) : null}
              </p>
            ) : null}
          </div>
          {isSearch ? (
            <>
              {providerKey === "google" ? (
                <label className={styles.field}>
                  <span>Google CSE ID <em className={styles.requiredMark}>*</em></span>
                  <input
                    data-testid="search-google-cx"
                    value={googleCx}
                    placeholder="搜索引擎 ID（cx）"
                    onChange={(event) => setGoogleCx(event.target.value)}
                  />
                  <p className={styles.hint}>在 Google Programmable Search Engine 中创建的搜索引擎 ID。</p>
                </label>
              ) : null}
              {providerKey !== "google" ? (
                <label className={styles.field}>
                  <span>搜索接口路径（可选）</span>
                  <input
                    data-testid="search-path"
                    className={styles.mono}
                    value={searchPath}
                    placeholder="/search"
                    onChange={(event) => setSearchPath(event.target.value)}
                  />
                  <p className={styles.hint}>自定义/兼容搜索服务的接口路径，留空使用默认路径。</p>
                </label>
              ) : null}
            </>
          ) : null}
          {isVoice ? (
            <>
              {providerKey === "tencent_cloud" ? (
                <>
                  <div className={styles.modelSwitchRow}>
                    <div>
                      <b>实时语音识别</b>
                      <p className={styles.hint}>开启后支持实时流式识别。</p>
                    </div>
                    <Switch
                      checked={realtimeAsr}
                      label="实时语音识别"
                      testId="voice-realtime-asr"
                      onChange={setRealtimeAsr}
                    />
                  </div>
                  <label className={styles.field}>
                    <span>AppID</span>
                    <input
                      data-testid="voice-app-id"
                      value={appId}
                      placeholder="1300000000"
                      onChange={(event) => setAppId(event.target.value)}
                    />
                  </label>
                </>
              ) : null}
              {providerKey === "openai" ? (
                <label className={styles.field}>
                  <span>API 接入点</span>
                  <select
                    data-testid="voice-api-endpoint"
                    value={baseUrl}
                    onChange={(event) => setBaseUrl(event.target.value)}
                  >
                    <option value="https://api.openai.com/v1">OpenAI API</option>
                    {baseUrl && baseUrl !== "https://api.openai.com/v1" ? (
                      <option value={baseUrl}>{baseUrl}</option>
                    ) : null}
                  </select>
                </label>
              ) : null}
              {isVoiceTts ? (
                <label className={styles.field}>
                  <span>音色</span>
                  <select
                    data-testid="voice-tts-name"
                    value={voiceName}
                    onChange={(event) => setVoiceName(event.target.value)}
                  >
                    {(providerKey === "xiaomi_mimo"
                      ? ["冰糖（中文女）"]
                      : ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]
                    ).map((option) => (
                      <option key={option} value={option}>{option}</option>
                    ))}
                    {!(providerKey === "xiaomi_mimo"
                      ? ["冰糖（中文女）"]
                      : ["alloy", "echo", "fable", "onyx", "nova", "shimmer"]
                    ).includes(voiceName) && voiceName ? (
                      <option value={voiceName}>{voiceName}</option>
                    ) : null}
                  </select>
                </label>
              ) : null}
            </>
          ) : null}
          {isEmbedding ? (
            <label className={styles.field}>
              <span>默认模型</span>
              <select
                data-testid="model-service-default-model"
                value={defaultModel}
                onChange={(event) => setDefaultModel(event.target.value)}
              >
                <option value="">使用第一个已激活的模型</option>
                {modelNames
                  .filter((modelName) => settingOf(modelName).enabled)
                  .map((modelName) => (
                    <option key={modelName} value={modelName}>
                      {settingOf(modelName).displayName || modelName}
                    </option>
                  ))}
              </select>
              <p className={styles.hint}>测试连接时使用此模型；留空则使用第一个已激活的模型。</p>
            </label>
          ) : null}

          {isGeneration ? (
            <>
              <div className={styles.modelFieldGrid}>
                <div className={styles.generationCapField}>
                  <div className={styles.generationSwitchHead}>
                    <span>启用生图工具</span>
                    <Switch
                      checked={imageEnabled}
                      label="启用生图工具"
                      testId="generation-image-enabled"
                      onChange={setImageEnabled}
                    />
                  </div>
                  <label className={styles.field}>
                    <span>图片模型</span>
                    <GenerationModelCombo
                      value={imageModel}
                      onChange={setImageModel}
                      options={generationModels}
                      testId="generation-image-model"
                      placeholder="选择或填写图片模型 ID"
                    />
                  </label>
                </div>
                <div className={styles.generationCapField}>
                  <div className={styles.generationSwitchHead}>
                    <span>启用生视频工具</span>
                    <Switch
                      checked={videoEnabled}
                      label="启用生视频工具"
                      testId="generation-video-enabled"
                      onChange={setVideoEnabled}
                    />
                  </div>
                  <label className={styles.field}>
                    <span>视频模型</span>
                    <GenerationModelCombo
                      value={videoModel}
                      onChange={setVideoModel}
                      options={generationModels}
                      testId="generation-video-model"
                      placeholder="选择或填写视频模型 ID"
                    />
                  </label>
                </div>
              </div>
              <div className={styles.providerTestRow}>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="generation-fetch-models"
                  loading={fetchModels.isPending}
                  onClick={fetchGenerationModels}
                >
                  <TitleIcon path={icons.refresh} />
                  获取模型列表
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="generation-verify"
                  loading={fetchModels.isPending}
                  onClick={verifyGenerationCredentials}
                >
                  <TitleIcon path={icons.spark} />
                  验证凭证
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="generation-test-image"
                  loading={testService.isPending}
                  onClick={() => testGeneration("image")}
                >
                  实际测试图片模型
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="generation-test-video"
                  loading={testService.isPending}
                  onClick={() => testGeneration("video")}
                >
                  提交并取消视频测试任务
                </Button>
              </div>
              <p className={styles.hint}>
                图片/视频模型可从服务商「获取模型列表」后选择，也可以手动填写模型 ID。
              </p>
              <div className={`${styles.alert} ${styles.alertWarn}`}>
                模型测试会向所选服务商提交真实请求，可能产生少量费用；异步任务被接受后会尽力立即取消。
              </div>
            </>
          ) : isEmbedding ? (
            <>
              <div className={styles.providerCompatSection}>
                <div className={styles.providerCompatHead}>
                  <span className={styles.compatChevron}>⌄</span>
                  <span>兼容性</span>
                </div>
                <div className={styles.providerTestRow}>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="model-service-test"
                    loading={testService.isPending}
                    onClick={() => testEmbeddingModel()}
                  >
                    <TitleIcon path={icons.spark} />
                    测试连接
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="model-service-fetch-models"
                    loading={fetchModels.isPending}
                    onClick={fetchRemoteModels}
                  >
                    <TitleIcon path={icons.refresh} />
                    获取模型列表
                  </Button>
                </div>
                <p className={styles.hint}>
                  测试连接会使用当前保存的服务配置发起一次最小向量请求。
                </p>
              </div>
              <div className={styles.drawerDivider}><span>管理模型</span></div>
              <div className={styles.embeddingModelManager}>
                <div className={styles.search}>
                  <input
                    data-testid="model-service-model-search"
                    placeholder="搜索模型 ID 或名称"
                    aria-label="搜索模型 ID 或名称"
                    value={modelSearch}
                    onChange={(event) => setModelSearch(event.target.value)}
                  />
                </div>
                {modelNames.length === 0 ? (
                  <div className={styles.providerModelsEmpty}>
                    暂无模型，点击「获取模型列表」或手动添加模型。
                  </div>
                ) : filteredModels.length === 0 ? (
                  <div className={styles.providerModelsEmpty}>没有匹配的模型</div>
                ) : (
                  <div className={styles.embeddingModelList}>
                    {filteredModels.map((modelName) => {
                      const setting = settingOf(modelName);
                      const display = setting.displayName || modelName;
                      return (
                        <div
                          key={modelName}
                          className={styles.embeddingModelRow}
                          data-testid={`model-service-model-row-${modelName}`}
                        >
                          <Switch
                            checked={setting.enabled}
                            label={`启用模型 ${modelName}`}
                            testId={`model-service-model-toggle-${modelName}`}
                            onChange={(next) => {
                              setModelSettings((prev) => ({
                                ...prev,
                                [modelName]: { ...setting, enabled: next },
                              }));
                              if (!next && defaultModel === modelName) {
                                setDefaultModel("");
                              }
                            }}
                          />
                          <div className={styles.embeddingModelInfo}>
                            <b title={display}>{display}</b>
                            <span>仅 Embedding（不进聊天/Auto）</span>
                          </div>
                          <div className={styles.poolModelActions}>
                            <button
                              type="button"
                              className={styles.iconBtn}
                              data-testid={`model-service-model-test-${modelName}`}
                              aria-label={`测试模型 ${modelName}`}
                              title="测试模型"
                              disabled={testService.isPending}
                              onClick={() => testEmbeddingModel(modelName)}
                            >
                              <TitleIcon path={icons.spark} />
                            </button>
                            <button
                              type="button"
                              className={styles.iconBtn}
                              data-testid={`model-service-model-edit-${modelName}`}
                              aria-label={`编辑模型 ${modelName}`}
                              title="编辑模型"
                              onClick={() => openModelEditor(modelName)}
                            >
                              <TitleIcon path={icons.edit} />
                            </button>
                            <button
                              type="button"
                              className={`${styles.iconBtn} ${styles.iconDanger}`}
                              data-testid={`model-service-model-remove-${modelName}`}
                              aria-label={`移除模型 ${modelName}`}
                              title="移除模型"
                              onClick={() => removeModel(modelName)}
                            >
                              <TitleIcon path={icons.trash} />
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
                <div className={styles.addModelRow}>
                  <input
                    data-testid="model-service-model-new"
                    placeholder="手动添加模型 ID"
                    value={newModelName}
                    onChange={(event) => setNewModelName(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter") {
                        event.preventDefault();
                        addModel();
                      }
                    }}
                  />
                  <Button
                    size="sm"
                    variant="outline"
                    data-testid="model-service-model-add"
                    onClick={addModel}
                  >
                    添加模型
                  </Button>
                </div>
                {editingModel ? (
                  <div
                    className={styles.modelConfigPanel}
                    data-testid="model-service-model-editor"
                  >
                    <label className={styles.field}>
                      <span>模型 ID <em className={styles.requiredMark}>*</em></span>
                      <input className={styles.mono} value={editingModel} readOnly disabled />
                    </label>
                    <label className={styles.field}>
                      <span>模型名称</span>
                      <input
                        data-testid="model-service-model-display-name"
                        value={editingDisplayName}
                        placeholder={editingModel}
                        onChange={(event) => setEditingDisplayName(event.target.value)}
                      />
                    </label>
                    <div className={styles.modelFormActions}>
                      <Button
                        size="sm"
                        variant="outline"
                        data-testid="model-service-model-test"
                        loading={testService.isPending}
                        onClick={() => testEmbeddingModel(editingModel)}
                      >
                        <TitleIcon path={icons.spark} />
                        测试连接
                      </Button>
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() => setEditingModel(null)}
                      >
                        取消
                      </Button>
                      <Button
                        size="sm"
                        data-testid="model-service-model-save"
                        loading={update.isPending}
                        onClick={() => void saveInlineModel()}
                      >
                        保存修改
                      </Button>
                    </div>
                  </div>
                ) : null}
              </div>
            </>
          ) : !isVoice && !isSearch ? (
            <>
              <div className={styles.drawerDivider}><span>管理模型</span></div>
              <div className={styles.modelServiceFetchRow}>
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="model-service-fetch-models"
                  loading={fetchModels.isPending}
                  onClick={fetchRemoteModels}
                >
                  <TitleIcon path={icons.refresh} />
                  获取模型列表
                </Button>
                <span className={styles.hint}>从 Base URL 的 /models 拉取并合并到下方列表。</span>
              </div>
              <label className={styles.field}>
                <span>模型列表</span>
                <textarea
                  data-testid="model-service-models"
                  rows={4}
                  value={models}
                  placeholder={"每行一个模型名，例如：\nqwen3.7-text-embedding-flash"}
                  onChange={(event) => setModels(event.target.value)}
                />
                <p className={styles.hint}>支持逗号或换行分隔。</p>
              </label>
            </>
          ) : null}

          {!isVoice ? (
          <label className={styles.field}>
            <span>备注（可选）</span>
            <textarea
              data-testid="model-service-note"
              rows={2}
              maxLength={300}
              value={note}
              placeholder="自定义说明，仅在配置页展示"
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          ) : null}
        </div>
      </Drawer>
      <Dialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title={service?.isCustom ? "删除服务" : "清除配置"}
        description={service?.isCustom
          ? "删除后该服务的配置与密钥将无法恢复。"
          : "清除后恢复为未配置状态，默认服务选择也会被清空。"}
        footer={
          <>
            <Button variant="secondary" onClick={() => setConfirmDelete(false)}>取消</Button>
            <Button
              variant="danger"
              loading={remove.isPending}
              onClick={() => void confirmRemove()}
            >
              {service?.isCustom ? "删除" : "清除"}
            </Button>
          </>
        }
      >
        <p className={styles.muted}>
          确定{service?.isCustom ? "删除" : "清除"}「{service?.name}」？
        </p>
      </Dialog>
    </>
  );
}

function familyLoadingError(
  query: { isLoading: boolean; isError: boolean; refetch: () => unknown },
  label: string,
) {
  if (query.isLoading) return <Loading label={`载入${label}…`} />;
  if (query.isError) {
    return (
      <ErrorState
        message={`${label}加载失败`}
        onRetry={() => void query.refetch()}
      />
    );
  }
  return null;
}

export function EmbeddingModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const query = useModelServices("embedding");
  const save = useSaveModelFamilySettings();
  const [drawer, setDrawer] = useState<DrawerState>({
    open: false, creating: false, family: "embedding", service: null,
  });
  const items = query.data?.items ?? [];
  const settings = query.data?.settings;
  const currentId = settings?.defaultServiceId ?? null;
  const groups = items
    .filter((item) => item.configured && item.enabled && item.models.length > 0)
    .map((item) => {
      const modelItems = item.modelItems && item.modelItems.length > 0
        ? item.modelItems
        : item.models.map((modelName) => ({
          modelId: modelName,
          name: modelName,
          displayName: modelName,
          enabled: true,
        }));
      return {
        name: item.name,
        models: modelItems
          .filter((model) => model.enabled)
          .map((model) => model.displayName || model.name),
      };
    })
    .filter((group) => group.models.length > 0);
  const loading = familyLoadingError(query, "向量服务");
  if (loading) return loading;

  function setCurrent(service: ModelServiceRow) {
    save.mutate(
      { family: "embedding", defaultServiceId: service.serviceId },
      {
        onSuccess: () => onNotice(`已切换到「${service.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.poolSection} data-testid="embedding-model-pool">
        <div className={styles.poolHeader}>
          <div className={styles.poolTitleRow}>
            <h3>可用向量模型</h3>
          </div>
          <span className={`${styles.badge} ${styles.badgeGreen}`}>
            {groups.reduce((sum, group) => sum + group.models.length, 0)} 个模型
          </span>
        </div>
        <p className={styles.poolDesc}>
          知识库与检索使用下列向量模型；配置向量服务后可在服务卡片中指定当前服务。
        </p>
        {groups.length === 0 ? (
          <p className={styles.poolEmpty}>暂无可用的向量模型配置。</p>
        ) : (
          <div className={styles.poolList}>
            {groups.map((group) => (
              <div key={group.name} className={styles.poolGroup}>
                <div className={styles.poolGroupHead}>
                  <b>{group.name}</b>
                  <span className={styles.kindPill}>embedding</span>
                  <span className={styles.spacer} />
                  <span className={styles.poolGroupCount}>{group.models.length} 个模型</span>
                </div>
                <div className={styles.poolModels}>
                  {group.models.map((model) => (
                    <div key={model} className={styles.poolModelRow}>
                      <b>{model}</b>
                      <div className={styles.poolTags}>
                        <span className={styles.tagText}>向量</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
      <section className={styles.serviceSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>向量服务</h2>
            <p>管理知识库使用的 embedding 服务；支持 OpenAI 兼容接口和本地 ONNX。</p>
          </div>
        </div>
        <div className={styles.providerGrid}>
          {items.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              current={currentId === service.serviceId}
              canSetCurrent
              onNotice={onNotice}
              onError={onError}
              onConfigure={(target) => setDrawer({
                open: true, creating: false, family: "embedding", service: target,
              })}
              onSetCurrent={setCurrent}
            />
          ))}
          <button
            type="button"
            className={styles.addServiceCard}
            data-testid="model-service-add"
            onClick={() => setDrawer({
              open: true, creating: true, family: "embedding", service: null,
            })}
          >
            <span>＋</span>
            <b>添加自定义服务</b>
            <small>接入 OpenAI 兼容服务</small>
          </button>
        </div>
      </section>
      <ModelServiceDrawer
        state={drawer}
        onClose={() => setDrawer((current) => ({ ...current, open: false }))}
        onNotice={onNotice}
        onError={onError}
      />
    </div>
  );
}

function configString(config: Record<string, unknown>, key: string): string {
  const value = config[key];
  return typeof value === "string" ? value : "";
}

function configBool(config: Record<string, unknown>, key: string, fallback: boolean): boolean {
  const value = config[key];
  return typeof value === "boolean" ? value : fallback;
}

function configNumber(config: Record<string, unknown>, key: string, fallback: number): number {
  const value = config[key];
  return typeof value === "number" && Number.isFinite(value) ? value : fallback;
}

export function GenerationModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const query = useModelServices("generation");
  const save = useSaveModelFamilySettings();
  const [drawer, setDrawer] = useState<DrawerState>({
    open: false, creating: false, family: "generation", service: null,
  });
  const [enabled, setEnabled] = useState(false);
  const [imageRoute, setImageRoute] = useState("");
  const [videoRoute, setVideoRoute] = useState("");
  const items = useMemo(() => query.data?.items ?? [], [query.data]);
  const settings = query.data?.settings;

  useEffect(() => {
    if (!settings) return;
    setEnabled(settings.enabled);
    setImageRoute(configString(settings.config, "defaultImageServiceId"));
    setVideoRoute(configString(settings.config, "defaultVideoServiceId"));
  }, [settings]);

  const imageRouteOptions = useMemo(
    () => items
      .filter((item) => item.configured && item.enabled)
      .flatMap((item) => {
        if (item.config.imageEnabled === false) return [];
        const configured = configString(item.config, "imageModel");
        const models = configured ? [configured] : item.models;
        return models.map((model) => ({
          value: `${item.serviceId}::${model}`,
          label: `${item.name} · ${model}`,
        }));
      }),
    [items],
  );
  const videoRouteOptions = useMemo(
    () => items
      .filter((item) => item.configured && item.enabled)
      .flatMap((item) => {
        if (item.config.videoEnabled === false) return [];
        const configured = configString(item.config, "videoModel");
        const models = configured ? [configured] : item.models;
        return models.map((model) => ({
          value: `${item.serviceId}::${model}`,
          label: `${item.name} · ${model}`,
        }));
      }),
    [items],
  );

  const loading = familyLoadingError(query, "生成模型服务");
  if (loading) return loading;

  function saveRoutes() {
    save.mutate(
      {
        family: "generation",
        enabled,
        config: {
          defaultImageServiceId: imageRoute || null,
          defaultVideoServiceId: videoRoute || null,
        },
      },
      {
        onSuccess: () => onNotice("已保存生成模型路由"),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.routeCard} data-testid="generation-route">
        <div className={styles.routeHead}>
          <div>
            <h2>生成工具路由</h2>
            <p>统一控制生成工具开关，并指定图片与视频请求默认使用的厂商实例。</p>
          </div>
          <Switch
            checked={enabled}
            label="启用媒体生成"
            testId="generation-enabled"
            onChange={setEnabled}
          />
        </div>
        <div className={styles.routeGrid}>
          <label className={styles.field}>
            <span>默认生图路由</span>
            <select
              data-testid="generation-image-route"
              value={imageRoute}
              onChange={(event) => setImageRoute(event.target.value)}
            >
              <option value="">未指定默认模型</option>
              {imageRouteOptions.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <label className={styles.field}>
            <span>默认生视频路由</span>
            <select
              data-testid="generation-video-route"
              value={videoRoute}
              onChange={(event) => setVideoRoute(event.target.value)}
            >
              <option value="">未指定默认模型</option>
              {videoRouteOptions.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
        </div>
        <div className={styles.routeActions}>
          <Button
            size="sm"
            variant="outline"
            onClick={() => void query.refetch()}
          >
            刷新
          </Button>
          <Button
            size="sm"
            data-testid="generation-save"
            loading={save.isPending}
            onClick={saveRoutes}
          >
            保存路由
          </Button>
        </div>
      </section>
      <section className={styles.serviceSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>生成模型厂商</h2>
            <p>像配置对话模型一样管理图片 / 视频生成厂商；凭证与模型统一保存。</p>
          </div>
          <Button
            size="sm"
            data-testid="model-service-add"
            onClick={() => setDrawer({
              open: true, creating: true, family: "generation", service: null,
            })}
          >
            ＋ 添加服务商
          </Button>
        </div>
        <div className={styles.providerGrid}>
          {items.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              onNotice={onNotice}
              onError={onError}
              onConfigure={(target) => setDrawer({
                open: true, creating: false, family: "generation", service: target,
              })}
            />
          ))}
        </div>
      </section>
      <ModelServiceDrawer
        state={drawer}
        onClose={() => setDrawer((current) => ({ ...current, open: false }))}
        onNotice={onNotice}
        onError={onError}
      />
    </div>
  );
}

function VoiceServiceCard({
  service,
  family,
  current,
  onConfigure,
  onSetCurrent,
  onNotice,
  onError,
}: {
  service: ModelServiceRow;
  family: "voice_stt" | "voice_tts";
  current: boolean;
  onConfigure: (service: ModelServiceRow) => void;
  onSetCurrent: (service: ModelServiceRow) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const update = useUpdateModelService();
  const initial = service.name.trim().slice(0, 1).toUpperCase() || "V";
  const kindCode = service.providerKey.replace(/_/g, " ").toUpperCase();
  const freeLabel = !service.requiresKey
    || service.providerKey === "tencent_cloud"
    ? "免费"
    : service.providerKey === "xiaomi_mimo" && family === "voice_tts"
      ? "限时免费"
      : null;
  const free = Boolean(freeLabel);
  const canUse = service.enabled && service.configured;

  function toggleEnabled(next: boolean) {
    update.mutate(
      {
        serviceId: service.serviceId,
        family,
        enabled: next,
      },
      {
        onSuccess: () =>
          onNotice(`${next ? "已启用" : "已停用"}「${service.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <article
      className={`${styles.voiceCard} ${
        current && service.enabled ? styles.voiceCardCurrent : ""
      }`}
      data-testid="model-service-card"
      data-service-key={service.providerKey}
    >
      <div className={styles.voiceCardHead}>
        <span className={`${styles.providerLogo} ${styles.icon0}`}>{initial}</span>
        <div className={styles.voiceCardTitle}>
          <b title={service.name}>{service.name}</b>
          <span>{kindCode}</span>
        </div>
        <div className={styles.voiceBadges}>
          {!service.enabled && service.configured ? (
            <span className={`${styles.badge} ${styles.badgeNeutral}`}>未启用</span>
          ) : null}
          {current && service.enabled ? (
            <span className={`${styles.badge} ${styles.badgeGreen}`}>✓ 当前</span>
          ) : null}
          {freeLabel ? (
            <span className={`${styles.badge} ${styles.badgeGreen}`}>{freeLabel}</span>
          ) : null}
          {service.configured ? null : (
            <span className={`${styles.badge} ${styles.badgeNeutral}`}>未配置</span>
          )}
          {service.configured && service.enabled && !current && !free ? (
            <span className={`${styles.badge} ${styles.badgeGreen}`}>已配置</span>
          ) : null}
        </div>
      </div>
      <p className={styles.voiceCardDesc}>
        {service.description || `${service.name} 语音服务。`}
      </p>
      <div className={styles.voiceCardFoot}>
        {service.configured ? (
          <span
            className={styles.serviceToggle}
            onClick={(event) => event.stopPropagation()}
          >
            <Switch
              checked={service.enabled}
              label={`启用 ${service.name}`}
              testId={`model-service-toggle-${service.providerKey}`}
              onChange={toggleEnabled}
            />
          </span>
        ) : null}
        <span className={styles.spacer} />
        {current && service.enabled ? (
          <Button size="sm" variant="secondary" disabled>使用中</Button>
        ) : null}
        {!current && canUse ? (
          <Button
            size="sm"
            variant="outline"
            data-testid={`model-service-current-${service.providerKey}`}
            onClick={() => onSetCurrent(service)}
          >
            设为当前
          </Button>
        ) : null}
        {!service.builtin ? (
          <Button
            size="sm"
            variant={canUse ? "outline" : "primary"}
            data-testid={`model-service-configure-${service.providerKey}`}
            onClick={() => onConfigure(service)}
          >
            配置
          </Button>
        ) : null}
      </div>
    </article>
  );
}

export function VoiceModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const sttQuery = useModelServices("voice_stt");
  const ttsQuery = useModelServices("voice_tts");
  const save = useSaveModelFamilySettings();
  const [drawer, setDrawer] = useState<DrawerState>({
    open: false, creating: false, family: "voice_stt", service: null,
  });
  const sttItems = sttQuery.data?.items ?? [];
  const ttsItems = ttsQuery.data?.items ?? [];
  const sttSettings = sttQuery.data?.settings;
  const ttsSettings = ttsQuery.data?.settings;
  const sttCurrent = sttSettings?.defaultServiceId
    ?? sttItems.find((item) => item.providerKey === "browser" && item.enabled)?.serviceId
    ?? null;
  const ttsCurrent = ttsSettings?.defaultServiceId
    ?? ttsItems.find((item) => item.providerKey === "browser" && item.enabled)?.serviceId
    ?? null;

  const loading = familyLoadingError(sttQuery, "语音服务")
    ?? familyLoadingError(ttsQuery, "语音服务");
  if (loading) return loading;

  function setCurrent(family: "voice_stt" | "voice_tts", service: ModelServiceRow) {
    save.mutate(
      { family, defaultServiceId: service.serviceId },
      {
        onSuccess: () => onNotice(`已切换到「${service.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function openConfig(family: "voice_stt" | "voice_tts", service: ModelServiceRow) {
    setDrawer({ open: true, creating: false, family, service });
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.serviceSection} data-testid="voice-stt-section">
        <div className={styles.voiceSectionHead}>
          <h2>语音输入 (STT)</h2>
        </div>
        <div className={styles.voiceGrid}>
          {sttItems.map((service) => (
            <VoiceServiceCard
              key={service.serviceId}
              service={service}
              family="voice_stt"
              current={sttCurrent === service.serviceId}
              onNotice={onNotice}
              onError={onError}
              onConfigure={(target) => openConfig("voice_stt", target)}
              onSetCurrent={(target) => setCurrent("voice_stt", target)}
            />
          ))}
        </div>
      </section>
      <section className={styles.serviceSection} data-testid="voice-tts-section">
        <div className={styles.voiceSectionHead}>
          <h2>语音朗读 (TTS)</h2>
        </div>
        <div className={styles.voiceGrid}>
          {ttsItems.map((service) => (
            <VoiceServiceCard
              key={service.serviceId}
              service={service}
              family="voice_tts"
              current={ttsCurrent === service.serviceId}
              onNotice={onNotice}
              onError={onError}
              onConfigure={(target) => openConfig("voice_tts", target)}
              onSetCurrent={(target) => setCurrent("voice_tts", target)}
            />
          ))}
        </div>
      </section>
      <ModelServiceDrawer
        state={drawer}
        onClose={() => setDrawer((current) => ({ ...current, open: false }))}
        onNotice={onNotice}
        onError={onError}
      />
    </div>
  );
}

const LAYA_DECISION_MODELS = [
  { value: "auto", label: "自动选择" },
  { value: "multilingual", label: "multilingual · 中文等多语言" },
  { value: "english", label: "english · 英文" },
  { value: "typed-decisions", label: "typed-decisions · 分类与打分" },
];

function DecisionServiceDrawer({
  state,
  onClose,
  onNotice,
  onError,
}: {
  state: DrawerState;
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const update = useUpdateModelService();
  const testService = useTestModelService();
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [modelName, setModelName] = useState("");
  const [showKey, setShowKey] = useState(false);
  const service = state.service;
  const providerKey = service?.providerKey ?? "";
  const isLaya = providerKey === "laya" || service?.kind === "local";
  const isCustom = providerKey === "custom" || Boolean(service?.isCustom);

  useEffect(() => {
    if (!state.open) return;
    const current = state.service;
    const cfg = current?.config ?? {};
    setBaseUrl(current?.baseUrl ?? "");
    setApiKey("");
    setModelName(
      configString(cfg, "model")
      || current?.models[0]
      || (current?.providerKey === "laya" ? "auto" : ""),
    );
    setShowKey(false);
    if (current?.hasKey) {
      let active = true;
      modelServices.revealKey(current.serviceId)
        .then((result) => {
          if (active) setApiKey(result.apiKey ?? "");
        })
        .catch(() => undefined);
      return () => { active = false; };
    }
    return undefined;
  }, [state.open, state.service]);

  if (!service) return null;
  const infoText = providerKey === "jev"
    ? "Typesafe 的决策模型。不写回答，只判断每一项是否适用，并给出 0 到 1 的概率。"
    : providerKey === "microsoft"
      ? "微软从 Qwen 微调的小决策模型。判断方式和 Jev 一样，只返回概率，不生成正文。"
      : isLaya
        ? "开源决策模型，当前由服务端内置的本地评分适配器提供，不需要外部安装。"
        : "用于接入使用同一决策接口的其他模型或服务。";
  const keyUrl = baseUrl.toLowerCase().includes("openrouter")
    ? "https://openrouter.ai/keys"
    : null;

  async function toggleKeyVisibility() {
    if (showKey) {
      setShowKey(false);
      return;
    }
    if (!apiKey && service?.hasKey) {
      try {
        const result = await modelServices.revealKey(service.serviceId);
        setApiKey(result.apiKey ?? "");
      } catch (error) {
        onError(messageOf(error));
        return;
      }
    }
    setShowKey(true);
  }

  function saveDecisionService() {
    if (!isLaya && !baseUrl.trim()) {
      onError("请填写服务地址");
      return;
    }
    if (!isLaya && !isCustom && !modelName.trim()) {
      onError("请填写模型");
      return;
    }
    update.mutate(
      {
        serviceId: service!.serviceId,
        family: "decision",
        baseUrl: baseUrl.trim(),
        ...(apiKey.trim() ? { apiKey: apiKey.trim() } : {}),
        config: {
          ...(service!.config ?? {}),
          model: modelName.trim(),
          models: isLaya
            ? LAYA_DECISION_MODELS.map((item) => item.value)
            : (modelName.trim() ? [modelName.trim()] : []),
        },
      },
      {
        onSuccess: () => {
          onNotice(`已保存「${service!.name}」`);
          onClose();
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testDecisionService() {
    testService.mutate(
      {
        serviceId: service!.serviceId,
        model: modelName.trim() || undefined,
        capability: "decision",
        input: "ping",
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

  return (
    <Drawer
      open={state.open}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={`配置 ${service.name}`}
      width={520}
      footer={(
        <div className={styles.drawerFooter}>
          <Button variant="secondary" onClick={onClose}>取消</Button>
          <Button
            variant="outline"
            data-testid="decision-service-test"
            loading={testService.isPending}
            onClick={testDecisionService}
          >
            <TitleIcon path={icons.spark} />
            测试连接
          </Button>
          <Button
            data-testid="decision-service-save"
            loading={update.isPending}
            onClick={saveDecisionService}
          >
            保存
          </Button>
        </div>
      )}
    >
      <div className={styles.providerDrawerForm}>
        <div className={styles.voiceInfoBanner}>{infoText}</div>
        {isLaya ? (
          <div className={styles.decisionLayaPanel}>
            <div className={styles.decisionLayaHead}>
              <b>本机安装</b>
              <div className={styles.voiceBadges}>
                <span className={`${styles.badge} ${styles.badgeGreen}`}>服务已就绪</span>
                <span className={`${styles.badge} ${styles.badgeNeutral}`}>内置</span>
              </div>
            </div>
            <p className={styles.hint}>
              当前版本由服务端内置本地评分适配器运行，无需安装外部进程。
            </p>
          </div>
        ) : null}
        <div className={styles.drawerDivider}><span>连接配置</span></div>
        <label className={styles.field}>
          <span>服务地址 {isCustom || !isLaya ? <em className={styles.requiredMark}>*</em> : null}</span>
          <input
            data-testid="decision-base-url"
            className={styles.mono}
            value={baseUrl}
            placeholder="https://openrouter.ai/api/alpha/decisions"
            onChange={(event) => setBaseUrl(event.target.value)}
          />
        </label>
        {isLaya ? (
          <div className={styles.field}>
            <span>模型 <em className={styles.requiredMark}>*</em></span>
            <div className={styles.decisionRadioList}>
              {LAYA_DECISION_MODELS.map((option) => (
                <label
                  key={option.value}
                  className={`${styles.decisionRadioOption} ${
                    modelName === option.value ? styles.decisionRadioOptionOn : ""
                  }`}
                >
                  <input
                    type="radio"
                    name="laya-decision-model"
                    checked={modelName === option.value}
                    onChange={() => setModelName(option.value)}
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
            <p className={styles.hint}>
              自动选择会按文本语言挑选检查点，也可以固定用其中一项。
            </p>
          </div>
        ) : (
          <label className={styles.field}>
            <span>
              模型 {isCustom ? null : <em className={styles.requiredMark}>*</em>}
            </span>
            <input
              data-testid="decision-model"
              className={styles.mono}
              value={modelName}
              placeholder={providerKey === "microsoft"
                ? "microsoft/microsoft-decision-1"
                : "typesafe/jev-1.13"}
              onChange={(event) => setModelName(event.target.value)}
            />
            <p className={styles.hint}>
              {isCustom
                ? "按该服务的文档填写。没有模型名就留空。"
                : "可以从列表里选，也可以直接填写。"}
            </p>
          </label>
        )}
        <div className={styles.field}>
          <span>
            API Key {isLaya ? null : <em className={styles.requiredMark}>*</em>}
          </span>
          <div className={styles.secretInput}>
            <input
              data-testid="decision-api-key"
              type={showKey ? "text" : "password"}
              value={apiKey}
              placeholder={service.hasKey ? "已保存；留空保持不变" : "sk-…"}
              onChange={(event) => setApiKey(event.target.value)}
            />
            <button
              type="button"
              className={styles.secretToggle}
              aria-label={showKey ? "隐藏 API Key" : "显示 API Key"}
              onClick={() => void toggleKeyVisibility()}
            >
              <TitleIcon path={showKey ? icons.eyeOff : icons.eye} />
            </button>
          </div>
          <p className={styles.hint}>
            {isLaya
              ? "本机服务默认不校验密钥，留空即可；如启动时设置了密钥再填写。"
              : "密钥只保存在服务端，留空表示稍后再填。"}
            {keyUrl ? (
              <>
                {" "}
                <a
                  className={styles.apiKeyLink}
                  href={keyUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  在 OpenRouter 创建密钥
                </a>
              </>
            ) : null}
          </p>
        </div>
      </div>
    </Drawer>
  );
}

function DecisionServiceCard({
  service,
  selected,
  onSelect,
  onConfigure,
  onNotice,
  onError,
}: {
  service: ModelServiceRow;
  selected: boolean;
  onSelect: (service: ModelServiceRow) => void;
  onConfigure: (service: ModelServiceRow) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const update = useUpdateModelService();
  const initial = service.name.trim().slice(0, 1).toUpperCase() || "D";
  const isLocal = service.builtin || service.kind === "local";
  const isCustom = service.providerKey === "custom" || service.isCustom;
  const badges: Array<{ label: string; tone: string }> = isLocal
    ? [
      { label: "本机部署", tone: styles.badgeNeutral },
      {
        label: !service.enabled
          ? "未启用"
          : service.configured ? "服务已就绪" : "未配置",
        tone: service.enabled && service.configured
          ? styles.badgeGreen
          : styles.badgeNeutral,
      },
    ]
    : isCustom
      ? [
        { label: "自定义服务", tone: styles.badgeNeutral },
        ...(service.configured && !service.enabled
          ? [{ label: "未启用", tone: styles.badgeNeutral }]
          : []),
      ]
      : [
        { label: "云端服务", tone: styles.badgeNeutral },
        ...(!service.configured
          ? [{ label: "未配置", tone: styles.badgeNeutral }]
          : service.enabled
            ? []
            : [{ label: "未启用", tone: styles.badgeNeutral }]),
      ];

  function toggleEnabled(next: boolean) {
    update.mutate(
      {
        serviceId: service.serviceId,
        family: "decision",
        enabled: next,
      },
      {
        onSuccess: () =>
          onNotice(`${next ? "已启用" : "已停用"}「${service.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }
  return (
    <article
      className={`${styles.decisionCard} ${
        selected ? styles.decisionCardSelected : ""
      }`}
      data-testid="model-service-card"
      data-service-key={service.providerKey}
      onClick={() => onSelect(service)}
    >
      <div className={styles.voiceCardHead}>
        <span className={`${styles.providerLogo} ${styles.icon0}`}>{initial}</span>
        <div className={styles.voiceCardTitle}>
          <b title={service.name}>{service.name}</b>
        </div>
        <div className={styles.voiceBadges}>
          {badges.map((badge) => (
            <span
              key={badge.label}
              className={`${styles.badge} ${badge.tone}`}
            >
              {badge.label}
            </span>
          ))}
        </div>
      </div>
      <p className={styles.decisionCardDesc}>
        {service.description || "决策模型服务。"}
      </p>
      <div className={styles.decisionCardFoot}>
        {service.configured ? (
          <span
            className={styles.serviceToggle}
            onClick={(event) => event.stopPropagation()}
          >
            <Switch
              checked={service.enabled}
              label={`启用 ${service.name}`}
              testId={`model-service-toggle-${service.providerKey}`}
              onChange={toggleEnabled}
            />
          </span>
        ) : null}
        <Button
          size="sm"
          variant={service.configured ? "outline" : "primary"}
          data-testid={`model-service-configure-${service.providerKey}`}
          onClick={(event) => {
            event.stopPropagation();
            onConfigure(service);
          }}
        >
          <TitleIcon path={icons.sliders} />
          配置
        </Button>
      </div>
    </article>
  );
}

export function DecisionModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const query = useModelServices("decision");
  const save = useSaveModelFamilySettings();
  const [drawer, setDrawer] = useState<DrawerState>({
    open: false, creating: false, family: "decision", service: null,
  });
  const [enabled, setEnabled] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [filterSkills, setFilterSkills] = useState(true);
  const [filterTools, setFilterTools] = useState(false);
  const [filterMembers, setFilterMembers] = useState(true);
  const [threshold, setThreshold] = useState(0.5);
  const [toolThreshold, setToolThreshold] = useState(8);
  const [advancedOpen, setAdvancedOpen] = useState(true);
  const items = query.data?.items ?? [];
  const settings = query.data?.settings;

  useEffect(() => {
    if (!settings) return;
    setEnabled(settings.enabled);
    setSelectedId(settings.defaultServiceId);
    setFilterSkills(configBool(settings.config, "filterSkills", true));
    setFilterTools(configBool(settings.config, "filterTools", false));
    setFilterMembers(configBool(settings.config, "filterMembers", true));
    setThreshold(configNumber(settings.config, "threshold", 0.5));
    setToolThreshold(configNumber(settings.config, "toolThreshold", 8));
  }, [settings]);

  const loading = familyLoadingError(query, "决策模型服务");
  if (loading) return loading;
  const selectedService = items.find((item) => item.serviceId === selectedId);
  const decisionReady = Boolean(
    selectedService?.configured && selectedService?.enabled,
  );

  function saveDecision() {
    if (enabled && !decisionReady) {
      onError("已开启决策模型，但尚未选择并配置可用的默认决策服务，请先完成服务配置后再保存。");
      return;
    }
    save.mutate(
      {
        family: "decision",
        enabled,
        defaultServiceId: selectedId,
        config: {
          filterSkills,
          filterTools,
          filterMembers,
          threshold,
          toolThreshold,
        },
      },
      {
        onSuccess: () => onNotice(
          enabled ? "已保存决策模型设置" : "已保存决策模型设置（当前关闭）",
        ),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage} data-testid="decision-settings">
      <p className={styles.decisionIntro}>
        聊天模型开口前，先用一个小模型缩小这一轮的技能、工具和团队成员。默认关闭，关闭时和现在一样。
      </p>
      <div className={styles.decisionSwitchRow}>
        <span>启用决策模型</span>
        <Switch
          checked={enabled}
          label="启用决策模型"
          testId="decision-enabled"
          onChange={setEnabled}
        />
      </div>

      {enabled && !decisionReady ? (
        <div className={`${styles.alert} ${styles.alertWarn}`}>
          已开启决策模型，但尚未选择并配置可用的默认服务；请先完成服务配置后再保存。
        </div>
      ) : null}
      {enabled ? (
      <>
      <section className={styles.serviceSection}>
        <div className={styles.voiceSectionHead}>
          <h2>选择默认服务</h2>
        </div>
        <div className={styles.decisionGrid}>
          {items.map((service) => (
            <DecisionServiceCard
              key={service.serviceId}
              service={service}
              selected={selectedId === service.serviceId}
              onNotice={onNotice}
              onError={onError}
              onSelect={(target) => setSelectedId(target.serviceId)}
              onConfigure={(target) => setDrawer({
                open: true, creating: false, family: "decision", service: target,
              })}
            />
          ))}
        </div>
      </section>

      <section className={styles.serviceSection}>
        <div className={styles.voiceSectionHead}>
          <h2>决策用在哪</h2>
        </div>
        <div className={styles.decisionUseGrid}>
          <label className={`${styles.decisionUseOption} ${
            filterSkills ? styles.decisionUseOptionOn : ""
          }`}>
            <span className={styles.decisionUseHead}>
              <input
                type="checkbox"
                data-testid="decision-filter-skills"
                checked={filterSkills}
                onChange={(event) => setFilterSkills(event.target.checked)}
              />
              <b>筛选技能</b>
            </span>
            <small>只把相关技能交给聊天模型。</small>
          </label>
          <label className={`${styles.decisionUseOption} ${
            filterTools ? styles.decisionUseOptionOn : ""
          }`}>
            <span className={styles.decisionUseHead}>
              <input
                type="checkbox"
                data-testid="decision-filter-tools"
                checked={filterTools}
                onChange={(event) => setFilterTools(event.target.checked)}
              />
              <b>筛选工具</b>
            </span>
            <small>
              去掉本轮用不上的插件/MCP 工具；投递、浏览器、截屏等内置能力仍会保留。
            </small>
          </label>
          <label className={`${styles.decisionUseOption} ${
            filterMembers ? styles.decisionUseOptionOn : ""
          }`}>
            <span className={styles.decisionUseHead}>
              <input
                type="checkbox"
                data-testid="decision-filter-members"
                checked={filterMembers}
                onChange={(event) => setFilterMembers(event.target.checked)}
              />
              <b>筛选团队成员</b>
            </span>
            <small>只把相关成员放进这一轮的派工名单。</small>
          </label>
        </div>
      </section>

      <section className={styles.decisionAdvanced}>
        <button
          type="button"
          className={styles.collapseLink}
          onClick={() => setAdvancedOpen((open) => !open)}
        >
          <span aria-hidden="true">{advancedOpen ? "⌄" : "›"}</span>
          入选分数和工具数量
        </button>
        {advancedOpen ? (
          <div className={styles.decisionAdvancedBody}>
            <div className={styles.decisionSliderBlock}>
              <span className={styles.decisionFieldLabel}>入选分数</span>
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={threshold}
                data-testid="decision-threshold"
                onChange={(event) => setThreshold(Number(event.target.value))}
              />
              <div className={styles.decisionSliderLabels}>
                <span>宽松</span>
                <span>标准</span>
                <span>严格</span>
              </div>
              <p className={styles.hint}>
                每一项会得到 0 到 1 的分。达到这条线才留下，向右更难入选。差一点到线的也会留下。
              </p>
            </div>
            <label className={styles.decisionNumberField}>
              <span>工具数量超过多少才筛选</span>
              <input
                type="number"
                min={0}
                max={999}
                value={toolThreshold}
                data-testid="decision-tool-threshold"
                onChange={(event) => setToolThreshold(
                  Math.max(0, Number(event.target.value) || 0),
                )}
              />
              <p className={styles.hint}>工具不多时保持现在的完整列表。</p>
            </label>
          </div>
        ) : null}
      </section>

      <p className={styles.hint}>
        分数不够、或服务没有返回结果时，这一轮仍使用原来的技能、工具和成员名单。
      </p>
      </>
      ) : null}
      <div className={styles.decisionSaveRow}>
        <Button
          size="sm"
          data-testid="decision-save"
          loading={save.isPending}
          onClick={saveDecision}
        >
          保存
        </Button>
      </div>

      <DecisionServiceDrawer
        state={drawer}
        onClose={() => setDrawer((current) => ({ ...current, open: false }))}
        onNotice={onNotice}
        onError={onError}
      />
    </div>
  );
}

export function SearchModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const query = useModelServices("search");
  const save = useSaveModelFamilySettings();
  const [drawer, setDrawer] = useState<DrawerState>({
    open: false, creating: false, family: "search", service: null,
  });
  const items = query.data?.items ?? [];
  const settings = query.data?.settings;
  const current = items.find(
    (item) =>
      item.serviceId === settings?.defaultServiceId
      && item.configured
      && item.enabled,
  );
  const currentLabel = current?.name ?? "内置搜索";

  const loading = familyLoadingError(query, "搜索服务");
  if (loading) return loading;

  function setCurrent(service: ModelServiceRow) {
    save.mutate(
      { family: "search", defaultServiceId: service.serviceId },
      {
        onSuccess: () => onNotice(`当前搜索源已切换为「${service.name}」`),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.searchCurrent} data-testid="search-current">
        <span className={styles.searchCurrentIcon}><TitleIcon path={icons.search} /></span>
        <div>
          <b>当前搜索源：{currentLabel}</b>
          <p>
            {current
              ? "聊天中会优先使用当前第三方搜索服务。"
              : "未配置第三方搜索服务时，仍可使用内置搜索；配置后可设为当前。"}
          </p>
        </div>
      </section>
      <section className={styles.serviceSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>搜索服务</h2>
            <p>管理网络搜索提供商的凭证与模型；已配置 0 个时使用内置搜索。</p>
          </div>
        </div>
        <div className={styles.providerGrid}>
          {items.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              current={settings?.defaultServiceId === service.serviceId}
              canSetCurrent
              onNotice={onNotice}
              onError={onError}
              onConfigure={(target) => setDrawer({
                open: true, creating: false, family: "search", service: target,
              })}
              onSetCurrent={setCurrent}
            />
          ))}
        </div>
        {items.length === 0 ? (
          <Empty title="暂无搜索服务" hint="稍后再试或检查模型服务配置。" />
        ) : null}
      </section>
      <ModelServiceDrawer
        state={drawer}
        onClose={() => setDrawer((current) => ({ ...current, open: false }))}
        onNotice={onNotice}
        onError={onError}
      />
    </div>
  );
}
