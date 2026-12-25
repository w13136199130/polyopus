/** Subcomponents for the admin model service drawer. */

import type { Dispatch, SetStateAction } from "react";
import { Button, Dialog, Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import type { ModelServiceRow } from "@/lib/api/wire";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import styles from "./AdminConfig.module.css";
import {
  GenerationModelCombo,
  TitleIcon,
  kindLabel,
  type DrawerState,
  type ModelSettingDraft,
} from "./AdminModelFamilyPanels";

export function ModelServiceDrawerFooter({
  state,
  service,
  isVoice,
  canDelete,
  busy,
  testPending,
  onClose,
  onRevoke,
  onProbe,
  onSave,
  onRequestDelete,
}: {
  state: DrawerState;
  service: ModelServiceRow | null;
  isVoice: boolean;
  canDelete: boolean;
  busy: boolean;
  testPending: boolean;
  onClose: () => void;
  onRevoke: () => void;
  onProbe: () => void;
  onSave: () => void;
  onRequestDelete: () => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      {!isVoice && service?.hasKey && !state.creating ? (
        <Button
          variant="outline"
          className={styles.revokeBtn}
          data-testid="model-service-revoke"
          onClick={onRevoke}
        >
          {ct("撤销授权")}
        </Button>
      ) : null}
      {!isVoice && canDelete ? (
        <Button
          variant="ghost"
          className={styles.danger}
          data-testid="model-service-delete"
          onClick={onRequestDelete}
        >
          {service?.isCustom ? ct("删除服务") : ct("清除配置")}
        </Button>
      ) : null}
      <span className={styles.spacer} />
      <Button variant="secondary" onClick={onClose}>{ct("取消")}</Button>
      {isVoice ? (
        <Button
          variant="outline"
          data-testid="model-service-probe"
          loading={testPending}
          onClick={onProbe}
        >
          <TitleIcon path={icons.spark} />
          {ct("探测")}
        </Button>
      ) : null}
      <Button
        data-testid="model-service-save"
        loading={busy}
        onClick={onSave}
      >
        {state.creating ? ct("创建") : ct("保存")}
      </Button>
    </>
  );
}

export function ModelServiceSeedFields({
  state,
  service,
  isVoice,
  isGeneration,
  isEmbedding,
  name,
  onNameChange,
  baseUrl,
  onBaseUrlChange,
}: {
  state: DrawerState;
  service: ModelServiceRow | null;
  isVoice: boolean;
  isGeneration: boolean;
  isEmbedding: boolean;
  name: string;
  onNameChange: (value: string) => void;
  baseUrl: string;
  onBaseUrlChange: (value: string) => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      {isVoice ? null : isGeneration ? (
        <div className={styles.modelFieldGrid}>
          <label className={styles.field}>
            <span>{ct("路由 ID")}</span>
            <input
              className={styles.mono}
              value={state.creating ? ct("保存后生成") : service?.providerKey ?? ""}
              readOnly
              disabled
            />
          </label>
          <label className={styles.field}>
            <span>{ct("显示名称")} <em className={styles.requiredMark}>*</em></span>
            <input
              data-testid="model-service-name"
              value={name}
              placeholder={ct("例如：Volcengine Ark")}
              onChange={(event) => onNameChange(event.target.value)}
            />
          </label>
        </div>
      ) : (
        <>
          <label className={styles.field}>
            <span>{ct("名称")} <em className={styles.requiredMark}>*</em></span>
            <input
              data-testid="model-service-name"
              value={name}
              placeholder={ct("例如：my-service")}
              onChange={(event) => onNameChange(event.target.value)}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("类型")}</span>
            <select
              value={state.creating ? "openai_compat" : service?.kind ?? "custom"}
              disabled
            >
              <option value={state.creating ? "openai_compat" : service?.kind ?? "custom"}>
                {kindLabel(state.creating ? "openai_compat" : service?.kind ?? "custom")}
              </option>
            </select>
            <p className={styles.hint}>{ct("当前版本统一使用 OpenAI 兼容协议。")}</p>
          </label>
        </>
      )}
      {isVoice ? null : (
      <label className={styles.field}>
        <span>{isGeneration ? ct("API 地址") : "Base URL"}</span>
        <input
          data-testid="model-service-base"
          className={styles.mono}
          value={baseUrl}
          placeholder={isGeneration
            ? "https://ark.cn-beijing.volces.com/api/v3"
            : "https://api.example.com/v1"}
          onChange={(event) => onBaseUrlChange(event.target.value)}
        />
        <p className={styles.hint}>
          {isGeneration
            ? ct("服务商 API 根地址，例如方舟 API 地址。")
            : isEmbedding
              ? ct("OpenAI 兼容 endpoint 的 base URL，留空则使用官方默认。")
              : ct("OpenAI 兼容 endpoint 的 base URL。")}
        </p>
      </label>
      )}
    </>
  );
}

