/** Admin → 向量模型服务面板。 */

import { useState } from "react";
import type { ModelServiceRow } from "@/lib/api/wire";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import {
  useModelServices,
  useSaveModelFamilySettings,
} from "@/features/admin/api";
import styles from "./AdminConfig.module.css";
import {
  type DrawerState,
  ServiceCard,
  familyLoadingError,
  messageOf,
} from "./AdminModelFamilyPanels";
import { ModelServiceDrawer } from "./ModelServiceDrawer";

export function EmbeddingModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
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
        onSuccess: () => onNotice(ct("已切换到「{name}」", { name: service.name })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.poolSection} data-testid="embedding-model-pool">
        <div className={styles.poolHeader}>
          <div className={styles.poolTitleRow}>
            <h3>{ct("可用向量模型")}</h3>
          </div>
          <span className={`${styles.badge} ${styles.badgeGreen}`}>
            {ct("{n} 个模型", {
              n: groups.reduce((sum, group) => sum + group.models.length, 0),
            })}
          </span>
        </div>
        <p className={styles.poolDesc}>
          {ct("知识库与检索使用下列向量模型；配置向量服务后可在服务卡片中指定当前服务。 Local Hash 仅为本地 token 哈希（local-hash，非语义），dense / hybrid 不具备语义理解。")}
        </p>
        {items.some((item) =>
          item.serviceId === currentId && item.embeddingStrategy === "local-hash") ? (
          <p className={`${styles.poolDesc}`} data-testid="embedding-local-hash-note">
            {ct("当前启用的是 Local Hash（local-hash，非语义）：只做词面哈希， 不建议作为生产语义检索方案。")}
          </p>
        ) : null}
        {groups.length === 0 ? (
          <p className={styles.poolEmpty}>{ct("暂无可用的向量模型配置。")}</p>
        ) : (
          <div className={styles.poolList}>
            {groups.map((group) => (
              <div key={group.name} className={styles.poolGroup}>
                <div className={styles.poolGroupHead}>
                  <b>{group.name}</b>
                  <span className={styles.kindPill}>embedding</span>
                  <span className={styles.spacer} />
                  <span className={styles.poolGroupCount}>
                    {ct("{n} 个模型", { n: group.models.length })}
                  </span>
                </div>
                <div className={styles.poolModels}>
                  {group.models.map((model) => (
                    <div key={model} className={styles.poolModelRow}>
                      <b>{model}</b>
                      <div className={styles.poolTags}>
                        <span className={styles.tagText}>{ct("向量")}</span>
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
            <h2>{ct("向量服务")}</h2>
            <p>
              {ct("管理知识库使用的 embedding 服务；支持 OpenAI 兼容语义向量服务， 以及本地 local-hash 哈希向量（非语义，仅开发/测试）。")}
            </p>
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
            <b>{ct("添加自定义服务")}</b>
            <small>{ct("接入 OpenAI 兼容服务")}</small>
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
