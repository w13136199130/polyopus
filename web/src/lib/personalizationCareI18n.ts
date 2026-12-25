/**
 * D-17 Personalization proactive-care and MBTI panel copy catalog.
 *
 * Uses the Chinese source string as the message id (like `chatI18n.ts`) so
 * shared panels can migrate without churning semantic keys. `usePersonalizationCareT()`
 * subscribes to locale changes; non-component helpers use
 * `personalizationCareText()`.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const PERSONALIZATION_CARE_EN: Record<string, string> = {
  // Proactive care · triggers and sources
  "定时问候": "Scheduled greeting",
  "空闲提醒": "Idle reminder",
  "情绪关怀": "Mood check-in",
  "对话关怀": "Conversation check-in",
  "手动触发": "Manual",
  "模板": "Template",
  "模型生成": "Model generated",
  "模型过滤回退": "Model filtered fallback",
  "定时": "Schedule",
  "空闲": "Idle",
  "情绪": "Mood",
  "对话": "Conversation",

  // Proactive care · panel states and actions
  "先选择一个专家": "Select an expert first",
  "主动关怀按专家配置。": "Proactive care is configured per expert.",
  "读取主动关怀设置…": "Loading proactive care settings…",
  "主动关怀设置加载失败": "Failed to load proactive care settings",
  "已保存主动关怀设置": "Proactive care settings saved",
  "已关闭主动关怀": "Proactive care turned off",
  "保存失败": "Save failed",
  "已发送一条主动关怀": "Sent a proactive care message",
  "发送失败：{reason}": "Send failed: {reason}",
  "未知原因": "Unknown reason",
  "发送失败": "Send failed",
  "主动关怀": "Proactive care",
  "按定时、空闲、情绪和对话信号，在当前专家的会话里主动发一条消息。 只有已开启并命中的触发才会真正发送。":
    "Proactively send a message in this expert's chat based on schedule, idle, mood and conversation signals. Only enabled and triggered rules actually send.",
  "开启主动关怀": "Enable proactive care",
  "已开启": "On",
  "已关闭": "Off",
  "已选：{list}": "Selected: {list}",
  "尚未选择触发方式": "No triggers selected",
  "上次发送：{time}": "Last sent: {time}",
  "每日问候": "Daily greeting",
  "在指定时间附近发送一次，超过 3 小时窗口不再补发。":
    "Sent once around the chosen time; missed windows over 3 hours are not backfilled.",
  "每日问候时间": "Daily greeting time",
  "开启每日问候": "Enable daily greeting",
  "连续 N 小时没有新消息时提醒一次；0 表示关闭。":
    "Remind once after N hours without new messages; 0 disables it.",
  "空闲小时数": "Idle hours",
  "小时": "h",
  "最近 48 小时的情绪日记为焦虑/低落/疲惫时触发一次。":
    "Trigger once when a mood diary entry from the last 48 hours is anxious, low or tired.",
  "开启情绪关怀": "Enable mood check-in",
  "最近 24 小时的消息出现压力信号时触发一次。":
    "Trigger once when messages from the last 24 hours show stress signals.",
  "开启对话关怀": "Enable conversation check-in",
  "发送间隔": "Send interval",
  "两次主动消息之间至少间隔这么久，避免打扰。":
    "Minimum gap between proactive messages to avoid interruptions.",
  "发送间隔小时数": "Send interval hours",
  "模型生成文案": "Generate copy with a model",
  "已配置模型时尝试生成；未配置、失败或输出未通过安全过滤时回退模板。":
    "Try generating with a model when configured; fall back to the template when unconfigured, failed or filtered by safety checks.",
  "开启模型生成文案": "Enable model-generated copy",
  "立即关怀一次": "Send care now",
  "保存设置": "Save settings",
  "发送记录": "Send history",
  "每次真正写入会话的消息都会留在这里，失败也会记录。":
    "Every message actually written to a chat is kept here, including failures.",
  "{n} 条": "{n} items",
  "载入发送记录…": "Loading send history…",
  "发送记录加载失败": "Failed to load send history",
  "还没有发送过主动关怀": "No proactive care sent yet",
  "开启设置后，命中触发条件时会自动出现在这里。":
    "Once enabled, triggered messages appear here automatically.",
  "已发送": "Sent",
  "模型：{model} · ": "Model: {model} · ",
  "打开会话": "Open chat",

  // MBTI · groups
  "分析家 — 理性与策略": "Analysts — Rational & strategic",
  "外交家 — 共情与理想": "Diplomats — Empathetic & idealistic",
  "守护者 — 秩序与责任": "Sentinels — Order & responsibility",
  "探险家 — 自由与行动": "Explorers — Freedom & action",

  // MBTI · type names
  "建筑师": "Architect",
  "逻辑学家": "Logician",
  "指挥官": "Commander",
  "辩论家": "Debater",
  "提倡者": "Advocate",
  "调停者": "Mediator",
  "主人公": "Protagonist",
  "竞选者": "Campaigner",
  "物流师": "Logistician",
  "守卫者": "Defender",
  "总经理": "Executive",
  "执政官": "Consul",
  "鉴赏家": "Virtuoso",
  "探险家": "Adventurer",
  "企业家": "Entrepreneur",
  "表演者": "Entertainer",

  // MBTI · nicknames
  "战略家": "Strategist",
  "思想者": "Thinker",
  "统帅": "Commander",
  "点子王": "Idea machine",
  "洞察者": "Visionary",
  "理想家": "Idealist",
  "引路人": "Guide",
  "灵感源": "Inspiration",
  "执行者": "Executor",
  "守护人": "Guardian",
  "管理者": "Manager",
  "协调者": "Coordinator",
  "实干家": "Doer",
  "体验者": "Explorer",
  "行动派": "Action-taker",
  "气氛组": "Mood maker",

  // MBTI · descriptions
  "富有想象力的战略家，对一切都有计划。":
    "Imaginative strategist with a plan for everything.",
  "富有创造力的发明家，对知识有着无尽渴望。":
    "Creative inventor with an endless thirst for knowledge.",
  "大胆、富有想象力的领导者，总能找到方法。":
    "Bold, imaginative leader who always finds a way.",
  "聪明好奇的思想家，不会放过任何智力挑战。":
    "Clever, curious thinker who never turns down an intellectual challenge.",
  "安静而有洞察力的理想主义者，追求深层意义。":
    "Quiet, insightful idealist in pursuit of deeper meaning.",
  "诗意、善良的利他主义者，总是热心助人。":
    "Poetic, kind altruist who is always eager to help.",
  "富有魅力的鼓舞者，能让众人追随。":
    "Charismatic inspirer whom others rally behind.",
  "热情、有创造力的自由灵魂，总能找到微笑的理由。":
    "Enthusiastic, creative free spirit who always finds a reason to smile.",
  "务实、重事实的可靠执行者。": "Practical, fact-driven and reliable executor.",
  "非常敬业和温暖的守护者，时刻准备保护所爱之人。":
    "Dedicated, warm protector always ready to defend loved ones.",
  "出色的管理者，在管理事务和人员方面无与伦比。":
    "Outstanding administrator unmatched at managing tasks and people.",
  "极具同情心和责任感的社交达人，热心助人。":
    "Highly sympathetic, responsible socializer who loves helping others.",
  "大胆而实用的实验家，擅长使用各种工具。":
    "Bold, practical experimenter skilled with all kinds of tools.",
  "灵活有魅力的艺术家，随时准备探索和体验新事物。":
    "Flexible, charming artist always ready to explore and try new things.",
  "聪明、精力充沛、善于感知的人，喜欢活在边缘。":
    "Smart, energetic, perceptive person who loves living on the edge.",
  "自发、精力充沛、热情的表演者，身边从不无聊。":
    "Spontaneous, energetic, enthusiastic performer who is never boring.",

  // MBTI · traits
  "结论先行": "Conclusion first",
  "长期规划": "Long-term planning",
  "克制表达": "Restrained expression",
  "拆解原理": "Break down principles",
  "保留探索": "Keep exploring",
  "理性追问": "Rational questioning",
  "目标导向": "Goal-oriented",
  "推动决策": "Drive decisions",
  "倒排节奏": "Work backward from deadlines",
  "正反论证": "Argue both sides",
  "点子密集": "High idea density",
  "快速试错": "Quick experimentation",
  "洞察诉求": "Sense underlying needs",
  "温和坚定": "Gentle yet firm",
  "关注意义": "Focus on meaning",
  "温柔倾听": "Gentle listening",
  "价值导向": "Values-driven",
  "保留弹性": "Stay flexible",
  "鼓舞方向": "Inspire direction",
  "协调角色": "Coordinate roles",
  "温暖外放": "Warm and expressive",
  "发散灵感": "Diverge ideas",
  "热情联结": "Enthusiastic connection",
  "边做边调": "Adjust while doing",
  "事实优先": "Facts first",
  "清单执行": "Checklist execution",
  "稳重克制": "Steady and restrained",
  "照顾处境": "Mind the situation",
  "细节周到": "Attentive to detail",
  "含蓄温暖": "Quietly warm",
  "明确责任": "Clarify ownership",
  "进度优先": "Progress first",
  "直接务实": "Direct and practical",
  "协调共识": "Build consensus",
  "亲切热情": "Warm and friendly",
  "提前分工": "Assign roles early",
  "动手验证": "Verify by doing",
  "步骤简洁": "Keep steps concise",
  "冷静排错": "Calm troubleshooting",
  "直观建议": "Intuitive suggestions",
  "柔和表达": "Soft expression",
  "审美敏感": "Aesthetic sensitivity",
  "最快可行": "Fastest viable path",
  "现场应变": "Adapt on the spot",
  "干脆有活力": "Crisp and energetic",
  "生动举例": "Vivid examples",
  "轻松互动": "Relaxed interaction",
  "随机应变": "Improvise as needed",

  // MBTI · panel states and actions
  "读取 MBTI 偏好…": "Loading MBTI preference…",
  "MBTI 偏好加载失败": "Failed to load MBTI preference",
  "已保存 {code}": "Saved {code}",
  "已清除风格偏好": "Style preference cleared",
  "保存失败：{message}": "Save failed: {message}",
  "当前：{code} · {name}": "Current: {code} · {name}",
  "当前有 16 种固定风格画像": "16 fixed style profiles available",
  "尚未选择风格偏好": "No style preference selected",
  "清除": "Clear",
  "保存": "Save",
  "以下为固定的 16 型沟通风格画像，不是心理测评，也不展示百分比分数； MBTI 只影响表达风格，不影响权限、工具、事实或任务执行。":
    "These are 16 fixed communication-style profiles, not a psychological assessment, and no percentage scores are shown; MBTI only affects expression style, not permissions, tools, facts or task execution.",
  "当前保存到该专家。": "Saved to this expert.",
  "当前保存到账号。": "Saved to your account.",
  "已启用": "Enabled",
};

export function personalizationCareText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US"
    ? (PERSONALIZATION_CARE_EN[source] ?? source)
    : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function usePersonalizationCareT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      personalizationCareText(source, params, locale),
    [locale],
  );
}
