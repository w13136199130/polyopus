/** Admin → 对话模型：模型配置抽屉、供应商配置抽屉与确认对话框。 */

import { Button, Dialog, Drawer, Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import type { ProviderModelRow, ProviderRow } from "@/lib/api/wire";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import styles from "./AdminConfig.module.css";
import {
  Icon,
  ModelCapabilityFields,
  SearchIcon,
  modelTags,
  type FormState,
  type ModelFormState,
  type PoolModel,
} from "./AdminChatModelsHelpers";

export interface ModelEditingState {
  provider: ProviderRow;
  model: ProviderModelRow;
}

export interface DrawerModelRow {
  name: string;
  model: ProviderModelRow | undefined;
}

export function AdminChatModelsModelConfigDrawer({
  modelEditing,
  modelForm,
  onModelFormChange,
  probingModel,
  updateModelPending,
  onClose,
  onProbeModel,
  onSave,
}: {
  modelEditing: ModelEditingState | null;
  modelForm: ModelFormState;
  onModelFormChange: (next: ModelFormState) => void;
  probingModel: string | null;
  updateModelPending: boolean;
  onClose: () => void;
  onProbeModel: (model: PoolModel) => void;
  onSave: () => void;
}) {
  const ct = useAdminModelsT();
  return (
    <Drawer
      open={modelEditing !== null}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={ct("配置模型")}
      description={modelEditing
        ? `${modelEditing.provider.name} · ${modelEditing.model.name}`
        : undefined}
      width={560}
    >
      {modelEditing ? (
        <div className={`${styles.providerDrawerForm} ${styles.modelConfigPanel}`}>
          <label className={styles.field}>
            <span>{ct("模型 ID")} <em className={styles.requiredMark}>*</em></span>
            <input
              className={styles.mono}
              value={modelEditing.model.name}
              readOnly
              disabled
            />
          </label>
          <label className={styles.field}>
            <span>{ct("模型名称")}</span>
            <input
              data-testid="model-config-display-name"
              value={modelForm.displayName}
              placeholder={modelEditing.model.name}
              onChange={(event) => onModelFormChange({
                ...modelForm,
                displayName: event.target.value,
              })}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("OpenAI API 模式")}</span>
            <select value="chat_completions" onChange={() => undefined}>
              <option value="chat_completions">
                Chat Completions (/v1/chat/completions)
              </option>
            </select>
            <p className={styles.hint}>
              {ct("请选择该模型提供商支持的生成端点；当前版本支持 Chat Completions。")}
            </p>
          </label>
          <div className={`${styles.modelSwitchRow} ${styles.activationRow}`}>
            <Switch
              checked={modelForm.enabled}
              label={ct("激活模型")}
              testId="model-config-enabled"
              onChange={(next) => onModelFormChange({ ...modelForm, enabled: next })}
            />
            <div>
              <b>{ct("激活模型")}</b>
              <p className={styles.hint}>{ct("未激活的模型不会出现在对话模型选择中。")}</p>
            </div>
          </div>
          <ModelCapabilityFields
            value={modelForm}
            onChange={onModelFormChange}
            prefix="model-config"
          />
          <div className={styles.modelFormActions}>
            <Button
              variant="outline"
              data-testid="model-config-probe"
              loading={probingModel === `${modelEditing.provider.providerId}:${modelEditing.model.modelId}`}
              onClick={() => onProbeModel({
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
              {ct("测试连接")}
            </Button>
            <Button variant="secondary" onClick={onClose}>{ct("取消")}</Button>
            <Button
              data-testid="model-config-save"
              loading={updateModelPending}
              onClick={onSave}
            >
              {ct("保存修改")}
            </Button>
          </div>
        </div>
      ) : null}
    </Drawer>
  );
}

export interface AdminChatModelsProviderDrawerProps {
  open: boolean;
  editing: ProviderRow | null;
  presetName: string | null;
  currentEditing: ProviderRow | null;
  form: FormState;
  onFormChange: (next: FormState) => void;
  showKey: boolean;
  onToggleKeyVisibility: () => void;
  revealKeyPending: boolean;
  apiKeyUrl: string | null;
  onClose: () => void;
  onSave: () => void;
  savePending: boolean;
  onRevokeRequest: () => void;
  probeConfigPending: boolean;
  onTestProviderForm: (modelName?: string) => void;
  fetchModelsPending: boolean;
  onFetchRemoteModels: () => void;
  modelSearch: string;
  onModelSearchChange: (value: string) => void;
  updateModelsPending: boolean;
  onSetDrawerModelsEnabled: (enabled: boolean) => void;
  formModels: string[];
  visibleDrawerModels: DrawerModelRow[];
  inlineModelName: string | null;
  inlineModelForm: ModelFormState;
  onInlineModelFormChange: (next: ModelFormState) => void;
  updateModelPending: boolean;
  disabledDraftModels: Set<string>;
  onToggleDrawerModel: (row: ProviderModelRow, next: boolean) => void;
  onOpenInlineModel: (row: ProviderModelRow) => void;
  onCloseInlineModel: () => void;
  onSaveInlineModel: (row: ProviderModelRow) => void;
  onRemoveModelFromForm: (name: string) => void;
  addingModel: boolean;
  newModelName: string;
  onNewModelNameChange: (value: string) => void;
  onOpenAddModel: () => void;
  onCancelAddModel: () => void;
  onAddModelToForm: () => void;
}



export function AdminChatModelsProviderDrawer({
  open,
  editing,
  presetName,
  currentEditing,
  form,
  onFormChange,
  showKey,
  onToggleKeyVisibility,
  revealKeyPending,
  apiKeyUrl,
  onClose,
  onSave,
  savePending,
  onRevokeRequest,
  probeConfigPending,
  onTestProviderForm,
  fetchModelsPending,
  onFetchRemoteModels,
  modelSearch,
  onModelSearchChange,
  updateModelsPending,
  onSetDrawerModelsEnabled,
  formModels,
  visibleDrawerModels,
  inlineModelName,
  inlineModelForm,
  onInlineModelFormChange,
  updateModelPending,
  disabledDraftModels,
  onToggleDrawerModel,
  onOpenInlineModel,
  onCloseInlineModel,
  onSaveInlineModel,
  onRemoveModelFromForm,
  addingModel,
  newModelName,
  onNewModelNameChange,
  onOpenAddModel,
  onCancelAddModel,
  onAddModelToForm,
}: AdminChatModelsProviderDrawerProps) {
  const ct = useAdminModelsT();
  return (
    <Drawer
      open={open}
      onOpenChange={(nextOpen) => { if (!nextOpen) onClose(); }}
      title={editing
        ? ct("编辑供应商")
        : presetName
          ? ct("配置 {name}", { name: ct(presetName) })
          : ct("自定义供应商")}
      description={editing
        ? ct("修改供应商配置；API Key 留空保持原值。")
        : presetName
          ? ct("已预填官方 Base URL 与常用模型；填写 API Key 后保存即可使用。")
          : ct("添加 OpenAI 兼容模型服务；保存后模型进入可用模型池。")}
      width={620}
      footer={(
        <div className={styles.drawerFooter}>
          {currentEditing?.configured ? (
            <Button
              variant="outline"
              className={styles.revokeBtn}
              data-testid="provider-revoke"
              onClick={onRevokeRequest}
            >
              {ct("撤销授权")}
            </Button>
          ) : null}
          <span className={styles.spacer} />
          <Button variant="secondary" onClick={onClose}>{ct("取消")}</Button>
          <Button
            data-testid="provider-save"
            loading={savePending}
            onClick={onSave}
          >
            {editing ? ct("保存") : ct("创建")}
          </Button>
        </div>
      )}
    >
      <div className={styles.providerDrawerForm}>
        <label className={styles.field}>
          <span>{ct("名称")} <em className={styles.requiredMark}>*</em></span>
          <input
            data-testid="provider-name"
            value={form.name}
            placeholder={ct("例如：my-openai")}
            onChange={(event) => onFormChange({ ...form, name: event.target.value })}
          />
        </label>
        <label className={styles.field}>
          <span>{ct("类型")} <em className={styles.requiredMark}>*</em></span>
          <select value="openai_compat" disabled>
            <option value="openai_compat">openai</option>
          </select>
          <p className={styles.hint}>{ct("当前版本仅支持 OpenAI 兼容接口。")}</p>
        </label>
        <label className={styles.field}>
          <span>Base URL <em className={styles.requiredMark}>*</em></span>
          <input
            data-testid="provider-base"
            className={styles.mono}
            value={form.baseUrl}
            placeholder="https://api.openai.com/v1"
            onChange={(event) => onFormChange({ ...form, baseUrl: event.target.value })}
          />
          <p className={styles.hint}>{ct("OpenAI 兼容 endpoint 的 base URL。")}</p>
        </label>
        <div className={styles.field}>
          <span>API Key</span>
          <div className={styles.secretInput}>
            <input
              data-testid="provider-key"
              type={showKey ? "text" : "password"}
              value={form.apiKey}
              placeholder={editing?.configured ? ct("留空保持原 key") : "sk-…"}
              onChange={(event) => onFormChange({ ...form, apiKey: event.target.value })}
            />
            <button
              type="button"
              className={styles.secretToggle}
              aria-label={showKey ? ct("隐藏 API Key") : ct("显示 API Key")}
              title={showKey ? ct("隐藏 API Key") : ct("显示 API Key")}
              disabled={revealKeyPending}
              onClick={() => void onToggleKeyVisibility()}
            >
              <Icon path={showKey ? icons.eyeOff : icons.eye} size={15} />
            </button>
          </div>
          <p className={styles.hint}>
            {editing?.configured
              ? ct("已配置 API Key，留空表示保持原值。")
              : ct("API Key 只写不读，保存后不会回显。")}
            {apiKeyUrl ? (
              <>
                {" "}
                <a
                  className={styles.apiKeyLink}
                  href={apiKeyUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  {ct("↗ 获取 API Key")}
                </a>
              </>
            ) : null}
          </p>
        </div>
        <label className={styles.field}>
          <span>{ct("测试连接默认模型")}</span>
          <select
            data-testid="provider-default-model"
            value={form.defaultModel}
            onChange={(event) => onFormChange({
              ...form,
              defaultModel: event.target.value,
            })}
          >
            <option value="">{ct("留空（使用第一个已激活的模型）")}</option>
            {formModels.map((name) => (
              <option key={name} value={name}>{name}</option>
            ))}
          </select>
          <p className={styles.hint}>
            {ct("仅用于测试连接；留空则使用第一个已激活的模型。对话使用的默认模型在可用模型池的星标中设置。")}
          </p>
        </label>
        <label className={styles.field}>
          <span>{ct("备注（可选）")}</span>
          <textarea
            data-testid="provider-note"
            rows={3}
            value={form.note}
            placeholder={ct("自定义说明，仅在仪表盘可见")}
            onChange={(event) => onFormChange({ ...form, note: event.target.value })}
          />
        </label>

        <div className={styles.providerCompatSection}>
          <div className={styles.providerCompatHead}>
            <span className={styles.compatChevron}>⌄</span>
            <span>{ct("兼容性")}</span>
          </div>
          <div className={styles.providerTestRow}>
            <Button
              size="sm"
              variant="outline"
              data-testid="provider-test"
              loading={probeConfigPending}
              onClick={() => onTestProviderForm()}
            >
              <Icon path={icons.spark} size={13} />
              {ct("测试连接")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              data-testid="provider-fetch-models"
              loading={fetchModelsPending}
              onClick={onFetchRemoteModels}
            >
              <Icon path={icons.refresh} size={13} />
              {ct("获取模型列表")}
            </Button>
          </div>
          <p className={styles.hint}>
            {ct("测试连接会使用当前填写的配置发送一次最小请求；若聊天失败，请检查模型与 API Key。")}
          </p>
        </div>

        <div className={styles.drawerDivider}><span>{ct("管理模型")}</span></div>
        <div className={styles.providerModelsBlock}>
          <div className={styles.search}>
            <SearchIcon />
            <input
              data-testid="provider-model-search"
              placeholder={ct("搜索模型 ID 或名称")}
              aria-label={ct("搜索模型 ID 或名称")}
              value={modelSearch}
              onChange={(event) => onModelSearchChange(event.target.value)}
            />
          </div>
          {currentEditing ? (
            <div className={styles.providerModelBulk}>
              <Button
                size="sm"
                variant="ghost"
                data-testid="provider-models-activate-all"
                loading={updateModelsPending}
                onClick={() => onSetDrawerModelsEnabled(true)}
              >
                {ct("全部激活")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                data-testid="provider-models-deactivate-all"
                loading={updateModelsPending}
                onClick={() => onSetDrawerModelsEnabled(false)}
              >
                {ct("全部停用")}
              </Button>
            </div>
          ) : null}
          {formModels.length === 0 ? (
            <div className={styles.providerModelsEmpty}>
              {ct("暂无模型，点击下方「添加模型」或「获取模型列表」。")}
            </div>
          ) : visibleDrawerModels.length === 0 ? (
            <div className={styles.providerModelsEmpty}>{ct("没有匹配的模型")}</div>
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
                        disabled={!row || updateModelPending}
                        label={ct("激活模型 {name}", { name })}
                        testId={`provider-model-toggle-${name}`}
                        onChange={(next) => {
                          if (row) onToggleDrawerModel(row, next);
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
                        aria-label={ct("测试模型 {name}", { name })}
                        title={ct("测试模型")}
                        disabled={probeConfigPending}
                        onClick={() => onTestProviderForm(name)}
                      >
                        <Icon path={icons.spark} size={14} />
                      </button>
                      {row ? (
                        <button
                          type="button"
                          className={styles.iconBtn}
                          data-testid={`provider-model-edit-${name}`}
                          aria-label={ct("编辑模型 {name}", { name })}
                          title={ct("编辑模型")}
                          onClick={() => onOpenInlineModel(row)}
                        >
                          <Icon path={icons.edit} size={14} />
                        </button>
                      ) : null}
                      <button
                        type="button"
                        className={`${styles.iconBtn} ${styles.iconDanger}`}
                        data-testid={`provider-model-remove-${name}`}
                        aria-label={ct("移除模型 {name}", { name })}
                        title={ct("移除模型")}
                        onClick={() => onRemoveModelFromForm(name)}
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
                          <span>{ct("模型名称")}</span>
                          <input
                            data-testid="provider-inline-display-name"
                            value={inlineModelForm.displayName}
                            placeholder={name}
                            onChange={(event) => onInlineModelFormChange({
                              ...inlineModelForm,
                              displayName: event.target.value,
                            })}
                          />
                        </label>
                        <ModelCapabilityFields
                          value={inlineModelForm}
                          onChange={onInlineModelFormChange}
                          prefix="provider-inline"
                        />
                        <div className={styles.inlineModelActions}>
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={onCloseInlineModel}
                          >
                            {ct("取消")}
                          </Button>
                          <Button
                            size="sm"
                            data-testid="provider-inline-save"
                            loading={updateModelPending}
                            onClick={() => onSaveInlineModel(row)}
                          >
                            {ct("保存模型")}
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
                placeholder={ct("输入模型 ID，例如 deepseek-chat")}
                value={newModelName}
                onChange={(event) => onNewModelNameChange(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    onAddModelToForm();
                  }
                }}
              />
              <Button
                size="sm"
                data-testid="provider-model-add-confirm"
                onClick={onAddModelToForm}
              >
                {ct("添加")}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                onClick={onCancelAddModel}
              >
                {ct("取消")}
              </Button>
            </div>
          ) : (
            <button
              type="button"
              className={styles.addModelBtn}
              data-testid="provider-add-model"
              onClick={onOpenAddModel}
            >
              <Icon path={icons.plus} size={14} />
              {ct("添加模型")}
            </button>
          )}
        </div>
      </div>
    </Drawer>
  );
}

export function AdminChatModelsDialogs({
  revoking,
  onRevokingChange,
  updatePending,
  onRevokeConfirm,
  currentEditingName,
  deleting,
  onDeletingChange,
  removePending,
  onDeleteConfirm,
}: {
  revoking: boolean;
  onRevokingChange: (open: boolean) => void;
  updatePending: boolean;
  onRevokeConfirm: () => void;
  currentEditingName: string | undefined;
  deleting: ProviderRow | null;
  onDeletingChange: (row: ProviderRow | null) => void;
  removePending: boolean;
  onDeleteConfirm: () => void;
}) {
  const ct = useAdminModelsT();
  return (
    <>
      <Dialog
        open={revoking}
        onOpenChange={onRevokingChange}
        title={ct("撤销授权")}
        description={ct("清除该供应商保存的 API Key，并标记为未配置；模型配置会保留。")}
        footer={(
          <>
            <Button variant="secondary" onClick={() => onRevokingChange(false)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              data-testid="provider-revoke-confirm"
              loading={updatePending}
              onClick={onRevokeConfirm}
            >
              {ct("撤销授权")}
            </Button>
          </>
        )}
      >
        <p className={styles.muted}>
          {ct("确定撤销「{name}」的 API Key 授权？撤销后需要重新填写 Key 才能调用。", {
            name: currentEditingName ?? "",
          })}
        </p>
      </Dialog>

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => { if (!open) onDeletingChange(null); }}
        title={ct("删除供应商")}
        description={ct("该供应商下的模型配置会一并删除；进行中的会话不受影响。")}
        footer={
          <>
            <Button variant="secondary" onClick={() => onDeletingChange(null)}>{ct("取消")}</Button>
            <Button
              variant="danger"
              loading={removePending}
              onClick={onDeleteConfirm}
            >
              {ct("删除")}
            </Button>
          </>
        }
      >
        <p className={styles.muted}>
          {ct("确定删除「{name}」？", { name: deleting?.name ?? "" })}
        </p>
      </Dialog>
    </>
  );
}
