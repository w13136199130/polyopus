/** Admin → 生成模型服务面板。 */

import { useEffect, useMemo, useState } from "react";
import { Button, Switch } from "@/components/ui";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import {
  useModelServices,
  useSaveModelFamilySettings,
} from "@/features/admin/api";
import styles from "./AdminConfig.module.css";
import {
  type DrawerState,
  ServiceCard,
  configString,
  familyLoadingError,
  messageOf,
} from "./AdminModelFamilyPanels";
import { ModelServiceDrawer } from "./ModelServiceDrawer";

export function GenerationModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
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

  const imageRouteOptions = useMemo(
    () => items
      .filter((item) => item.supported !== false && item.configured && item.enabled)
      .flatMap((item) => {
        if (item.config.imageEnabled === false) return [];
        const configured = configString(item.config, "imageModel");
        const models = configured ? [configured] : item.models;
        return models.map((model) => ({
          value: `${item.serviceId}::${model}`,
          label: `${item.name} · ${model}`,
        }));
      }),
    [items],
  );
  const videoRouteOptions = useMemo(
    () => items
      .filter((item) => item.supported !== false && item.configured && item.enabled)
      .flatMap((item) => {
        if (item.config.videoEnabled === false) return [];
        const configured = configString(item.config, "videoModel");
        const models = configured ? [configured] : item.models;
        return models.map((model) => ({
          value: `${item.serviceId}::${model}`,
          label: `${item.name} · ${model}`,
        }));
      }),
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
        onSuccess: () => onNotice(ct("已保存生成模型路由")),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage}>
      <section className={styles.routeCard} data-testid="generation-route">
        <div className={styles.routeHead}>
          <div>
            <h2>{ct("生成工具路由")}</h2>
            <p>{ct("统一控制生成工具开关，并指定图片与视频请求默认使用的厂商实例。")}</p>
          </div>
          <Switch
            checked={enabled}
            label={ct("启用媒体生成")}
            testId="generation-enabled"
            onChange={setEnabled}
          />
        </div>
        <div className={styles.routeGrid}>
          <label className={styles.field}>
            <span>{ct("默认生图路由")}</span>
            <select
              data-testid="generation-image-route"
              value={imageRoute}
              onChange={(event) => setImageRoute(event.target.value)}
            >
              <option value="">{ct("未指定默认模型")}</option>
              {imageRouteOptions.map((option) => (
                <option key={option.value} value={option.value}>{option.label}</option>
              ))}
            </select>
          </label>
          <label className={styles.field}>
            <span>{ct("默认生视频路由")}</span>
            <select
              data-testid="generation-video-route"
              value={videoRoute}
              onChange={(event) => setVideoRoute(event.target.value)}
            >
              <option value="">{ct("未指定默认模型")}</option>
              {videoRouteOptions.map((option) => (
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
            {ct("刷新")}
          </Button>
          <Button
            size="sm"
            data-testid="generation-save"
            loading={save.isPending}
            onClick={saveRoutes}
          >
            {ct("保存路由")}
          </Button>
        </div>
      </section>
      <section className={styles.serviceSection}>
        <div className={styles.sectionHeader}>
          <div>
            <h2>{ct("生成模型厂商")}</h2>
            <p>{ct("像配置对话模型一样管理图片 / 视频生成厂商；凭证与模型统一保存。")}</p>
          </div>
          <Button
            size="sm"
            data-testid="model-service-add"
            onClick={() => setDrawer({
              open: true, creating: true, family: "generation", service: null,
            })}
          >
            {ct("＋ 添加服务商")}
          </Button>
        </div>
        <div className={styles.providerGrid}>
          {items.map((service) => (
            <ServiceCard
              key={service.serviceId}
              service={service}
              onNotice={onNotice}
              onError={onError}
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
