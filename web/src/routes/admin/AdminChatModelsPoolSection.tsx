/** Admin → 对话模型：可用模型池区块。 */

import { Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import styles from "./AdminConfig.module.css";
import {
  Icon,
  kindLabel,
  modelTags,
  type PoolGroup,
  type PoolModel,
} from "./AdminChatModelsHelpers";

export interface AdminChatModelsPoolSectionProps {
  pool: PoolGroup[];
  poolCount: number;
  defaultModelId: string | undefined;
  probingModel: string | null;
  updateModelPending: boolean;
  onSetProviderModelsEnabled: (
    providerId: string, providerName: string, enabled: boolean,
  ) => void;
  onSetDefaultModel: (model: PoolModel) => void;
  onToggleModel: (model: PoolModel, next: boolean) => void;
  onProbeModel: (model: PoolModel) => void;
  onOpenModelConfig: (model: PoolModel) => void;
}

export function AdminChatModelsPoolSection({
  pool,
  poolCount,
  defaultModelId,
  probingModel,
  updateModelPending,
  onSetProviderModelsEnabled,
  onSetDefaultModel,
  onToggleModel,
  onProbeModel,
  onOpenModelConfig,
}: AdminChatModelsPoolSectionProps) {
  const ct = useAdminModelsT();
  return (
    <section className={styles.poolSection} data-testid="model-pool">
      <div className={styles.poolHeader}>
        <div className={styles.poolTitleRow}>
          <h3>{ct("可用模型池")}</h3>
          <span
            className={styles.poolInfo}
            title={ct("默认模型优先取数据库供应商的启用模型；无可用数据库供应商时使用环境变量模型")}
          >
            i
          </span>
        </div>
        <span className={`${styles.badge} ${styles.badgeGreen}`}>
          {ct("{n} 个可用", { n: poolCount })}
        </span>
      </div>
      <p className={styles.poolDesc}>
        {ct("模型标签与上下文由下方模型配置决定；只有已激活的模型会被对话使用。数据库供应商优先，未配置可用模型时使用环境变量兜底。")}
      </p>
      {pool.length === 0 ? (
        <div className={styles.poolEmpty}>
          {ct("暂无可用模型。请在下方添加供应商并配置模型。")}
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
                    <span className={styles.poolWarn}>{ct("未配置凭证")}</span>
                  ) : null}
                  <span className={styles.spacer} />
                  <span className={styles.poolGroupCount}>
                    {ct("{active}/{total} 已激活", {
                      active: activeCount,
                      total: group.models.length,
                    })}
                  </span>
                  {group.env ? null : (
                    <button
                      type="button"
                      className={styles.poolBulkBtn}
                      data-testid={`pool-toggle-all-${group.providerId}`}
                      onClick={() => onSetProviderModelsEnabled(
                        group.providerId, group.provider, !allActive,
                      )}
                    >
                      {allActive ? ct("全部停用") : ct("全部激活")}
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
                              ? ct("当前默认模型 {name}", { name: model.name })
                              : ct("设为默认模型 {name}", { name: model.name })}
                            title={group.env
                              ? ct("环境变量兜底模型")
                              : !model.enabled
                                ? ct("请先激活模型")
                                : isDefault
                                  ? ct("当前默认模型")
                                  : ct("设为默认模型")}
                            disabled={group.env || !model.enabled || updateModelPending}
                            onClick={() => onSetDefaultModel(model)}
                          >
                            {isDefault ? "★" : "☆"}
                          </button>
                          <b className={styles.poolModelName} title={model.name}>
                            {group.provider} / {model.displayName || model.name}
                          </b>
                          {model.enabled ? null : (
                            <span className={styles.poolModelState}>{ct("未激活")}</span>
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
                              label={ct("激活模型 {name}", { name: model.name })}
                              testId={`model-activate-${model.modelId}`}
                              onChange={(next) => onToggleModel(model, next)}
                            />
                          )}
                          <div className={styles.poolModelActions}>
                            <button
                              type="button"
                              className={styles.iconBtn}
                              data-testid={`model-probe-${model.modelId}`}
                              aria-label={ct("测试模型 {name}", { name: model.name })}
                              title={ct("测试模型")}
                              disabled={probingModel === `${model.providerId}:${model.modelId}`}
                              onClick={() => onProbeModel(model)}
                            >
                              <Icon path={icons.spark} size={14} />
                            </button>
                            {group.env ? null : (
                              <button
                                type="button"
                                className={styles.iconBtn}
                                data-testid={`model-config-${model.modelId}`}
                                aria-label={ct("配置模型 {name}", { name: model.name })}
                                title={ct("配置模型")}
                                onClick={() => onOpenModelConfig(model)}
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
  );
}
