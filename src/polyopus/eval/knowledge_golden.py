"""Knowledge golden evaluation set (LV2-06).

52 deterministic question/expected-answer pairs across an operational manual.
CI reports recall@5 and MRR and blocks regression below the baseline.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from polyopus.domains import knowledge as kb
from polyopus.platform.db import migrator as m

GOLDEN_VERSION = "2026.12-v1"

GOLDEN_DOC = """# PolyOpus 运维与产品手册

## 备份策略
备份每天凌晨两点执行全量复制，保留最近七份。备份文件包含 manifest 与
sha256 校验和，恢复之前必须先校验。每季度进行一次恢复演练，演练结果留档。
备份失败时告警必须立即触发。

## 升级流程
升级前执行 poly migrate --check 查看待应用迁移；遇到 SCHEMA_TOO_NEW 必须停止。
迁移失败时使用备份恢复，禁止手工修改数据库。升级完成后运行 poly doctor
确认六项健康检查全部通过，再放开流量。

## 权限模型
资源默认可见性是 private，没有授权时完全不可见。授权条目写入
resource_group_grants，effect 支持 allow 与 deny。授权带 expires_at 到期后
自动失效；跨租户共享在 v1 版本不开放。管理员操作必须写入审计日志。

## 审批与注意力
attention 只能由结构化字段创建，禁止从报告自由文本推断。审批默认三十分钟
过期，过期后自动拒绝并记录 expired。人的消息唤醒优先级高于后台任务，
审批卡片必须显示当前状态与操作人。

## 多实例
实例每十五秒上报一次心跳，超过六十秒没有心跳判定离线。配置、权限、策略
与 ACL 变更都会递增 config_versions 并通知各实例缓存失效。定时任务由租约
保证单飞执行，避免重复触发。

## 用量与预算
每个工单可以配置 max_total_tokens 预算，超限后执行器报告 blocked 并进入
收件箱。模型用量按 tokens 与 cost_micros 双口径记账，价格表带版本号。
预算阈值变更必须记录审计事件。

## 检索与知识库
关键词检索使用 BM25 的 FTS5 索引，向量检索使用 sqlite-vec 的 KNN 查询。
候选片段经过可选 rerank 重新排序，失败时保留词法 recall fallback。
每条检索结果都携带文档名、标题路径与字符区间作为引用。

## 记忆系统
记忆抽取先写入候选，再进行去重与冲突检测。相同断言合并，矛盾断言进入
人工复核；超过九十天未更新的活跃记忆标记为陈旧。敏感信息在写入阶段就被
污染拦截，不会进入召回上下文。

## 插件与沙箱
插件包必须通过 Ed25519 公钥验签，未签名插件直接拒绝安装。默认使用进程隔离
基线，容器强沙箱作为可选模式。沙箱默认内存上限是 256，执行超时是 60 秒，
标准输入输出各限制 1MB。

## 可观测性
健康检查端点是 readyz，指标端点是 metrics。链路追踪使用 OpenTelemetry
导出到 OTLP 端点，缺失依赖时降级为本地 span。关键告警包括迁移失败、
队列积压与模型错误率。

## 通知与通道
飞书适配器支持消息卡片更新与审批卡片回调。Webhook 入站使用签名头验证，
并限制时间戳重放窗口。通道发送失败进入 outbox 重试，超过重试次数标记失败。

## 前端交互
流式聊天使用 SSE 推送事件，每个流由独立 AbortController 管理。长列表采用
虚拟列表渲染，发送消息时先做乐观更新再以服务端事件校准。切换会话会清理
过时响应，避免串流。

