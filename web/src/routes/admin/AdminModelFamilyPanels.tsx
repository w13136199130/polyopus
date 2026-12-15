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
  useModelServices,
  useSaveModelFamilySettings,
  useUpdateModelService,
} from "@/features/admin/api";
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
}: {
  service: ModelServiceRow;
  current?: boolean;
  selected?: boolean;
  canSetCurrent?: boolean;
  onConfigure: (service: ModelServiceRow) => void;
  onSetCurrent?: (service: ModelServiceRow) => void;
  onSelect?: (service: ModelServiceRow) => void;
}) {
  const [status, tone] = serviceStatus(service);
  const initial = service.name.trim().slice(0, 1).toUpperCase() || "M";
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
        {service.requiresKey ? (
          <div>
            <dt>API Key</dt>
            <dd className={service.hasKey ? "" : styles.infoEmpty}>
              {service.hasKey ? "已配置" : "未配置"}
            </dd>
          </div>
        ) : null}
        {service.models.length > 0 ? (
          <div>
            <dt>模型</dt>
            <dd title={service.models.join(", ")}>
              {service.models.slice(0, 2).join("、")}
              {service.models.length > 2 ? ` 等 ${service.models.length} 个` : ""}
            </dd>
          </div>
        ) : (
          <div>
            <dt>模型</dt>
            <dd className={styles.infoEmpty}>未填写</dd>
          </div>
        )}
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
        {canSetCurrent && service.configured && !current && onSetCurrent ? (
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
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [models, setModels] = useState("");
  const [note, setNote] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    if (!state.open) return;
    const service = state.service;
    setName(service?.name ?? "");
    setBaseUrl(service?.baseUrl ?? "");
    setApiKey("");
    setModels((service?.models ?? []).join("\n"));
    setNote(service?.note ?? "");
    setShowKey(false);
    setConfirmDelete(false);
  }, [state.open, state.service]);

  const canDelete = Boolean(
    state.service && (state.service.isCustom || state.service.updatedAt !== null),
  );
  const busy = create.isPending || update.isPending || remove.isPending;

  async function save() {
    if (!name.trim()) {
      onError("名称不能为空");
      return;
    }
    const cleanModels = models
      .split(/[,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean);
    const baseConfig = {
      ...(state.service?.config ?? {}),
      models: cleanModels,
      note: note.trim(),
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
      } else if (state.service) {
        await update.mutateAsync({
          serviceId: state.service.serviceId,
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

  async function confirmRemove() {
    if (!state.service) return;
    try {
      await remove.mutateAsync({
        serviceId: state.service.serviceId,
        family: state.family,
      });
      onNotice(
        state.service.isCustom
          ? `已删除服务「${state.service.name}」`
          : `已清除「${state.service.name}」配置`,
      );
      setConfirmDelete(false);
      onClose();
    } catch (error) {
      onError(messageOf(error));
    }
  }

  const service = state.service;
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
            {canDelete ? (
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
          <label className={styles.field}>
            <span>Base URL</span>
            <input
              data-testid="model-service-base"
              className={styles.mono}
              value={baseUrl}
              placeholder="https://api.example.com/v1"
              onChange={(event) => setBaseUrl(event.target.value)}
            />
            <p className={styles.hint}>OpenAI 兼容 endpoint 的 base URL。</p>
          </label>
          <label className={styles.field}>
            <span>API Key</span>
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
                onClick={() => setShowKey((visible) => !visible)}
              >
                <TitleIcon path={showKey ? icons.eyeOff : icons.eye} />
              </button>
            </div>
            <p className={styles.hint}>凭证加密保存且不会回显。</p>
          </label>
          <div className={styles.drawerDivider}><span>管理模型</span></div>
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
    .filter((item) => item.configured && item.models.length > 0)
    .map((item) => ({ name: item.name, models: item.models }));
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

  const routeOptions = useMemo(
    () => items
      .filter((item) => item.configured)
      .flatMap((item) => item.models.map((model) => ({
        value: `${item.serviceId}::${model}`,
        label: `${item.name} · ${model}`,
      }))),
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
              {routeOptions.map((option) => (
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
              {routeOptions.map((option) => (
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
    ?? sttItems.find((item) => item.providerKey === "browser")?.serviceId
    ?? null;
  const ttsCurrent = ttsSettings?.defaultServiceId
    ?? ttsItems.find((item) => item.providerKey === "browser")?.serviceId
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
        <div className={styles.sectionHeader}>
          <div>
            <h2>语音输入 (STT)</h2>
            <p>管理语音识别模型，并选择当前使用的服务。</p>
          </div>
        </div>
        <div className={styles.providerGrid}>
          {sttItems.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              current={sttCurrent === service.serviceId}
              canSetCurrent
              onConfigure={(target) => openConfig("voice_stt", target)}
              onSetCurrent={(target) => setCurrent("voice_stt", target)}
            />
          ))}
        </div>
      </section>
      <section className={styles.serviceSection} data-testid="voice-tts-section">
        <div className={styles.sectionHeader}>
          <div>
            <h2>语音朗读 (TTS)</h2>
            <p>管理语音合成模型，并选择当前使用的服务。</p>
          </div>
        </div>
        <div className={styles.providerGrid}>
          {ttsItems.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              current={ttsCurrent === service.serviceId}
              canSetCurrent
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
  const items = query.data?.items ?? [];
  const settings = query.data?.settings;

  useEffect(() => {
    if (!settings) return;
    setEnabled(settings.enabled);
    setSelectedId(settings.defaultServiceId);
    setFilterSkills(configBool(settings.config, "filterSkills", true));
    setFilterTools(configBool(settings.config, "filterTools", false));
    setFilterMembers(configBool(settings.config, "filterMembers", true));
  }, [settings]);

  const loading = familyLoadingError(query, "决策模型服务");
  if (loading) return loading;

  function saveDecision() {
    save.mutate(
      {
        family: "decision",
        enabled,
        defaultServiceId: selectedId,
        config: {
          filterSkills,
          filterTools,
          filterMembers,
        },
      },
      {
        onSuccess: () => onNotice("已保存决策模型设置"),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.panelCard} data-testid="decision-settings">
        <div className={styles.routeHead}>
          <div>
            <h2>决策模型</h2>
            <p>聊天模型开口前，先用一个小模型缩小这一轮的技能、工具和团队成员；关闭时保持现状。</p>
          </div>
          <Switch
            checked={enabled}
            label="启用决策模型"
            testId="decision-enabled"
            onChange={setEnabled}
          />
        </div>
        <div className={styles.routeActions}>
          <Button
            size="sm"
            data-testid="decision-save"
            loading={save.isPending}
            onClick={saveDecision}
          >
            保存
          </Button>
        </div>
      </section>
      <section className={styles.serviceSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>选择默认服务</h2>
            <p>点击卡片选择默认决策服务，再保存设置。</p>
          </div>
        </div>
        <div className={styles.providerGrid}>
          {items.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              selected={selectedId === service.serviceId}
              onSelect={(target) => setSelectedId(target.serviceId)}
              onConfigure={(target) => setDrawer({
                open: true, creating: false, family: "decision", service: target,
              })}
            />
          ))}
        </div>
      </section>
      <section className={styles.panelCard}>
        <div className={styles.sectionTitle}>决策用在哪</div>
        <div className={styles.decisionOptions}>
          <label className={styles.decisionOption}>
            <input
              type="checkbox"
              data-testid="decision-filter-skills"
              checked={filterSkills}
              onChange={(event) => setFilterSkills(event.target.checked)}
            />
            <span><b>筛选技能</b><small>只把相关技能交给聊天模型。</small></span>
          </label>
          <label className={styles.decisionOption}>
            <input
              type="checkbox"
              data-testid="decision-filter-tools"
              checked={filterTools}
              onChange={(event) => setFilterTools(event.target.checked)}
            />
            <span><b>筛选工具</b><small>去掉本轮用不上的插件/MCP 工具；投递、浏览器、截屏等内置能力仍会保留。</small></span>
          </label>
          <label className={styles.decisionOption}>
            <input
              type="checkbox"
              data-testid="decision-filter-members"
              checked={filterMembers}
              onChange={(event) => setFilterMembers(event.target.checked)}
            />
            <span><b>筛选团队成员</b><small>只把相关成员放进这一轮的派工名单。</small></span>
          </label>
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
    (item) => item.serviceId === settings?.defaultServiceId && item.configured,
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
