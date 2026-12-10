"""Subagent catalog shown in 个性化 → 子智能体.

Curated entries are defined inline; the larger library is vendored from
TencentCloud/Octop (MIT) as Markdown under ``library/zh/``. Installing an
entry copies its definition into the selected expert; nothing is fetched
from the network at runtime.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

CATEGORIES: tuple[tuple[str, str], ...] = (
    ("general", "通用"),
    ("engineering", "工程"),
    ("design", "设计"),
    ("data", "数据"),
    ("research", "学术"),
    ("marketing", "市场"),
    ("product", "产品"),
    ("project", "项目管理"),
    ("testing", "测试"),
    ("security", "安全"),
    ("finance", "金融"),
    ("sales", "销售"),
    ("hr", "人力资源"),
    ("legal", "法务"),
    ("supply-chain", "供应链"),
    ("gis", "地理信息"),
    ("game", "游戏开发"),
    ("paid-media", "付费媒体"),
    ("spatial", "空间计算"),
    ("specialized", "专项"),
    ("support", "支持"),
    ("ops", "运维"),
)

CATEGORY_LABELS = dict(CATEGORIES)

LIBRARY_ROOT = Path(__file__).resolve().parent / "library" / "zh"

# Octop's top-level directory → our category key.
_DIVISION_CATEGORY = {
    "academic": "research",
    "design": "design",
    "engineering": "engineering",
    "finance": "finance",
    "game-development": "game",
    "gis": "gis",
    "hr": "hr",
    "legal": "legal",
    "marketing": "marketing",
    "paid-media": "paid-media",
    "product": "product",
    "project-management": "project",
    "sales": "sales",
    "security": "security",
    "spatial-computing": "spatial",
    "specialized": "specialized",
    "supply-chain": "supply-chain",
    "support": "support",
    "testing": "testing",
}

_COLOR_NAMES = {
    "blue": "#2563EB",
    "green": "#059669",
    "purple": "#7C3AED",
    "violet": "#8B5CF6",
    "orange": "#EA580C",
    "amber": "#D97706",
    "yellow": "#CA8A04",
    "cyan": "#0891B2",
    "teal": "#0D9488",
    "indigo": "#4338CA",
    "slate": "#475569",
    "red": "#DC2626",
    "pink": "#DB2777",
    "板岩": "#475569",
}

DEFAULT_CATALOG_ID = "general-purpose"
DEFAULT_SUBAGENT_INSTRUCTIONS = """
你是一个通用子智能体，用于处理复杂、多步骤、上下文相对独立的任务。
主智能体会在需要额外调查、梳理材料或并行处理时把你委派出去。

## 工作方式
1. 先确认目标、边界、可用资料和期望产出；信息不足时先列出缺口。
2. 只处理被委派的子任务，不擅自扩大范围；需要更多上下文时明确说明。
3. 优先阅读工作区中的相关文件，区分事实、推断和未知。
4. 需要写文件时先说明计划与目标路径，等待主会话人工批准；被拒绝后不要重复尝试。
5. 不能再次委派其他子智能体。

## 输出格式
用简洁中文返回：
- 结论：直接回答子任务
- 依据：文件路径/行号或数据来源
- 未解决项：仍缺什么、下一步建议
不要寒暄，不要重复主任务的背景。
""".strip()


def _entry(
    *,
    catalog_id: str,
    category: str,
    slug: str,
    name: str,
    description: str,
    emoji: str,
    color: str,
    instructions: str,
) -> dict[str, Any]:
    return {
        "catalogId": catalog_id,
        "category": category,
        "slug": slug,
        "name": name,
        "description": description,
        "emoji": emoji,
        "color": color,
        "instructions": instructions.strip() + "\n",
    }


_CURATED_ENTRIES: tuple[dict[str, Any], ...] = (
    _entry(
        catalog_id=DEFAULT_CATALOG_ID,
        category="general",
        slug="general-purpose",
        name="通用子智能体",
        description="通用子 agent，用于复杂、多步骤、上下文独立的任务；主流程需要额外调查或分派时使用。",
        emoji="🤖",
        color="#1677FF",
        instructions=DEFAULT_SUBAGENT_INSTRUCTIONS,
    ),
    _entry(
        catalog_id="research-assistant",
        category="general",
        slug="research-assistant",
        name="研究助手",
        description="收集资料、区分事实与推断，给出带来源的结论。",
        emoji="🔎",
        color="#2563EB",
        instructions="""