## 数据库与迁移
SQLite 是单节点默认数据库，PostgreSQL 通过双跑与影子读验证后切换。
每个迁移都有 PostgreSQL twin，并记录 checksum 防止篡改。回滚前必须执行
integrity_check 并确认已应用版本。
"""

# 52 probes: recall@5 >= 0.80 and MRR >= 0.60 are the CI floors.
GOLDEN: list[tuple[str, str]] = [
    # 备份策略
    ("备份每天几点执行", "凌晨两点"),
    ("备份保留多少份", "七份"),
    ("备份校验使用什么算法", "sha256"),
    ("恢复演练多久一次", "季度"),
    # 升级流程
    ("升级前执行什么检查命令", "poly migrate --check"),
    ("遇到 SCHEMA_TOO_NEW 怎么办", "SCHEMA_TOO_NEW"),
    ("迁移失败怎么恢复", "备份恢复"),
    ("升级后运行什么命令确认健康", "poly doctor"),
    # 权限模型
    ("资源默认可见性是什么", "private"),
    ("授权条目写入哪张表", "resource_group_grants"),
    ("授权 effect 支持哪些值", "allow 与 deny"),
    ("授权过期字段叫什么", "expires_at"),
    # 审批与注意力
    ("attention 可以从自由文本推断吗", "结构化字段"),
    ("审批默认多久过期", "三十分钟"),
    ("审批过期记录什么状态", "expired"),
    ("人的消息和后台任务谁优先", "人的消息"),
    # 多实例
    ("实例心跳上报间隔是多少", "十五秒"),
    ("多久没有心跳判定离线", "六十秒"),
    ("配置变更递增哪个字段", "config_versions"),
    ("定时任务如何保证单飞", "租约"),
    # 用量与预算
    ("工单预算字段叫什么", "max_total_tokens"),
    ("预算超限执行器报告什么", "blocked"),
    ("模型用量双口径记账包含什么", "cost_micros"),
    ("价格表是否带版本", "价格表带版本号"),
    # 检索与知识库
    ("关键词检索使用什么索引", "BM25"),
    ("向量检索使用哪个扩展", "sqlite-vec"),
    ("rerank 失败保留什么 fallback", "recall fallback"),
    ("检索结果引用包含哪些字段", "字符区间"),
    # 记忆系统
    ("记忆矛盾断言进入什么流程", "人工复核"),
    ("超过多少天未更新记忆算陈旧", "九十天"),
    ("敏感信息在哪个阶段被拦截", "写入阶段"),
    ("记忆抽取先写入什么", "候选"),
    # 插件与沙箱
    ("插件验签使用什么算法", "Ed25519"),
    ("未签名插件如何处理", "拒绝安装"),
    ("默认沙箱隔离模式是什么", "进程隔离"),
    ("沙箱默认内存上限是多少", "256"),
    # 可观测性
    ("健康检查端点名称是什么", "readyz"),
    ("指标端点名称是什么", "metrics"),
    ("链路追踪使用什么标准", "OpenTelemetry"),
    ("缺失 OTLP 依赖时如何降级", "本地 span"),
    # 通知与通道
    ("哪个通道适配器支持审批卡片", "飞书"),
    ("Webhook 入站如何验证", "签名头"),
    ("时间戳重放窗口限制在哪类请求", "重放窗口"),
    ("通道发送失败进入哪里重试", "outbox"),
    # 前端交互
    ("流式聊天使用什么协议推送", "SSE"),
    ("每个流用什么控制取消", "AbortController"),
    ("长列表采用什么渲染方式", "虚拟列表"),
    ("发送消息先做什么更新", "乐观更新"),
    # 数据库与迁移
    ("单节点默认数据库是什么", "SQLite"),
    ("PostgreSQL 切换前如何验证", "影子读"),
    ("每个迁移都有什么 twin", "PostgreSQL twin"),
    ("迁移防止篡改记录什么", "checksum"),
]


def evaluate() -> dict[str, Any]:
    """Run the golden KB set; returns recall@5, MRR and miss diagnostics."""
    root = Path(__file__).resolve().parents[3]
    with tempfile.TemporaryDirectory(prefix="poly-golden-") as tmp:
        conn = m.connect(Path(tmp) / "golden.db")
        try:
            m.apply(conn, m.discover(root / "migrations"))
            kb_id = kb.create_kb(conn, "golden-kb")
            kb.ingest_markdown(conn, kb_id, "manual.md", GOLDEN_DOC)
            hits = 0
            reciprocal = 0.0
            misses: list[str] = []
            for query, expected in GOLDEN:
                result = kb.search(conn, kb_id, query, top_k=5)
                top5 = result.get("hits", [])
                rank = next(
                    (
                        index
                        for index, hit in enumerate(top5, start=1)
                        if expected in str(hit.get("content", ""))
                    ),
                    None,
                )
                if rank is not None:
                    hits += 1
                    reciprocal += 1.0 / rank
                else:
                    misses.append(f"{query} -> expected {expected}")
            return {
                "version": GOLDEN_VERSION,
                "count": len(GOLDEN),
                "recallAt5": round(hits / len(GOLDEN), 4),
                "mrr": round(reciprocal / len(GOLDEN), 4),
                "misses": misses,
            }
        finally:
            conn.close()


__all__ = ["GOLDEN", "GOLDEN_DOC", "GOLDEN_VERSION", "evaluate"]
