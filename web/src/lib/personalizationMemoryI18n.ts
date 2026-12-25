/**
 * D-17 Personalization memory panel copy catalog.
 *
 * Uses the Chinese source string as the message id (like `chatI18n.ts`) so
 * panel copy can migrate without churning semantic keys. `usePersonalizationMemoryT()`
 * subscribes to locale changes; non-component helpers use `personalizationMemoryText()`.
 */
import { useCallback } from "react";
import { getLocale, useLocale, type Locale } from "./i18n";

export const PERSONALIZATION_MEMORY_EN: Record<string, string> = {
  // Memory kinds / statuses (features/memory/api.ts)
  "偏好": "Preference",
  "事实": "Fact",
  "情节": "Episode",
  "画像": "Profile",
  "技能": "Skill",
  "生效中": "Active",
  "待复核": "Pending review",
  "已退休": "Retired",
  "候选": "Candidate",

  // Shared tabs / filters / moods / events
  "概览": "Overview",
  "记忆树": "Memory tree",
  "用户画像": "User profile",
  "强记忆": "Strong memory",
  "用户档案": "User file",
  "情绪日记": "Mood diary",
  "主动关怀": "Proactive care",
  "记忆沉淀": "Memory sediment",
  "整理记录": "Curated records",
  "记忆被采纳、忽略或删除的审计时间线。":
    "Audit timeline of memories being adopted, ignored or deleted.",
  "对话记录": "Chat records",
  "长期记忆": "Long-term memory",
  "设置": "Settings",
  "全部": "All",
  "全部类型": "All types",
  "待沉淀": "Pending",
  "已采纳": "Adopted",
  "已忽略": "Ignored",
  "开心": "Happy",
  "平静": "Calm",
  "疲惫": "Tired",
  "焦虑": "Anxious",
  "兴奋": "Excited",
  "低落": "Low",
  "采纳": "Adopt",
  "忽略/删除": "Ignored/deleted",
  "合并": "Merged",
  "被替代": "Superseded",
  "原始素材": "Raw material",

  // Shared helpers (MemoryPanelShared.tsx)
  "用户显式写入": "Explicitly written by user",
  "用户显式要求": "Explicitly requested by user",
  "助手推断": "Inferred by assistant",
  "导入": "Imported",
  "迁移": "Migrated",
  "未知来源": "Unknown source",
  "无额外证据": "No extra evidence",
  "会话 {thread}": "Chat {thread}",
  "回合 {turn}": "Turn {turn}",
  "记录人 {by}": "Recorded by {by}",
  "模型 {model}": "Model {model}",
  "规则 {rule}": "Rule {rule}",
  "不可用": "Unavailable",
  "（{error}）": " ({error})",
  "为什么记这条": "Why this was remembered",
  "来源：{source}": "Source: {source}",
  "证据：{evidence}": "Evidence: {evidence}",
  "词面 {score} × {weight}": "Lexical {score} × {weight}",
  "向量 {text}": "Vector {text}",
  "新鲜度 {score} × {weight}": "Recency {score} × {weight}",
  "置信度 {score} × {weight}": "Confidence {score} × {weight}",
  "混合召回": "Hybrid recall",
  "关键词召回": "Keyword recall",
  "综合得分 {score}": "Combined score {score}",

  // Memory drawer (MemoryPanelShared.tsx)
  "纠错记忆": "Correct memory",
  "新增记忆": "New memory",
  "显式写入一条记忆，立即生效": "Explicitly write a memory; it takes effect immediately",
  "取消": "Cancel",
  "保存": "Save",
  "类型": "Type",
  "内容 *": "Content *",
  "状态": "Status",

  // Memory panel (MemoryPanel.tsx)
  "未知日期": "Unknown date",
  "操作失败": "Operation failed",
  "已重建 {n} 个主题": "Rebuilt {n} topics",
  "重建失败": "Rebuild failed",
  "已更新主题": "Topic updated",
  "更新失败": "Update failed",
  "已删除主题，原子记忆仍保留": "Topic deleted; atomic memories remain",
  "删除失败": "Delete failed",
  "记忆功能": "Memory features",
  "已新增记忆": "Memory added",
  "新增失败": "Add failed",
  "已保存记忆": "Memory saved",
  "保存失败": "Save failed",
  "删除记忆": "Delete memory",
  "确认删除": "Confirm delete",
  "删除后不再参与检索；该操作会留审计记录。":
    "After deletion it no longer participates in retrieval; an audit record is kept.",
  "删除情绪记录": "Delete mood entry",
  "已删除记忆": "Memory deleted",
  "已删除情绪记录": "Mood entry deleted",
  "删除": "Delete",
  "只删除这条情绪记录，不影响记忆。":
    "Deletes only this mood entry; memories are unaffected.",
  "删除会话": "Delete chat",
  "已删除会话": "Chat deleted",
  "删除后会话从列表隐藏并保留审计；不影响已生成的记忆。":
    "The chat is hidden from the list with the audit record kept; existing memories are unaffected.",
  "重建记忆树？": "Rebuild memory tree?",
  "按最新生效记忆重新聚类": "Re-cluster by active memories",
  "确认重建": "Confirm rebuild",
  "已有主题会被重新聚类，手动改过的标题和摘要会重置；原子记忆本身不受影响。":
    "Existing topics will be re-clustered; manually edited titles and summaries reset; atomic memories are unaffected.",
  "编辑主题": "Edit topic",
  "标题 *": "Title *",
  "摘要": "Summary",
  "删除主题": "Delete topic",
  "只删除主题分组和摘要，不会删除里面的原子记忆。":
    "Deletes only the topic grouping and summary; atomic memories inside are kept.",

  // Memory settings tab (MemorySettingsTab.tsx)
  "读取记忆设置…": "Loading memory settings…",
  "记忆设置加载失败": "Failed to load memory settings",
  "已保存记忆提取设置": "Memory extraction settings saved",
  "记忆设置": "Memory settings",
  "控制当前专家是否使用记忆，以及对话内容何时被整理成长记忆。":
    "Control whether this expert uses memory and when conversations are turned into long-term memories.",
  "召回方式：{label}": "Recall mode: {label}",
  "字符/二元组重合 + 类型提示 + 置信度加权；配置语义 embedding 后自动升级为混合召回。":
    "Character/bigram overlap + type hint + confidence weighting; configuring semantic embedding automatically upgrades to hybrid recall.",
  "{description}；{scoring}": "{description}; {scoring}",
  "语义 embedding：{provider} / {model} ({strategy})":
    "Semantic embedding: {provider} / {model} ({strategy})",
  "当前降级原因：{reason}": "Current fallback reason: {reason}",
  "存储记忆": "Store memories",
  "允许专家读取已有记忆，并从新对话中持续积累记忆。":
    "Allow the expert to read existing memories and keep accumulating memories from new chats.",
  "已开启": "On",
  "已关闭": "Off",
  "启用记忆": "Enable memory",
  "记忆提取时机": "Memory extraction timing",
  "选择何时把对话记忆整理为可召回的长期记忆。":
    "Choose when conversation memories are organized into retrievable long-term memories.",
  "回合结束立即提炼": "Extract at turn end",
  "每次回复完成后立即整理，最及时。": "Extract right after each reply; most timely.",
  "对话空闲后提炼": "Extract when idle",
  "等对话安静一段时间再提炼，记忆质量最好。":
    "Wait until the chat has been quiet for a while; best memory quality.",
  "固定间隔提炼": "Extract at fixed intervals",
  "每隔固定时间批量提炼，可能整理到进行中的对话。":
    "Batch-extract at fixed intervals; may capture in-progress chats.",
  "推荐": "Recommended",
  "对话空闲": "Idle for",
  "分钟后提炼": "minutes, then extract",
  "每": "Every",
  "分钟提炼一次": "minutes",
  "空闲时间只决定何时开始提炼；请求超时或临时服务错误会按设置重试， 模型不可用时自动回退规则提取，不会阻塞对话；失败原因会记录到审计日志（memory.extract_fallback）。":
    "Idle time only decides when to start extraction; request timeouts or transient service errors retry per settings, and when models are unavailable it falls back to rule extraction without blocking the chat; failure reasons are logged to the audit log (memory.extract_fallback).",
  "记忆提取模型": "Memory extraction model",
  "选择规则提取或一个已配置模型；模型失败会自动回退规则。":
    "Choose rule extraction or a configured model; on model failure it falls back to rules automatically.",
  "规则提取（不使用模型）": "Rule extraction (no model)",
  "规则提取": "Rule extraction",
  "提取失败队列": "Failed extraction queue",
  "模型抽取失败时保留原始素材与错误原因，可修正模型配置后幂等重试； 同一批素材重复失败只更新同一条任务。":
    "When model extraction fails, raw material and the error reason are kept so it can be retried idempotently after fixing the model config; repeated failures on the same batch only update the same job.",
  "失败 {failed} · 运行中 {running} · 已完成 {done}":
    "Failed {failed} · Running {running} · Completed {done}",
  "读取提取失败队列…": "Loading failed extraction queue…",
  "提取失败队列加载失败": "Failed to load the failed extraction queue",
  "暂无失败任务": "No failed jobs",
  "未知错误": "Unknown error",
  "模型 {model} · 线程 {thread} · 原始事件 {events} · 已尝试 {attempts} 次":
    "Model {model} · Thread {thread} · Raw events {events} · Attempts {attempts}",
  "错误码：{code}": "Error code: {code}",
  "已重试记忆提取": "Memory extraction retried",
  "重试后仍未提取成功": "Retry did not extract successfully",
  "重试失败": "Retry failed",
  "重试": "Retry",
  "记忆高级设置": "Advanced memory settings",
  "账号级暂停、导出与作用范围。": "Account-level pause, export and scope.",
  "暂停写入（账号级）": "Pause writes (account-level)",
  "暂停记忆写入": "Pause memory writes",
  "已暂停记忆写入": "Memory writes paused",
  "已恢复记忆写入": "Memory writes resumed",
  "状态更新失败": "Status update failed",
  "当前已暂停写入。": "Writes are currently paused.",
  "当前会按规则写入记忆。": "Memories are currently written according to the rules.",
  "导出失败": "Export failed",
  "导出 JSON": "Export JSON",
  "当前查看的是所选专家的记忆；专家记忆包含该专家自己的条目和账号级（*）条目。":
    "You are viewing memories for the selected expert; expert memories include that expert's own entries and account-level (*) entries.",
  "当前查看的是账号级记忆，未按专家过滤。":
    "You are viewing account-level memories, not filtered by expert.",
  "暂停写入仍是账号级设置；MEMORY.md / USER.md 为只读投影。":
    "Pausing writes is still an account-level setting; MEMORY.md / USER.md are read-only projections.",
  "最近一次后台提取：{time}": "Last background extraction: {time}",
  "尚未运行": "Not run yet",
  "保存后新会话生效；当前对话不会被删除。":
    "Takes effect for new chats after saving; the current chat is not deleted.",

  // Memory stats tabs (MemoryStatsTabs.tsx)
  "● 已暂停写入": "● Writes paused",
  "● 记忆运行中": "● Memory running",
  "记忆概览": "Memory overview",
  "快速了解当前专家记住了什么，以及记忆处理是否正常。":
    "See at a glance what this expert remembers and whether memory processing is healthy.",
  "刷新": "Refresh",
  "＋ 新增记忆": "＋ New memory",
  "+{n} / 7天": "+{n} / 7d",
  "关键类型": "Key types",
  "对话记忆": "Chat memories",
  "记忆流水线": "Memory pipeline",
  "对话记忆在会话结束后自动提取；确认后进入长期记忆。":
    "Chat memories are extracted automatically after a chat ends; once confirmed they enter long-term memory.",
  "全部记忆": "All memories",
  "已沉淀": "Sedimented",
  "近 7 天新增 {n} 条 · 最近更新 {time}":
    "{n} new in the last 7 days · Last updated {time}",
  "暂无": "None",
  "近 7 天记忆增长": "Memory growth over the last 7 days",
  "按创建时间统计": "Counted by creation time",
  "记忆类型": "Memory types",
  "条记忆": "memories",
  "最近更新": "Recently updated",
  "来自当前作用域": "From the current scope",
  "置信度 {pct}% · {source}": "Confidence {pct}% · {source}",
  "与旧记忆冲突": "Conflicts with an old memory",
  "已保留新记忆": "Kept the new memory",
  "保留这条": "Keep this",
  "已保留旧记忆": "Kept the old memory",
  "保留旧条": "Keep old",
  "已采纳该记忆": "Memory adopted",
  "已忽略该记忆": "Memory ignored",
  "忽略": "Ignore",
  "旧记忆：{text}": "Old memory: {text}",
  "更新于 {time}": "Updated {time}",
  "载入记忆沉淀…": "Loading memory sediment…",
  "没有符合条件的记忆": "No matching memories",
  "对话结束后会自动提取候选；也可以手动新增一条。":
    "Candidates are extracted automatically after a chat ends; you can also add one manually.",
  "沉淀类型": "Sediment type",
  "审阅提取出的记忆；采纳后进入长期记忆，忽略后退休。":
    "Review extracted memories; adopted ones enter long-term memory, ignored ones retire.",
  "召回测试": "Recall test",
  "按当前召回方式检索记忆，并展示“为什么记这条”的打分分解。":
    "Retrieve memories using the current recall mode and show the score breakdown for “why this was remembered”.",
  "测试记忆召回": "Test memory recall",
  "输入问题，例如：回答风格偏好": "Enter a question, e.g. answer style preferences",
  "测试召回": "Test recall",
  "召回测试失败": "Recall test failed",
  "字符/二元组重合 + 类型提示 + 置信度加权。":
    "Character/bigram overlap + type hint + confidence weighting.",
  "没有命中的记忆": "No matching memories",
  "换一个说法，或先确认当前作用域里已有生效记忆。":
    "Try different wording, or confirm active memories exist in the current scope first.",
  "得分 {score}": "Score {score}",
  "纠错": "Correct",
  "当前作用域生效中的事实、偏好和画像。":
    "Facts, preferences and profiles active in the current scope.",
  "搜索记忆": "Search memories",
  "搜索记忆内容": "Search memory content",
  "载入记忆…": "Loading memories…",
  "记忆加载失败": "Failed to load memories",
  "还没有记忆": "No memories yet",
  "没有匹配的记忆": "No matching memories",
  "在对话里说「记住…」会生成候选记忆；也可以手动新增。":
    "Say “remember…” in a chat to generate candidate memories; you can also add one manually.",
  "换个状态、类型或关键词。": "Try a different status, type or keyword.",
  "清除筛选": "Clear filters",
  "置信度 {pct}%": "Confidence {pct}%",
  "已退休该记忆": "Memory retired",
  "退休": "Retire",
  "已恢复该记忆": "Memory restored",
  "恢复": "Restore",
  "把生效中的原子记忆按主题聚合；重建会重置手动改过的标题。":
    "Group active atomic memories by topic; rebuilding resets manually edited titles.",
  "重建记忆树": "Rebuild memory tree",
  "载入记忆树…": "Loading memory tree…",
  "记忆树加载失败": "Failed to load the memory tree",
  "还没有构建记忆树": "No memory tree built yet",
  "还没有可聚类的记忆": "No memories to cluster yet",
  "当前有 {n} 条生效记忆，构建后会按主题聚合。":
    "{n} active memories will be grouped by topic after building.",
  "先在长期记忆里新增，或等对话提取出记忆后再来看。":
    "Add one in long-term memory, or come back after conversations extract memories.",
  "构建记忆树": "Build memory tree",
  "{kind} · {n} 条 · 置信度 {pct}%": "{kind} · {n} items · Confidence {pct}%",
  "收起": "Collapse",
  "展开": "Expand",
  "暂无摘要": "No summary",
  "构建于 {time}": "Built {time}",
  "重命名": "Rename",

  // Memory emotion tab (MemoryEmotionTab.tsx)
  "这里记录你与 PolyOpus 相处中的情绪和小故事。":
    "Record moods and little stories from your time with PolyOpus here.",
  "目前为手动记录，不会用于常规对话引用；后续可用于周/月小结。":
    "Currently recorded manually and not used for regular chat citations; will be usable in weekly/monthly summaries later.",
  "今天有什么想记下来的？一件小事、一个念头都可以。":
    "Anything you want to note today? A small thing or a passing thought will do.",
  "记录到当前专家": "Recorded to the current expert",
  "记录到账号": "Recorded to the account",
  "已记录今天的心情": "Today's mood recorded",
  "记录失败": "Record failed",
  "记录今天": "Record today",
  "载入情绪日记…": "Loading mood diary…",
  "暂无数据": "No data yet",
  "还没有情绪记录；写下今天的心情试试。":
    "No mood entries yet; try writing down how you feel today.",

  // Memory profile tabs (MemoryProfileTabs.tsx)
  "关于你": "About you",
  "长期稳定的偏好与事实，只有生效中的记忆会进入画像。":
    "Long-term stable preferences and facts; only active memories enter the profile.",
  "还没有可用的用户画像": "No user profile available yet",
  "先新增或采纳一些长期记忆。": "Add or adopt some long-term memories first.",
  "去长期记忆": "Go to long-term memory",
  "{n} 条": "{n} items",
  "强记忆（MEMORY.md）": "Strong memory (MEMORY.md)",
  "每个会话开始时加载一次；这里是后端生成的只读投影，修改请处理具体记忆条目。":
    "Loaded once at the start of each chat; this is a backend-generated read-only projection—edit individual memory entries to change it.",
  "编辑记忆": "Edit memories",
  "生成 MEMORY.md…": "Generating MEMORY.md…",
  "MEMORY.md 加载失败": "Failed to load MEMORY.md",
  "用户档案（USER.md）": "User file (USER.md)",
  "账号级只读视图，不按专家共享；修改请到账号设置。":
    "Account-level read-only view, not shared per expert; edit it in account settings.",
  "生成 USER.md…": "Generating USER.md…",
  "USER.md 加载失败": "Failed to load USER.md",

  // Memory records tabs (MemoryRecordsTabs.tsx)
  "整理记录类型": "Curated records type",
  "全部记录": "All records",
  "载入整理记录…": "Loading curated records…",
  "暂无整理记录": "No curated records yet",
  "采纳、忽略或删除记忆后会出现在这里。":
    "Adopted, ignored or deleted memories appear here.",
  "按会话查看你与 PolyOpus 的完整对话。":
    "View your complete conversations with PolyOpus by chat.",
  "搜索会话": "Search chats",
  "搜索会话标题或 ID": "Search chat title or ID",
  "载入对话记录…": "Loading chat records…",
  "暂无对话记录": "No chat records yet",
  "开始一次对话后会出现在这里。": "Chats appear here after you start one.",
  "会话 ID": "Chat ID",
  "标题": "Title",
  "来源": "Source",
  "最近活跃": "Last active",
  "创建时间": "Created",
  "操作": "Actions",
  "打开会话": "Open chat",
  "共 {n} 条会话": "{n} chats in total",
  "上一页": "Previous",
  "下一页": "Next",
};

export function personalizationMemoryText(
  source: string,
  params?: Record<string, string | number>,
  locale: Locale = getLocale(),
): string {
  let value = locale === "en-US"
    ? (PERSONALIZATION_MEMORY_EN[source] ?? source)
    : source;
  if (!params) return value;
  value = value.replace(/\{(\w+)\}/g, (match, name: string) =>
    params[name] === undefined ? match : String(params[name]));
  return value;
}

export function usePersonalizationMemoryT(): (
  source: string, params?: Record<string, string | number>,
) => string {
  const locale = useLocale();
  return useCallback(
    (source: string, params?: Record<string, string | number>) =>
      personalizationMemoryText(source, params, locale),
    [locale],
  );
}
