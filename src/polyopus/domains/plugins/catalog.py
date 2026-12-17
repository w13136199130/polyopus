"""Built-in plugin marketplace catalog.

Every entry is backed by a real MCP runtime exposed by
``polyopus.domains.plugins.marketplace_mcp``. Installing an entry registers
executable tools; there are no registered-only placeholder plugins here.
"""

from __future__ import annotations

from typing import Any

MARKET_CATEGORIES: tuple[str, ...] = (
    "全部", "生活", "资讯", "财经", "影音", "趣味", "游戏", "工具", "运维",
)


def _tool(
    name: str, description: str, properties: dict[str, Any] | None = None,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": list(required),
        },
    }


MARKET_PLUGINS: tuple[dict[str, Any], ...] = (
    {
        "id": "wiki-summary",
        "name": "维基摘要",
        "category": "资讯",
        "icon": "📚",
        "color": "#0f766e",
        "version": "0.2.0",
        "description": "读取 Wikipedia 条目摘要，快速了解一个概念或人物。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "summary", "读取维基百科条目的简介",
                {
                    "title": {"type": "string", "description": "条目名称，例如 Python"},
                    "lang": {
                        "type": "string", "enum": ["zh", "en"], "default": "zh",
                        "description": "维基语言",
                    },
                },
                ("title",),
            ),
        ],
    },
    {
        "id": "what-to-eat",
        "name": "今天吃什么",
        "category": "生活",
        "icon": "🍜",
        "color": "#ea580c",
        "version": "0.1.0",
        "description": "按餐次和忌口随机推荐菜品，解决每日选择困难。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "pick", "随机推荐今天吃什么",
                {
                    "meal": {
                        "type": "string",
                        "enum": ["any", "breakfast", "lunch", "dinner"],
                        "default": "any",
                    },
                    "avoid": {"type": "string", "description": "不想吃的关键词，逗号分隔"},
                },
            ),
        ],
    },
    {
        "id": "weather",
        "name": "天气",
        "category": "生活",
        "icon": "🌤",
        "color": "#2563eb",
        "version": "0.2.0",
        "description": "查询全球城市当前天气与未来几天预报（Open-Meteo，无需 API Key）。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "forecast", "按城市查询天气和预报",
                {
                    "city": {"type": "string", "description": "城市名称，例如 杭州 或 Tokyo"},
                    "days": {
                        "type": "integer", "minimum": 1, "maximum": 7, "default": 3,
                    },
                },
                ("city",),
            ),
        ],
    },
    {
        "id": "unit-convert",
        "name": "单位换算",
        "category": "工具",
        "icon": "⇄",
        "color": "#7c3aed",
        "version": "0.1.0",
        "description": "长度、重量、温度、面积、体积、速度与数据大小单位互转。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "convert", "换算数值单位",
                {
                    "value": {"type": "number", "description": "待换算数值"},
                    "from": {"type": "string", "description": "原单位，例如 km、kg、C、GB"},
                    "to": {"type": "string", "description": "目标单位，例如 m、lb、F、MB"},
                },
                ("value", "from", "to"),
            ),
        ],
    },
    {
        "id": "travel-inspire",
        "name": "旅行灵感",
        "category": "生活",
        "icon": "🧳",
        "color": "#0891b2",
        "version": "0.1.0",
        "description": "按季节与偏好推荐旅行目的地和行程灵感。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "suggest", "推荐适合当前季节的旅行地",
                {
                    "season": {
                        "type": "string",
                        "enum": ["any", "spring", "summer", "autumn", "winter"],
                        "default": "any",
                    },
                    "interest": {
                        "type": "string",
                        "enum": ["any", "food", "nature", "culture", "city", "island"],
                        "default": "any",
                    },
                    "count": {
                        "type": "integer", "minimum": 1, "maximum": 5, "default": 3,
                    },
                },
            ),
        ],
    },
    {
        "id": "sports-scores",
        "name": "赛况",
        "category": "资讯",
        "icon": "🏆",
        "color": "#dc2626",
        "version": "0.1.0",
        "description": "查看 NBA、英超、西甲等近期比赛比分与赛程（ESPN 公开数据）。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "scores", "查询近期比赛比分",
                {
                    "league": {
                        "type": "string",
                        "enum": ["nba", "premier-league", "laliga", "nfl"],
                        "default": "nba",
                    },
                    "date": {
                        "type": "string",
                        "description": "可选，YYYYMMDD 格式",
                    },
                },
            ),
        ],
    },
    {
        "id": "short-link",
        "name": "短链接",
        "category": "工具",
        "icon": "🔗",
        "color": "#0284c7",
        "version": "0.1.0",
        "description": "将长 URL 压缩为 is.gd 短链接，方便分享。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "shorten", "生成短链接",
                {"url": {"type": "string", "description": "http/https 长链接"}},
                ("url",),
            ),
        ],
    },
    {
        "id": "server-status",
        "name": "服务器状态",
        "category": "运维",
        "icon": "🖥",
        "color": "#475569",
        "version": "0.1.0",
        "description": "查看运行服务的操作系统、CPU、内存与磁盘占用。",
        "permissions": ["tools:call"],
        "tools": [
            _tool("status", "读取当前服务器基础运行状态"),
        ],
    },
    {
        "id": "qrcode",
        "name": "二维码",
        "category": "工具",
        "icon": "▦",
        "color": "#111827",
        "version": "0.1.0",
        "description": "把文本或链接生成二维码图片链接。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "generate", "生成二维码图片 URL",
                {
                    "text": {"type": "string", "description": "需要编码的文本或链接"},
                    "size": {
                        "type": "integer", "minimum": 120, "maximum": 1000,
                        "default": 300,
                    },
                },
                ("text",),
            ),
        ],
    },
    {
        "id": "movie-search",
        "name": "影视搜索",
        "category": "影音",
        "icon": "🎬",
        "color": "#9333ea",
        "version": "0.1.0",
        "description": "搜索电影信息、导演、年份与简介（iTunes 公开目录）。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "search", "按关键词搜索电影",
                {
                    "query": {"type": "string", "description": "电影名称或关键词"},
                    "limit": {
                        "type": "integer", "minimum": 1, "maximum": 10, "default": 5,
                    },
                },
                ("query",),
            ),
        ],
    },
    {
        "id": "mini-games",
        "name": "小游戏",
        "category": "游戏",
        "icon": "🎲",
        "color": "#d97706",
        "version": "0.2.0",
        "description": "掷骰子、猜硬币、石头剪刀布与随机趣味问答。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "play", "进行一个小游戏",
                {
                    "game": {
                        "type": "string",
                        "enum": ["dice", "coin", "rps", "trivia"],
                        "default": "dice",
                    },
                    "faces": {
                        "type": "integer", "minimum": 2, "maximum": 100, "default": 6,
                    },
                    "choice": {
                        "type": "string",
                        "enum": ["rock", "paper", "scissors"],
                    },
                    "category": {"type": "string"},
                },
            ),
        ],
    },
    {
        "id": "meme-maker",
        "name": "表情包",
        "category": "趣味",
        "icon": "😂",
        "color": "#f59e0b",
        "version": "0.1.0",
        "description": "使用常见模板生成文字表情包图片链接。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "create", "生成表情包图片链接",
                {
                    "top": {"type": "string", "description": "上方文字"},
                    "bottom": {"type": "string", "description": "下方文字"},
                    "template": {
                        "type": "string",
                        "enum": ["drake", "distracted", "success", "crying", "fine"],
                        "default": "drake",
                    },
                },
            ),
        ],
    },
    {
        "id": "market-quotes",
        "name": "行情",
        "category": "财经",
        "icon": "📈",
        "color": "#15803d",
        "version": "0.1.0",
        "description": "查询美股/基金行情与主流加密货币价格。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "quote", "查询股票或加密货币行情",
                {
                    "symbol": {
                        "type": "string",
                        "description": "代码，例如 AAPL、SPY、bitcoin",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["stock", "crypto"],
                        "default": "stock",
                    },
                },
                ("symbol",),
            ),
        ],
    },
    {
        "id": "ip-lookup",
        "name": "IP 查询",
        "category": "工具",
        "icon": "🌐",
        "color": "#0d9488",
        "version": "0.1.0",
        "description": "查询 IP 归属地、运营商与时区信息。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "lookup", "查询 IP 信息；留空时查询当前出口 IP",
                {"ip": {"type": "string", "description": "可选的 IPv4/IPv6 地址"}},
            ),
        ],
    },
    {
        "id": "hot-topics",
        "name": "热榜",
        "category": "资讯",
        "icon": "🔥",
        "color": "#e11d48",
        "version": "0.1.0",
        "description": "查看 Hacker News 或哔哩哔哩热门内容。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "list", "获取热门榜单",
                {
                    "source": {
                        "type": "string",
                        "enum": ["hackernews", "bilibili"],
                        "default": "hackernews",
                    },
                    "limit": {
                        "type": "integer", "minimum": 1, "maximum": 10, "default": 5,
                    },
                },
            ),
        ],
    },
    {
        "id": "github-trending",
        "name": "GitHub 趋势",
        "category": "资讯",
        "icon": "🐙",
        "color": "#24292f",
        "version": "0.1.0",
        "description": "按语言与时间范围查看近期高星 GitHub 仓库。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "trending", "查看 GitHub 热门仓库",
                {
                    "language": {"type": "string", "description": "可选，如 python、typescript"},
                    "since": {
                        "type": "string",
                        "enum": ["daily", "weekly", "monthly"],
                        "default": "daily",
                    },
                    "limit": {
                        "type": "integer", "minimum": 1, "maximum": 10, "default": 5,
                    },
                },
            ),
        ],
    },
    {
        "id": "fun-facts",
        "name": "趣味百科",
        "category": "趣味",
        "icon": "🧠",
        "color": "#6366f1",
        "version": "0.1.0",
        "description": "随机返回一条科学、历史、技术或自然冷知识。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "random_fact", "随机获取一条冷知识",
                {
                    "category": {
                        "type": "string",
                        "enum": ["any", "science", "history", "technology", "nature", "space"],
                        "default": "any",
                    },
                },
            ),
        ],
    },
    {
        "id": "fortune",
        "name": "抽签运势",
        "category": "趣味",
        "icon": "🎴",
        "color": "#c026d3",
        "version": "0.1.0",
        "description": "每日抽签，给出运势关键词与行动建议。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "draw", "抽一张今日运势签",
                {"name": {"type": "string", "description": "可选昵称"}},
            ),
        ],
    },
    {
        "id": "daily-english",
        "name": "每日英语",
        "category": "工具",
        "icon": "🔤",
        "color": "#0284c7",
        "version": "0.1.0",
        "description": "每日一词：音标、释义与英文例句。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "word", "获取某天的英语单词",
                {"date": {"type": "string", "description": "可选，YYYY-MM-DD"}},
            ),
        ],
    },
    {
        "id": "color-convert",
        "name": "颜色转换",
        "category": "工具",
        "icon": "🎨",
        "color": "#db2777",
        "version": "0.1.0",
        "description": "在 HEX、RGB 与 HSL 颜色格式之间转换。",
        "permissions": ["tools:call"],
        "tools": [
            _tool(
                "convert", "转换颜色格式并输出三种表示",
                {"color": {"type": "string", "description": "HEX、rgb(...) 或 hsl(...)"}},
                ("color",),
            ),
        ],
    },
    {
        "id": "arxiv-search",
        "name": "arXiv 论文查询",
        "category": "资讯",
        "icon": "📄",
        "color": "#b91c1c",
        "version": "0.1.0",
        "description": "按关键词检索 arXiv 论文标题、作者、摘要与原文链接。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "search", "检索 arXiv 论文",
                {
                    "query": {"type": "string", "description": "检索关键词"},
                    "max_results": {
                        "type": "integer", "minimum": 1, "maximum": 10, "default": 3,
                    },
                },
                ("query",),
            ),
        ],
    },
    {
        "id": "air-quality",
        "name": "空气质量",
        "category": "生活",
        "icon": "🌿",
        "color": "#16a34a",
        "version": "0.1.0",
        "description": "查询城市空气质量与 PM2.5、PM10、臭氧等指标。",
        "permissions": ["network", "tools:call"],
        "tools": [
            _tool(
                "check", "查询城市空气质量",
                {"city": {"type": "string", "description": "城市名称"}},
                ("city",),
            ),
        ],
    },
)

_BY_ID = {entry["id"]: entry for entry in MARKET_PLUGINS}


def find_market_plugin(plugin_id: str) -> dict[str, Any] | None:
    return _BY_ID.get(plugin_id)


def plugin_tool_descriptors(plugin_id: str) -> list[dict[str, Any]]:
    entry = _BY_ID.get(plugin_id)
    return list(entry["tools"]) if entry else []


__all__ = [
    "MARKET_CATEGORIES", "MARKET_PLUGINS", "find_market_plugin",
    "plugin_tool_descriptors",
]
