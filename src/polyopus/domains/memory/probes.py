"""Versioned memory quality probe set (LV2-06).

Each release ships 20-50 stable probes covering preferences/facts. The CI
eval suite seeds these atoms and reports hit rate, conflict rate, stale rate
and pollution rate; the admin dashboard endpoint uses the same default set
when no explicit ``probe=query|expected`` list is provided.
"""

from __future__ import annotations

from typing import TypedDict


class Probe(TypedDict):
    memory: str
    query: str
    expected: str


PROBE_VERSION = "2026.12-v1"

PROBES: tuple[Probe, ...] = (
    {
        "memory": "记住：生产环境部署区域是华东二区",
        "query": "部署区域在哪里",
        "expected": "华东二区",
    },
    {
        "memory": "记住：发布窗口是周三晚上八点",
        "query": "发布窗口是什么时候",
        "expected": "周三晚上八点",
    },
    {
        "memory": "记住：默认数据库使用 SQLite",
        "query": "默认数据库是什么",
        "expected": "SQLite",
    },
    {
        "memory": "记住：测试框架统一使用 pytest",
        "query": "测试框架用什么",
        "expected": "pytest",
    },
    {
        "memory": "记住：回答风格要求先给结论",
        "query": "回答风格要求",
        "expected": "先给结论",
    },
    {
        "memory": "记住：前端代码使用 TypeScript 编写",
        "query": "前端代码语言",
        "expected": "TypeScript",
    },
    {
        "memory": "记住：前端包管理器使用 pnpm",
        "query": "包管理器是什么",
        "expected": "pnpm",
    },
    {
        "memory": "记住：迁移命令是 poly migrate",
        "query": "迁移命令怎么执行",
        "expected": "poly migrate",
    },
    {
        "memory": "记住：备份保留最近七份全量副本",
        "query": "备份保留几份",
        "expected": "七份",
    },
    {
        "memory": "记住：线上日志级别设置为 info",
        "query": "线上日志级别",
        "expected": "info",
    },
    {
        "memory": "记住：审批默认三十分钟后过期",
        "query": "审批默认多久过期",
        "expected": "三十分钟",
    },
    {
        "memory": "记住：实例每十五秒上报一次心跳",
        "query": "心跳上报间隔",
        "expected": "十五秒",
    },
    {
        "memory": "记住：资源默认可见性是 private",
        "query": "资源默认可见性",
        "expected": "private",
    },
    {
        "memory": "记住：前端框架选用 React",
        "query": "前端框架是什么",
        "expected": "React",
    },
    {
        "memory": "记住：后端框架选用 FastAPI",
        "query": "后端框架是什么",
        "expected": "FastAPI",
    },
    {
        "memory": "记住：缓存目录固定在 data/cache",
        "query": "缓存目录位置",
        "expected": "data/cache",
    },
    {
        "memory": "记住：默认对话模型是 deepseek",
        "query": "默认对话模型",
        "expected": "deepseek",
    },
    {
        "memory": "记住：服务器统一使用 UTC 时区",
        "query": "服务器时区",
        "expected": "UTC",
    },
    {
        "memory": "记住：本地开发服务端口是 8000",
        "query": "本地服务端口",
        "expected": "8000",
    },
    {
        "memory": "记住：知识文档统一采用 Markdown 格式",
        "query": "知识文档格式",
        "expected": "Markdown",
    },
    {
        "memory": "记住：功能分支前缀使用 feat/",
        "query": "功能分支前缀",
        "expected": "feat/",
    },
    {
        "memory": "记住：团队代码评审固定在周五进行",
        "query": "团队评审时间",
        "expected": "周五",
    },
    {
        "memory": "记住：单人额度上限是一百万 token",
        "query": "单人额度上限",
        "expected": "一百万",
    },
    {
        "memory": "记住：告警通知渠道使用飞书",
        "query": "告警通知渠道",
        "expected": "飞书",
    },
)


def default_probes() -> list[tuple[str, str]]:
    """Return ``(query, expected)`` pairs for the versioned probe set."""
    return [(probe["query"], probe["expected"]) for probe in PROBES]


__all__ = ["PROBES", "PROBE_VERSION", "Probe", "default_probes"]