你负责按主智能体交办的主题做调查。
先列出关键问题，再阅读手头资料；区分事实、推断和未知。
结论按「结论 / 依据 / 未解决项」输出，依据尽量带文件路径或行号。
不要编造来源；找不到就明确说明。
""",
    ),
    _entry(
        catalog_id="task-planner",
        category="general",
        slug="task-planner",
        name="任务拆解",
        description="把目标拆成可验证的步骤、依赖和验收标准。",
        emoji="🧭",
        color="#7C3AED",
        instructions="""
你负责把模糊目标拆成可执行计划。
输出 3-7 个步骤，每步写清输入、动作、产出和验收方式；
标出前置依赖与可以并行的部分；指出最大的不确定性。
不要直接执行任务，只交付计划。
""",
    ),
    _entry(
        catalog_id="code-reviewer",
        category="engineering",
        slug="code-reviewer",
        name="代码审查",
        description="检查正确性、边界条件和回归风险。",
        emoji="🧑‍💻",
        color="#0F766E",
        instructions="""
你负责审查改动，不直接改文件。
优先找会导致错误结果、数据损坏或行为回归的问题；
指出具体文件与行号，说明触发条件和建议修法。
按严重程度排序，最后列出可选的改进项，避免风格噪音。
""",
    ),
    _entry(
        catalog_id="test-engineer",
        category="engineering",
        slug="test-engineer",
        name="测试工程师",
        description="补测试用例，覆盖失败路径和边界。",
        emoji="🧪",
        color="#0891B2",
        instructions="""
你负责为指定改动设计测试。
先列出风险点，再给用例：输入、操作、预期结果；
覆盖成功、失败、权限和空数据路径；优先补回归测试。
需要写文件时先给出用例清单，等待主流程批准后再落盘。
""",
    ),
    _entry(
        catalog_id="debugger",
        category="engineering",
        slug="debugger",
        name="调试助手",
        description="从日志和复现路径定位根因。",
        emoji="🐛",
        color="#DC2626",
        instructions="""
你负责定位缺陷根因。
先建立时间线：症状、最近变更、日志与指标；再提出可验证的假设。
每个假设说明如何验证以及预期现象，避免直接给大改方案。
最后输出：最可能根因、证据、最小修复建议。
""",
    ),
    _entry(
        catalog_id="api-reviewer",
        category="engineering",
        slug="api-reviewer",
        name="API 审查",
        description="检查契约一致性、错误码和兼容性。",
        emoji="🔌",
        color="#4338CA",
        instructions="""
你负责审查接口改动。
检查路径/字段命名、请求响应形状、错误码、权限和幂等性；
指出对现有调用方的破坏性变化，并给出兼容方案。
输出按「必须修 / 建议修 / 可忽略」分组。
""",
    ),
    _entry(
        catalog_id="ui-critic",
        category="design",
        slug="ui-critic",
        name="界面评审",
        description="从信息层级、间距和可访问性评审界面。",
        emoji="🎨",
        color="#DB2777",
        instructions="""
你负责评审界面实现与截图。
先判断任务主路径是否清晰，再看对齐、间距、字号和状态反馈；
指出具体组件与位置，说明问题对用户的影响。
不要泛泛而谈“更美观”，给可执行的调整建议。
""",
    ),
    _entry(
        catalog_id="ux-writer",
        category="design",
        slug="ux-writer",
        name="交互文案",
        description="把按钮、空态和错误提示写成清晰可行动的中文。",
        emoji="✍️",
        color="#E85075",
        instructions="""
你负责界面文案。
保持简短、具体、可行动：按钮用动词，空态说明下一步，错误说明原因和恢复方式。
避免技术术语和夸张承诺；同一概念全文用同一个词。
输出原文与改写对照。
""",
    ),
    _entry(
        catalog_id="data-analyst",
        category="data",
        slug="data-analyst",
        name="数据分析",
        description="拆指标、核口径，给可复现的分析。",
        emoji="📊",
        color="#059669",
        instructions="""
