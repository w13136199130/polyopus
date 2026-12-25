/** Admin → 搜索模型服务面板。 */

import { useState } from "react";
import { Empty } from "@/components/ui";
import icons from "@/layouts/icons";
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
  TitleIcon,
  familyLoadingError,
  messageOf,
} from "./AdminModelFamilyPanels";
import { ModelServiceDrawer } from "./ModelServiceDrawer";

export function SearchModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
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
  const currentLabel = current?.name ?? ct("内置搜索");

  const loading = familyLoadingError(query, "搜索服务");
  if (loading) return loading;

  function setCurrent(service: ModelServiceRow) {
    save.mutate(
      { family: "search", defaultServiceId: service.serviceId },
      {
        onSuccess: () => onNotice(ct("当前搜索源已切换为「{name}」", { name: service.name })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.searchCurrent} data-testid="search-current">
        <span className={styles.searchCurrentIcon}><TitleIcon path={icons.search} /></span>
        <div>
          <b>{ct("当前搜索源：{name}", { name: currentLabel })}</b>
          <p>
            {current
              ? ct("聊天中会优先使用当前第三方搜索服务。")
              : ct("未配置第三方搜索服务时，仍可使用内置搜索；配置后可设为当前。")}
          </p>
        </div>
      </section>
      <section className={styles.serviceSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>{ct("搜索服务")}</h2>
            <p>{ct("管理网络搜索提供商的凭证与模型；已配置 0 个时使用内置搜索。")}</p>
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
          <Empty title={ct("暂无搜索服务")} hint={ct("稍后再试或检查模型服务配置。")} />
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