export function VoiceIdentityFields({
  providerKey,
  secretId,
  onSecretIdChange,
  baseUrl,
  onBaseUrlChange,
}: {
  providerKey: string;
  secretId: string;
  onSecretIdChange: (value: string) => void;
  baseUrl: string;
  onBaseUrlChange: (value: string) => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      <div className={styles.voiceInfoBanner}>
        {providerKey === "tencent_cloud"
          ? ct("在腾讯云控制台创建 SecretId / SecretKey，语音识别与合成都享有免费试用额度。")
          : providerKey === "openai"
            ? ct("使用 OpenAI Whisper 识别、OpenAI TTS 朗读。")
            : ct("小米 MiMo 语音识别与合成。选择接入点并填写对应的 API Key。")}
      </div>
      {providerKey === "tencent_cloud" ? (
        <label className={styles.field}>
          <span>SecretId <em className={styles.requiredMark}>*</em></span>
          <input
            data-testid="voice-secret-id"
            value={secretId}
            placeholder="SecretId"
            onChange={(event) => onSecretIdChange(event.target.value)}
          />
        </label>
      ) : providerKey === "xiaomi_mimo" ? (
        <label className={styles.field}>
          <span>{ct("API 接入点")} <em className={styles.requiredMark}>*</em></span>
          <select
            data-testid="voice-api-endpoint"
            value={baseUrl}
            onChange={(event) => onBaseUrlChange(event.target.value)}
          >
            <option value="https://api.xiaomimimo.com/v1">
              {ct("按量付费 API (sk-...)")}
            </option>
            {baseUrl && baseUrl !== "https://api.xiaomimimo.com/v1" ? (
              <option value={baseUrl}>{baseUrl}</option>
            ) : null}
          </select>
        </label>
      ) : null}
    </>
  );
}

