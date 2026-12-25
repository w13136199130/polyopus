/** Admin → 决策模型服务面板。 */

import { useEffect, useState } from "react";
import { Button, Drawer, Switch } from "@/components/ui";
import icons from "@/layouts/icons";
import type { ModelServiceRow } from "@/lib/api/wire";
import {
  useModelServices,
  useSaveModelFamilySettings,
  useTestModelService,
  useUpdateModelService,
} from "@/features/admin/api";
import { modelServices } from "@/lib/api/endpoints";
import { useAdminModelsT } from "@/lib/adminModelsI18n";
import styles from "./AdminConfig.module.css";
import {
  type DrawerState,
  TitleIcon,
  configBool,
  configNumber,
  configString,
  familyLoadingError,
  messageOf,
} from "./AdminModelFamilyPanels";

const LAYA_DECISION_MODELS = [
  { value: "auto", label: "自动选择" },
  { value: "multilingual", label: "multilingual · 中文等多语言" },
  { value: "english", label: "english · 英文" },
  { value: "typed-decisions", label: "typed-decisions · 分类与打分" },
];

function DecisionServiceDrawer({
  state,
  onClose,
  onNotice,
  onError,
}: {
  state: DrawerState;
  onClose: () => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
  const update = useUpdateModelService();
  const testService = useTestModelService();
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [modelName, setModelName] = useState("");
  const [showKey, setShowKey] = useState(false);
  const service = state.service;
  const providerKey = service?.providerKey ?? "";
  const isLaya = providerKey === "laya" || service?.kind === "local";
  const isCustom = providerKey === "custom" || Boolean(service?.isCustom);

  useEffect(() => {
    if (!state.open) return;
    const current = state.service;
    const cfg = current?.config ?? {};
    setBaseUrl(current?.baseUrl ?? "");
    setApiKey("");
    setModelName(
      configString(cfg, "model")
      || current?.models[0]
      || (current?.providerKey === "laya" ? "auto" : ""),
    );
    setShowKey(false);
    if (current?.hasKey) {
      let active = true;
      modelServices.revealKey(current.serviceId)
        .then((result) => {
          if (active) setApiKey(result.apiKey ?? "");
        })
        .catch(() => undefined);
      return () => { active = false; };
    }
    return undefined;
  }, [state.open, state.service]);

  if (!service) return null;
  const infoText = providerKey === "jev"
    ? ct("Typesafe 的决策模型。不写回答，只判断每一项是否适用，并给出 0 到 1 的概率。")
    : providerKey === "microsoft"
      ? ct("微软从 Qwen 微调的小决策模型。判断方式和 Jev 一样，只返回概率，不生成正文。")
      : isLaya
        ? ct("开源决策模型，当前由服务端内置的本地评分适配器提供，不需要外部安装。")
        : ct("用于接入使用同一决策接口的其他模型或服务。");
  const keyUrl = baseUrl.toLowerCase().includes("openrouter")
    ? "https://openrouter.ai/keys"
    : null;

  async function toggleKeyVisibility() {
    if (showKey) {
      setShowKey(false);
      return;
    }
    if (!apiKey && service?.hasKey) {
      try {
        const result = await modelServices.revealKey(service.serviceId);
        setApiKey(result.apiKey ?? "");
      } catch (error) {
        onError(messageOf(error));
        return;
      }
    }
    setShowKey(true);
  }

  function saveDecisionService() {
    if (!isLaya && !baseUrl.trim()) {
      onError(ct("请填写服务地址"));
      return;
    }
    if (!isLaya && !isCustom && !modelName.trim()) {
      onError(ct("请填写模型"));
      return;
    }
    update.mutate(
      {
        serviceId: service!.serviceId,
        family: "decision",
        baseUrl: baseUrl.trim(),
        ...(apiKey.trim() ? { apiKey: apiKey.trim() } : {}),
        config: {
          ...(service!.config ?? {}),
          model: modelName.trim(),
          models: isLaya
            ? LAYA_DECISION_MODELS.map((item) => item.value)
            : (modelName.trim() ? [modelName.trim()] : []),
        },
      },
      {
        onSuccess: () => {
          onNotice(ct("已保存「{name}」", { name: service!.name }));
          onClose();
        },
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  function testDecisionService() {
    testService.mutate(
      {
        serviceId: service!.serviceId,
        model: modelName.trim() || undefined,
        capability: "decision",
        input: "ping",
      },
      {
        onSuccess: (result) =>
          result.ok
            ? onNotice(ct("连接正常 · {detail}", { detail: result.detail }))
            : onError(ct("连接失败：{detail}", { detail: result.detail })),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <Drawer
      open={state.open}
      onOpenChange={(open) => { if (!open) onClose(); }}
      title={ct("配置 {name}", { name: service.name })}
      width={520}
      footer={(
        <div className={styles.drawerFooter}>
          <Button variant="secondary" onClick={onClose}>{ct("取消")}</Button>
          <Button
            variant="outline"
            data-testid="decision-service-test"
            loading={testService.isPending}
            onClick={testDecisionService}
          >
            <TitleIcon path={icons.spark} />
            {ct("测试连接")}
          </Button>
          <Button
            data-testid="decision-service-save"
            loading={update.isPending}
            onClick={saveDecisionService}
          >
            {ct("保存")}
          </Button>
        </div>
      )}
    >
      <div className={styles.providerDrawerForm}>
        <div className={styles.voiceInfoBanner}>{infoText}</div>
        {isLaya ? (
          <div className={styles.decisionLayaPanel}>
            <div className={styles.decisionLayaHead}>
              <b>{ct("本机安装")}</b>
              <div className={styles.voiceBadges}>
                <span className={`${styles.badge} ${styles.badgeGreen}`}>{ct("服务已就绪")}</span>
                <span className={`${styles.badge} ${styles.badgeNeutral}`}>{ct("内置")}</span>
              </div>
            </div>
            <p className={styles.hint}>
              {ct("当前版本由服务端内置本地评分适配器运行，无需安装外部进程。")}
            </p>
          </div>
        ) : null}
        <div className={styles.drawerDivider}><span>{ct("连接配置")}</span></div>
        <label className={styles.field}>
          <span>{ct("服务地址")} {isCustom || !isLaya ? <em className={styles.requiredMark}>*</em> : null}</span>
          <input
            data-testid="decision-base-url"
            className={styles.mono}
            value={baseUrl}
            placeholder="https://openrouter.ai/api/alpha/decisions"
            onChange={(event) => setBaseUrl(event.target.value)}
          />
        </label>
        {isLaya ? (
          <div className={styles.field}>
            <span>{ct("模型")} <em className={styles.requiredMark}>*</em></span>
            <div className={styles.decisionRadioList}>
              {LAYA_DECISION_MODELS.map((option) => (
                <label
                  key={option.value}
                  className={`${styles.decisionRadioOption} ${
                    modelName === option.value ? styles.decisionRadioOptionOn : ""
                  }`}
                >
                  <input
                    type="radio"
                    name="laya-decision-model"
                    checked={modelName === option.value}
                    onChange={() => setModelName(option.value)}
                  />
                  <span>{ct(option.label)}</span>
                </label>
              ))}
            </div>
            <p className={styles.hint}>
              {ct("自动选择会按文本语言挑选检查点，也可以固定用其中一项。")}
            </p>
          </div>
        ) : (
          <label className={styles.field}>
            <span>
              {ct("模型")} {isCustom ? null : <em className={styles.requiredMark}>*</em>}
            </span>
            <input
              data-testid="decision-model"
              className={styles.mono}
              value={modelName}
              placeholder={providerKey === "microsoft"
                ? "microsoft/microsoft-decision-1"
                : "typesafe/jev-1.13"}
              onChange={(event) => setModelName(event.target.value)}
            />
            <p className={styles.hint}>
              {isCustom
                ? ct("按该服务的文档填写。没有模型名就留空。")
                : ct("可以从列表里选，也可以直接填写。")}
            </p>
          </label>
        )}
        <div className={styles.field}>
          <span>
            API Key {isLaya ? null : <em className={styles.requiredMark}>*</em>}
          </span>
          <div className={styles.secretInput}>
            <input
              data-testid="decision-api-key"
              type={showKey ? "text" : "password"}
              value={apiKey}
              placeholder={service.hasKey ? ct("已保存；留空保持不变") : "sk-…"}
              onChange={(event) => setApiKey(event.target.value)}
            />
            <button
              type="button"
              className={styles.secretToggle}
              aria-label={showKey ? ct("隐藏 API Key") : ct("显示 API Key")}
              onClick={() => void toggleKeyVisibility()}
            >
              <TitleIcon path={showKey ? icons.eyeOff : icons.eye} />
            </button>
          </div>
          <p className={styles.hint}>
            {isLaya
              ? ct("本机服务默认不校验密钥，留空即可；如启动时设置了密钥再填写。")
              : ct("密钥只保存在服务端，留空表示稍后再填。")}
            {keyUrl ? (
              <>
                {" "}
                <a
                  className={styles.apiKeyLink}
                  href={keyUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  {ct("在 OpenRouter 创建密钥")}
                </a>
              </>
            ) : null}
          </p>
        </div>
      </div>
    </Drawer>
  );
}

function DecisionServiceCard({
  service,
  selected,
  onSelect,
  onConfigure,
  onNotice,
  onError,
}: {
  service: ModelServiceRow;
  selected: boolean;
  onSelect: (service: ModelServiceRow) => void;
  onConfigure: (service: ModelServiceRow) => void;
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
  const update = useUpdateModelService();
  const initial = service.name.trim().slice(0, 1).toUpperCase() || "D";
  const isLocal = service.builtin || service.kind === "local";
  const isCustom = service.providerKey === "custom" || service.isCustom;
  const badges: Array<{ label: string; tone: string }> = isLocal
    ? [
      { label: ct("本机部署"), tone: styles.badgeNeutral },
      {
        label: !service.enabled
          ? ct("未启用")
          : service.configured ? ct("服务已就绪") : ct("未配置"),
        tone: service.enabled && service.configured
          ? styles.badgeGreen
          : styles.badgeNeutral,
      },
    ]
    : isCustom
      ? [
        { label: ct("自定义服务"), tone: styles.badgeNeutral },
        ...(service.configured && !service.enabled
          ? [{ label: ct("未启用"), tone: styles.badgeNeutral }]
          : []),
      ]
      : [
        { label: ct("云端服务"), tone: styles.badgeNeutral },
        ...(!service.configured
          ? [{ label: ct("未配置"), tone: styles.badgeNeutral }]
          : service.enabled
            ? []
            : [{ label: ct("未启用"), tone: styles.badgeNeutral }]),
      ];

  function toggleEnabled(next: boolean) {
    update.mutate(
      {
        serviceId: service.serviceId,
        family: "decision",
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
      className={`${styles.decisionCard} ${
        selected ? styles.decisionCardSelected : ""
      }`}
      data-testid="model-service-card"
      data-service-key={service.providerKey}
      onClick={() => onSelect(service)}
    >
      <div className={styles.voiceCardHead}>
        <span className={`${styles.providerLogo} ${styles.icon0}`}>{initial}</span>
        <div className={styles.voiceCardTitle}>
          <b title={service.name}>{service.name}</b>
        </div>
        <div className={styles.voiceBadges}>
          {badges.map((badge) => (
            <span
              key={badge.label}
              className={`${styles.badge} ${badge.tone}`}
            >
              {badge.label}
            </span>
          ))}
        </div>
      </div>
      <p className={styles.decisionCardDesc}>
        {service.description || ct("决策模型服务。")}
      </p>
      <div className={styles.decisionCardFoot}>
        {service.configured ? (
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
        <Button
          size="sm"
          variant={service.configured ? "outline" : "primary"}
          data-testid={`model-service-configure-${service.providerKey}`}
          onClick={(event) => {
            event.stopPropagation();
            onConfigure(service);
          }}
        >
          <TitleIcon path={icons.sliders} />
          {ct("配置")}
        </Button>
      </div>
    </article>
  );
}

export function DecisionModelsPanel({
  onNotice, onError,
}: {
  onNotice: (message: string) => void;
  onError: (message: string) => void;
}) {
  const ct = useAdminModelsT();
  const query = useModelServices("decision");
  const save = useSaveModelFamilySettings();
  const [drawer, setDrawer] = useState<DrawerState>({
    open: false, creating: false, family: "decision", service: null,
  });
  const [enabled, setEnabled] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [filterSkills, setFilterSkills] = useState(true);
  const [filterTools, setFilterTools] = useState(false);
  const [filterMembers, setFilterMembers] = useState(true);
  const [threshold, setThreshold] = useState(0.5);
  const [toolThreshold, setToolThreshold] = useState(8);
  const [advancedOpen, setAdvancedOpen] = useState(true);
  const items = query.data?.items ?? [];
  const settings = query.data?.settings;

  useEffect(() => {
    if (!settings) return;
    setEnabled(settings.enabled);
    setSelectedId(settings.defaultServiceId);
    setFilterSkills(configBool(settings.config, "filterSkills", true));
    setFilterTools(configBool(settings.config, "filterTools", false));
    setFilterMembers(configBool(settings.config, "filterMembers", true));
    setThreshold(configNumber(settings.config, "threshold", 0.5));
    setToolThreshold(configNumber(settings.config, "toolThreshold", 8));
  }, [settings]);

  const loading = familyLoadingError(query, "决策模型服务");
  if (loading) return loading;
  const selectedService = items.find((item) => item.serviceId === selectedId);
  const decisionReady = Boolean(
    selectedService?.configured && selectedService?.enabled,
  );

  function saveDecision() {
    if (enabled && !decisionReady) {
      onError(ct("已开启决策模型，但尚未选择并配置可用的默认决策服务，请先完成服务配置后再保存。"));
      return;
    }
    save.mutate(
      {
        family: "decision",
        enabled,
        defaultServiceId: selectedId,
        config: {
          filterSkills,
          filterTools,
          filterMembers,
          threshold,
          toolThreshold,
        },
      },
      {
        onSuccess: () => onNotice(
          enabled
            ? ct("已保存决策模型设置")
            : ct("已保存决策模型设置（当前关闭）"),
        ),
        onError: (error) => onError(messageOf(error)),
      },
    );
  }

  return (
    <div className={styles.familyPage} data-testid="decision-settings">
      <p className={styles.decisionIntro}>
        {ct("聊天模型开口前，先用一个小模型缩小这一轮的技能、工具和团队成员。默认关闭，关闭时和现在一样。")}
      </p>
      <div className={styles.decisionSwitchRow}>
        <span>{ct("启用决策模型")}</span>
        <Switch
          checked={enabled}
          label={ct("启用决策模型")}
          testId="decision-enabled"
          onChange={setEnabled}
        />
      </div>

      {enabled && !decisionReady ? (
        <div className={`${styles.alert} ${styles.alertWarn}`}>
          {ct("已开启决策模型，但尚未选择并配置可用的默认服务；请先完成服务配置后再保存。")}
        </div>
      ) : null}
      {enabled ? (
      <>
      <section className={styles.serviceSection}>
        <div className={styles.voiceSectionHead}>
          <h2>{ct("选择默认服务")}</h2>
        </div>
        <div className={styles.decisionGrid}>
          {items.map((service) => (
            <DecisionServiceCard
              key={service.serviceId}
              service={service}
              selected={selectedId === service.serviceId}
              onNotice={onNotice}
              onError={onError}
              onSelect={(target) => setSelectedId(target.serviceId)}
              onConfigure={(target) => setDrawer({
                open: true, creating: false, family: "decision", service: target,
              })}
            />
          ))}
        </div>
      </section>

      <section className={styles.serviceSection}>
        <div className={styles.voiceSectionHead}>
          <h2>{ct("决策用在哪")}</h2>
        </div>
        <div className={styles.decisionUseGrid}>
          <label className={`${styles.decisionUseOption} ${
            filterSkills ? styles.decisionUseOptionOn : ""
          }`}>
            <span className={styles.decisionUseHead}>
              <input
                type="checkbox"
                data-testid="decision-filter-skills"
                checked={filterSkills}
                onChange={(event) => setFilterSkills(event.target.checked)}
              />
              <b>{ct("筛选技能")}</b>
            </span>
            <small>{ct("只把相关技能交给聊天模型。")}</small>
          </label>
          <label className={`${styles.decisionUseOption} ${
            filterTools ? styles.decisionUseOptionOn : ""
          }`}>
            <span className={styles.decisionUseHead}>
              <input
                type="checkbox"
                data-testid="decision-filter-tools"
                checked={filterTools}
                onChange={(event) => setFilterTools(event.target.checked)}
              />
              <b>{ct("筛选工具")}</b>
            </span>
            <small>
              {ct("去掉本轮用不上的插件/MCP 工具；投递、浏览器、截屏等内置能力仍会保留。")}
            </small>
          </label>
          <label className={`${styles.decisionUseOption} ${
            filterMembers ? styles.decisionUseOptionOn : ""
          }`}>
            <span className={styles.decisionUseHead}>
              <input
                type="checkbox"
                data-testid="decision-filter-members"
                checked={filterMembers}
                onChange={(event) => setFilterMembers(event.target.checked)}
              />
              <b>{ct("筛选团队成员")}</b>
            </span>
            <small>{ct("只把相关成员放进这一轮的派工名单。")}</small>
          </label>
        </div>
      </section>

      <section className={styles.decisionAdvanced}>
        <button
          type="button"
          className={styles.collapseLink}
          onClick={() => setAdvancedOpen((open) => !open)}
        >
          <span aria-hidden="true">{advancedOpen ? "⌄" : "›"}</span>
          {ct("入选分数和工具数量")}
        </button>
        {advancedOpen ? (
          <div className={styles.decisionAdvancedBody}>
            <div className={styles.decisionSliderBlock}>
              <span className={styles.decisionFieldLabel}>{ct("入选分数")}</span>
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={threshold}
                data-testid="decision-threshold"
                onChange={(event) => setThreshold(Number(event.target.value))}
              />
              <div className={styles.decisionSliderLabels}>
                <span>{ct("宽松")}</span>
                <span>{ct("标准")}</span>
                <span>{ct("严格")}</span>
              </div>
              <p className={styles.hint}>
                {ct("每一项会得到 0 到 1 的分。达到这条线才留下，向右更难入选。差一点到线的也会留下。")}
              </p>
            </div>
            <label className={styles.decisionNumberField}>
              <span>{ct("工具数量超过多少才筛选")}</span>
              <input
                type="number"
                min={0}
                max={999}
                value={toolThreshold}
                data-testid="decision-tool-threshold"
                onChange={(event) => setToolThreshold(
                  Math.max(0, Number(event.target.value) || 0),
                )}
              />
              <p className={styles.hint}>{ct("工具不多时保持现在的完整列表。")}</p>
            </label>
          </div>
        ) : null}
      </section>

      <p className={styles.hint}>
        {ct("分数不够、或服务没有返回结果时，这一轮仍使用原来的技能、工具和成员名单。")}
      </p>
      </>
      ) : null}
      <div className={styles.decisionSaveRow}>
        <Button
          size="sm"
          data-testid="decision-save"
          loading={save.isPending}
          onClick={saveDecision}
        >
          {ct("保存")}
        </Button>
      </div>

      <DecisionServiceDrawer
        state={drawer}
        onClose={() => setDrawer((current) => ({ ...current, open: false }))}
        onNotice={onNotice}
        onError={onError}
      />
    </div>
  );
}
