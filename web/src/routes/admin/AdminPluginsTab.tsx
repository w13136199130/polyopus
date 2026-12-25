/** Admin plugin console aligned with Octop: installed list, real marketplace,
 * detail drawer, reload and ZIP package installation. */

import { useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import {
  Button,
  Chip,
  Dialog,
  Drawer,
  Empty,
  ErrorState,
  Loading,
  Switch,
  Tabs,
  ViewToggle,
  type ViewMode,
} from "@/components/ui";
import {
  useInstallMarketPlugin,
  useInstallZipPlugin,
  usePluginMarket,
  usePlugins,
  useReloadPlugins,
  useTogglePlugin,
  useUninstallPlugin,
} from "@/features/plugins/api";
import { useCan } from "@/lib/auth/permissions";
import { useAdminOpsT } from "@/lib/adminOpsI18n";
import type { PluginMarketItem, PluginRow } from "@/lib/api/wire";
import icons from "@/layouts/icons";
import styles from "./AdminPlugins.module.css";

import {
  Icon, PluginIcon, formatInstalledAt, isEnabled, manifestHelp, messageOf,
  permissionLabel, statusText,
} from "./AdminPluginsHelpers";

export function AdminPluginsTab({
  onNotice,
  onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminOpsT();
  const canWrite = useCan("admin:write");
  const [params, setParams] = useSearchParams();
  const view: "installed" | "market" = params.get("sub") === "market"
    ? "market"
    : "installed";
  const setView = (next: "installed" | "market") => {
    const query = new URLSearchParams(params);
    if (next === "market") query.set("sub", "market");
    else query.delete("sub");
    setParams(query, { replace: true });
  };

  const installedQuery = usePlugins();
  const marketQuery = usePluginMarket();
  const togglePlugin = useTogglePlugin();
  const uninstallPlugin = useUninstallPlugin();
  const installMarket = useInstallMarketPlugin();
  const installZip = useInstallZipPlugin();
  const reloadPlugins = useReloadPlugins();

  const [viewMode, setViewMode] = useState<ViewMode>("card");
  const [overwrite, setOverwrite] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<PluginRow | null>(null);
  const [marketSearch, setMarketSearch] = useState("");
  const [category, setCategory] = useState("全部");
  const [zipPending, setZipPending] = useState<{
    filename: string;
    contentBase64: string;
  } | null>(null);
  const [zipSigner, setZipSigner] = useState("local");
  const [zipSignature, setZipSignature] = useState("");
  const zipInputRef = useRef<HTMLInputElement | null>(null);

  const plugins = useMemo(
    () => installedQuery.data?.items ?? [],
    [installedQuery.data],
  );
  const selectedPlugin = useMemo(
    () => plugins.find((plugin) => plugin.pluginId === selectedId) ?? null,
    [plugins, selectedId],
  );

  const market = marketQuery.data?.items ?? [];
  const categories = marketQuery.data?.categories ?? ["全部"];
  const filteredMarket = market.filter((item) => {
    if (category !== "全部" && item.category !== category) return false;
    const needle = marketSearch.trim().toLowerCase();
    if (!needle) return true;
    return `${item.name} ${item.id} ${item.description} ${item.category} ${item.tools.join(" ")}`
      .toLowerCase().includes(needle);
  });
  const installedCount = plugins.length;

  function installFromMarket(item: PluginMarketItem) {
    const overwriteExisting = overwrite || item.updateAvailable;
    installMarket.mutate(
      { pluginId: item.pluginId, overwrite: overwriteExisting },
      {
        onSuccess: (plugin) => onNotice(
          ct(item.updateAvailable ? "已更新插件「{name}」" : "已安装插件「{name}」", {
            name: plugin.name,
          }),
        ),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function togglePluginEnabled(plugin: PluginRow, next: boolean) {
    togglePlugin.mutate(
      { pluginId: plugin.pluginId, enabled: next },
      {
        onSuccess: () => onNotice(
          ct(next ? "已启用插件「{name}」" : "已停用插件「{name}」", {
            name: plugin.name,
          }),
        ),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function reloadAll() {
    reloadPlugins.mutate(undefined, {
      onSuccess: (data) => onNotice(ct("已重新加载 {n} 个插件", {
        n: data.items.length,
      })),
      onError: (error) => onError(messageOf(error)),
    });
  }

  function confirmUninstall() {
    if (!deleting) return;
    uninstallPlugin.mutate(deleting.pluginId, {
      onSuccess: () => {
        onNotice(ct("已卸载插件「{name}」", { name: deleting.name }));
        if (selectedId === deleting.pluginId) setSelectedId(null);
        setDeleting(null);
      },
      onError: (error) => onError(messageOf(error)),
    });
  }

  function chooseZip() {
    zipInputRef.current?.click();
  }

  function onZipSelected(file: File) {
    if (!file.name.toLowerCase().endsWith(".zip")) {
      onError(ct("请选择 .zip 插件包"));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || "");
      const encoded = result.includes(",") ? result.slice(result.indexOf(",") + 1) : "";
      if (!encoded) {
        onError(ct("读取 ZIP 文件失败"));
        return;
      }
      setZipSigner("local");
      setZipSignature("");
      setZipPending({ filename: file.name, contentBase64: encoded });
    };
    reader.onerror = () => onError(ct("读取 ZIP 文件失败"));
    reader.readAsDataURL(file);
    if (zipInputRef.current) zipInputRef.current.value = "";
  }

  const installingId = installMarket.isPending
    ? installMarket.variables?.pluginId
    : undefined;

  return (
    <div className={styles.page}>
      <section className={styles.shell}>
        <div className={styles.tabsBar}>
          <Tabs
            ariaLabel={ct("插件管理视图")}
            value={view}
            onChange={setView}
            size="lg"
            items={[
              {
                key: "installed",
                testId: "admin-plugin-tab-installed",
                label: (
                  <span className={styles.tabLabel}>
                    <Icon path={icons.puzzle} size={14} />
                    {ct("已安装插件")}
                  </span>
                ),
              },
              {
                key: "market",
                testId: "admin-plugin-tab-market",
                label: (
                  <span className={styles.tabLabel}>
                    <Icon path={icons.plug} size={14} />
                    {ct("插件市场")}
                  </span>
                ),
              },
            ]}
          />
        </div>

        {view === "installed" ? (
          <div className={styles.content}>
            <button
              type="button"
              className={styles.helpToggle}
              data-testid="admin-plugin-help-toggle"
              aria-expanded={helpOpen}
              onClick={() => setHelpOpen((open) => !open)}
            >
              <span className={styles.helpChevron} aria-hidden="true">
                {helpOpen ? "▾" : "▸"}
              </span>
              <Icon path={icons.book} size={14} />
              <b>{ct("如何开发并导入插件")}</b>
              <span className={styles.helpSummary}>
                {ct("使用 MCP 运行时声明 manifest，打包为 ZIP 后即可安装")}
              </span>
            </button>
            {helpOpen ? (
              <div className={styles.helpPanel} data-testid="admin-plugin-help">
                <div>
                  <b>{ct("1. 准备运行时")}</b>
                  <p>
                    {ct("插件是一个独立的 MCP stdio 或 HTTP 服务，不依赖宿主内部接口； 工具调用按高风险工具处理，需要专家绑定后才会执行。")}
                  </p>
                </div>
                <div>
                  <b>{ct("2. 编写 manifest.json")}</b>
                  <p>
                    {ct("放在 ZIP 根目录或唯一一级目录内，apiVersion 需为 2.0， runtime 声明启动命令，tools 列出可由 MCP 发现的工具名。")}
                  </p>
                  <pre>{manifestHelp()}</pre>
                </div>
                <div>
                  <b>{ct("3. 从 ZIP 安装")}</b>
                  <p>
                    {ct("ZIP 最大 8 MB、解压后不超过 30 MB。安装前会用 Ed25519 公钥校验 manifest 签名（本地签名或 POLY_PLUGIN_TRUSTED_KEYS 配置的信任公钥）， 未签名或不受信任的插件会被拒绝。安装时会实际启动运行时并发现工具， 相对 cwd 会以解压后的插件目录为基准。")}
                  </p>
                </div>
              </div>
            ) : null}

            <div className={styles.toolbar}>
              <span className={styles.count}>{ct("共 {n} 个插件", { n: installedCount })}</span>
              <span className={styles.spacer} />
              <ViewToggle
                value={viewMode}
                onChange={setViewMode}
                testIdPrefix="admin-plugin-view"
              />
              <label className={styles.checkLabel}>
                <input
                  type="checkbox"
                  data-testid="admin-plugin-overwrite"
                  checked={overwrite}
                  onChange={(event) => setOverwrite(event.target.checked)}
                />
                {ct("覆盖已安装")}
              </label>
              <Button
                size="sm"
                variant="outline"
                data-testid="admin-plugin-reload"
                disabled={!canWrite}
                loading={reloadPlugins.isPending}
                onClick={reloadAll}
              >
                <Icon path={icons.refresh} size={13} />
                {ct("重新加载")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                data-testid="admin-plugin-zip-install"
                disabled={!canWrite}
                loading={installZip.isPending}
                onClick={chooseZip}
              >
                <Icon path={icons.upload} size={13} />
                {ct("从 ZIP 安装")}
              </Button>
              <Button
                size="sm"
                data-testid="admin-plugin-open-market"
                onClick={() => setView("market")}
              >
                <Icon path={icons.plus} size={13} />
                {ct("安装")}
              </Button>
              <input
                ref={zipInputRef}
                type="file"
                accept=".zip,application/zip"
                data-testid="admin-plugin-zip-input"
                className={styles.hiddenInput}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  if (file) onZipSelected(file);
                }}
              />
            </div>

            {installedQuery.isLoading ? (
              <Loading label={ct("载入插件…")} />
            ) : installedQuery.isError ? (
              <ErrorState
                message={ct("插件加载失败")}
                onRetry={() => void installedQuery.refetch()}
              />
            ) : plugins.length === 0 ? (
              <div className={styles.emptyWrap}>
                <span className={styles.emptyIcon}>
                  <Icon path={icons.puzzle} size={34} />
                </span>
                <b>{ct("尚未安装插件")}</b>
                <p>{ct("可前往插件市场，将精选插件安装到本机。")}</p>
                <Button
                  size="sm"
                  data-testid="admin-plugin-empty-market"
                  onClick={() => setView("market")}
                >
                  <Icon path={icons.plug} size={13} />
                  {ct("打开插件市场")}
                </Button>
              </div>
            ) : viewMode === "card" ? (
              <div className={styles.pluginGrid}>
                {plugins.map((plugin) => {
                  const enabled = isEnabled(plugin);
                  return (
                    <article
                      key={plugin.pluginId}
                      className={styles.pluginCard}
                      data-testid="admin-plugin-card"
                      data-plugin-id={plugin.pluginId}
                    >
                      <div className={styles.pluginHead}>
                        <PluginIcon icon={plugin.icon} color={plugin.color} />
                        <div className={styles.pluginIdentity}>
                          <b title={plugin.name}>{plugin.name}</b>
                          <span>
                            tool · {ct(plugin.category || "工具")} · v{plugin.version}
                          </span>
                        </div>
                        <span
                          className={`${styles.badge} ${
                            plugin.status === "failed"
                              ? styles.badgeRed
                              : enabled
                                ? styles.badgeGreen
                                : styles.badgeNeutral
                          }`}
                        >
                          {statusText(plugin)}
                        </span>
                      </div>
                      <p className={styles.pluginDesc}>
                        {plugin.description || ct("{name} 插件", { name: plugin.name })}
                      </p>
                      <div className={styles.pluginFoot}>
                        <button
                          type="button"
                          className={styles.linkButton}
                          data-testid="admin-plugin-detail"
                          onClick={() => setSelectedId(plugin.pluginId)}
                        >
                          {ct("查看详情")}
                        </button>
                        <span className={styles.spacer} />
                        <Switch
                          label={ct(enabled ? "停用 {name}" : "启用 {name}", {
                            name: plugin.name,
                          })}
                          testId={`admin-plugin-toggle-${plugin.pluginId}`}
                          checked={enabled}
                          disabled={!canWrite}
                          onChange={(next) => togglePluginEnabled(plugin, next)}
                        />
                        <button
                          type="button"
                          className={styles.trashButton}
                          data-testid="admin-plugin-remove"
                          aria-label={ct("卸载 {name}", { name: plugin.name })}
                          title={ct("卸载插件")}
                          disabled={!canWrite}
                          onClick={() => setDeleting(plugin)}
                        >
                          <Icon path={icons.trash} size={14} />
                        </button>
                      </div>
                    </article>
                  );
                })}
              </div>
            ) : (
              <div className={styles.tableWrap}>
                <table className={styles.table}>
                  <thead>
                    <tr>
                      <th>{ct("名称")}</th>
                      <th>ID</th>
                      <th>{ct("版本")}</th>
                      <th>{ct("类型")}</th>
                      <th>{ct("分组")}</th>
                      <th>{ct("状态")}</th>
                      <th>{ct("启用")}</th>
                      <th>{ct("操作")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {plugins.map((plugin) => {
                      const enabled = isEnabled(plugin);
                      return (
                        <tr
                          key={plugin.pluginId}
                          data-testid="admin-plugin-row"
                          data-plugin-id={plugin.pluginId}
                        >
                          <td>
                            <div className={styles.nameCell}>
                              <PluginIcon
                                icon={plugin.icon}
                                color={plugin.color}
                                size="sm"
                              />
                              <b>{plugin.name}</b>
                            </div>
                          </td>
                          <td className={styles.mono}>{plugin.pluginId}</td>
                          <td className={styles.mono}>{plugin.version}</td>
                          <td><span className={styles.typeChip}>tool</span></td>
                          <td>{ct(plugin.category || "工具")}</td>
                          <td>
                            <span
                              className={`${styles.badge} ${
                                plugin.status === "failed"
                                  ? styles.badgeRed
                                  : enabled
                                    ? styles.badgeGreen
                                    : styles.badgeNeutral
                              }`}
                            >
                              {statusText(plugin)}
                            </span>
                          </td>
                          <td>
                            <Switch
                              label={ct(enabled ? "停用 {name}" : "启用 {name}", {
                                name: plugin.name,
                              })}
                              testId={`admin-plugin-toggle-${plugin.pluginId}`}
                              checked={enabled}
                              disabled={!canWrite}
                              onChange={(next) => togglePluginEnabled(plugin, next)}
                            />
                          </td>
                          <td>
                            <div className={styles.rowActions}>
                              <button
                                type="button"
                                className={styles.linkButton}
                                data-testid="admin-plugin-detail"
                                onClick={() => setSelectedId(plugin.pluginId)}
                              >
                                {ct("查看详情")}
                              </button>
                              <button
                                type="button"
                                className={styles.trashButton}
                                data-testid="admin-plugin-remove"
                                aria-label={ct("卸载 {name}", { name: plugin.name })}
                                title={ct("卸载插件")}
                                disabled={!canWrite}
                                onClick={() => setDeleting(plugin)}
                              >
                                <Icon path={icons.trash} size={14} />
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : (
          <div className={styles.content}>
            <div className={styles.marketTop}>
              <span className={styles.count}>{ct("共 {n} 个", { n: filteredMarket.length })}</span>
              <span className={styles.spacer} />
              <label className={styles.checkLabel}>
                <input
                  type="checkbox"
                  data-testid="admin-plugin-market-overwrite"
                  checked={overwrite}
                  onChange={(event) => setOverwrite(event.target.checked)}
                />
                {ct("覆盖已安装")}
              </label>
              <div className={styles.searchBox}>
                <Icon path={icons.search} size={14} />
                <input
                  type="search"
                  aria-label={ct("搜索插件市场")}
                  placeholder={ct("搜索插件市场")}
                  data-testid="admin-plugin-market-search"
                  value={marketSearch}
                  onChange={(event) => setMarketSearch(event.target.value)}
                />
              </div>
              <button
                type="button"
                className={styles.iconButton}
                aria-label={ct("刷新插件市场")}
                data-testid="admin-plugin-market-refresh"
                onClick={() => void marketQuery.refetch()}
              >
                <Icon path={icons.refresh} size={14} />
              </button>
            </div>
            <div className={styles.categoryRow}>
              {categories.map((item) => (
                <Chip
                  key={item}
                  active={category === item}
                  testId={`admin-plugin-category-${item}`}
                  onClick={() => setCategory(item)}
                >
                  {ct(item)}
                </Chip>
              ))}
            </div>

            {marketQuery.isLoading ? (
              <Loading label={ct("载入插件市场…")} />
            ) : marketQuery.isError ? (
              <ErrorState
                message={ct("插件市场加载失败")}
                onRetry={() => void marketQuery.refetch()}
              />
            ) : filteredMarket.length === 0 ? (
              <Empty
                title={ct("没有匹配的插件")}
                hint={ct("换个分类或关键词试试。")}
              />
            ) : (
              <div className={styles.marketGrid}>
                {filteredMarket.map((item) => {
                  const installed = item.installed;
                  return (
                    <article
                      key={item.id}
                      className={styles.marketCard}
                      data-testid="admin-plugin-market-card"
                      data-plugin-id={item.id}
                    >
                      <div className={styles.pluginHead}>
                        <PluginIcon icon={item.icon} color={item.color} />
                        <div className={styles.pluginIdentity}>
                          <b title={item.name}>{item.name}</b>
                          <span>tool · {ct(item.category)} · v{item.version}</span>
                        </div>
                        {installed ? (
                          <span
                            className={`${styles.badge} ${
                              item.updateAvailable
                                ? styles.badgeRed
                                : styles.badgeGreen
                            }`}
                            data-testid={`admin-plugin-market-status-${item.id}`}
                          >
                            {item.updateAvailable
                              ? ct("可更新 v{version}", { version: item.latestVersion })
                              : ct("已安装")}
                          </span>
                        ) : null}
                      </div>
                      <p className={styles.pluginDesc}>{item.description}</p>
                      <div className={styles.pluginFoot}>
                        <code className={styles.pluginCode}>{item.id}</code>
                        <span className={styles.spacer} />
                        <Button
                          size="sm"
                          variant={
                            installed && !overwrite && !item.updateAvailable
                              ? "secondary"
                              : "primary"
                          }
                          data-testid={`admin-plugin-install-${item.id}`}
                          disabled={
                            !canWrite
                            || (installed && !overwrite && !item.updateAvailable)
                            || (installMarket.isPending && installingId !== item.id)
                          }
                          loading={installingId === item.id}
                          onClick={() => installFromMarket(item)}
                        >
                          {installed
                            ? (item.updateAvailable
                              ? ct("更新到 v{version}", { version: item.latestVersion })
                              : (overwrite ? ct("重新安装") : ct("已安装")))
                            : ct("安装")}
                        </Button>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </section>

      <Drawer
        open={selectedPlugin !== null}
        onOpenChange={(open) => {
          if (!open) setSelectedId(null);
        }}
        title={selectedPlugin?.name ?? ct("插件详情")}
        description={selectedPlugin?.pluginId}
        width={520}
        footer={selectedPlugin ? (
          <>
            <Button
              size="sm"
              variant="outlineDanger"
              data-testid="admin-plugin-detail-remove"
              disabled={!canWrite}
              onClick={() => {
                const target = selectedPlugin;
                setSelectedId(null);
                setDeleting(target);
              }}
            >
              <Icon path={icons.trash} size={13} />
              {ct("卸载插件")}
            </Button>
            <span className={styles.spacer} />
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setSelectedId(null)}
            >
              {ct("关闭")}
            </Button>
          </>
        ) : null}
      >
        {selectedPlugin ? (
          <div className={styles.detailBody}>
            <div className={styles.detailHead}>
              <PluginIcon
                icon={selectedPlugin.icon}
                color={selectedPlugin.color}
                size="lg"
              />
              <div>
                <p>{selectedPlugin.description || ct("暂无插件说明")}</p>
              </div>
            </div>
            <div className={styles.detailBadges}>
              <span className={styles.typeChip}>tool</span>
              <span className={styles.badge}>
                {ct(selectedPlugin.category || "工具")}
              </span>
              <span className={styles.badge}>v{selectedPlugin.version}</span>
              <span
                className={`${styles.badge} ${
                  selectedPlugin.status === "failed"
                    ? styles.badgeRed
                    : isEnabled(selectedPlugin)
                      ? styles.badgeGreen
                      : styles.badgeNeutral
                }`}
              >
                {statusText(selectedPlugin)}
              </span>
              {!selectedPlugin.ui ? (
                <span className={`${styles.badge} ${styles.badgeNeutral}`}>
                  {ct("暂无 UI")}
                </span>
              ) : null}
            </div>

            <div className={styles.enableBox}>
              <div>
                <b>{ct("启用")}</b>
                <p>
                  {ct("启用后插件会在服务端加载；专家可在工具配置中启用对应工具。")}
                </p>
              </div>
              <Switch
                label={ct(isEnabled(selectedPlugin) ? "停用 {name}" : "启用 {name}", {
                  name: selectedPlugin.name,
                })}
                testId="admin-plugin-detail-toggle"
                checked={isEnabled(selectedPlugin)}
                disabled={!canWrite}
                onChange={(next) => togglePluginEnabled(selectedPlugin, next)}
              />
            </div>

            <div className={styles.detailSection}>
              <h3>{ct("基本信息")}</h3>
              <dl className={styles.infoList}>
                <div>
                  <dt>{ct("路径")}</dt>
                  <dd className={`${styles.mono} ${styles.pathText}`}>
                    {selectedPlugin.packagePath || ct("内置插件包")}
                  </dd>
                </div>
                <div>
                  <dt>{ct("前端 UI")}</dt>
                  <dd className={styles.mono}>
                    {selectedPlugin.ui ? (
                      <a
                        href={`/api/v1/plugins/${encodeURIComponent(selectedPlugin.pluginId)}/ui`}
                        target="_blank"
                        rel="noreferrer"
                        data-testid="admin-plugin-ui-link"
                      >
                        {selectedPlugin.ui} ↗
                      </a>
                    ) : ct("暂无 UI")}
                  </dd>
                </div>
                <div>
                  <dt>{ct("依赖")}</dt>
                  <dd>
                    {selectedPlugin.requiresNetwork
                      ? ct("清单声明网络访问 · MCP 运行时")
                      : ct("未声明网络访问 · MCP 运行时")}
                  </dd>
                </div>
                <div>
                  <dt>{ct("运行时")}</dt>
                  <dd>
                    {selectedPlugin.runtimeReady
                      ? `MCP · ${selectedPlugin.runtimeTransport || "stdio"}`
                      : ct("未发现可执行运行时")}
                  </dd>
                </div>
                <div>
                  <dt>{ct("来源")}</dt>
                  <dd>
                    {selectedPlugin.source === "market"
                      ? ct("插件市场")
                      : selectedPlugin.source === "zip"
                        ? ct("ZIP 安装")
                        : ct("手动安装")}
                  </dd>
                </div>
                <div>
                  <dt>{ct("签名")}</dt>
                  <dd data-testid="admin-plugin-trust">
                    {selectedPlugin.signatureVerified
                      ? ct("Ed25519 公钥验签通过 · 签名者：{signer}", {
                        signer: selectedPlugin.signer || "local",
                      })
                      : selectedPlugin.signed
                        ? ct("签名无效或不受信任（已拒绝执行）")
                        : ct("未签名（已拒绝执行）")}
                  </dd>
                </div>
                <div>
                  <dt>{ct("运行时隔离")}</dt>
                  <dd data-testid="admin-plugin-sandbox">
                    {selectedPlugin.revoked
                      ? ct("已撤销：{reason}", {
                        reason: selectedPlugin.revocationReason || ct("策略撤销"),
                      })
                      : ct("{level} 隔离 · sandboxMode={sandboxMode} · {mode}", {
                        level: selectedPlugin.isolationLevel || "process",
                        sandboxMode: selectedPlugin.sandboxMode || "process",
                        mode: selectedPlugin.osSandboxed
                          ? ct("OS 级沙箱已启用（只读文件系统/能力限制/资源配额/网络默认禁止）")
                          : ct("受控进程隔离（Job Object/rlimit、环境变量白名单、包目录 cwd、超时/进程树终止）；强隔离后端不可用时仅允许内部可信插件"),
                      })}
                  </dd>
                </div>
                <div>
                  <dt>{ct("安装时间")}</dt>
                  <dd>{formatInstalledAt(selectedPlugin.installedAt)}</dd>
                </div>
              </dl>
            </div>

            <div className={styles.detailSection}>
              <h3>{ct("工具（{n}）", { n: selectedPlugin.tools.length })}</h3>
              {selectedPlugin.toolDetails?.length ? (
                <ul className={styles.toolList}>
                  {selectedPlugin.toolDetails.map((tool) => (
                    <li key={tool.toolKey}>
                      <div className={styles.toolHead}>
                        <code>{tool.toolKey}</code>
                        {tool.description ? <span>{tool.description}</span> : null}
                      </div>
                    </li>
                  ))}
                </ul>
              ) : (
                <div className={styles.chipWrap}>
                  {selectedPlugin.tools.length ? selectedPlugin.tools.map((tool) => (
                    <code key={tool} className={styles.toolChip}>{tool}</code>
                  )) : (
                    <span className={styles.muted}>{ct("未发现工具")}</span>
                  )}
                </div>
              )}
            </div>

            <div className={styles.detailSection}>
              <h3>{ct("权限（{n}）", { n: selectedPlugin.permissions.length })}</h3>
              <div className={styles.chipWrap}>
                {selectedPlugin.permissions.length
                  ? selectedPlugin.permissions.map((permission) => (
                    <span
                      key={permission}
                      className={styles.permissionChip}
                      title={permission}
                    >
                      {permissionLabel(permission)}
                    </span>
                  ))
                  : <span className={styles.muted}>{ct("无需额外权限")}</span>}
              </div>
              <p className={styles.muted}>
                {ct("network 对 HTTP 运行时强制校验；stdio 子进程尚未启用 OS 级网络/文件沙箱，请只安装可信插件。")}
              </p>
              {selectedPlugin.networkAllowlist?.length ? (
                <p className={styles.muted}>
                  {ct("网络域名白名单：{list}", {
                    list: selectedPlugin.networkAllowlist.join(ct("、")),
                  })}
                </p>
              ) : null}
              {selectedPlugin.permissionSummary?.fsWorkspaceWrite ? (
                <p className={styles.muted}>{ct("允许显式任务工作区读写。")}</p>
              ) : null}
              {selectedPlugin.runtimeEnvVars?.length ? (
                <p className={styles.muted}>
                  {ct("可读取应用环境变量：{list}", {
                    list: selectedPlugin.runtimeEnvVars.join(ct("、")),
                  })}
                </p>
              ) : (
                <p className={styles.muted}>{ct("不会读取应用环境变量。")}</p>
              )}
            </div>

            {selectedPlugin.lastError ? (
              <div className={styles.errorBox}>
                {ct("最近错误：{error}", { error: selectedPlugin.lastError })}
              </div>
            ) : null}
          </div>
        ) : null}
      </Drawer>

      <Dialog
        open={zipPending !== null}
        onOpenChange={(open) => { if (!open) setZipPending(null); }}
        title={ct("从 ZIP 安装已签名插件")}
        description={zipPending ? zipPending.filename : undefined}
        width={520}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setZipPending(null)}>
              {ct("取消")}
            </Button>
            <Button
              data-testid="admin-plugin-zip-confirm"
              loading={installZip.isPending}
              disabled={!zipSignature.trim()}
              onClick={() => {
                if (!zipPending) return;
                installZip.mutate(
                  {
                    filename: zipPending.filename,
                    contentBase64: zipPending.contentBase64,
                    overwrite,
                    signature: zipSignature.trim(),
                    signer: zipSigner.trim() || "local",
                  },
                  {
                    onSuccess: (plugin) => {
                      setZipPending(null);
                      onNotice(ct("已从 ZIP 安装插件「{name}」", { name: plugin.name }));
                      setView("installed");
                    },
                    onError: (error) => onError(messageOf(error)),
                  },
                );
              }}
            >
              {ct("校验签名并安装")}
            </Button>
          </>
        )}
      >
        <div className={styles.form}>
          <label className={styles.field}>
            <span>{ct("签名者（signer）")}</span>
            <input
              data-testid="admin-plugin-zip-signer"
              value={zipSigner}
              maxLength={64}
              onChange={(event) => setZipSigner(event.target.value)}
              placeholder={ct("local 或已配置信任公钥的发布者名")}
            />
          </label>
          <label className={styles.field}>
            <span>{ct("Ed25519 签名（base64）*")}</span>
            <textarea
              data-testid="admin-plugin-zip-signature"
              rows={3}
              value={zipSignature}
              onChange={(event) => setZipSignature(event.target.value)}
              placeholder={ct("由发布者离线对 manifest 签名；未签名或签名不匹配将被拒绝")}
            />
          </label>
          <p className={styles.muted}>
            {ct("本地签名由实例 secret 派生的 Ed25519 密钥生成；外部发布者需在 POLY_PLUGIN_TRUSTED_KEYS 中配置对应的公钥。")}
          </p>
        </div>
      </Dialog>

      <Dialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) setDeleting(null);
        }}
        title={ct("卸载插件")}
        description={ct("卸载后对应工具会从工具注册表停用，已安装的插件目录也会移除。")}
        width={420}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>
              {ct("取消")}
            </Button>
            <Button
              variant="danger"
              data-testid="confirm-admin-plugin-remove"
              loading={uninstallPlugin.isPending}
              onClick={confirmUninstall}
            >
              {ct("卸载")}
            </Button>
          </>
        )}
      >
        <p>{ct("确定卸载「{name}」？", { name: deleting?.name ?? "" })}</p>
      </Dialog>
    </div>
  );
}
