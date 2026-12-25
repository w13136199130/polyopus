/** Admin → 模型配置 · 对话模型：可用模型池 + 供应商卡片 + 右侧配置抽屉。 */

import { useEffect, useState } from "react";
import type {
  ProviderModelRow,
  ProviderRow,
} from "@/lib/api/wire";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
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
import {
  PROVIDER_PRESETS,
  apiKeyConsoleUrl,
  emptyModelForm,
  formOf,
  messageOf,
  modelCapsPayload,
  modelFormOf,
  presetProviderOf,
  type FormState,
  type ModelFormState,
  type PoolGroup,
  type PoolModel,
  type ProviderPreset,
} from "./AdminChatModelsHelpers";
import { AdminChatModelsPoolSection } from "./AdminChatModelsPoolSection";
import {
  AdminChatModelsEnvNotice,
  AdminChatModelsProviderSections,
} from "./AdminChatModelsProviderSections";
import {
  AdminChatModelsDialogs,
  AdminChatModelsModelConfigDrawer,
  AdminChatModelsProviderDrawer,
  type ModelEditingState,
} from "./AdminChatModelsDrawers";

export function AdminChatModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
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
  const [modelEditing, setModelEditing] = useState<ModelEditingState | null>(null);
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
        provider: ct("环境变量"),
        providerId: "env",
        kind: "openai_compat",
        configured: true,
        env: true,
        models: [{
          modelId: "env",
          name: env.modelName ?? ct("环境默认模型"),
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
      onError(ct("名称与 Base URL 不能为空"));
      return;
    }
    const models = form.models
      .map((item) => item.trim())
      .filter(Boolean);
    const disabledModels = Array.from(disabledDraftModels)
      .filter((name) => models.includes(name));
    const defaultModel = form.defaultModel.trim() || null;
    if (defaultModel && !models.includes(defaultModel)) {
      onError(ct("默认模型必须在模型列表中"));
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
            onNotice(ct("已保存供应商「{name}」", { name: form.name.trim() }));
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
            onNotice(ct("已创建供应商「{name}」", { name: form.name.trim() }));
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
          ? onNotice(ct("{name} 连接正常 · {detail}", {
            name: row.name,
            detail: result.detail,
          }))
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
          onNotice(next
            ? ct("已激活供应商「{name}」", { name: row.name })
            : ct("已停用供应商「{name}」", { name: row.name })),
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
      onError(ct("上下文窗口留空，或填写不小于 256 的整数"));
      return;
    }
    if (!Number.isFinite(modelForm.max_output_tokens)
      || (modelForm.max_output_tokens !== 0 && modelForm.max_output_tokens < 1)) {
      onError(ct("最大输出 Token 留空，或填写大于 0 的整数"));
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
          onNotice(ct("已保存模型「{name}」", { name: modelEditing.model.name }));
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
            ? onNotice(ct("模型「{name}」测试正常 · {detail}", {
              name: model.name,
              detail: result.detail,
            }))
            : onError(ct("模型「{name}」测试失败：{detail}", {
              name: model.name,
              detail: result.detail,
            })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testProviderForm(modelName?: string) {
    if (!form.baseUrl.trim()) {
      onError(ct("请填写 Base URL"));
      return;
    }
    const target = (modelName || form.defaultModel || form.models[0] || "").trim();
    if (!target) {
      onError(ct("请先添加模型或选择默认模型"));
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
            ? onNotice(ct("连接正常 · {detail}", { detail: result.detail }))
            : onError(ct("连接失败：{detail}", { detail: result.detail })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function fetchRemoteModels() {
    if (!form.baseUrl.trim()) {
      onError(ct("请填写 Base URL"));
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
            onError(ct("获取模型列表失败：{detail}", { detail: result.detail }));
            return;
          }
          if (result.items.length === 0) {
            onError(ct("未获取到模型"));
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
          onNotice(additions.length > 0
            ? ct("获取到 {n} 个模型（新模型默认关闭，保存后可按需激活）", {
              n: result.items.length,
            })
            : ct("获取到 {n} 个模型", { n: result.items.length }));
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function addModelToForm() {
    const value = newModelName.trim();
    if (!value) {
      onError(ct("请输入模型 ID"));
      return;
    }
    if (form.models.includes(value)) {
      onError(ct("模型已在列表中"));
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
    onNotice(ct("已从列表移除模型「{name}」，保存供应商后生效", { name }));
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
          onNotice(next
            ? ct("已激活模型「{name}」", { name: row.name })
            : ct("已停用模型「{name}」", { name: row.name })),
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
          onNotice(next
            ? ct("已激活模型「{name}」", { name: model.name })
            : ct("已停用模型「{name}」", { name: model.name })),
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
        onSuccess: () => onNotice(ct("已设为默认模型「{name}」", { name: model.name })),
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
          onNotice(enabled
            ? ct("已激活「{name}」的全部模型", { name: providerName })
            : ct("已停用「{name}」的全部模型", { name: providerName })),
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
      onError(ct("上下文窗口留空，或填写不小于 256 的整数"));
      return;
    }
    if (!Number.isFinite(inlineModelForm.max_output_tokens)
      || (inlineModelForm.max_output_tokens !== 0
        && inlineModelForm.max_output_tokens < 1)) {
      onError(ct("最大输出 Token 留空，或填写大于 0 的整数"));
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
          onNotice(ct("已保存模型「{name}」", { name: row.name }));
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
          onNotice(ct("已撤销供应商「{name}」的授权", { name: currentEditing.name }));
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function confirmDeleteProvider() {
    if (!deleting) return;
    remove.mutate(deleting.providerId, {
      onSuccess: () => {
        onNotice(ct("已删除供应商「{name}」", { name: deleting.name }));
        setDeleting(null);
        setEditing(null);
      },
      onError: (error) => onError(messageOf(error)),
    });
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
      <AdminChatModelsPoolSection
        pool={pool}
        poolCount={poolCount}
        defaultModelId={defaultModelId}
        probingModel={probingModel}
        updateModelPending={updateModel.isPending}
        onSetProviderModelsEnabled={setProviderModelsEnabled}
        onSetDefaultModel={setPoolDefaultModel}
        onToggleModel={togglePoolModel}
        onProbeModel={probePoolModel}
        onOpenModelConfig={openModelConfig}
      />

      <AdminChatModelsEnvNotice
        env={env}
        dbActive={dbActive}
        envFallbackActive={envFallbackActive}
      />

      <AdminChatModelsProviderSections
        env={env}
        envFallbackActive={envFallbackActive}
        presetEntries={presetEntries}
        probePending={probe.isPending}
        customProviders={customProviders}
        filtered={filtered}
        search={search}
        onSearchChange={setSearch}
        isLoading={query.isLoading}
        isError={query.isError}
        onRetry={() => void query.refetch()}
        onProbeRow={probeRow}
        onOpenEdit={openEdit}
        onSetDeleting={setDeleting}
        onToggleProvider={toggleProvider}
        onOpenPreset={openPreset}
        onOpenCreate={openCreate}
      />

      <AdminChatModelsModelConfigDrawer
        modelEditing={modelEditing}
        modelForm={modelForm}
        onModelFormChange={setModelForm}
        probingModel={probingModel}
        updateModelPending={updateModel.isPending}
        onClose={() => setModelEditing(null)}
        onProbeModel={probePoolModel}
        onSave={saveModel}
      />

      <AdminChatModelsProviderDrawer
        open={creating || editing !== null}
        editing={editing}
        presetName={presetName}
        currentEditing={currentEditing}
        form={form}
        onFormChange={setForm}
        showKey={showKey}
        onToggleKeyVisibility={() => void toggleProviderKeyVisibility()}
        revealKeyPending={revealKey.isPending}
        apiKeyUrl={apiKeyUrl}
        onClose={closeDrawer}
        onSave={save}
        savePending={create.isPending || update.isPending}
        onRevokeRequest={() => setRevoking(true)}
        probeConfigPending={probeConfig.isPending}
        onTestProviderForm={testProviderForm}
        fetchModelsPending={fetchModels.isPending}
        onFetchRemoteModels={fetchRemoteModels}
        modelSearch={modelSearch}
        onModelSearchChange={setModelSearch}
        updateModelsPending={updateModels.isPending}
        onSetDrawerModelsEnabled={setDrawerModelsEnabled}
        formModels={form.models}
        visibleDrawerModels={visibleDrawerModels}
        inlineModelName={inlineModelName}
        inlineModelForm={inlineModelForm}
        onInlineModelFormChange={setInlineModelForm}
        updateModelPending={updateModel.isPending}
        disabledDraftModels={disabledDraftModels}
        onToggleDrawerModel={toggleDrawerModel}
        onOpenInlineModel={openInlineModel}
        onCloseInlineModel={() => setInlineModelName(null)}
        onSaveInlineModel={saveInlineModel}
        onRemoveModelFromForm={removeModelFromForm}
        addingModel={addingModel}
        newModelName={newModelName}
        onNewModelNameChange={setNewModelName}
        onOpenAddModel={() => setAddingModel(true)}
        onCancelAddModel={() => {
          setAddingModel(false);
          setNewModelName("");
        }}
        onAddModelToForm={addModelToForm}
      />

      <AdminChatModelsDialogs
        revoking={revoking}
        onRevokingChange={setRevoking}
        updatePending={update.isPending}
        onRevokeConfirm={revokeProviderAuthorization}
        currentEditingName={currentEditing?.name}
        deleting={deleting}
        onDeletingChange={setDeleting}
        removePending={remove.isPending}
        onDeleteConfirm={confirmDeleteProvider}
      />
    </div>
  );
}