export function ModelServiceKeyField({
  isVoice,
  providerKey,
  hasKey,
  apiKey,
  onApiKeyChange,
  showKey,
  revealPending,
  onToggleVisibility,
  keyUrl,
}: {
  isVoice: boolean;
  providerKey: string;
  hasKey: boolean;
  apiKey: string;
  onApiKeyChange: (value: string) => void;
  showKey: boolean;
  revealPending: boolean;
  onToggleVisibility: () => void;
  keyUrl: string | null;
}) {
  const ct = useAdminModelsT();
  return (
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
          placeholder={hasKey ? ct("已保存；留空保持不变") : "sk-…"}
          onChange={(event) => onApiKeyChange(event.target.value)}
        />
        <button
          type="button"
          className={styles.secretToggle}
          aria-label={showKey ? ct("隐藏 API Key") : ct("显示 API Key")}
          disabled={revealPending}
          onClick={onToggleVisibility}
        >
          <TitleIcon path={showKey ? icons.eyeOff : icons.eye} />
        </button>
      </div>
      {!isVoice ? (
        <p className={styles.hint}>
          {hasKey
            ? ct("已配置 API Key，留空表示保持原值。")
            : ct("凭证加密保存且不会回显。")}
          {keyUrl ? (
            <>
              {" "}
              <a
                className={styles.apiKeyLink}
                href={keyUrl}
                target="_blank"
                rel="noreferrer"
              >
                {ct("↗ 获取 API Key")}
              </a>
            </>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

export function SearchFields({
  providerKey,
  googleCx,
  onGoogleCxChange,
  searchPath,
  onSearchPathChange,
}: {
  providerKey: string;
  googleCx: string;
  onGoogleCxChange: (value: string) => void;
  searchPath: string;
  onSearchPathChange: (value: string) => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      {providerKey === "google" ? (
        <label className={styles.field}>
          <span>Google CSE ID <em className={styles.requiredMark}>*</em></span>
          <input
            data-testid="search-google-cx"
            value={googleCx}
            placeholder={ct("搜索引擎 ID（cx）")}
            onChange={(event) => onGoogleCxChange(event.target.value)}
          />
          <p className={styles.hint}>{ct("在 Google Programmable Search Engine 中创建的搜索引擎 ID。")}</p>
        </label>
      ) : null}
      {providerKey !== "google" ? (
        <label className={styles.field}>
          <span>{ct("搜索接口路径（可选）")}</span>
          <input
            data-testid="search-path"
            className={styles.mono}
            value={searchPath}
            placeholder="/search"
            onChange={(event) => onSearchPathChange(event.target.value)}
          />
          <p className={styles.hint}>{ct("自定义/兼容搜索服务的接口路径，留空使用默认路径。")}</p>
        </label>
      ) : null}
    </>
  );
}

function voiceOptionsFor(providerKey: string): string[] {
  return providerKey === "xiaomi_mimo"
    ? ["冰糖（中文女）"]
    : ["alloy", "echo", "fable", "onyx", "nova", "shimmer"];
}

export function VoiceExtraFields({
  providerKey,
  isVoiceTts,
  realtimeAsr,
  onRealtimeAsrChange,
  appId,
  onAppIdChange,
  baseUrl,
  onBaseUrlChange,
  voiceName,
  onVoiceNameChange,
}: {
  providerKey: string;
  isVoiceTts: boolean;
  realtimeAsr: boolean;
  onRealtimeAsrChange: (next: boolean) => void;
  appId: string;
  onAppIdChange: (value: string) => void;
  baseUrl: string;
  onBaseUrlChange: (value: string) => void;
  voiceName: string;
  onVoiceNameChange: (value: string) => void;
}) {
  // Shared between the option list and the "preserve unknown voice" check.
  const ct = useAdminModelsT();
  const options = voiceOptionsFor(providerKey);
  return (
    <>
      {providerKey === "tencent_cloud" ? (
        <>
          <div className={styles.modelSwitchRow}>
            <div>
              <b>{ct("实时语音识别")}</b>
              <p className={styles.hint}>{ct("开启后支持实时流式识别。")}</p>
            </div>
            <Switch
              checked={realtimeAsr}
              label={ct("实时语音识别")}
              testId="voice-realtime-asr"
              onChange={onRealtimeAsrChange}
            />
          </div>
          <label className={styles.field}>
            <span>AppID</span>
            <input
              data-testid="voice-app-id"
              value={appId}
              placeholder="1300000000"
              onChange={(event) => onAppIdChange(event.target.value)}
            />
          </label>
        </>
      ) : null}
      {providerKey === "openai" ? (
        <label className={styles.field}>
          <span>{ct("API 接入点")}</span>
          <select
            data-testid="voice-api-endpoint"
            value={baseUrl}
            onChange={(event) => onBaseUrlChange(event.target.value)}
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
          <span>{ct("音色")}</span>
          <select
            data-testid="voice-tts-name"
            value={voiceName}
            onChange={(event) => onVoiceNameChange(event.target.value)}
          >
            {options.map((option) => (
              <option key={option} value={option}>{ct(option)}</option>
            ))}
            {!options.includes(voiceName) && voiceName ? (
              <option value={voiceName}>{voiceName}</option>
            ) : null}
          </select>
        </label>
      ) : null}
    </>
  );
}

export function GenerationSection({
  imageEnabled,
  onImageEnabledChange,
  imageModel,
  onImageModelChange,
  videoEnabled,
  onVideoEnabledChange,
  videoModel,
  onVideoModelChange,
  generationModels,
  fetchPending,
  testPending,
  onFetchModels,
  onVerify,
  onTestImage,
  onTestVideo,
}: {
  imageEnabled: boolean;
  onImageEnabledChange: (next: boolean) => void;
  imageModel: string;
  onImageModelChange: (value: string) => void;
  videoEnabled: boolean;
  onVideoEnabledChange: (next: boolean) => void;
  videoModel: string;
  onVideoModelChange: (value: string) => void;
  generationModels: string[];
  fetchPending: boolean;
  testPending: boolean;
  onFetchModels: () => void;
  onVerify: () => void;
  onTestImage: () => void;
  onTestVideo: () => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      <div className={styles.modelFieldGrid}>
        <div className={styles.generationCapField}>
          <div className={styles.generationSwitchHead}>
            <span>{ct("启用生图工具")}</span>
            <Switch
              checked={imageEnabled}
              label={ct("启用生图工具")}
              testId="generation-image-enabled"
              onChange={onImageEnabledChange}
            />
          </div>
          <label className={styles.field}>
            <span>{ct("图片模型")}</span>
            <GenerationModelCombo
              value={imageModel}
              onChange={onImageModelChange}
              options={generationModels}
              testId="generation-image-model"
              placeholder={ct("选择或填写图片模型 ID")}
            />
          </label>
        </div>
        <div className={styles.generationCapField}>
          <div className={styles.generationSwitchHead}>
            <span>{ct("启用生视频工具")}</span>
            <Switch
              checked={videoEnabled}
              label={ct("启用生视频工具")}
              testId="generation-video-enabled"
              onChange={onVideoEnabledChange}
            />
          </div>
          <label className={styles.field}>
            <span>{ct("视频模型")}</span>
            <GenerationModelCombo
              value={videoModel}
              onChange={onVideoModelChange}
              options={generationModels}
              testId="generation-video-model"
              placeholder={ct("选择或填写视频模型 ID")}
            />
          </label>
        </div>
      </div>
      <div className={styles.providerTestRow}>
        <Button
          size="sm"
          variant="outline"
          data-testid="generation-fetch-models"
          loading={fetchPending}
          onClick={onFetchModels}
        >
          <TitleIcon path={icons.refresh} />
          {ct("获取模型列表")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="generation-verify"
          loading={fetchPending}
          onClick={onVerify}
        >
          <TitleIcon path={icons.spark} />
          {ct("验证凭证")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="generation-test-image"
          loading={testPending}
          onClick={onTestImage}
        >
          {ct("实际测试图片模型")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="generation-test-video"
          loading={testPending}
          onClick={onTestVideo}
        >
          {ct("提交并取消视频测试任务")}
        </Button>
      </div>
      <p className={styles.hint}>
        {ct("图片/视频模型可从服务商「获取模型列表」后选择，也可以手动填写模型 ID。")}
      </p>
      <div className={`${styles.alert} ${styles.alertWarn}`}>
        {ct("模型测试会向所选服务商提交真实请求，可能产生少量费用；异步任务被接受后会尽力立即取消。")}
      </div>
    </>
  );
}

export function EmbeddingCompatSection({
  testPending,
  fetchPending,
  onTest,
  onFetchModels,
}: {
  testPending: boolean;
  fetchPending: boolean;
  onTest: () => void;
  onFetchModels: () => void;
}) {
  const ct = useAdminModelsT();
  return (
    <div className={styles.providerCompatSection}>
      <div className={styles.providerCompatHead}>
        <span className={styles.compatChevron}>⌄</span>
        <span>{ct("兼容性")}</span>
      </div>
      <div className={styles.providerTestRow}>
        <Button
          size="sm"
          variant="outline"
          data-testid="model-service-test"
          loading={testPending}
          onClick={onTest}
        >
          <TitleIcon path={icons.spark} />
          {ct("测试连接")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          data-testid="model-service-fetch-models"
          loading={fetchPending}
          onClick={onFetchModels}
        >
          <TitleIcon path={icons.refresh} />
          {ct("获取模型列表")}
        </Button>
      </div>
      <p className={styles.hint}>
        {ct("测试连接会使用当前保存的服务配置发起一次最小向量请求。")}
      </p>
    </div>
  );
}

export function EmbeddingModelManager({
  modelNames,
  filteredModels,
  settingOf,
  modelSearch,
  onModelSearchChange,
  defaultModel,
  setDefaultModel,
  setModelSettings,
  testPending,
  updatePending,
  editingModel,
  setEditingModel,
  editingDisplayName,
  onEditingDisplayNameChange,
  newModelName,
  onNewModelNameChange,
  onAddModel,
  onRemoveModel,
  onOpenModelEditor,
  onTestModel,
  onSaveInlineModel,
}: {
  modelNames: string[];
  filteredModels: string[];
  settingOf: (modelName: string) => ModelSettingDraft;
  modelSearch: string;
  onModelSearchChange: (value: string) => void;
  defaultModel: string;
  setDefaultModel: Dispatch<SetStateAction<string>>;
  setModelSettings: Dispatch<SetStateAction<Record<string, ModelSettingDraft>>>;
  testPending: boolean;
  updatePending: boolean;
  editingModel: string | null;
  setEditingModel: Dispatch<SetStateAction<string | null>>;
  editingDisplayName: string;
  onEditingDisplayNameChange: (value: string) => void;
  newModelName: string;
  onNewModelNameChange: (value: string) => void;
  onAddModel: () => void;
  onRemoveModel: (modelName: string) => void;
  onOpenModelEditor: (modelName: string) => void;
  onTestModel: (modelName?: string) => void;
  onSaveInlineModel: () => void;
}) {
  const ct = useAdminModelsT();
  return (
    <div className={styles.embeddingModelManager}>
      <div className={styles.search}>
        <input
          data-testid="model-service-model-search"
          placeholder={ct("搜索模型 ID 或名称")}
          aria-label={ct("搜索模型 ID 或名称")}
          value={modelSearch}
          onChange={(event) => onModelSearchChange(event.target.value)}
        />
      </div>
      {modelNames.length === 0 ? (
        <div className={styles.providerModelsEmpty}>
          {ct("暂无模型，点击「获取模型列表」或手动添加模型。")}
        </div>
      ) : filteredModels.length === 0 ? (
        <div className={styles.providerModelsEmpty}>{ct("没有匹配的模型")}</div>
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
                  label={ct("启用模型 {name}", { name: modelName })}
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
                  <span>{ct("仅 Embedding（不进聊天/Auto）")}</span>
                </div>
                <div className={styles.poolModelActions}>
                  <button
                    type="button"
                    className={styles.iconBtn}
                    data-testid={`model-service-model-test-${modelName}`}
                    aria-label={ct("测试模型 {name}", { name: modelName })}
                    title={ct("测试模型")}
                    disabled={testPending}
                    onClick={() => onTestModel(modelName)}
                  >
                    <TitleIcon path={icons.spark} />
                  </button>
                  <button
                    type="button"
                    className={styles.iconBtn}
                    data-testid={`model-service-model-edit-${modelName}`}
                    aria-label={ct("编辑模型 {name}", { name: modelName })}
                    title={ct("编辑模型")}
                    onClick={() => onOpenModelEditor(modelName)}
                  >
                    <TitleIcon path={icons.edit} />
                  </button>
                  <button
                    type="button"
                    className={`${styles.iconBtn} ${styles.iconDanger}`}
                    data-testid={`model-service-model-remove-${modelName}`}
                    aria-label={ct("移除模型 {name}", { name: modelName })}
                    title={ct("移除模型")}
                    onClick={() => onRemoveModel(modelName)}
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
          placeholder={ct("手动添加模型 ID")}
          value={newModelName}
          onChange={(event) => onNewModelNameChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              onAddModel();
            }
          }}
        />
        <Button
          size="sm"
          variant="outline"
          data-testid="model-service-model-add"
          onClick={onAddModel}
        >
          {ct("添加模型")}
        </Button>
      </div>
      {editingModel ? (
        <div
          className={styles.modelConfigPanel}
          data-testid="model-service-model-editor"
        >
          <label className={styles.field}>
            <span>{ct("模型 ID")} <em className={styles.requiredMark}>*</em></span>
            <input className={styles.mono} value={editingModel} readOnly disabled />
          </label>
          <label className={styles.field}>
            <span>{ct("模型名称")}</span>
            <input
              data-testid="model-service-model-display-name"
              value={editingDisplayName}
              placeholder={editingModel}
              onChange={(event) => onEditingDisplayNameChange(event.target.value)}
            />
          </label>
          <div className={styles.modelFormActions}>
            <Button
              size="sm"
              variant="outline"
              data-testid="model-service-model-test"
              loading={testPending}
              onClick={() => onTestModel(editingModel)}
            >
              <TitleIcon path={icons.spark} />
              {ct("测试连接")}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setEditingModel(null)}
            >
              {ct("取消")}
            </Button>
            <Button
              size="sm"
              data-testid="model-service-model-save"
              loading={updatePending}
              onClick={onSaveInlineModel}
            >
              {ct("保存修改")}
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export function ManualModelListFields({
  fetchPending,
  onFetchModels,
  models,
  onModelsChange,
}: {
  fetchPending: boolean;
  onFetchModels: () => void;
  models: string;
  onModelsChange: (value: string) => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      <div className={styles.drawerDivider}><span>{ct("管理模型")}</span></div>
      <div className={styles.modelServiceFetchRow}>
        <Button
          size="sm"
          variant="outline"
          data-testid="model-service-fetch-models"
          loading={fetchPending}
          onClick={onFetchModels}
        >
          <TitleIcon path={icons.refresh} />
          {ct("获取模型列表")}
        </Button>
        <span className={styles.hint}>{ct("从 Base URL 的 /models 拉取并合并到下方列表。")}</span>
      </div>
      <label className={styles.field}>
        <span>{ct("模型列表")}</span>
        <textarea
          data-testid="model-service-models"
          rows={4}
          value={models}
          placeholder={ct("每行一个模型名，例如：\nqwen3.7-text-embedding-flash")}
          onChange={(event) => onModelsChange(event.target.value)}
        />
        <p className={styles.hint}>{ct("支持逗号或换行分隔。")}</p>
      </label>
    </>
  );
}

export function ConfirmDeleteDialog({
  open,
  onOpenChange,
  service,
  pending,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  service: ModelServiceRow | null;
  pending: boolean;
  onConfirm: () => void;
}) {
  const ct = useAdminModelsT();
  const isDelete = Boolean(service?.isCustom);
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={isDelete ? ct("删除服务") : ct("清除配置")}
      description={isDelete
        ? ct("删除后该服务的配置与密钥将无法恢复。")
        : ct("清除后恢复为未配置状态，默认服务选择也会被清空。")}
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>{ct("取消")}</Button>
          <Button
            variant="danger"
            loading={pending}
            onClick={onConfirm}
          >
            {isDelete ? ct("删除") : ct("清除")}
          </Button>
        </>
      }
    >
      <p className={styles.muted}>
        {isDelete
          ? ct("确定删除「{name}」？", { name: service?.name ?? "" })
          : ct("确定清除「{name}」？", { name: service?.name ?? "" })}
      </p>
    </Dialog>
  );
}
