/** Admin → 模型服务配置抽屉（共享）。 */

import { useEffect, useState } from "react";
import { Drawer } from "@/components/ui";
import {
  useCreateModelService,
  useDeleteModelService,
  useFetchModelServiceModels,
  useRevealModelServiceKey,
  useTestModelService,
  useUpdateModelService,
} from "@/features/admin/api";
import { modelServices } from "@/lib/api/endpoints";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import styles from "./AdminConfig.module.css";
import {
  apiKeyConsoleUrl,
  messageOf,
  type DrawerState,
  type ModelSettingDraft,
} from "./AdminModelFamilyPanels";
import {
  buildModelServiceConfig,
  cleanModelSettings,
  modelServiceFormValues,
  parseModelNames,
} from "./modelServiceDrawerHelpers";
import {
  ConfirmDeleteDialog,
  EmbeddingCompatSection,
  EmbeddingModelManager,
  GenerationSection,
  ManualModelListFields,
  ModelServiceDrawerFooter,
  ModelServiceKeyField,
  ModelServiceSeedFields,
  SearchFields,
  VoiceExtraFields,
  VoiceIdentityFields,
} from "./ModelServiceDrawerParts";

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
  const ct = useAdminModelsT();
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
  const modelNames = parseModelNames(models);
  const settingOf = (modelName: string): ModelSettingDraft => (
    modelSettings[modelName] ?? { displayName: "", enabled: true }
  );

  useEffect(() => {
    if (!state.open) return;
    const current = state.service;
    const values = modelServiceFormValues(current);
    setName(values.name);
    setBaseUrl(values.baseUrl);
    setApiKey("");
    setModels(values.models);
    setNote(values.note);
    setDefaultModel(values.defaultModel);
    setModelSettings(values.modelSettings);
    setModelSearch("");
    setEditingModel(null);
    setEditingDisplayName("");
    setNewModelName("");
    setImageEnabled(values.imageEnabled);
    setVideoEnabled(values.videoEnabled);
    setImageModel(values.imageModel);
    setVideoModel(values.videoModel);
    setGenerationModels(values.generationModels);
    setSecretId(values.secretId);
    setAppId(values.appId);
    setRealtimeAsr(values.realtimeAsr);
    setVoiceName(values.voiceName);
    setGoogleCx(values.googleCx);
    setSearchPath(values.searchPath);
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

  async function save() {
    if (!name.trim()) {
      onError(ct("名称不能为空"));
      return;
    }
    const cleanModels = isGeneration
      ? Array.from(new Set(
        [imageModel.trim(), videoModel.trim()].filter(Boolean),
      ))
      : modelNames;
    const cleanSettings = cleanModelSettings(cleanModels, modelSettings);
    const baseConfig = buildModelServiceConfig({
      service,
      family: state.family,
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
    });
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
        onNotice(ct("已创建服务「{name}」", { name: name.trim() }));
      } else if (service) {
        await update.mutateAsync({
          serviceId: service.serviceId,
          family: state.family,
          name: name.trim(),
          baseUrl: baseUrl.trim(),
          ...(apiKey.trim() ? { apiKey: apiKey.trim() } : {}),
          config: baseConfig,
        });
        onNotice(ct("已保存「{name}」", { name: name.trim() }));
      }
      onClose();
    } catch (error) {
      onError(messageOf(error));
    }
  }

  function fetchRemoteModels() {
    if (!baseUrl.trim()) {
      onError(ct("请填写 Base URL"));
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
            onError(ct("获取模型列表失败：{detail}", { detail: result.detail }));
            return;
          }
          if (result.items.length === 0) {
            onError(ct("未获取到模型"));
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
          onNotice(ct("获取到 {n} 个模型（新模型默认关闭）", { n: result.items.length }));
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function probeVoiceService() {
    if (!service || state.creating) {
      onError(ct("请先保存服务后再探测"));
      return;
    }
    testService.mutate(
      { serviceId: service.serviceId, capability: state.family },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(ct("探测通过 · {detail}", { detail: result.detail }))
            : onError(ct("探测失败：{detail}", { detail: result.detail })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function verifyGenerationCredentials() {
    if (!baseUrl.trim()) {
      onError(ct("请填写 API 地址"));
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
            onError(ct("凭证验证失败：{detail}", { detail: result.detail }));
            return;
          }
          if (result.items.length > 0) {
            setGenerationModels((prev) =>
              Array.from(new Set([...prev, ...result.items])));
          }
          onNotice(ct("凭证验证通过 · {detail}", { detail: result.detail }));
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function fetchGenerationModels() {
    if (!baseUrl.trim()) {
      onError(ct("请填写 API 地址"));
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
            onError(ct("获取模型列表失败：{detail}", { detail: result.detail }));
            return;
          }
          if (result.items.length === 0) {
            onError(ct("未获取到模型"));
            return;
          }
          setGenerationModels((prev) =>
            Array.from(new Set([...prev, ...result.items])));
          onNotice(ct("获取到 {n} 个模型", { n: result.items.length }));
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testGeneration(capability: "image" | "video") {
    if (!service || state.creating) {
      onError(ct("请先保存服务商后再测试"));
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
          ? ct("一只橘猫坐在窗台上")
          : ct("一只小猫在草地上奔跑"),
      },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(capability === "image"
              ? ct("图片模型测试通过 · {detail}", { detail: result.detail })
              : ct("视频模型测试通过 · {detail}", { detail: result.detail }))
            : onError(ct("测试失败：{detail}", { detail: result.detail })),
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
      onError(ct("请先保存服务后再测试连接"));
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
            ? onNotice(ct("连接正常 · {detail}", { detail: result.detail }))
            : onError(ct("连接失败：{detail}", { detail: result.detail })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function addModel() {
    const value = newModelName.trim();
    if (!value) {
      onError(ct("请输入模型 ID"));
      return;
    }
    if (modelNames.includes(value)) {
      onError(ct("模型已在列表中"));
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
    onNotice(ct("已从列表移除「{name}」，保存服务后生效", { name: modelName }));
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
        onNotice(ct("已保存模型「{name}」", {
          name: editingDisplayName.trim() || editingModel,
        }));
        setEditingModel(null);
      } catch (error) {
        onError(messageOf(error));
      }
    } else {
      onNotice(ct("已更新模型信息，保存服务后生效"));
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
        onSuccess: () => onNotice(ct("已撤销「{name}」的授权", { name: service.name })),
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
          ? ct("已删除服务「{name}」", { name: service.name })
          : ct("已清除「{name}」配置", { name: service.name }),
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
        title={state.creating
          ? ct("添加自定义服务")
          : ct("配置 {name}", { name: service?.name ?? "" })}
        description={state.creating
          ? ct("接入 OpenAI 兼容模型服务；保存后可在下方卡片中管理。")
          : ct("API Key 只写不读；留空表示保持已保存的值。")}
        width={600}
        footer={(
          <ModelServiceDrawerFooter
            state={state}
            service={service}
            isVoice={isVoice}
            canDelete={canDelete}
            busy={busy}
            testPending={testService.isPending}
            onClose={onClose}
            onRevoke={revokeAuthorization}
            onProbe={probeVoiceService}
            onSave={() => void save()}
            onRequestDelete={() => setConfirmDelete(true)}
          />
        )}
      >
        <div className={styles.providerDrawerForm}>
          <ModelServiceSeedFields
            state={state}
            service={service}
            isVoice={isVoice}
            isGeneration={isGeneration}
            isEmbedding={isEmbedding}
            name={name}
            onNameChange={setName}
            baseUrl={baseUrl}
            onBaseUrlChange={setBaseUrl}
          />
          {isVoice ? (
            <VoiceIdentityFields
              providerKey={providerKey}
              secretId={secretId}
              onSecretIdChange={setSecretId}
              baseUrl={baseUrl}
              onBaseUrlChange={setBaseUrl}
            />
          ) : null}
          <ModelServiceKeyField
            isVoice={isVoice}
            providerKey={providerKey}
            hasKey={Boolean(service?.hasKey)}
            apiKey={apiKey}
            onApiKeyChange={setApiKey}
            showKey={showKey}
            revealPending={revealKey.isPending}
            onToggleVisibility={() => void toggleKeyVisibility()}
            keyUrl={keyUrl}
          />
          {isSearch ? (
            <SearchFields
              providerKey={providerKey}
              googleCx={googleCx}
              onGoogleCxChange={setGoogleCx}
              searchPath={searchPath}
              onSearchPathChange={setSearchPath}
            />
          ) : null}
          {isVoice ? (
            <VoiceExtraFields
              providerKey={providerKey}
              isVoiceTts={isVoiceTts}
              realtimeAsr={realtimeAsr}
              onRealtimeAsrChange={setRealtimeAsr}
              appId={appId}
              onAppIdChange={setAppId}
              baseUrl={baseUrl}
              onBaseUrlChange={setBaseUrl}
              voiceName={voiceName}
              onVoiceNameChange={setVoiceName}
            />
          ) : null}
          {isEmbedding ? (
            <label className={styles.field}>
              <span>{ct("默认模型")}</span>
              <select
                data-testid="model-service-default-model"
                value={defaultModel}
                onChange={(event) => setDefaultModel(event.target.value)}
              >
                <option value="">{ct("使用第一个已激活的模型")}</option>
                {modelNames
                  .filter((modelName) => settingOf(modelName).enabled)
                  .map((modelName) => (
                    <option key={modelName} value={modelName}>
                      {settingOf(modelName).displayName || modelName}
                    </option>
                  ))}
              </select>
              <p className={styles.hint}>{ct("测试连接时使用此模型；留空则使用第一个已激活的模型。")}</p>
            </label>
          ) : null}

          {isGeneration ? (
            <GenerationSection
              imageEnabled={imageEnabled}
              onImageEnabledChange={setImageEnabled}
              imageModel={imageModel}
              onImageModelChange={setImageModel}
              videoEnabled={videoEnabled}
              onVideoEnabledChange={setVideoEnabled}
              videoModel={videoModel}
              onVideoModelChange={setVideoModel}
              generationModels={generationModels}
              fetchPending={fetchModels.isPending}
              testPending={testService.isPending}
              onFetchModels={fetchGenerationModels}
              onVerify={verifyGenerationCredentials}
              onTestImage={() => testGeneration("image")}
              onTestVideo={() => testGeneration("video")}
            />
          ) : isEmbedding ? (
            <>
              <EmbeddingCompatSection
                testPending={testService.isPending}
                fetchPending={fetchModels.isPending}
                onTest={() => testEmbeddingModel()}
                onFetchModels={fetchRemoteModels}
              />
              <div className={styles.drawerDivider}><span>{ct("管理模型")}</span></div>
              <EmbeddingModelManager
                modelNames={modelNames}
                filteredModels={filteredModels}
                settingOf={settingOf}
                modelSearch={modelSearch}
                onModelSearchChange={setModelSearch}
                defaultModel={defaultModel}
                setDefaultModel={setDefaultModel}
                setModelSettings={setModelSettings}
                testPending={testService.isPending}
                updatePending={update.isPending}
                editingModel={editingModel}
                setEditingModel={setEditingModel}
                editingDisplayName={editingDisplayName}
                onEditingDisplayNameChange={setEditingDisplayName}
                newModelName={newModelName}
                onNewModelNameChange={setNewModelName}
                onAddModel={addModel}
                onRemoveModel={removeModel}
                onOpenModelEditor={openModelEditor}
                onTestModel={testEmbeddingModel}
                onSaveInlineModel={() => void saveInlineModel()}
              />
            </>
          ) : !isVoice && !isSearch ? (
            <ManualModelListFields
              fetchPending={fetchModels.isPending}
              onFetchModels={fetchRemoteModels}
              models={models}
              onModelsChange={setModels}
            />
          ) : null}

          {!isVoice ? (
          <label className={styles.field}>
            <span>{ct("备注（可选）")}</span>
            <textarea
              data-testid="model-service-note"
              rows={2}
              maxLength={300}
              value={note}
              placeholder={ct("自定义说明，仅在配置页展示")}
              onChange={(event) => setNote(event.target.value)}
            />
          </label>
          ) : null}
        </div>
      </Drawer>
      <ConfirmDeleteDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        service={service}
        pending={remove.isPending}
        onConfirm={() => void confirmRemove()}
      />
    </>
  );
}
