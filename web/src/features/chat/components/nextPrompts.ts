/** Contextual follow-up chips for the last assistant answer. */

export interface FollowUpTrace {
  steps?: unknown[];
  files?: unknown[];
  citations?: unknown[];
}

export function followUpPrompts(
  content: string, trace?: FollowUpTrace | null,
): string[] {
  const prompts: string[] = [];
  const text = content ?? "";
  const hasCode = /```|代码|函数|class |def |const |接口|报错/.test(text);
  if (hasCode) prompts.push("解释这段代码");
  if (hasCode || /测试|回归|test/i.test(text)) {
    prompts.push("补一个回归测试");
  }
  if (trace?.citations?.length) prompts.push("列出引用来源");
  if (trace?.steps?.length) prompts.push("总结执行步骤");
  if (trace?.files?.length) prompts.push("说明产物怎么用");
  if (/计划|步骤|方案/.test(text)) prompts.push("按这个计划继续");
  return [...new Set(prompts)].slice(0, 2);
}
