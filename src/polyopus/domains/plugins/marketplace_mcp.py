"""Stdio MCP runtime for built-in marketplace plugins.

The process is spawned per installed plugin with ``--plugin <id>``. Tools are
described by :mod:`polyopus.domains.plugins.catalog` and every call performs the
real local computation or HTTP request described by the plugin metadata.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import platform
import random
import shutil
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from polyopus.domains.plugins import catalog

from .marketplace_tools import (
    Handler,
    _http_json,
    _http_text,
    _json_text,
    _require,
    air_quality,
    short_link,
    sports_scores,
    travel_inspire,
    unit_convert,
    weather,
    what_to_eat,
    wiki_summary,
)


def _memory_status() -> tuple[int | None, int | None]:
    if sys.platform == "win32":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys), int(status.ullAvailPhys)
        except Exception:  # noqa: BLE001
            pass
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            values: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                key, _, rest = line.partition(":")
                amount = rest.strip().split()[0]
                values[key] = int(amount) * 1024
            total = values.get("MemTotal")
            available = values.get("MemAvailable", values.get("MemFree"))
            return total, available
        except (OSError, ValueError, IndexError):
            pass
    return None, None


def _gib(value: int | None) -> str:
    return f"{value / (1024 ** 3):.2f} GB" if value is not None else "未知"


def server_status(_args: dict[str, Any]) -> str:
    usage = shutil.disk_usage(Path.cwd())
    total_mem, avail_mem = _memory_status()
    lines = [
        f"系统：{platform.platform()}",
        f"Python：{platform.python_version()}",
        f"CPU：{os.cpu_count() or '未知'} 核",
        f"内存：{_gib(avail_mem)} 可用 / {_gib(total_mem)} 总计",
        f"工作目录：{Path.cwd()}",
        (
            f"磁盘：{usage.free / (1024 ** 3):.2f} GB 可用 / "
            f"{usage.total / (1024 ** 3):.2f} GB 总计"
        ),
        f"本地时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    getloadavg = getattr(os, "getloadavg", None)
    if callable(getloadavg):
        try:
            load = getloadavg()
            lines.append(f"负载：{load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}")
        except (AttributeError, OSError):
            pass
    return "\n".join(lines)


# --- qrcode / meme-maker --------------------------------------------------

def qrcode_generate(args: dict[str, Any]) -> str:
    text = _require(args, "text")
    try:
        size = max(120, min(1000, int(args.get("size") or 300)))
    except (TypeError, ValueError):
        size = 300
    url = (
        "https://api.qrserver.com/v1/create-qr-code/?"
        + urllib.parse.urlencode({"size": f"{size}x{size}", "data": text})
    )
    return f"二维码图片：{url}\n![二维码]({url})"


def meme_maker(args: dict[str, Any]) -> str:
    template = str(args.get("template") or "drake")
    if template not in ("drake", "distracted", "success", "crying", "fine"):
        template = "drake"

    def part(value: Any) -> str:
        clean = str(value or "").strip()
        if not clean:
            return "_"
        return urllib.parse.quote(clean.replace(" ", "_"), safe="")

    top = part(args.get("top"))
    bottom = part(args.get("bottom"))
    url = f"https://api.memegen.link/images/{template}/{top}/{bottom}.png?width=600"
    return f"表情包图片：{url}\n![表情包]({url})"


# --- movie-search ---------------------------------------------------------

def movie_search(args: dict[str, Any]) -> str:
    query = _require(args, "query")
    try:
        limit = max(1, min(10, int(args.get("limit") or 5)))
    except (TypeError, ValueError):
        limit = 5
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({
        "term": query, "media": "movie", "entity": "movie",
        "country": "CN", "limit": limit,
    })
    data = _http_json(url)
    results = data.get("results") if isinstance(data, dict) else None
    if not results:
        return f"没有找到与「{query}」相关的电影。"
    lines = [f"影视搜索：{query}"]
    for item in results:
        year = str(item.get("releaseDate") or "")[:4]
        genre = item.get("primaryGenreName") or ""
        lines.append(
            f"- {item.get('trackName') or '未知'}（{year or '年份未知'}，{genre or '类型未知'}）"
            + (f"\n  {item.get('trackViewUrl')}" if item.get("trackViewUrl") else "")
        )
    return "\n".join(lines)


# --- mini-games -----------------------------------------------------------

_TRIVIA: list[dict[str, str]] = [
    {"category": "科学", "q": "光在真空中的速度约是多少？", "a": "约 299,792 公里/秒"},
    {"category": "科学", "q": "人体最大的器官是什么？", "a": "皮肤"},
    {"category": "地理", "q": "世界上面积最大的海洋是？", "a": "太平洋"},
    {"category": "历史", "q": "第一台通用电子计算机通常被认为是？", "a": "ENIAC（1946）"},
    {"category": "自然", "q": "蜜蜂通过什么方式交流蜜源位置？", "a": "摇摆舞"},
    {"category": "技术", "q": "HTTP 默认端口号是？", "a": "80"},
]


def mini_games(args: dict[str, Any]) -> str:
    game = str(args.get("game") or "dice")
    rng = random.SystemRandom()
    if game == "coin":
        return "硬币结果：" + rng.choice(["正面", "反面"])
    if game == "rps":
        choice = str(args.get("choice") or "")
        if choice not in ("rock", "paper", "scissors"):
            mine = rng.choice(["rock", "paper", "scissors"])
            return f"电脑出了 {mine}；传入 choice=rock|paper|scissors 可以和你对战。"
        mine = rng.choice(["rock", "paper", "scissors"])
        labels = {"rock": "石头", "paper": "布", "scissors": "剪刀"}
        wins = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
        result = "平局" if mine == choice else "你赢了" if wins[choice] == mine else "你输了"
        return f"你出 {labels[choice]}，电脑出 {labels[mine]}：{result}"
    if game == "trivia":
        category = str(args.get("category") or "").strip()
        pool = [item for item in _TRIVIA if not category or item["category"] == category]
        if not pool:
            pool = _TRIVIA
        item = rng.choice(pool)
        return f"【{item['category']}】{item['q']}\n答案：{item['a']}"
    try:
        faces = max(2, min(100, int(args.get("faces") or 6)))
    except (TypeError, ValueError):
        faces = 6
    return f"掷出 {faces} 面骰子：{rng.randint(1, faces)}"


# --- market-quotes --------------------------------------------------------

def market_quotes(args: dict[str, Any]) -> str:
    symbol = _require(args, "symbol")
    kind = str(args.get("kind") or "stock")
    if kind == "crypto":
        ident = symbol.strip().lower()
        url = "https://api.coingecko.com/api/v3/simple/price?" + urllib.parse.urlencode({
            "ids": ident,
            "vs_currencies": "usd",
            "include_24hr_change": "true",
        })
        data = _http_json(url)
        row = data.get(ident) if isinstance(data, dict) else None
        if not isinstance(row, dict) or "usd" not in row:
            raise ValueError(f"没有找到加密货币：{symbol}")
        change = row.get("usd_24h_change")
        return (
            f"{ident}：${row['usd']}"
            + (f"（24h {change:+.2f}%）" if isinstance(change, (int, float)) else "")
        )
    ticker = symbol.strip().lower()
    if "." not in ticker:
        ticker += ".us"
    url = "https://stooq.com/q/l/?" + urllib.parse.urlencode({
        "s": ticker, "f": "sd2t2ohlcv", "h": "", "e": "csv",
    })
    text = _http_text(url)
    rows = [row for row in csv.DictReader(io.StringIO(text)) if row]
    if not rows:
        raise ValueError(f"没有找到行情：{symbol}")
    row = rows[0]
    if str(row.get("Close") or "").lower() in ("", "n/a"):
        raise ValueError(f"没有找到行情：{symbol}")
    return (
        f"{ticker.upper()} {row.get('Date')}：开 {row.get('Open')} / "
        f"高 {row.get('High')} / 低 {row.get('Low')} / 收 {row.get('Close')} "
        f"/ 量 {row.get('Volume')}"
    )


# --- ip-lookup ------------------------------------------------------------

def ip_lookup(args: dict[str, Any]) -> str:
    target = str(args.get("ip") or "").strip()
    if not target:
        me = _http_json("https://api.ipify.org?format=json")
        target = str(me.get("ip") or "") if isinstance(me, dict) else ""
    if not target:
        raise ValueError("无法获取当前出口 IP")
    data = _http_json(f"https://ipwho.is/{urllib.parse.quote(target, safe='')}")
    if not isinstance(data, dict) or data.get("success") is False:
        raise ValueError(str((data or {}).get("message") or "IP 查询失败"))
    connection = data.get("connection") or {}
    timezone = data.get("timezone") or {}
    return (
        f"IP：{data.get('ip')}\n"
        f"位置：{data.get('city') or '-'}, {data.get('region') or '-'}, {data.get('country') or '-'}\n"
        f"运营商：{connection.get('isp') or connection.get('org') or '-'}\n"
        f"时区：{timezone.get('id') or '-'}\n"
        f"坐标：{data.get('latitude')}, {data.get('longitude')}"
    )


# --- hot-topics -----------------------------------------------------------

def hot_topics(args: dict[str, Any]) -> str:
    source = str(args.get("source") or "hackernews")
    try:
        limit = max(1, min(10, int(args.get("limit") or 5)))
    except (TypeError, ValueError):
        limit = 5
    if source == "bilibili":
        data = _http_json(
            f"https://api.bilibili.com/x/web-interface/popular?ps={limit}&pn=1",
            headers={"Referer": "https://www.bilibili.com/"},
        )
        items = ((data.get("data") or {}).get("list") or []) if isinstance(data, dict) else []
        if not items:
            return "哔哩哔哩当前没有返回热门内容。"
        lines = ["哔哩哔哩热门："]
        for item in items[:limit]:
            owner = ((item.get("owner") or {}).get("name")) or ""
            stat = item.get("stat") or {}
            lines.append(
                f"- {item.get('title')}"
                + (f"（UP：{owner}" if owner else "（")
                + f"，播放 {stat.get('view')}）"
            )
        return "\n".join(lines)
    ids = _http_json("https://hacker-news.firebaseio.com/v0/topstories.json")
    lines = ["Hacker News 热榜："]
    for story_id in (ids or [])[:limit]:
        item = _http_json(
            f"https://hacker-news.firebaseio.com/v0/item/{story_id}.json",
        )
        if not isinstance(item, dict):
            continue
        link = item.get("url") or f"https://news.ycombinator.com/item?id={story_id}"
        lines.append(
            f"- {item.get('title')}（{item.get('score', 0)} 分）\n  {link}"
        )
    return "\n".join(lines)


# --- github-trending ------------------------------------------------------

def github_trending(args: dict[str, Any]) -> str:
    language = str(args.get("language") or "").strip()
    since = str(args.get("since") or "daily")
    days = {"daily": 1, "weekly": 7, "monthly": 30}.get(since, 1)
    try:
        limit = max(1, min(10, int(args.get("limit") or 5)))
    except (TypeError, ValueError):
        limit = 5
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    qualifiers = [f"created:>{cutoff}", "stars:>5"]
    if language:
        qualifiers.append(f"language:{language}")
    url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode({
        "q": " ".join(qualifiers),
        "sort": "stars",
        "order": "desc",
        "per_page": limit,
    })
    data = _http_json(url, headers={"Accept": "application/vnd.github+json"})
    items = data.get("items") if isinstance(data, dict) else None
    if not items:
        return "没有找到符合条件的 GitHub 仓库。"
    lines = [f"GitHub 趋势（{since}）："]
    for item in items:
        lines.append(
            f"- {item.get('full_name')} ★{item.get('stargazers_count')}"
            + (f"\n  {item.get('description')}" if item.get("description") else "")
            + f"\n  {item.get('html_url')}"
        )
    return "\n".join(lines)


# --- fun-facts / fortune / daily-english ---------------------------------

_FACTS: dict[str, list[str]] = {
    "science": [
        "一杯 250ml 水中约有 8.3×10²⁴ 个水分子。",
        "声音在空气中的速度约为 343 m/s，随温度升高而变快。",
        "人体内的铁元素总量大约可以打出一颗 3 厘米长的铁钉。",
    ],
    "history": [
        "古罗马人曾用尿液作为洗涤剂来清洗衣物。",
        "1889 年，第一台可商业生产的打字机 Remington No.1 上市。",
        "中国宋代已出现世界上最早的纸币「交子」。",
    ],
    "technology": [
        "HTTP 状态码 404 来自“未找到资源”，并不代表服务器宕机。",
        "第一个网页浏览器 WorldWideWeb 同时也是网页编辑器。",
        "UNIX 时间戳从 1970-01-01 00:00:00 UTC 开始计时。",
    ],
    "nature": [
        "章鱼有三颗心脏和蓝色的血液。",
        "一棵成熟的橡树每天可以通过蒸腾作用释放数百升水分。",
        "蜂鸟是唯一能够真正悬停并向后飞行的鸟类。",
    ],
    "space": [
        "金星上的一天比它的一年还要长。",
        "太阳光到达地球大约需要 8 分 20 秒。",
        "木星的大红斑是一场持续了数百年的巨型风暴。",
    ],
}


def fun_facts(args: dict[str, Any]) -> str:
    category = str(args.get("category") or "any")
    if category == "any" or category not in _FACTS:
        pool = [fact for facts in _FACTS.values() for fact in facts]
        category = "随机"
    else:
        pool = _FACTS[category]
    return f"【{category}】{random.SystemRandom().choice(pool)}"


_FORTUNES: list[tuple[str, str, str]] = [
    ("上上签", "顺水推舟", "适合推进搁置已久的重要事项，主动约人沟通会有意外收获。"),
    ("上签", "稳中有进", "把手头的小事做扎实，今天会积累出可见的进展。"),
    ("中上签", "贵人相助", "遇到卡点时不妨直接请教同事或朋友，别独自硬扛。"),
    ("中签", "按部就班", "保持节奏，少做临时决策，完成清单比开新坑更重要。"),
    ("中签", "先难后易", "上午先处理最不想做的事，下午会轻松很多。"),
    ("下签", "以退为进", "遇到争执先暂停十分钟，晚一点再回复效果更好。"),
    ("上签", "灵感在线", "适合写作、设计和头脑风暴，记得随手记录灵感。"),
    ("中上签", "劳逸结合", "安排一次短时间散步，比连续加班更能提升效率。"),
    ("中签", "量力而行", "今天不适合承诺过多，留一点缓冲时间。"),
    ("上签", "人气旺盛", "适合社交与协作，主动分享你的想法会得到回应。"),
    ("中上签", "细水长流", "长期习惯比一时冲刺更有效，今天从最小的一步开始。"),
    ("下签", "谨言慎行", "重要消息先核对再发送，涉及金钱的决定放到明天。"),
]


def fortune(args: dict[str, Any]) -> str:
    name = str(args.get("name") or "").strip()
    seed = f"{date.today().isoformat()}:{name}".encode()
    digest = hashlib.sha256(seed).digest()
    level, keyword, advice = _FORTUNES[digest[0] % len(_FORTUNES)]
    who = f"{name} 的" if name else "今日"
    return f"{who}运势签（{date.today().isoformat()}）\n等级：{level}\n关键词：{keyword}\n建议：{advice}"


_WORDS: list[tuple[str, str, str, str]] = [
    ("serendipity", "/ˌserənˈdɪpəti/", "n. 意外发现美好事物的幸运", "Finding that cafe was pure serendipity."),
    ("resilience", "/rɪˈzɪliəns/", "n. 韧性；恢复能力", "Her resilience helped her through the setback."),
    ("clarity", "/ˈklærəti/", "n. 清晰；明确", "A short break gave him clarity on the decision."),
    ("momentum", "/məˈmentəm/", "n. 势头；动力", "The team kept the momentum after the first win."),
    ("nuance", "/ˈnuːɑːns/", "n. 细微差别", "There is a nuance in the wording that changes the meaning."),
    ("pragmatic", "/præɡˈmætɪk/", "adj. 务实的", "We need a pragmatic solution, not a perfect one."),
    ("empathy", "/ˈempəθi/", "n. 共情；同理心", "Good design starts with empathy for the user."),
    ("iterate", "/ˈɪtəreɪt/", "v. 迭代；反复改进", "Build a small version and iterate quickly."),
    ("concise", "/kənˈsaɪs/", "adj. 简明的", "Keep the summary concise and actionable."),
    ("insight", "/ˈɪnsaɪt/", "n. 洞察；见解", "The survey gave us useful insight into user habits."),
    ("delegate", "/ˈdelɪɡeɪt/", "v. 委派；授权", "Learn to delegate tasks that others can do well."),
    ("sustain", "/səˈsteɪn/", "v. 维持；支撑", "Small habits are easier to sustain over time."),
]


def daily_english(args: dict[str, Any]) -> str:
    raw = str(args.get("date") or "").strip()
    if raw:
        try:
            day = date.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError("date 需要 YYYY-MM-DD 格式") from exc
    else:
        day = date.today()
    word, phonetic, meaning, example = _WORDS[day.toordinal() % len(_WORDS)]
    return f"{day.isoformat()} 每日英语\n{word} {phonetic}\n{meaning}\n例句：{example}"


# --- color-convert --------------------------------------------------------

def _rgb_from_color(raw: str) -> tuple[int, int, int]:
    text = raw.strip().lower()
    if text.startswith("#"):
        value = text[1:]
        if len(value) == 3:
            value = "".join(ch * 2 for ch in value)
        if len(value) != 6:
            raise ValueError("HEX 颜色需要 3 或 6 位")
        return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    if text.startswith("rgb"):
        inside = text[text.find("(") + 1:text.rfind(")")]
        parts = [part.strip() for part in inside.split(",")]
        if len(parts) != 3:
            raise ValueError("RGB 需要三个通道")
        values = []
        for part in parts:
            if part.endswith("%"):
                values.append(round(float(part[:-1]) * 2.55))
            else:
                values.append(round(float(part)))
        rgb = tuple(max(0, min(255, value)) for value in values)
        return int(rgb[0]), int(rgb[1]), int(rgb[2])
    if text.startswith("hsl"):
        inside = text[text.find("(") + 1:text.rfind(")")]
        parts = [part.strip().rstrip("°%") for part in inside.split(",")]
        if len(parts) != 3:
            raise ValueError("HSL 需要三个分量")
        hue = float(parts[0]) % 360 / 360
        sat = max(0.0, min(1.0, float(parts[1]) / 100))
        light = max(0.0, min(1.0, float(parts[2]) / 100))

        def channel(p: float, q: float, t: float) -> float:
            t %= 1.0
            if t < 1 / 6:
                return p + (q - p) * 6 * t
            if t < 1 / 2:
                return q
            if t < 2 / 3:
                return p + (q - p) * (2 / 3 - t) * 6
            return p

        if sat == 0:
            gray = round(light * 255)
            return gray, gray, gray
        q = light * (1 + sat) if light < 0.5 else light + sat - light * sat
        p = 2 * light - q
        return (
            round(channel(p, q, hue + 1 / 3) * 255),
            round(channel(p, q, hue) * 255),
            round(channel(p, q, hue - 1 / 3) * 255),
        )
    raise ValueError("支持 HEX(#2563eb)、rgb(37,99,235) 或 hsl(217,91%,53%)")


def color_convert(args: dict[str, Any]) -> str:
    red, green, blue = _rgb_from_color(_require(args, "color"))
    hex_color = f"#{red:02x}{green:02x}{blue:02x}"
    r, g, b = red / 255, green / 255, blue / 255
    high, low = max(r, g, b), min(r, g, b)
    delta = high - low
    light = (high + low) / 2
    if delta == 0:
        hue = 0.0
        sat = 0.0
    else:
        sat = delta / (1 - abs(2 * light - 1))
        if high == r:
            hue = ((g - b) / delta) % 6
        elif high == g:
            hue = (b - r) / delta + 2
        else:
            hue = (r - g) / delta + 4
        hue *= 60
    return (
        f"HEX：{hex_color}\n"
        f"RGB：rgb({red}, {green}, {blue})\n"
        f"HSL：hsl({hue:.0f}, {sat * 100:.0f}%, {light * 100:.0f}%)"
    )


# --- arxiv-search ---------------------------------------------------------

def arxiv_search(args: dict[str, Any]) -> str:
    query = _require(args, "query")
    try:
        limit = max(1, min(10, int(args.get("max_results") or 3)))
    except (TypeError, ValueError):
        limit = 3
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode({
        "search_query": f"all:{query}",
        "start": 0,
        "max_results": limit,
    })
    xml = _http_text(url)
    root = ET.fromstring(xml)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries = root.findall("atom:entry", ns)
    if not entries:
        return f"没有找到与「{query}」相关的 arXiv 论文。"
    lines = [f"arXiv 检索：{query}"]
    for entry in entries:
        title = " ".join((entry.findtext("atom:title", default="", namespaces=ns)).split())
        summary = " ".join((entry.findtext("atom:summary", default="", namespaces=ns)).split())
        authors = [
            author.findtext("atom:name", default="", namespaces=ns)
            for author in entry.findall("atom:author", ns)
        ]
        link = ""
        for candidate in entry.findall("atom:link", ns):
            if candidate.get("rel") == "alternate":
                link = candidate.get("href") or ""
                break
        published = str(entry.findtext("atom:published", default="", namespaces=ns))[:10]
        lines.append(
            f"- {title}（{published}）\n"
            f"  作者：{', '.join(author for author in authors if author) or '—'}\n"
            f"  摘要：{summary[:400]}{'…' if len(summary) > 400 else ''}"
            + (f"\n  {link}" if link else "")
        )
    return "\n".join(lines)


HANDLERS: dict[str, dict[str, Handler]] = {
    "wiki-summary": {"summary": wiki_summary},
    "what-to-eat": {"pick": what_to_eat},
    "weather": {"forecast": weather},
    "unit-convert": {"convert": unit_convert},
    "travel-inspire": {"suggest": travel_inspire},
    "sports-scores": {"scores": sports_scores},
    "short-link": {"shorten": short_link},
    "server-status": {"status": server_status},
    "qrcode": {"generate": qrcode_generate},
    "movie-search": {"search": movie_search},
    "mini-games": {"play": mini_games},
    "meme-maker": {"create": meme_maker},
    "market-quotes": {"quote": market_quotes},
    "ip-lookup": {"lookup": ip_lookup},
    "hot-topics": {"list": hot_topics},
    "github-trending": {"trending": github_trending},
    "fun-facts": {"random_fact": fun_facts},
    "fortune": {"draw": fortune},
    "daily-english": {"word": daily_english},
    "color-convert": {"convert": color_convert},
    "arxiv-search": {"search": arxiv_search},
    "air-quality": {"check": air_quality},
}


def _plugin_id() -> str:
    argv = sys.argv[1:]
    for index, item in enumerate(argv):
        if item == "--plugin" and index + 1 < len(argv):
            return argv[index + 1]
        if item.startswith("--plugin="):
            return item.split("=", 1)[1]
    return os.environ.get("POLYOPUS_PLUGIN_ID", "")


def _result(request_id: Any, result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": request_id, "result": result,
    }, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error(request_id: Any, code: int, message: str) -> None:
    sys.stdout.write(json.dumps({
        "jsonrpc": "2.0", "id": request_id,
        "error": {"code": code, "message": message},
    }, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    plugin_id = _plugin_id()
    tools = catalog.plugin_tool_descriptors(plugin_id)
    handlers = HANDLERS.get(plugin_id, {})
    tool_specs = [
        {
            "name": tool["name"],
            "description": tool["description"],
            "inputSchema": tool["inputSchema"],
        }
        for tool in tools
    ]
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        method = str(message.get("method") or "")
        request_id = message.get("id")
        if method == "initialize":
            _result(request_id, {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": f"polyopus-market-{plugin_id}",
                    "version": "1.0.0",
                },
            })
        elif method == "tools/list":
            _result(request_id, {"tools": tool_specs})
        elif method == "tools/call":
            params = message.get("params") or {}
            name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            handler = handlers.get(name)
            if handler is None or not isinstance(arguments, dict):
                _result(request_id, {
                    "isError": True,
                    "content": [{
                        "type": "text",
                        "text": f"未知工具或参数错误：{name}",
                    }],
                })
                continue
            try:
                output = _json_text(handler(arguments))
            except Exception as exc:  # noqa: BLE001 - tool failures become content
                _result(request_id, {
                    "isError": True,
                    "content": [{"type": "text", "text": f"调用失败：{exc}"}],
                })
                continue
            _result(request_id, {
                "content": [{"type": "text", "text": output}],
            })
        elif request_id is not None:
            _error(request_id, -32601, "method not found")


if __name__ == "__main__":
    main()
