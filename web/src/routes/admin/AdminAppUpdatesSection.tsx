import { Button, Switch } from "@/components/ui";
import type { Dispatch, SetStateAction } from "react";
import type { useCheckUpdate } from "@/features/admin/api";
import { useAdminOpsT } from "@/lib/adminOpsI18n";
import styles from "./AdminApp.module.css";
import {
  ICON_INFO, ICON_REFRESH, ICON_SPARK, ICONS, SvgIcon, TabIntro,
} from "./AdminAppShared";

export function AdminAppUpdatesSection({
  stableOnly, setStableOnly, update, checkUpdate, runUpdateCheck,
}: {
  stableOnly: boolean;
  setStableOnly: Dispatch<SetStateAction<boolean>>;
  update: {
    currentVersion: string;
    latestVersion: string;
    updateAvailable: boolean;
    note: string;
  };
  checkUpdate: ReturnType<typeof useCheckUpdate>;
  runUpdateCheck: () => void;
}) {
  const ct = useAdminOpsT();
  return (
    <>
                <TabIntro
                  icon={ICONS.updates}
                  title={ct("版本与更新（在线检查未接入）")}
                  subtitle={ct("当前版本与手动升级说明；在线检查更新/一键升级尚未接入。")}
                />
                <div className={styles.updateLayout}>
                  <div className={styles.updateCard}>
                    <div className={styles.updateCardHead}>
                      <span className={styles.sectionHeadIcon}>
                        <SvgIcon path={ICON_SPARK} size={16} />
                      </span>
                      <div>
                        <h3>{ct("版本升级")}</h3>
                        <p>{ct("检查是否有新版本；当前版本通过更新代码或重新安装后重启升级。")}</p>
                      </div>
                    </div>
                    <div className={styles.toggleBlock}>
                      <div className={styles.toggleLine}>
                        <span>{ct("只更新稳定版（自动检查未接入，不生效）")}</span>
                        <Switch
                          label={ct("只更新稳定版")}
                          testId="app-update-stable-only"
                          checked={stableOnly}
                          disabled
                          onChange={setStableOnly}
                        />
                      </div>
                      <p>{ct("在线检查与自动更新尚未接入；当前开关仅占位，不会触发检查或升级。")}</p>
                    </div>
                    <div className={styles.versionGrid}>
                      <div className={styles.versionBox}>
                        <span>{ct("当前版本")}</span>
                        <b>{update.currentVersion}</b>
                      </div>
                      <div className={styles.versionBox}>
                        <span>{ct("最新版本")}</span>
                        <b>{update.latestVersion || ct("未接入")}</b>
                      </div>
                    </div>
                    <div className={styles.warnBanner} data-testid="app-update-not-integrated">
                      <span className={styles.infoBannerIcon}>
                        <SvgIcon path={ICON_INFO} size={14} />
                      </span>
                      <span>
                        {update.updateAvailable
                          ? ct("发现新版本 {version}", { version: update.latestVersion })
                          : update.note}
                      </span>
                    </div>
                    <div className={styles.actionRow}>
                      <Button
                        size="sm"
                        variant="outline"
                        data-testid="app-update-check"
                        loading={checkUpdate.isPending}
                        onClick={runUpdateCheck}
                      >
                        <SvgIcon path={ICON_REFRESH} size={13} />
                        {ct("检查更新（未接入）")}
                      </Button>
                    </div>
                  </div>

                  <div className={styles.updateCard}>
                    <div className={styles.updateCardHead}>
                      <span className={styles.sectionHeadIcon}>
                        <SvgIcon path={ICON_INFO} size={16} />
                      </span>
                      <div>
                        <h3>{ct("按安装方式更新")}</h3>
                        <p>{ct("若不能使用一键升级，请按你的安装方式选择下方命令。升级后请重启服务。")}</p>
                      </div>
                    </div>
                    <div className={styles.infoBanner}>
                      <span className={styles.infoBannerIcon}>
                        <SvgIcon path={ICON_INFO} size={14} />
                      </span>
                      <span>
                        {ct("升级不会清空本机数据：用户账号、专家、对话、记忆、通道、模型配置等均保留在 data 目录中；升级前建议先创建一个备份。")}
                      </span>
                    </div>
                    <div>
                      <div className={styles.updateBlock}>
                        <b>{ct("源码安装")}</b>
                        <p>{ct("从 Git 源码 / editable 安装时，拉取最新代码并同步依赖后重启：")}</p>
                        <pre className={styles.codeBlock}>{`git pull
uv sync
uv run poly serve`}</pre>
                      </div>
                      <div className={styles.updateBlock}>
                        <b>{ct("pip 安装")}</b>
                        <p>{ct("若使用 pip 安装到当前 Python 环境，可升级包本身：")}</p>
                        <pre className={styles.codeBlock}>{`pip install -U polyopus
poly serve`}</pre>
                      </div>
                      <div className={styles.updateBlock}>
                        <b>{ct("控制台更新")}</b>
                        <p>
                          {ct("当前版本尚未接入在线一键升级；请按上方方式升级后重启服务， 并在「备份与恢复」中确认备份可用。")}
                        </p>
                      </div>
                    </div>
                  </div>
                </div>
    </>
  );
}
