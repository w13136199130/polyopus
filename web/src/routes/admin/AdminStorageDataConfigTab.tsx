/** Admin data configuration: SQLite (read-only default) and PostgreSQL profiles. */

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Dialog } from "@/components/ui";
import {
  useAdminApp,
  useSaveAppConfig,
} from "@/features/admin/api";
import type { StorageSnapshot } from "@/lib/api/wire";
import { adminOpsText, useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminConfig.module.css";

type DbKind = "sqlite" | "postgresql";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : adminOpsText("操作失败");
}

function maskDsn(url: string): string {
  if (!url || !url.includes("://") || !url.includes("@")) return url;
  const index = url.indexOf("://");
  const scheme = url.slice(0, index);
  const rest = url.slice(index + 3);
  const at = rest.lastIndexOf("@");
  const credentials = rest.slice(0, at);
  const host = rest.slice(at + 1);
  const user = credentials.split(":", 1)[0];
  return `${scheme}://${user}:***@${host}`;
}

export function AdminStorageDataConfigTab({
  snapshot,
  onOpenMigration,
  onNotice,
  onError,
}: {
  snapshot?: StorageSnapshot;
  onOpenMigration: (sub: "full" | "rollback") => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const queryClient = useQueryClient();
  const appQuery = useAdminApp();
  const saveAppConfig = useSaveAppConfig();
  const rawConfig = appQuery.data?.config.raw;
  const runtimeDriver: DbKind = snapshot?.database?.driver === "postgresql"
    ? "postgresql" : "sqlite";
  const configuredDriver: DbKind = (
    rawConfig?.database?.driver
    || snapshot?.database?.configuredDriver
    || runtimeDriver
  ) === "postgresql" ? "postgresql" : "sqlite";
  const configuredSqlite = String(
    rawConfig?.database?.sqlite_path
      || snapshot?.database?.configuredSqlitePath
      || snapshot?.database?.sqlitePath
      || snapshot?.db.path
      || "",
  );
  const configuredPostgres = String(
    rawConfig?.database?.url || snapshot?.database?.postgresUrl || "",
  );
  const configuredPostgresMasked = String(
    rawConfig?.database?.urlMasked
      || snapshot?.database?.postgresUrlMasked
      || (configuredPostgres ? maskDsn(configuredPostgres) : ""),
  );
  const postgresConfigured = Boolean(
    rawConfig?.database?.urlConfigured
      ?? configuredPostgres
      ?? snapshot?.database?.postgresConfigured,
  );
  const runtimeSqlitePath = snapshot?.database?.sqlitePath
    || snapshot?.db.path || "";
  const runtimePostgres = snapshot?.database?.runtimePostgresUrlMasked
    || snapshot?.database?.postgresUrlMasked || "";
  const restartRequired = Boolean(snapshot?.database?.restartRequired);
  const [editing, setEditing] = useState<DbKind | null>(null);
  const [viewing, setViewing] = useState<DbKind | null>(null);
  const [leavePromptOpen, setLeavePromptOpen] = useState(false);
  const [postgresDraft, setPostgresDraft] = useState("");
  const postgresDirty = editing === "postgresql"
    && postgresDraft.trim() !== "";

  function openDetails(kind: DbKind) {
    setViewing(kind);
  }

  function openPostgresEdit() {
    if (!rawConfig) return;
    setPostgresDraft("");
    setEditing("postgresql");
    setLeavePromptOpen(false);
  }

  function closePostgresEdit(force = false) {
    if (!force && postgresDirty) {
      setLeavePromptOpen(true);
      return;
    }
    setEditing(null);
    setLeavePromptOpen(false);
  }

  async function savePostgresProfile() {
    if (!rawConfig) return false;
    try {
      await saveAppConfig.mutateAsync({
        ...rawConfig,
        database: {
          ...rawConfig.database,
          url: postgresDraft.trim(),
        },
      });
      await queryClient.invalidateQueries({ queryKey: ["admin-storage"] });
      onNotice(ct("已保存数据库连接配置，重启服务后生效"));
      closePostgresEdit(true);
      return true;
    } catch (error) {
      onError(messageOf(error));
      return false;
    }
  }

  function profileStatus(kind: DbKind): { label: string; tone: string } {
    if (runtimeDriver === kind) {
      return { label: ct("当前运行"), tone: styles.badgeGreen };
    }
    if (configuredDriver === kind && restartRequired) {
      return { label: ct("待重启生效"), tone: styles.badgeAmber };
    }
    const configured = kind === "sqlite" ? Boolean(configuredSqlite) : postgresConfigured;
    if (configured) return { label: ct("已配置"), tone: styles.badgeBlue };
    return { label: ct("未配置"), tone: styles.badgeNeutral };
  }

  const sqliteStatus = profileStatus("sqlite");
  const postgresStatus = profileStatus("postgresql");
  const runtimeLabel = runtimeDriver === "postgresql" ? "PostgreSQL" : "SQLite";
  const runtimeDetail = runtimeDriver === "postgresql"
    ? (runtimePostgres || "—")
    : (runtimeSqlitePath || "—");
  const detailTitle = viewing === "postgresql"
    ? ct("PostgreSQL 运行数据库详情")
    : ct("SQLite 运行数据库详情");
  const detailStatus = viewing === "postgresql" ? postgresStatus : sqliteStatus;
  const detailValue = viewing === "postgresql"
    ? (postgresConfigured
      ? (configuredPostgresMasked || "postgresql://***")
      : ct("尚未配置连接串"))
    : (configuredSqlite || "—");

  return (
    <>
      <section className={styles.storageTypesSection}>
        <div className={styles.storageTypesHead}>
          <h2>{ct("数据配置")}</h2>
          <p>{ct("SQLite 是默认单机数据库且仅作为回滚目标，不可调整；PostgreSQL 连接配置可编辑。切换当前运行数据库请使用「迁移与回滚」。")}</p>
        </div>

        <div
          className={`${styles.dataConfigBanner} ${
            restartRequired ? styles.dataConfigWarn : ""
          }`}
          data-testid="data-config-runtime-banner"
        >
          <div className={styles.dataConfigBannerMain}>
            <span className={styles.migrationMuted}>
              {ct("当前实际运行数据库")}
            </span>
            <b>{runtimeLabel}</b>
            <code>{runtimeDetail}</code>
          </div>
          {restartRequired ? (
            <span className={`${styles.badge} ${styles.badgeAmber}`}>
              {ct("配置已保存，重启服务后生效")}
            </span>
          ) : null}
        </div>

        <div className={styles.dataConfigGrid}>
          <article
            className={`${styles.dataConfigCard} ${
              runtimeDriver === "sqlite" ? styles.dataConfigCardActive : ""
            }`}
            data-testid="data-config-card-sqlite"
            role="button"
            tabIndex={0}
            onClick={() => openDetails("sqlite")}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                openDetails("sqlite");
              }
            }}
          >
            <div className={styles.dataConfigHead}>
              <span className={`${styles.providerLogo} ${styles.icon3}`}>S</span>
              <div className={styles.dataConfigTitle}>
                <b>{ct("SQLite 运行数据库")}</b>
                <div className={styles.dataConfigBadges}>
                  <span className={`${styles.badge} ${styles.badgeGreen}`}>
                    {ct("默认")}
                  </span>
                  <span className={`${styles.badge} ${sqliteStatus.tone}`}>
                    {sqliteStatus.label}
                  </span>
                </div>
              </div>
            </div>
            <p className={styles.dataConfigDesc}>
              {ct("单文件本地数据库，默认用于单机部署，同时作为回滚目标；路径固定，不支持调整。")}
            </p>
            <div className={styles.dataConfigFoot}>
              <Button
                size="sm"
                variant="outline"
                data-testid="data-config-sqlite-details"
                onClick={(event) => {
                  event.stopPropagation();
                  openDetails("sqlite");
                }}
              >
                {ct("查看详情")}
              </Button>
              <span className={styles.spacer} />
              {runtimeDriver === "postgresql" ? (
                <Button
                  size="sm"
                  data-testid="data-config-sqlite-switch"
                  onClick={(event) => {
                    event.stopPropagation();
                    onOpenMigration("rollback");
                  }}
                >
                  {ct("回滚到 SQLite")}
                </Button>
              ) : null}
            </div>
          </article>

          <article
            className={`${styles.dataConfigCard} ${
              runtimeDriver === "postgresql" ? styles.dataConfigCardActive : ""
            }`}
            data-testid="data-config-card-postgresql"
            role="button"
            tabIndex={0}
            onClick={() => openDetails("postgresql")}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                openDetails("postgresql");
              }
            }}
          >
            <div className={styles.dataConfigHead}>
              <span className={`${styles.providerLogo} ${styles.icon1}`}>P</span>
              <div className={styles.dataConfigTitle}>
                <b>{ct("PostgreSQL 运行数据库")}</b>
                <div className={styles.dataConfigBadges}>
                  <span className={`${styles.badge} ${styles.badgeBlue}`}>
                    {ct("外部数据库")}
                  </span>
                  <span className={`${styles.badge} ${postgresStatus.tone}`}>
                    {postgresStatus.label}
                  </span>
                </div>
              </div>
            </div>
            <p className={styles.dataConfigDesc}>
              {ct("PostgreSQL 多实例数据库；可配置连接串，并通过完整热迁移切换为当前运行数据库。")}
            </p>
            <div className={styles.dataConfigFoot}>
              <Button
                size="sm"
                variant="outline"
                data-testid="data-config-postgresql-details"
                onClick={(event) => {
                  event.stopPropagation();
                  openDetails("postgresql");
                }}
              >
                {ct("查看详情")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="data-config-postgresql-edit"
                disabled={!rawConfig}
                onClick={(event) => {
                  event.stopPropagation();
                  openPostgresEdit();
                }}
              >
                {ct("配置 PostgreSQL")}
              </Button>
              <span className={styles.spacer} />
              {runtimeDriver === "sqlite" ? (
                <Button
                  size="sm"
                  data-testid="data-config-postgresql-switch"
                  disabled={!postgresConfigured}
                  onClick={(event) => {
                    event.stopPropagation();
                    onOpenMigration("full");
                  }}
                >
                  {ct("迁移到 PostgreSQL")}
                </Button>
              ) : null}
            </div>
          </article>
        </div>
      </section>

      <Dialog
        open={viewing !== null}
        onOpenChange={(open) => {
          if (!open) setViewing(null);
        }}
        title={detailTitle}
        description={ct("当前数据库配置与运行状态详情。")}
        width={560}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setViewing(null)}>
              {ct("关闭")}
            </Button>
            {viewing === "postgresql" ? (
              <Button
                onClick={() => {
                  const target = viewing;
                  setViewing(null);
                  if (target === "postgresql") openPostgresEdit();
                }}
              >
                {ct("配置 PostgreSQL")}
              </Button>
            ) : null}
          </>
        )}
      >
        <div className={styles.dataConfigDetailList}>
          <div className={styles.dataConfigDetailRow}>
            <span>{ct("数据库类型")}</span>
            <b>{viewing === "postgresql" ? "PostgreSQL" : "SQLite"}</b>
          </div>
          <div className={styles.dataConfigDetailRow}>
            <span>{ct("状态")}</span>
            <b>{detailStatus.label}</b>
          </div>
          <div className={styles.dataConfigDetailRow}>
            <span>{viewing === "postgresql"
              ? ct("PostgreSQL 连接串") : ct("SQLite 文件")}</span>
            <code className={styles.dataConfigValue}>{detailValue}</code>
          </div>
          <p className={styles.dataConfigDesc}>
            {viewing === "postgresql"
              ? ct("PostgreSQL 多实例数据库；可配置连接串，并通过完整热迁移切换为当前运行数据库。")
              : ct("单文件本地数据库，默认用于单机部署，同时作为回滚目标；路径固定，不支持调整。")}
          </p>
        </div>
      </Dialog>

      <Dialog
        open={leavePromptOpen}
        onOpenChange={(open) => {
          if (!open) setLeavePromptOpen(false);
        }}
        title={ct("有未保存的更改")}
        width={430}
        footerVariant="plain"
        footer={(
          <>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setLeavePromptOpen(false)}
            >
              {ct("继续编辑")}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              data-testid="data-config-discard"
              onClick={() => closePostgresEdit(true)}
            >
              {ct("放弃更改")}
            </Button>
            <Button
              size="sm"
              data-testid="data-config-save-and-close"
              loading={saveAppConfig.isPending}
              onClick={() => {
                void savePostgresProfile().then((saved) => {
                  if (!saved) setLeavePromptOpen(false);
                });
              }}
            >
              {ct("保存并退出")}
            </Button>
          </>
        )}
      >
        <div className={styles.unsavedPrompt}>
          <span className={styles.unsavedPromptIcon}>!</span>
          <div className={styles.unsavedPromptBody}>
            <b>{ct("PostgreSQL 连接配置尚未保存")}</b>
            <p>
              {ct("退出会丢失本次输入；可保存后再退出，或放弃更改。")}
            </p>
          </div>
        </div>
      </Dialog>

      <Dialog
        open={editing === "postgresql" && !leavePromptOpen}
        onOpenChange={(open) => {
          if (!open) closePostgresEdit();
        }}
        title={ct("配置 PostgreSQL 数据库")}
        description={ct("保存只修改连接配置，不会迁移已有数据；连接串会加密保存在 config.json 中，界面仅脱敏显示。切换当前运行数据库请使用「迁移与回滚」，保存后需重启服务生效。")}
        width={560}
        footer={(
          <>
            <Button variant="secondary" onClick={() => closePostgresEdit()}>
              {ct("取消")}
            </Button>
            <Button
              data-testid="data-config-save"
              loading={saveAppConfig.isPending}
              onClick={() => void savePostgresProfile()}
            >
              {ct("保存")}
            </Button>
          </>
        )}
      >
        <label className={styles.field}>
          <span>{ct("PostgreSQL 连接串")}</span>
          <input
            data-testid="data-config-postgresql-url"
            type="password"
            autoComplete="off"
            value={postgresDraft}
            placeholder={configuredPostgresMasked || "postgresql://user:pass@127.0.0.1:5432/polyopus"}
            onChange={(event) => setPostgresDraft(event.target.value)}
          />
          <p className={styles.hint}>
            {ct("连接串已加密保存并脱敏显示；留空保持已保存连接串不变，填写完整连接串将覆盖保存。")}
          </p>
        </label>
      </Dialog>
    </>
  );
}
