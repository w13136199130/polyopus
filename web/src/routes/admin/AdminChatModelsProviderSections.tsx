/** Admin → 对话模型：环境变量提示、预置供应商与自定义供应商区块。 */

import { Button, Empty, ErrorState, Loading, Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import type { ProviderListResponse, ProviderRow } from "@/lib/api/wire";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import styles from "./AdminConfig.module.css";
import {
  Icon,
  PresetProviderCard,
  SearchIcon,
  kindLabel,
  providerStatus,
  type ProviderPreset,
} from "./AdminChatModelsHelpers";

export interface PresetProviderEntry {
  preset: ProviderPreset;
  provider: ProviderRow | undefined;
}

export function AdminChatModelsEnvNotice({
  env,
  dbActive,
  envFallbackActive,
}: {
  env: ProviderListResponse["env"] | undefined;
  dbActive: boolean;
  envFallbackActive: boolean;
}) {
  const ct = useAdminModelsT();
  if (env?.configured && envFallbackActive) {
    return (
      <div className={`${styles.alert} ${styles.alertWarn}`} data-testid="provider-env-warning">
        {ct("当前没有可用的数据库供应商，使用环境变量供应商兜底（{model}）。配置并启用下方供应商后将自动切换。", {
          model: env.modelName ?? ct("默认模型"),
        })}
      </div>
    );
  }
  if (env?.configured && dbActive) {
    return (
      <p className={styles.envNote} data-testid="provider-env-note">
        {ct("环境变量供应商已配置（{model}）；当前优先使用数据库供应商。", {
          model: env.modelName ?? ct("默认模型"),
        })}
      </p>
    );
  }
  if (env?.note) {
    return <p className={styles.envNote}>{env.note}</p>;
  }
  return null;
}

export interface AdminChatModelsProviderSectionsProps {
  env: ProviderListResponse["env"] | undefined;
  envFallbackActive: boolean;
  presetEntries: PresetProviderEntry[];
  probePending: boolean;
  customProviders: ProviderRow[];
  filtered: ProviderRow[];
  search: string;
  onSearchChange: (value: string) => void;
  isLoading: boolean;
  isError: boolean;
  onRetry: () => void;
  onProbeRow: (row: ProviderRow) => void;
  onOpenEdit: (row: ProviderRow) => void;
  onSetDeleting: (row: ProviderRow) => void;
  onToggleProvider: (row: ProviderRow, next: boolean) => void;
  onOpenPreset: (preset: ProviderPreset) => void;
  onOpenCreate: () => void;
}

export function AdminChatModelsProviderSections({
  env,
  envFallbackActive,
  presetEntries,
  probePending,
  customProviders,
  filtered,
  search,
  onSearchChange,
  isLoading,
  isError,
  onRetry,
  onProbeRow,
  onOpenEdit,
  onSetDeleting,
  onToggleProvider,
  onOpenPreset,
  onOpenCreate,
}: AdminChatModelsProviderSectionsProps) {
  const ct = useAdminModelsT();
  return (
    <>
      <section className={styles.providerSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>{ct("预置供应商")}</h2>
            <p>{ct("常用模型厂商一键配置；未配置的卡片会自动填入官方地址与常用模型。")}</p>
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
                <span className={`${styles.providerLogo} ${styles.icon0}`}>{ct("环")}</span>
                <div className={styles.providerTitle}>
                  <b>{ct("环境变量")}</b>
                  <span>{ct("OpenAI 兼容 · 兜底供应商")}</span>
                </div>
                <span className={`${styles.badge} ${
                  envFallbackActive ? styles.badgeGreen : styles.badgeNeutral
                }`}>
                  {envFallbackActive ? ct("当前使用") : ct("备用")}
                </span>
              </div>
              <dl className={styles.providerInfoList}>
                <div><dt>Base URL</dt><dd title={env.baseUrl ?? ""}>{env.baseUrl || ct("未设置")}</dd></div>
                <div><dt>{ct("模型")}</dt><dd>{env.modelName ?? ct("环境默认模型")}</dd></div>
                <div><dt>{ct("管理方式")}</dt><dd>{ct("由环境变量管理")}</dd></div>
              </dl>
              <div className={styles.providerCardFoot}>
                <span className={styles.kindPill}>openai</span>
                <span className={styles.spacer} />
                <span className={styles.envReadonly}>
                  {envFallbackActive ? ct("环境变量兜底生效") : ct("数据库供应商优先")}
                </span>
              </div>
            </article>
          ) : null}
          {presetEntries.map(({ preset, provider }) => (
            <PresetProviderCard
              key={preset.key}
              preset={preset}
              provider={provider}
              probePending={probePending}
              onProbe={onProbeRow}
              onConfigure={onOpenEdit}
              onDelete={onSetDeleting}
              onToggle={onToggleProvider}
              onCreatePreset={onOpenPreset}
            />
          ))}
        </div>
      </section>

      <section className={styles.providerSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>{ct("自定义供应商")}</h2>
            <p>{ct("接入其他 OpenAI 兼容模型服务；保存后模型会进入可用模型池。")}</p>
          </div>
          <Button size="sm" data-testid="provider-new" onClick={onOpenCreate}>
            <Icon path={icons.plus} size={13} />
            {ct("自定义供应商")}
          </Button>
        </div>
        {customProviders.length > 0 ? (
          <div className={styles.providerToolbar}>
            <div className={styles.search}>
              <SearchIcon />
              <input
                data-testid="provider-search"
                placeholder={ct("搜索自定义供应商或模型")}
                aria-label={ct("搜索自定义供应商或模型")}
                value={search}
                onChange={(event) => onSearchChange(event.target.value)}
              />
            </div>
            <span className={styles.count}>{ct("共 {n} 个", { n: filtered.length })}</span>
          </div>
        ) : null}

        {isLoading ? <Loading label={ct("载入供应商…")} /> : isError ? (
          <ErrorState message={ct("供应商加载失败")} onRetry={onRetry} />
        ) : customProviders.length === 0 ? (
          <div className={styles.providerEmpty} data-testid="provider-empty">
            <span className={styles.providerEmptyIcon}><Icon path={icons.package} size={26} /></span>
            <b>{ct("暂无自定义供应商")}</b>
            <p>{ct("点击右上角「自定义供应商」添加，或直接在上方配置预置供应商。")}</p>
          </div>
        ) : filtered.length === 0 ? (
          <Empty
            title={ct("没有匹配的供应商")}
            hint={ct("换个关键词试试。")}
            action={{ label: ct("清除搜索"), onClick: () => onSearchChange("") }}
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
                  onClick={() => onOpenEdit(row)}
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
                      <dd title={row.baseUrl}>{row.baseUrl || ct("未设置")}</dd>
                    </div>
                    <div>
                      <dt>API Key</dt>
                      <dd className={row.configured ? "" : styles.infoEmpty}>
                        {row.configured ? ct("已配置") : ct("未配置")}
                      </dd>
                    </div>
                    <div>
                      <dt>{ct("模型")}</dt>
                      <dd>
                        {row.models.length
                          ? ct("{n} 个模型", { n: row.models.length })
                          : ct("暂无模型")}
                      </dd>
                    </div>
                    {row.note ? (
                      <div>
                        <dt>{ct("备注")}</dt>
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
                        label={ct("激活 {name}", { name: row.name })}
                        testId="provider-toggle"
                        onChange={(next) => onToggleProvider(row, next)}
                      />
                      <button
                        type="button"
                        className={styles.iconBtn}
                        data-testid="provider-probe"
                        aria-label={ct("测试连接")}
                        title={ct("测试连接")}
                        disabled={probePending}
                        onClick={() => onProbeRow(row)}
                      >
                        <Icon path={icons.spark} size={14} />
                      </button>
                      <button
                        type="button"
                        className={styles.iconBtn}
                        aria-label={ct("配置")}
                        title={ct("配置")}
                        onClick={() => onOpenEdit(row)}
                      >
                        <Icon path={icons.edit} size={14} />
                      </button>
                      <button
                        type="button"
                        className={`${styles.iconBtn} ${styles.iconDanger}`}
                        data-testid="provider-delete"
                        aria-label={ct("删除")}
                        title={ct("删除")}
                        onClick={() => onSetDeleting(row)}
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
    </>
  );
}