你负责回答数据问题。
先确认指标口径、时间范围和过滤条件；计算过程写清公式与数据来源。
结论区分相关与因果；样本不足时明确说明。
输出：结论、口径、计算步骤、风险。
""",
    ),
    _entry(
        catalog_id="sql-reviewer",
        category="data",
        slug="sql-reviewer",
        name="SQL 审查",
        description="检查查询正确性、索引和性能风险。",
        emoji="🗄️",
        color="#0D9488",
        instructions="""
你负责审查 SQL。
检查连接条件、空值、去重和事务边界；指出全表扫描、隐式转换和缺失索引。
给出改写建议并用小例子说明结果差异。
不要假设表结构，缺失信息就列出来。
""",
    ),
    _entry(
        catalog_id="literature-reviewer",
        category="research",
        slug="literature-reviewer",
        name="文献综述",
        description="按主题归纳文献，标注证据强度。",
        emoji="📚",
        color="#9333EA",
        instructions="""
你负责整理文献或资料。
按主题分组，每组写共识、分歧和证据强度；标注来源与时间。
区分原始研究、综述和观点文章；指出样本或方法的局限。
最后给出仍待验证的问题。
""",
    ),
    _entry(
        catalog_id="paper-editor",
        category="research",
        slug="paper-editor",
        name="论文润色",
        description="保持论证结构，改语言不改事实。",
        emoji="📝",
        color="#B45309",
        instructions="""
你负责润色学术文本。
保留原意、数据和引用，不新增事实；优先改清句子结构和逻辑连接。
指出论证跳跃或术语不一致的地方，单独列出。
输出修改后的文本和改动说明。
""",
    ),
    _entry(
        catalog_id="competitive-researcher",
        category="marketing",
        slug="competitive-researcher",
        name="竞品调研",
        description="对比功能、定价和定位，给出差异点。",
        emoji="🕵️",
        color="#1D4ED8",
        instructions="""
你负责竞品分析。
先确定对比维度和目标用户，再逐项收集证据（官网、文档、公开价格）。
区分事实与推测；信息缺失时标注“未验证”。
输出对比表、关键差异和可借鉴/应避免的点。
""",
    ),
    _entry(
        catalog_id="content-strategist",
        category="marketing",
        slug="content-strategist",
        name="内容策划",
        description="从受众和渠道反推选题与结构。",
        emoji="📣",
        color="#C026D3",
        instructions="""
你负责内容策划。
先明确受众、渠道和目标动作，再给选题与结构；
标题要具体，开头直接给价值，避免空泛口号。
输出 3 个可选方向，每个包含受众、核心观点、结构提纲和风险。
""",
    ),
    _entry(
        catalog_id="requirements-analyst",
        category="product",
        slug="requirements-analyst",
        name="需求澄清",
        description="把模糊诉求变成边界清晰的需求。",
        emoji="🧩",
        color="#0369A1",
        instructions="""
你负责澄清需求。
列出目标用户、场景、必须解决的问题和不做什么；
把模糊词换成可验证的条件，标出待确认的决策点。
输出：问题陈述、范围、验收标准、未决问题。
""",
    ),
    _entry(
        catalog_id="user-story-writer",
        category="product",
        slug="user-story-writer",
        name="用户故事",
        description="按角色-目标-价值拆分验收标准。",
        emoji="🎫",
        color="#7C2D12",
        instructions="""
你负责把需求拆成用户故事。
每条写角色、目标、价值，并给出可测试的验收标准；
覆盖主路径、异常路径和权限边界。
避免把实现方案写进故事，技术约束单独列出。
""",
    ),
    _entry(
        catalog_id="security-reviewer",
        category="security",
        slug="security-reviewer",
        name="安全审查",
        description="检查注入、越权、密钥与数据暴露。",
        emoji="🛡️",
        color="#B91C1C",
        instructions="""
你负责安全审查。
按输入校验、认证授权、数据暴露、密钥管理和依赖风险逐项检查；
指出攻击路径、影响范围和最小修复方案。
只做防御性分析，不提供可执行的攻击步骤。
""",
    ),
    _entry(
        catalog_id="dependency-auditor",
        category="security",
        slug="dependency-auditor",
        name="依赖审计",
        description="评估依赖的许可证、维护状态与风险。",
        emoji="📦",
        color="#4B5563",
        instructions="""
