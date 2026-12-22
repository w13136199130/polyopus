"""HTTP/tool handlers for built-in marketplace MCP plugins (split, LV3-02)."""

from __future__ import annotations

import json
import random
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

USER_AGENT = "Mozilla/5.0 (compatible; PolyOpusPlugin/1.0)"
Handler = Callable[[dict[str, Any]], str]


def _require(args: dict[str, Any], key: str) -> str:
    value = str(args.get(key) or "").strip()
    if not value:
        raise ValueError(f"缺少参数 {key}")
    return value


def _http_text(url: str, *, timeout: float = 10.0, headers: dict[str, str] | None = None) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw: bytes = response.read()
    return raw.decode("utf-8", errors="replace")


def _http_json(url: str, *, timeout: float = 10.0, headers: dict[str, str] | None = None) -> Any:
    return json.loads(_http_text(url, timeout=timeout, headers=headers))


def _json_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


# --- wiki-summary ---------------------------------------------------------

def wiki_summary(args: dict[str, Any]) -> str:
    title = _require(args, "title")
    lang = str(args.get("lang") or "zh")
    if lang not in ("zh", "en"):
        lang = "zh"
    url = (
        f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/"
        f"{urllib.parse.quote(title, safe='')}"
    )
    data = _http_json(url, headers={"Accept": "application/json"})
    if not isinstance(data, dict):
        return "维基百科没有返回有效结果。"
    if data.get("type") == "disambiguation":
        return f"「{data.get('title') or title}」是一个消歧义页面，请提供更具体的条目名称。"
    parts = [f"# {data.get('title') or title}"]
    if data.get("description"):
        parts.append(str(data["description"]))
    if data.get("extract"):
        parts.append(str(data["extract"]))
    page = ((data.get("content_urls") or {}).get("desktop") or {}).get("page")
    if page:
        parts.append(f"来源：{page}")
    return "\n\n".join(parts)


# --- what-to-eat ----------------------------------------------------------

_DISHES: dict[str, list[str]] = {
    "breakfast": [
        "豆浆油条", "小笼包配粥", "煎饼果子", "牛奶燕麦加鸡蛋",
        "皮蛋瘦肉粥", "三明治配咖啡", "牛肉米粉", "生煎包配豆花",
    ],
    "lunch": [
        "番茄牛腩饭", "宫保鸡丁盖饭", "麻辣香锅", "黄焖鸡米饭",
        "兰州拉面", "轻食鸡胸沙拉", "照烧鸡腿饭", "剁椒鱼头配米饭",
    ],
    "dinner": [
        "清蒸鱼配时蔬", "麻婆豆腐", "菌菇鸡汤", "日式寿喜锅",
        "咖喱鸡肉饭", "虾仁炒饭", "干锅花菜", "番茄肥牛锅",
    ],
    "any": [
        "番茄鸡蛋面", "饺子", "烤肉拌饭", "麻辣烫", "鳗鱼饭",
        "酸菜鱼", "小炒黄牛肉", "寿司拼盘", "砂锅粥", "螺蛳粉",
    ],
}


def what_to_eat(args: dict[str, Any]) -> str:
    meal = str(args.get("meal") or "any")
    if meal not in _DISHES:
        meal = "any"
    avoid = [
        item.strip().lower()
        for item in str(args.get("avoid") or "").replace("，", ",").split(",")
        if item.strip()
    ]
    pool = _DISHES[meal] if meal != "any" else [
        dish for dishes in _DISHES.values() for dish in dishes
    ]
    filtered = [
        dish for dish in pool
        if not any(word in dish.lower() for word in avoid)
    ]
    if not filtered:
        return "筛选后没有可推荐的菜品，试试减少忌口关键词。"
    rng = random.SystemRandom()
    picks = rng.sample(filtered, min(3, len(filtered)))
    return "今天推荐：\n" + "\n".join(f"{index + 1}. {dish}" for index, dish in enumerate(picks))


# --- weather / air-quality shared geocoding -------------------------------

_WMO: dict[int, str] = {
    0: "晴", 1: "大致晴朗", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "强毛毛雨", 61: "小雨", 63: "中雨",
    65: "大雨", 71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "强阵雨", 82: "暴雨", 95: "雷阵雨", 96: "雷雨伴冰雹",
    99: "强雷雨伴冰雹",
}


