import { useState } from "react";
import {
  Button,
  Card,
  Chip,
  Dialog,
  Donut,
  Drawer,
  Empty,
  ErrorBoundary,
  ErrorState,
  FilterBar,
  Forbidden,
  Kpi,
  Loading,
  PageLoading,
  Skeleton,
  StreamConnectingIndicator,
  Table,
  Tabs,
  Toast,
  ViewToggle,
  type Column,
  type ToastTone,
  type ViewMode,
} from "@/components/ui";
import { useWorkspaceSettingsT } from "@/lib/workspaceSettingsI18n";
import styles from "./KitPage.module.css";

interface Row {
  id: string;
  name: string;
  state: string;
}

const ROWS: readonly Row[] = [
  { id: "tk_1", name: "修复登录 502", state: "done" },
  { id: "tk_2", name: "检查构建失败", state: "running" },
  { id: "tk_3", name: "升级依赖", state: "queued" },
];

/**
 * UI kit gallery — the target of the Playwright overflow/a11y checks
 * (V05-06). Public and data-free on purpose; NOT in the nav model.
 */
export function KitPage() {
  const ct = useWorkspaceSettingsT();
  const [dialogOpen, setDialogOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [tab, setTab] = useState<"mine" | "team" | "discover">("mine");
  const [scope, setScope] = useState<"all" | "local" | "cloud">("all");
  const [view, setView] = useState<ViewMode>("card");
  const [toastNotice, setToastNotice] = useState<{
    message: string;
    tone: ToastTone;
  } | null>(null);

  const columns: Array<Column<Row>> = [
    { key: "id", header: "ID", render: (row) => <code>{row.id}</code>, width: "90px" },
    { key: "name", header: ct("标题"), render: (row) => ct(row.name) },
    { key: "state", header: ct("状态"), render: (row) => row.state, width: "90px" },
  ];

  return (
    <main className={styles.page}>
      <h1 className={styles.h1}>UI Kit</h1>
      <p className={styles.note}>
        {ct("V05-06 组件陈列页：Playwright 在 1280/1024 下断言无横向溢出并截图。")}
      </p>

      <section className={styles.section} aria-label={ct("按钮")}>
        <h2 className={styles.h2}>Button</h2>
        <div className={styles.row}>
          <Button>{ct("主要")}</Button>
          <Button variant="secondary">{ct("次要")}</Button>
          <Button variant="danger">{ct("危险")}</Button>
          <Button variant="ghost">{ct("幽灵")}</Button>
          <Button loading>{ct("提交中")}</Button>
          <Button disabled>{ct("禁用")}</Button>
          <Button size="sm">{ct("小号")}</Button>
        </div>
      </section>

      <section className={styles.section} aria-label={ct("全局提示")}>
        <h2 className={styles.h2}>Toast</h2>
        <div className={styles.row}>
          <Button
            variant="secondary"
            onClick={() => setToastNotice({ message: "保存成功", tone: "success" })}
          >
            {ct("成功提示")}
          </Button>
          <Button
            variant="secondary"
            onClick={() => setToastNotice({ message: "保存失败，请重试", tone: "error" })}
          >
            {ct("失败提示")}
          </Button>
          <Button
            variant="secondary"
            onClick={() => setToastNotice({
              message: "该操作会影响已发布版本",
              tone: "warning",
            })}
          >
            {ct("警告提示")}
          </Button>
          <Button
            variant="secondary"
            onClick={() => setToastNotice({ message: "已复制到剪贴板", tone: "info" })}
          >
            {ct("信息提示")}
          </Button>
        </div>
        <Toast
          message={toastNotice ? ct(toastNotice.message) : null}
          tone={toastNotice?.tone}
          onClose={() => setToastNotice(null)}
        />
      </section>

      <section className={styles.section} aria-label={ct("对话框与抽屉")}>
        <h2 className={styles.h2}>Dialog / Drawer</h2>
        <div className={styles.row}>
          <Button variant="secondary" onClick={() => setDialogOpen(true)}>
            {ct("打开对话框")}
          </Button>
          <Button variant="secondary" onClick={() => setDrawerOpen(true)}>
            {ct("打开抽屉")}
          </Button>
        </div>
        <Dialog
          open={dialogOpen}
          onOpenChange={setDialogOpen}
          title={ct("确认操作")}
          description={ct("对话框说明文字；Esc/遮罩可关闭，焦点被圈在面板内。")}
          footer={<Button onClick={() => setDialogOpen(false)}>{ct("知道了")}</Button>}
        >
          <p>{ct("对话框内容区。")}</p>
        </Dialog>
        <Drawer
          open={drawerOpen}
          onOpenChange={setDrawerOpen}
          title={ct("详情抽屉")}
          description={ct("右侧面板；同样具备焦点圈与 Esc 关闭。")}
          footer={<Button onClick={() => setDrawerOpen(false)}>{ct("关闭")}</Button>}
        >
          <p>{ct("抽屉内容区。")}</p>
        </Drawer>
      </section>

      <section className={styles.section} aria-label={ct("表格")}>
        <h2 className={styles.h2}>Table</h2>
        <Table caption={ct("工单示例")} columns={columns} rows={ROWS} rowKey={(row) => row.id} />
      </section>

      <section className={styles.section} aria-label={ct("页内结构与过滤器")}>
        <h2 className={styles.h2}>Tabs / FilterBar / Chip / ViewToggle / Card / Kpi</h2>
        <Tabs
          ariaLabel={ct("专家视图")}
          items={[
            { key: "mine", label: ct("我的专家"), badge: 6 },
            { key: "team", label: ct("我的团队") },
            { key: "discover", label: ct("发现专家") },
          ]}
          value={tab}
          onChange={setTab}
        />
        <div style={{ height: 12 }} />
        <Tabs
          ariaLabel={ct("范围")}
          variant="segmented"
          items={[
            { key: "all", label: ct("全部") },
            { key: "local", label: ct("本地") },
            { key: "cloud", label: ct("云端") },
          ]}
          value={scope}
          onChange={setScope}
        />
        <div style={{ height: 16 }} />
        <FilterBar
          count={ct("共 6 个专家")}
          right={
            <>
              <Chip active={scope === "all"} onClick={() => setScope("all")} count={6}>
                {ct("全部")}
              </Chip>
              <ViewToggle value={view} onChange={setView} />
              <Button size="sm">{ct("＋ 新建专家")}</Button>
            </>
          }
        >
          <Chip active={scope === "local"} onClick={() => setScope("local")} count={4}>
            {ct("本地")}
          </Chip>
          <Chip active={scope === "cloud"} onClick={() => setScope("cloud")} count={2}>
            {ct("云端")}
          </Chip>
        </FilterBar>
        <div style={{ height: 16 }} />
        <Kpi
          items={[
            { label: "TOTAL TOKENS", value: "1.28M", hint: ct("近 30 天") },
            { label: ct("输入"), value: "812K" },
            { label: ct("输出"), value: "468K" },
            { label: ct("缓存命中率"), value: "37%" },
            { label: ct("对话轮数"), value: "2,431" },
            { label: ct("均值/轮"), value: "526" },
            { label: ct("成本"), value: "¥42.10" },
          ]}
        />
        <div style={{ height: 16 }} />
        <div className={styles.grid2}>
          <Donut
            title={ct("输入 / 输出")}
            segments={[
              { label: ct("输入"), value: 812000, color: "var(--primary)" },
              { label: ct("输出"), value: 468000, color: "var(--green)" },
            ]}
          />
          <Card
            title={ct("专家卡")}
            subtitle={ct("头像、ID、状态/模型/版本")}
            footer={<span>{ct("打开 · 试运行 · ⋯")}</span>}
          >
            <p style={{ margin: 0 }}>{ct("用 Card 承载列表项或设置块。")}</p>
          </Card>
          <Card title={ct("空态卡")} subtitle={ct("没有数据时的引导")}>
            <Empty title={ct("还没有内容")} hint={ct("创建第一条记录试试。")} />
          </Card>
        </div>
      </section>

      <section className={styles.section} aria-label={ct("四态")}>
        <h2 className={styles.h2}>Empty / ErrorState / Forbidden / Loading</h2>
        <div className={styles.grid2}>
          <Empty title={ct("还没有工单")} hint={ct("创建一个 webhook 触发器试试。")} />
          <ErrorState
            message={ct("加载工单失败：HTTP 500")}
            traceId="tr_demo_123"
            onRetry={() => undefined}
          />
          <Forbidden />
          <Loading />
          <PageLoading />
        </div>
      </section>

      <section className={styles.section} aria-label={ct("骨架与流式指示")}>
        <h2 className={styles.h2}>Skeleton / StreamConnectingIndicator</h2>
        <Skeleton lines={4} />
        <StreamConnectingIndicator />
      </section>

      <section className={styles.section} aria-label={ct("错误边界")}>
        <h2 className={styles.h2}>ErrorBoundary</h2>
        <ErrorBoundary>
          <p>{ct("子树正常渲染；崩溃时显示可重试的错误卡。")}</p>
        </ErrorBoundary>
      </section>
    </main>
  );
}