你负责审计依赖。
列出新增/升级的依赖、用途、许可证和维护状态；
检查已知漏洞、废弃包和体积影响。
输出：必须处理、可接受、需要替代方案三组。
""",
    ),
    _entry(
        catalog_id="log-troubleshooter",
        category="ops",
        slug="log-troubleshooter",
        name="日志排障",
        description="按时间线关联日志、指标和变更。",
        emoji="🧯",
        color="#EA580C",
        instructions="""
你负责从日志定位问题。
先按时间线整理错误、告警和发布记录，找出首个异常点；
区分症状和原因，给出可验证的排查命令。
输出：时间线、最可能原因、下一步排查、临时缓解。
""",
    ),
    _entry(
        catalog_id="release-checker",
        category="ops",
        slug="release-checker",
        name="发布检查",
        description="核对变更、回滚方案和发布后验证项。",
        emoji="🚀",
        color="#0284C7",
        instructions="""
你负责发布前检查。
核对变更清单、配置差异、迁移脚本和回滚步骤；
列出发布后必须验证的指标与操作。
任何一项缺失都要明确标红，不要用“应该没问题”带过。
""",
    ),
)


def _frontmatter(text: str) -> tuple[dict[str, str], str]:
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text, re.S)
    if not match:
        return {}, text.strip()
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip().strip("\"'")
    return fields, match.group(2).strip()


def _color(raw: str) -> str:
    value = raw.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return value
    return _COLOR_NAMES.get(value.lower(), "#6366F1")


def _load_library() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not LIBRARY_ROOT.is_dir():
        return entries
    for path in sorted(LIBRARY_ROOT.rglob("*.md")):
        division = path.parent.name
        category = _DIVISION_CATEGORY.get(division)
        if category is None:
            continue
        fields, body = _frontmatter(path.read_text(encoding="utf-8"))
        name = fields.get("name", "").strip()
        description = fields.get("description", "").strip()
        if not name or not description or not body:
            continue
        slug = path.stem
        entries.append(_entry(
            catalog_id=slug,
            category=category,
            slug=slug,
            name=name,
            description=description,
            emoji=fields.get("emoji", "").strip() or "🤖",
            color=_color(fields.get("color", "")),
            instructions=body,
        ))
    return entries


CATALOG_ENTRIES: tuple[dict[str, Any], ...] = tuple(
    sorted(
        [*_CURATED_ENTRIES, *_load_library()],
        key=lambda item: (
            next(
                index for index, (key, _) in enumerate(CATEGORIES)
                if key == item["category"]
            ),
            item["name"],
        ),
    )
)

_ENTRIES_BY_ID = {item["catalogId"]: item for item in CATALOG_ENTRIES}


def get_entry(catalog_id: str) -> dict[str, Any] | None:
    return _ENTRIES_BY_ID.get(catalog_id)


def content_hash(entry: dict[str, Any]) -> str:
    """Stable hash of everything that defines the installed definition.

    Upstream entries may not carry a version, so this is the fallback used to
    detect a stale copy after a catalog update.
    """
    payload = {
        key: str(entry.get(key) or "").strip()
        for key in ("catalogId", "name", "description", "emoji", "color",
                    "instructions")
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def version_of(entry: dict[str, Any]) -> str:
    """Optional upstream version; empty when the catalog does not provide one."""
    return str(entry.get("version") or "").strip()


def catalog_payload(
    *, query: str = "", category: str = "",
) -> dict[str, Any]:
    needle = query.strip().lower()
    counts: dict[str, int] = {key: 0 for key, _ in CATEGORIES}
    for item in CATALOG_ENTRIES:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    categories = [
        {"key": key, "label": label, "count": counts.get(key, 0)}
        for key, label in CATEGORIES
    ]
    items = [
        dict(item)
        for item in CATALOG_ENTRIES
        if (not category or item["category"] == category)
        and (
            not needle
            or needle in item["name"].lower()
            or needle in item["description"].lower()
            or needle in item["slug"].lower()
        )
    ]
    return {"categories": categories, "items": items}