def _geocode(city: str) -> dict[str, Any]:
    url = (
        "https://geocoding-api.open-meteo.com/v1/search?"
        + urllib.parse.urlencode({
            "name": city, "count": 1, "language": "zh", "format": "json",
        })
    )
    data = _http_json(url)
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list) or not results:
        raise ValueError(f"没有找到城市：{city}")
    place = results[0]
    if not isinstance(place, dict):
        raise ValueError(f"没有找到城市：{city}")
    return place


def weather(args: dict[str, Any]) -> str:
    city = _require(args, "city")
    try:
        days = max(1, min(7, int(args.get("days") or 3)))
    except (TypeError, ValueError):
        days = 3
    place = _geocode(city)
    lat = place["latitude"]
    lon = place["longitude"]
    label = ", ".join(
        str(item) for item in (
            place.get("name"), place.get("admin1"), place.get("country"),
        ) if item
    )
    url = (
        "https://api.open-meteo.com/v1/forecast?"
        + urllib.parse.urlencode({
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": days,
        })
    )
    data = _http_json(url)
    current = data.get("current") or {}
    daily = data.get("daily") or {}
    lines = [
        f"{label} 天气",
        (
            f"当前：{_WMO.get(int(current.get('weather_code') or 0), '未知')}，"
            f"{current.get('temperature_2m')}°C（体感 {current.get('apparent_temperature')}°C），"
            f"湿度 {current.get('relative_humidity_2m')}%，风速 {current.get('wind_speed_10m')} km/h"
        ),
        "预报：",
    ]
    dates = daily.get("time") or []
    for index, day in enumerate(dates):
        code = int((daily.get("weather_code") or [0])[index] or 0)
        rain = (daily.get("precipitation_probability_max") or [None])[index]
        lines.append(
            f"- {day} {_WMO.get(code, '未知')} "
            f"{daily.get('temperature_2m_min', [None])[index]}~"
            f"{daily.get('temperature_2m_max', [None])[index]}°C"
            + (f"，降水概率 {rain}%" if rain is not None else "")
        )
    return "\n".join(lines)


def air_quality(args: dict[str, Any]) -> str:
    city = _require(args, "city")
    place = _geocode(city)
    label = ", ".join(
        str(item) for item in (
            place.get("name"), place.get("admin1"), place.get("country"),
        ) if item
    )
    url = (
        "https://air-quality-api.open-meteo.com/v1/air-quality?"
        + urllib.parse.urlencode({
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "current": (
                "us_aqi,pm10,pm2_5,carbon_monoxide,nitrogen_dioxide,"
                "sulphur_dioxide,ozone"
            ),
            "timezone": "auto",
        })
    )
    data = _http_json(url)
    current = data.get("current") or {}
    aqi = current.get("us_aqi")
    try:
        aqi_value = float(str(aqi))
        level = (
            "优" if aqi_value <= 50 else "良" if aqi_value <= 100
            else "轻度污染" if aqi_value <= 150 else "中度污染"
            if aqi_value <= 200 else "重度污染" if aqi_value <= 300 else "严重污染"
        )
    except (TypeError, ValueError):
        level = "未知"
    return (
        f"{label} 空气质量：AQI {aqi}（{level}）\n"
        f"PM2.5 {current.get('pm2_5')} μg/m³ · PM10 {current.get('pm10')} μg/m³\n"
        f"臭氧 {current.get('ozone')} μg/m³ · 二氧化氮 {current.get('nitrogen_dioxide')} μg/m³\n"
        f"一氧化碳 {current.get('carbon_monoxide')} μg/m³ · 二氧化硫 {current.get('sulphur_dioxide')} μg/m³"
    )


# --- unit-convert ---------------------------------------------------------

