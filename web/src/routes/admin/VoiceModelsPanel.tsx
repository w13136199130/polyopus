/** Admin → 语音模型服务面板。 */

import { useState } from "react";
import { Button, Switch } from "@/components/ui";
import type { ModelServiceRow } from "@/lib/api/wire";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import {
  useModelServices,
  useSaveModelFamilySettings,
  useUpdateModelService,
} from "@/features/admin/api";
import styles from "./AdminConfig.module.css";
import {
  type DrawerState,
  familyLoadingError,
  messageOf,
} from "./AdminModelFamilyPanels";
import { ModelServiceDrawer } from "./ModelServiceDrawer";

function VoiceServiceCard({
  service,
  family,
  current,
  onConfigure,
  onSetCurrent,
  onNotice,
  onError,
}: {
  service: ModelServiceRow;
  family: "voice_stt" | "voice_tts";
  current: boolean;
  onConfigure: (service: ModelServiceRow) => void;
  onSetCurrent: (service: ModelServiceRow) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
  const update = useUpdateModelService();
  const initial = service.name.trim().slice(0, 1).toUpperCase() || "V";
  const kindCode = service.providerKey.replace(/_/g, " ").toUpperCase();
  const unsupported = service.supported === false;
  const freeLabel = unsupported
    ? null
    : !service.requiresKey || service.providerKey === "tencent_cloud"
      ? ct("免费")
      : service.providerKey === "xiaomi_mimo" && family === "voice_tts"
        ? ct("限时免费")
        : null;
  const free = Boolean(freeLabel);
  const canUse = service.enabled && service.configured && !unsupported;

  function toggleEnabled(next: boolean) {
    update.mutate(
      {
        serviceId: service.serviceId,
        family,
        enabled: next,
      },
      {
        onSuccess: () =>
          onNotice(next
            ? ct("已启用「{name}」", { name: service.name })
            : ct("已停用「{name}」", { name: service.name })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <article
      className={`${styles.voiceCard} ${
        current && service.enabled ? styles.voiceCardCurrent : ""
      }`}
      data-testid="model-service-card"
      data-service-key={service.providerKey}
    >
      <div className={styles.voiceCardHead}>
        <span className={`${styles.providerLogo} ${styles.icon0}`}>{initial}</span>
        <div className={styles.voiceCardTitle}>
          <b title={service.name}>{service.name}</b>
          <span>{kindCode}</span>
        </div>
        <div className={styles.voiceBadges}>
          {unsupported ? (
            <span className={`${styles.badge} ${styles.badgeNeutral}`}>{ct("暂不支持")}</span>
          ) : null}
          {!unsupported && !service.enabled && service.configured ? (
            <span className={`${styles.badge} ${styles.badgeNeutral}`}>{ct("未启用")}</span>
          ) : null}
          {current && service.enabled ? (
            <span className={`${styles.badge} ${styles.badgeGreen}`}>{ct("✓ 当前")}</span>
          ) : null}
          {freeLabel ? (
            <span className={`${styles.badge} ${styles.badgeGreen}`}>{freeLabel}</span>
          ) : null}
          {service.configured ? null : (
            <span className={`${styles.badge} ${styles.badgeNeutral}`}>{ct("未配置")}</span>
          )}
          {service.configured && service.enabled && !current && !free ? (
            <span className={`${styles.badge} ${styles.badgeGreen}`}>{ct("已配置")}</span>
          ) : null}
        </div>
      </div>
      <p className={styles.voiceCardDesc}>
        {unsupported
          ? service.unsupportedReason
            || service.description
            || ct("{name} 暂不支持。", { name: service.name })
          : service.description || ct("{name} 语音服务。", { name: service.name })}
      </p>
      <div className={styles.voiceCardFoot}>
        {service.configured && !unsupported ? (
          <span
            className={styles.serviceToggle}
            onClick={(event) => event.stopPropagation()}
          >
            <Switch
              checked={service.enabled}
              label={ct("启用 {name}", { name: service.name })}
              testId={`model-service-toggle-${service.providerKey}`}
              onChange={toggleEnabled}
            />
          </span>
        ) : null}
        <span className={styles.spacer} />
        {current && service.enabled && !unsupported ? (
          <Button size="sm" variant="secondary" disabled>{ct("使用中")}</Button>
        ) : null}
        {!current && canUse ? (
          <Button
            size="sm"
            variant="outline"
            data-testid={`model-service-current-${service.providerKey}`}
            onClick={() => onSetCurrent(service)}
          >
            {ct("设为当前")}
          </Button>
        ) : null}
        {!service.builtin && !unsupported ? (
          <Button
            size="sm"
            variant={canUse ? "outline" : "primary"}
            data-testid={`model-service-configure-${service.providerKey}`}
            onClick={() => onConfigure(service)}
          >
            {ct("配置")}
          </Button>
        ) : null}
      </div>
    </article>
  );
}

export function VoiceModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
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
    ?? sttItems.find(
      (item) => item.supported !== false && item.providerKey === "browser" && item.enabled,
    )?.serviceId
    ?? null;
  const ttsCurrent = ttsSettings?.defaultServiceId
    ?? ttsItems.find(
      (item) => item.supported !== false && item.providerKey === "browser" && item.enabled,
    )?.serviceId
    ?? null;

  const loading = familyLoadingError(sttQuery, "语音服务")
    ?? familyLoadingError(ttsQuery, "语音服务");
  if (loading) return loading;

  function setCurrent(family: "voice_stt" | "voice_tts", service: ModelServiceRow) {
    save.mutate(
      { family, defaultServiceId: service.serviceId },
      {
        onSuccess: () => onNotice(ct("已切换到「{name}」", { name: service.name })),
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
        <div className={styles.voiceSectionHead}>
          <h2>{ct("语音输入 (STT)")}</h2>
        </div>
        <div className={styles.voiceGrid}>
          {sttItems.map((service) => (
            <VoiceServiceCard
              key={service.serviceId}
              service={service}
              family="voice_stt"
              current={sttCurrent === service.serviceId}
              onNotice={onNotice}
              onError={onError}
              onConfigure={(target) => openConfig("voice_stt", target)}
              onSetCurrent={(target) => setCurrent("voice_stt", target)}
            />
          ))}
        </div>
      </section>
      <section className={styles.serviceSection} data-testid="voice-tts-section">
        <div className={styles.voiceSectionHead}>
          <h2>{ct("语音朗读 (TTS)")}</h2>
        </div>
        <div className={styles.voiceGrid}>
          {ttsItems.map((service) => (
            <VoiceServiceCard
              key={service.serviceId}
              service={service}
              family="voice_tts"
              current={ttsCurrent === service.serviceId}
              onNotice={onNotice}
              onError={onError}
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
