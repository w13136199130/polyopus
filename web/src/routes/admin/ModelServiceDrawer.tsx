/** Admin → 模型服务配置抽屉（共享）。 */

import { useEffect, useState } from "react";
import { Button, Dialog, Drawer, Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import {
  useCreateModelService,
  useDeleteModelService,
  useFetchModelServiceModels,
  useRevealModelServiceKey,
  useTestModelService,
  useUpdateModelService,
} from "@/features/admin/api";
import { modelServices } from "@/lib/api/endpoints";
import styles from "./AdminConfig.module.css";
import {
  GenerationModelCombo,
  TitleIcon,
  apiKeyConsoleUrl,
  kindLabel,
  messageOf,
  type DrawerState,
  type ModelSettingDraft,
} from "./AdminModelFamilyPanels";

export function ModelServiceDrawer({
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