_UNITS: dict[str, tuple[str, dict[str, float]]] = {
    "length": ("m", {
        "m": 1.0, "km": 1000.0, "cm": 0.01, "mm": 0.001,
        "mi": 1609.344, "ft": 0.3048, "in": 0.0254, "yd": 0.9144,
        "nmi": 1852.0,
    }),
    "mass": ("kg", {
        "kg": 1.0, "g": 0.001, "mg": 0.000001, "lb": 0.45359237,
        "oz": 0.028349523125, "t": 1000.0, "jin": 0.5, "liang": 0.05,
    }),
    "area": ("m2", {
        "m2": 1.0, "km2": 1_000_000.0, "cm2": 0.0001, "ha": 10_000.0,
        "acre": 4046.8564224, "ft2": 0.09290304,
    }),
    "volume": ("l", {
        "l": 1.0, "ml": 0.001, "m3": 1000.0, "gal": 3.785411784,
        "qt": 0.946352946, "cup": 0.2365882365,
    }),
    "speed": ("m/s", {
        "m/s": 1.0, "km/h": 0.2777777778, "mph": 0.44704, "kn": 0.5144444444,
    }),
    "data": ("b", {
        "b": 1.0, "kb": 1024.0, "mb": 1024.0 ** 2, "gb": 1024.0 ** 3,
        "tb": 1024.0 ** 4,
    }),
}

_UNIT_ALIASES: dict[str, str] = {
    "meter": "m", "meters": "m", "公里": "km", "千米": "km", "米": "m",
    "厘米": "cm", "毫米": "mm", "英里": "mi", "英尺": "ft", "英寸": "in",
    "码": "yd", "克": "g", "千克": "kg", "公斤": "kg", "斤": "jin",
    "两": "liang", "磅": "lb", "盎司": "oz", "吨": "t",
    "平方公里": "km2", "公顷": "ha", "亩": "acre",
    "升": "l", "毫升": "ml", "加仑": "gal",
    "迈": "km/h", "节": "kn", "字节": "b", "千字节": "kb", "兆": "mb",
    "gib": "gb", "mib": "mb", "kib": "kb",
}


def _norm_unit(value: str) -> str:
    clean = value.strip().lower().replace(" ", "")
    return _UNIT_ALIASES.get(clean, clean)


def unit_convert(args: dict[str, Any]) -> str:
    raw_value = args.get("value")
    try:
        value = float(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("value 必须是数字") from exc
    source = _norm_unit(_require(args, "from"))
    target = _norm_unit(_require(args, "to"))
    temps = {"c": "C", "°c": "C", "摄氏": "C", "f": "F", "°f": "F", "华氏": "F", "k": "K"}
    if source in temps and target in temps:
        src = temps[source]
        dst = temps[target]
        celsius = value if src == "C" else (value - 32) * 5 / 9 if src == "F" else value - 273.15
        result = celsius if dst == "C" else celsius * 9 / 5 + 32 if dst == "F" else celsius + 273.15
        return f"{value:g}°{src} = {result:.6g}°{dst}"
    for category, (_, factors) in _UNITS.items():
        if source in factors and target in factors:
            result = value * factors[source] / factors[target]
            return f"{value:g} {source} = {result:.6g} {target}（{category}）"
    raise ValueError(f"不支持的或不同类别的单位：{source} -> {target}")


# --- travel-inspire -------------------------------------------------------

_TRAVEL: list[dict[str, Any]] = [
    {"name": "大理", "seasons": {"spring", "autumn", "winter"}, "interests": {"nature", "culture", "city"},
     "tip": "环洱海骑行，清晨去喜洲古镇吃破酥粑粑。"},
    {"name": "成都", "seasons": {"spring", "autumn"}, "interests": {"food", "culture", "city"},
     "tip": "上午看熊猫，下午人民公园喝茶，晚上火锅。"},
    {"name": "厦门", "seasons": {"spring", "autumn", "winter"}, "interests": {"island", "food", "city"},
     "tip": "鼓浪屿住一晚，环岛路看日出。"},
    {"name": "哈尔滨", "seasons": {"winter"}, "interests": {"culture", "city"},
     "tip": "冰雪大世界夜场 + 中央大街俄式建筑。"},
    {"name": "杭州", "seasons": {"spring", "autumn"}, "interests": {"nature", "culture"},
     "tip": "西湖西线徒步，龙井村喝茶。"},
    {"name": "喀什", "seasons": {"spring", "autumn"}, "interests": {"culture", "food"},
     "tip": "老城巷子慢逛，周日牛羊大巴扎。"},
    {"name": "三亚", "seasons": {"winter"}, "interests": {"island", "nature"},
     "tip": "避开节假日，蜈支洲岛提前订票。"},
    {"name": "青岛", "seasons": {"summer", "autumn"}, "interests": {"island", "food", "city"},
     "tip": "老城区散步，啤酒博物馆后去海边。"},
    {"name": "丽江", "seasons": {"spring", "autumn"}, "interests": {"nature", "culture"},
     "tip": "清晨束河古镇，预留一天玉龙雪山。"},
    {"name": "西安", "seasons": {"spring", "autumn"}, "interests": {"culture", "food"},
     "tip": "陕历博提前预约，傍晚城墙骑行。"},
    {"name": "京都", "seasons": {"spring", "autumn"}, "interests": {"culture", "city"},
     "tip": "早起去清水寺，避开周末岚山人流。"},
    {"name": "清迈", "seasons": {"winter"}, "interests": {"food", "culture", "nature"},
     "tip": "古城寺庙 + 素贴山，周末夜市。"},
    {"name": "冰岛", "seasons": {"summer", "winter"}, "interests": {"nature"},
     "tip": "夏季环岛自驾，冬季追极光预留弹性天数。"},
    {"name": "巴厘岛", "seasons": {"summer", "autumn", "winter"}, "interests": {"island", "nature"},
     "tip": "乌布住两晚，南部海滩看日落。"},
]


def travel_inspire(args: dict[str, Any]) -> str:
    season = str(args.get("season") or "any")
    interest = str(args.get("interest") or "any")
    try:
        count = max(1, min(5, int(args.get("count") or 3)))
    except (TypeError, ValueError):
        count = 3
    pool = [
        item for item in _TRAVEL
        if (season == "any" or season in item["seasons"])
        and (interest == "any" or interest in item["interests"])
    ]
    if not pool:
        return "暂时没有完全匹配的目的地，可以放宽季节或兴趣条件。"
    picks = random.SystemRandom().sample(pool, min(count, len(pool)))
    return "\n".join(f"- {item['name']}：{item['tip']}" for item in picks)


# --- sports-scores --------------------------------------------------------

_ESPN: dict[str, tuple[str, str]] = {
    "nba": ("basketball", "nba"),
    "premier-league": ("soccer", "eng.1"),
    "laliga": ("soccer", "esp.1"),
    "nfl": ("football", "nfl"),
}


def sports_scores(args: dict[str, Any]) -> str:
    league = str(args.get("league") or "nba")
    if league not in _ESPN:
        league = "nba"
    sport, path = _ESPN[league]
    query: dict[str, str] = {}
    day = str(args.get("date") or "").strip()
    if day:
        if len(day) != 8 or not day.isdigit():
            raise ValueError("date 需要 YYYYMMDD 格式")
        query["dates"] = day
    url = f"https://site.api.espn.com/apis/site/v2/sports/{sport}/{path}/scoreboard"
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = _http_json(url)
    events = data.get("events") if isinstance(data, dict) else None
    if not events:
        return f"{league} 当前没有可展示的比赛。"
    lines = [f"{league} 赛况："]
    for event in events[:8]:
        competitions = event.get("competitions") or []
        comp = competitions[0] if competitions else {}
        competitors = comp.get("competitors") or []
        sides = []
        for competitor in competitors:
            team = competitor.get("team") or {}
            score = competitor.get("score")
            name = team.get("displayName") or team.get("name") or "?"
            sides.append(f"{name} {score if score is not None else '-'}")
        status = ((event.get("status") or {}).get("type") or {}).get("description") or ""
        lines.append(
            f"- {event.get('name') or comp.get('date', '')}："
            + " vs ".join(sides)
            + (f"（{status}）" if status else "")
        )
    return "\n".join(lines)


# --- short-link -----------------------------------------------------------

def short_link(args: dict[str, Any]) -> str:
    url = _require(args, "url")
    if not url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头")
    endpoint = "https://is.gd/create.php?" + urllib.parse.urlencode({
        "format": "json", "url": url,
    })
    data = _http_json(endpoint)
    if isinstance(data, dict) and data.get("errorcode"):
        raise ValueError(str(data.get("errormessage") or "短链接服务拒绝请求"))
    short = data.get("shorturl") if isinstance(data, dict) else None
    if not short:
        raise ValueError("短链接服务没有返回结果")
    return f"短链接：{short}\n原始链接：{url}"


# --- server-status --------------------------------------------------------

