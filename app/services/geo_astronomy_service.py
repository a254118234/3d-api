from __future__ import annotations

import datetime as dt
import json
import math
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.db import extract_typed_value

# Aligned with 150 `env-engine.js` `WEATHER` & `MANUAL_WEATHER` physics profiles:
# cloud (0..1), cloudType ('cumulus'|'stratus'|'storm'), visKm (km), sunMul (direct sun multiplier),
# rain (0..1), snow (0..1), wet (0..1), snowCover (0..1), haze (0..1), dust (0..1),
# wind (0..1), lightning (0..1), sat (saturation multiplier)
WEATHER_PRESET_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "clear",
        "label": "晴",
        "code": "100",
        "cloud": 0.08,
        "cloudType": "cumulus",
        "visKm": 25.0,
        "sunMul": 1.0,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.0,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.15,
        "windScale": 2,
        "lightning": 0.0,
        "sat": 1.0,
    },
    {
        "id": "few_clouds",
        "label": "少云",
        "code": "102",
        "cloud": 0.25,
        "cloudType": "cumulus",
        "visKm": 25.0,
        "sunMul": 0.96,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.0,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.18,
        "windScale": 2,
        "lightning": 0.0,
        "sat": 1.0,
    },
    {
        "id": "partly_cloudy",
        "label": "多云",
        "code": "101",
        "cloud": 0.55,
        "cloudType": "cumulus",
        "visKm": 20.0,
        "sunMul": 0.85,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.0,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.22,
        "windScale": 3,
        "lightning": 0.0,
        "sat": 0.96,
    },
    {
        "id": "overcast",
        "label": "阴",
        "code": "104",
        "cloud": 0.95,
        "cloudType": "stratus",
        "visKm": 12.0,
        "sunMul": 0.22,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.05,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.22,
        "windScale": 3,
        "lightning": 0.0,
        "sat": 0.75,
    },
    {
        "id": "mist",
        "label": "轻雾",
        "code": "500",
        "cloud": 0.55,
        "cloudType": "stratus",
        "visKm": 3.0,
        "sunMul": 0.58,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.18,
        "snowCover": 0.0,
        "haze": 0.08,
        "dust": 0.0,
        "wind": 0.10,
        "windScale": 1,
        "lightning": 0.0,
        "sat": 0.78,
    },
    {
        "id": "dense_fog",
        "label": "浓雾",
        "code": "509",
        "cloud": 0.82,
        "cloudType": "stratus",
        "visKm": 0.45,
        "sunMul": 0.25,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.30,
        "snowCover": 0.0,
        "haze": 0.12,
        "dust": 0.0,
        "wind": 0.08,
        "windScale": 1,
        "lightning": 0.0,
        "sat": 0.50,
    },
    {
        "id": "haze",
        "label": "霾",
        "code": "511",
        "cloud": 0.48,
        "cloudType": "stratus",
        "visKm": 2.5,
        "sunMul": 0.45,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.0,
        "snowCover": 0.0,
        "haze": 0.72,
        "dust": 0.0,
        "wind": 0.15,
        "windScale": 2,
        "lightning": 0.0,
        "sat": 0.60,
    },
    {
        "id": "dust",
        "label": "浮尘",
        "code": "503",
        "cloud": 0.45,
        "cloudType": "stratus",
        "visKm": 1.8,
        "sunMul": 0.38,
        "rain": 0.0,
        "snow": 0.0,
        "wet": 0.0,
        "snowCover": 0.0,
        "haze": 0.15,
        "dust": 0.72,
        "wind": 0.75,
        "windScale": 6,
        "lightning": 0.0,
        "sat": 0.62,
    },
    {
        "id": "light_rain",
        "label": "小雨",
        "code": "305",
        "cloud": 0.95,
        "cloudType": "stratus",
        "visKm": 7.0,
        "sunMul": 0.15,
        "rain": 0.34,
        "snow": 0.0,
        "wet": 0.72,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.25,
        "windScale": 3,
        "lightning": 0.0,
        "sat": 0.65,
    },
    {
        "id": "heavy_rain",
        "label": "大雨",
        "code": "307",
        "cloud": 1.0,
        "cloudType": "storm",
        "visKm": 3.0,
        "sunMul": 0.07,
        "rain": 0.85,
        "snow": 0.0,
        "wet": 1.0,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.48,
        "windScale": 5,
        "lightning": 0.0,
        "sat": 0.55,
    },
    {
        "id": "thunderstorm",
        "label": "雷阵雨",
        "code": "303",
        "cloud": 1.0,
        "cloudType": "storm",
        "visKm": 2.8,
        "sunMul": 0.06,
        "rain": 0.92,
        "snow": 0.0,
        "wet": 1.0,
        "snowCover": 0.0,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.72,
        "windScale": 6,
        "lightning": 1.0,
        "sat": 0.55,
    },
    {
        "id": "light_snow",
        "label": "小雪",
        "code": "400",
        "cloud": 0.95,
        "cloudType": "stratus",
        "visKm": 6.0,
        "sunMul": 0.18,
        "rain": 0.0,
        "snow": 0.38,
        "wet": 0.15,
        "snowCover": 0.55,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.22,
        "windScale": 3,
        "lightning": 0.0,
        "sat": 0.60,
    },
    {
        "id": "heavy_snow",
        "label": "大雪",
        "code": "402",
        "cloud": 1.0,
        "cloudType": "stratus",
        "visKm": 1.5,
        "sunMul": 0.08,
        "rain": 0.0,
        "snow": 0.88,
        "wet": 0.20,
        "snowCover": 0.95,
        "haze": 0.0,
        "dust": 0.0,
        "wind": 0.42,
        "windScale": 4,
        "lightning": 0.0,
        "sat": 0.50,
    },
]

PERIOD_CATALOG: List[str] = ["黎明", "白天", "黄昏", "夜晚", "深夜"]

# 150 `weather-feed.js` PHENOM_CODE & QWeather / WMO code normalization
PHENOM_CODE_MAP: Dict[str, Dict[str, str]] = {
    "clear": {"none": "100"},
    "cloudy": {"none": "101"},
    "overcast": {"none": "104"},
    "rain": {"light": "305", "moderate": "306", "heavy": "307", "extreme": "310"},
    "sleet": {"light": "404", "moderate": "405", "heavy": "405", "extreme": "405"},
    "snow": {"light": "400", "moderate": "401", "heavy": "402", "extreme": "403"},
    "fog": {"light": "500", "moderate": "501", "heavy": "509", "extreme": "515"},
    "haze": {"light": "502", "moderate": "511", "heavy": "512", "extreme": "513"},
    "dust": {"light": "504", "moderate": "503", "heavy": "507", "extreme": "508"},
}

QWEATHER_CODE_TO_PRESET_ID: Dict[str, str] = {
    "100": "clear",
    "150": "clear",
    "102": "few_clouds",
    "152": "few_clouds",
    "101": "partly_cloudy",
    "103": "partly_cloudy",
    "151": "partly_cloudy",
    "153": "partly_cloudy",
    "104": "overcast",
    "200": "partly_cloudy",
    "205": "partly_cloudy",
    "206": "partly_cloudy",
    "207": "partly_cloudy",
    "208": "dust",
    "300": "light_rain",
    "301": "heavy_rain",
    "302": "thunderstorm",
    "303": "thunderstorm",
    "304": "thunderstorm",
    "305": "light_rain",
    "306": "light_rain",
    "307": "heavy_rain",
    "308": "heavy_rain",
    "309": "light_rain",
    "310": "heavy_rain",
    "311": "heavy_rain",
    "312": "heavy_rain",
    "313": "light_snow",
    "314": "light_rain",
    "315": "heavy_rain",
    "316": "heavy_rain",
    "317": "heavy_rain",
    "318": "heavy_rain",
    "399": "light_rain",
    "400": "light_snow",
    "401": "light_snow",
    "402": "heavy_snow",
    "403": "heavy_snow",
    "404": "light_snow",
    "405": "light_snow",
    "406": "light_snow",
    "407": "light_snow",
    "408": "light_snow",
    "409": "heavy_snow",
    "410": "heavy_snow",
    "499": "light_snow",
    "500": "mist",
    "501": "mist",
    "502": "haze",
    "503": "dust",
    "504": "dust",
    "507": "dust",
    "508": "dust",
    "509": "dense_fog",
    "510": "dense_fog",
    "511": "haze",
    "512": "haze",
    "513": "haze",
    "514": "dense_fog",
    "515": "dense_fog",
}

WMO_CODE_TO_QWEATHER: Dict[int, Tuple[str, str, str, bool]] = {
    0: ("100", "clear", "none", False),
    1: ("102", "cloudy", "none", False),
    2: ("101", "cloudy", "none", False),
    3: ("104", "overcast", "none", False),
    45: ("500", "fog", "light", False),
    48: ("509", "fog", "heavy", False),
    51: ("305", "rain", "light", False),
    53: ("305", "rain", "light", False),
    55: ("306", "rain", "moderate", False),
    56: ("404", "sleet", "light", False),
    57: ("405", "sleet", "moderate", False),
    61: ("305", "rain", "light", False),
    63: ("306", "rain", "moderate", False),
    65: ("307", "rain", "heavy", False),
    66: ("404", "sleet", "light", False),
    67: ("405", "sleet", "heavy", False),
    71: ("400", "snow", "light", False),
    73: ("401", "snow", "moderate", False),
    75: ("402", "snow", "heavy", False),
    77: ("400", "snow", "light", False),
    80: ("305", "rain", "light", False),
    81: ("306", "rain", "moderate", False),
    82: ("307", "rain", "heavy", False),
    85: ("400", "snow", "light", False),
    86: ("402", "snow", "heavy", False),
    95: ("302", "rain", "moderate", True),
    96: ("303", "rain", "heavy", True),
    99: ("303", "rain", "extreme", True),
}

# Cache keyed by (round(lat, 2), round(lon, 2)) -> {"ts": epoch_s, "obs": dict}
_LIVE_WEATHER_CACHE: Dict[Tuple[float, float], Dict[str, Any]] = {}
LIVE_WEATHER_TTL_SEC = 600.0
LIVE_WEATHER_MAX_STALE_SEC = 10800.0  # 180 min aligned with 150 `weather-feed.js`


def ms_to_beaufort(speed_ms: float) -> int:
    s = max(0.0, float(speed_ms or 0.0))
    thresholds = [0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7]
    scale = 0
    for idx, thr in enumerate(thresholds):
        if s >= thr:
            scale = idx + 1
        else:
            break
    return scale


def resolve_weather_code_and_preset(
    code: Optional[str] = None,
    phenomenon: Optional[str] = None,
    intensity: Optional[str] = None,
    thunder: bool = False,
) -> Tuple[str, Dict[str, Any]]:
    raw_c = str(code or "").strip()
    if raw_c in QWEATHER_CODE_TO_PRESET_ID:
        pid = QWEATHER_CODE_TO_PRESET_ID[raw_c]
        preset = next((w for w in WEATHER_PRESET_CATALOG if w["id"] == pid), WEATHER_PRESET_CATALOG[0])
        return raw_c, preset

    for w in WEATHER_PRESET_CATALOG:
        if raw_c and (w["id"] == raw_c or w["label"] == raw_c or w["code"] == raw_c):
            return w["code"], w

    ph_map = PHENOM_CODE_MAP.get(str(phenomenon or "").strip().lower())
    if ph_map:
        inten = str(intensity or "none").strip().lower()
        if phenomenon == "rain" and thunder:
            resolved_c = "303" if inten in {"heavy", "extreme"} else "302"
        else:
            resolved_c = ph_map.get(inten) or ph_map.get("moderate") or ph_map.get("none") or "100"
        pid = QWEATHER_CODE_TO_PRESET_ID.get(resolved_c, "clear")
        preset = next((w for w in WEATHER_PRESET_CATALOG if w["id"] == pid), WEATHER_PRESET_CATALOG[0])
        return resolved_c, preset

    return "100", WEATHER_PRESET_CATALOG[0]


def format_weather_word(code: str, wind_scale: int, label: str = "") -> str:
    if not code or code == "999":
        return ""
    if int(wind_scale or 0) >= 6 and str(code).startswith("1"):
        return "大风"
    txt = str(label or "").strip()
    return txt[:4]


def _default_http_json_fetcher(url: str, timeout_sec: float = 2.4) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "3d-ngx-weather-feed/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def fetch_live_meteorology_by_coords(
    lat: float,
    lon: float,
    tz_name: str = "Asia/Shanghai",
    allow_remote: Optional[bool] = None,
    fetcher: Optional[Callable[[str, float], Dict[str, Any]]] = None,
    now_epoch: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """
    Zero-hardcoding live meteorological feed resolver for ANY site coordinates (`lat`, `lon`).
    Supports custom `LIVE_WEATHER_API_URL` upstream or Open-Meteo WMO feed, with 10-minute TTL cache
    and 180-minute stale window (aligned with 150 `weather-feed.js`).
    """
    now_s = float(now_epoch if now_epoch is not None else time.time())
    key = (round(float(lat), 2), round(float(lon), 2))
    cached = _LIVE_WEATHER_CACHE.get(key)
    if cached and (now_s - cached["ts"]) < LIVE_WEATHER_TTL_SEC and fetcher is None:
        age = max(0, int(round(now_s - cached["ts"])))
        return {**cached["obs"], "ageSec": age, "stale": False}

    if allow_remote is None:
        allow_remote = (
            os.environ.get("DISABLE_LIVE_WEATHER_FETCH") != "1"
            and os.environ.get("DISABLE_SIMULATOR") != "1"
        )
    if not allow_remote and fetcher is None:
        if cached and (now_s - cached["ts"]) < LIVE_WEATHER_MAX_STALE_SEC:
            age = max(0, int(round(now_s - cached["ts"])))
            return {**cached["obs"], "ageSec": age, "stale": True}
        return None

    do_fetch = fetcher or _default_http_json_fetcher
    custom_upstream = os.environ.get("LIVE_WEATHER_API_URL", "").strip()
    try:
        if custom_upstream:
            sep = "&" if "?" in custom_upstream else "?"
            url = f"{custom_upstream}{sep}{urllib.parse.urlencode({'lat': round(lat, 4), 'lon': round(lon, 4)})}"
            payload = do_fetch(url, 2.4)
            now_blk = payload.get("now") if isinstance(payload, dict) else None
            if isinstance(now_blk, dict):
                q_code, preset = resolve_weather_code_and_preset(
                    code=now_blk.get("code"),
                    phenomenon=now_blk.get("phenomenon"),
                    intensity=now_blk.get("intensity"),
                    thunder=bool(now_blk.get("thunder")),
                )
                ws = int(now_blk.get("windScale") or preset["windScale"])
                obs = {
                    "code": q_code,
                    "presetId": preset["id"],
                    "label": preset["label"],
                    "phenomenon": str(now_blk.get("phenomenon") or "clear"),
                    "intensity": str(now_blk.get("intensity") or "none"),
                    "thunder": bool(now_blk.get("thunder")),
                    "tempC": round(float(now_blk["temp"]), 1) if now_blk.get("temp") is not None else None,
                    "windScale": ws,
                    "windSpeedMs": round(float(now_blk.get("windSpeedMs") or 0.0), 1),
                    "windDirDeg": round(float(now_blk.get("windDirDeg") or 0.0), 0),
                    "obsTime": str(payload.get("obsTime") or now_blk.get("obsTime") or ""),
                    "source": "upstream_weather_api",
                }
                _LIVE_WEATHER_CACHE[key] = {"ts": now_s, "obs": obs}
                return {**obs, "ageSec": 0, "stale": False}

        q_params = urllib.parse.urlencode(
            {
                "latitude": round(float(lat), 4),
                "longitude": round(float(lon), 4),
                "current": "temperature_2m,weather_code,wind_speed_10m,wind_direction_10m",
                "wind_speed_unit": "ms",
                "timezone": tz_name or "Asia/Shanghai",
            }
        )
        om_url = f"https://api.open-meteo.com/v1/forecast?{q_params}"
        om_data = do_fetch(om_url, 2.4)
        cur_blk = om_data.get("current") if isinstance(om_data, dict) else None
        if isinstance(cur_blk, dict) and cur_blk.get("weather_code") is not None:
            wmo = int(cur_blk.get("weather_code") or 0)
            q_code, phenom, inten, is_thunder = WMO_CODE_TO_QWEATHER.get(wmo, ("100", "clear", "none", False))
            _, preset = resolve_weather_code_and_preset(
                code=q_code, phenomenon=phenom, intensity=inten, thunder=is_thunder
            )
            spd_ms = float(cur_blk.get("wind_speed_10m") or 0.0)
            ws = ms_to_beaufort(spd_ms)
            temp_v = cur_blk.get("temperature_2m")
            obs = {
                "code": q_code,
                "wmoCode": wmo,
                "presetId": preset["id"],
                "label": preset["label"],
                "phenomenon": phenom,
                "intensity": inten,
                "thunder": is_thunder,
                "tempC": round(float(temp_v), 1) if temp_v is not None else None,
                "windScale": ws,
                "windSpeedMs": round(spd_ms, 1),
                "windDirDeg": round(float(cur_blk.get("wind_direction_10m") or 0.0), 0),
                "obsTime": str(cur_blk.get("time") or ""),
                "source": "open_meteo_live",
            }
            _LIVE_WEATHER_CACHE[key] = {"ts": now_s, "obs": obs}
            return {**obs, "ageSec": 0, "stale": False}
    except Exception:
        if cached and (now_s - cached["ts"]) < LIVE_WEATHER_MAX_STALE_SEC:
            age = max(0, int(round(now_s - cached["ts"])))
            return {**cached["obs"], "ageSec": age, "stale": True}
    return None


def _fmt_hhmm(minutes_from_midnight: float) -> str:
    total = int(round(minutes_from_midnight)) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def compute_site_geo_weather(
    conn: sqlite3.Connection,
    site_attrs: Dict[str, Any],
    env_device_ids: Optional[List[str]] = None,
    now_dt: Optional[dt.datetime] = None,
    allow_remote_weather: Optional[bool] = None,
    weather_fetcher: Optional[Callable[[str, float], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Zero-hardcoding geographic astronomy & meteorological context resolver:
    Reads `latitude`, `longitude`, `city`, `timezone` from `siteAttrs` (`SERVER_SCOPE` on any site `ASSET`),
    merges live meteorological observation when online (aligned with 150 `weather-feed.js`), and seamlessly
    falls back to bound `env_sensor` telemetry + NOAA solar astronomy in offline/intranet environments.
    """
    lat = float(site_attrs.get("latitude") or 37.8081)
    lon = float(site_attrs.get("longitude") or 112.5618)
    city = str(site_attrs.get("city") or "本地")
    tz_name = str(site_attrs.get("timezone") or "Asia/Shanghai")

    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = dt.timezone(dt.timedelta(hours=8))

    cur = now_dt.astimezone(tz) if now_dt else dt.datetime.now(tz)
    doy = cur.timetuple().tm_yday
    minutes_now = cur.hour * 60.0 + cur.minute + cur.second / 60.0

    # NOAA solar declination & equation of time
    gamma = 2.0 * math.pi / 365.0 * (doy - 1 + (cur.hour - 12) / 24.0)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2 * gamma)
        - 0.040849 * math.sin(2 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2 * gamma)
        + 0.000907 * math.sin(2 * gamma)
        - 0.002697 * math.cos(3 * gamma)
        + 0.00148 * math.sin(3 * gamma)
    )

    lat_rad = math.radians(lat)
    zenith_sr = math.radians(90.833)
    cos_ha = (math.cos(zenith_sr) / (math.cos(lat_rad) * math.cos(decl))) - math.tan(lat_rad) * math.tan(decl)
    cos_ha = max(-0.999, min(0.999, cos_ha))
    ha_deg = math.degrees(math.acos(cos_ha))

    tz_offset_hours = (cur.utcoffset() or dt.timedelta(hours=8)).total_seconds() / 3600.0
    solar_noon_min = 720.0 - 4.0 * lon - eqtime + tz_offset_hours * 60.0
    sunrise_min = solar_noon_min - 4.0 * ha_deg
    sunset_min = solar_noon_min + 4.0 * ha_deg

    # Current solar elevation & direction vector (+X East, +Y Up, -Z North)
    true_solar_min = (minutes_now + eqtime + 4.0 * lon - 60.0 * tz_offset_hours) % 1440.0
    hour_angle_rad = math.radians(true_solar_min / 4.0 - 180.0)
    sin_el = math.sin(lat_rad) * math.sin(decl) + math.cos(lat_rad) * math.cos(decl) * math.cos(hour_angle_rad)
    sin_el = max(-1.0, min(1.0, sin_el))
    el_rad = math.asin(sin_el)
    el_deg = round(math.degrees(el_rad), 2)

    cos_el = max(1e-4, math.cos(el_rad))
    sin_az = -math.cos(decl) * math.sin(hour_angle_rad) / cos_el
    cos_az = (math.sin(decl) - math.sin(lat_rad) * sin_el) / (math.cos(lat_rad) * cos_el)
    az_rad = math.atan2(sin_az, cos_az)  # 0 = North, +pi/2 = East
    sun_dir = [
        round(cos_el * math.sin(az_rad), 4),
        round(sin_el, 4),
        round(-cos_el * math.cos(az_rad), 4),
    ]

    # Classify into 5 hospital/campus time-of-day periods (aligned with 150 `periodAt`)
    if minutes_now < sunrise_min - 40.0 or minutes_now >= 1380.0:
        period = "深夜"
    elif minutes_now < sunrise_min + 80.0:
        period = "黎明"
    elif minutes_now < sunset_min - 80.0:
        period = "白天"
    elif minutes_now < sunset_min + 40.0:
        period = "黄昏"
    else:
        period = "夜晚"

    # Representative target minutes for each manual period (aligned with 150 `periodTime`)
    period_minutes = {
        "黎明": round(sunrise_min + 20.0, 1),
        "白天": round((sunrise_min + sunset_min) * 0.5 - 60.0, 1),
        "黄昏": round(sunset_min - 15.0, 1),
        "夜晚": round(min(sunset_min + 150.0, 1350.0), 1),
        "深夜": 120.0,
    }

    # Live outdoor sensor telemetry from bound `env_sensor` role
    sensor_temp_c: Optional[float] = None
    irradiance_wm2: Optional[float] = None
    sensor_wx_code: Optional[str] = None
    sensor_wind_scale: Optional[int] = None
    for eid in env_device_ids or []:
        rows = conn.execute(
            "SELECT key, str_v, long_v, dbl_v, bool_v, json_v FROM ts_kv_latest WHERE entity_id = ? AND key IN ('ambient_temp_c', 'ambient_temp', 'irradiance_wm2', 'weather_code', 'wind_scale')",
            (eid,),
        ).fetchall()
        for r in rows:
            val = extract_typed_value(r)
            if r["key"] in ("ambient_temp_c", "ambient_temp") and isinstance(val, (int, float)) and sensor_temp_c is None:
                sensor_temp_c = round(float(val), 1)
            elif r["key"] == "irradiance_wm2" and isinstance(val, (int, float)):
                irradiance_wm2 = round(float(val), 1)
            elif r["key"] == "weather_code" and val is not None and sensor_wx_code is None:
                sensor_wx_code = str(val).strip()
            elif r["key"] == "wind_scale" and isinstance(val, (int, float)) and sensor_wind_scale is None:
                sensor_wind_scale = int(round(float(val)))

    live_obs = fetch_live_meteorology_by_coords(
        lat=lat,
        lon=lon,
        tz_name=tz_name,
        allow_remote=allow_remote_weather,
        fetcher=weather_fetcher,
    )

    if live_obs:
        wx_code, wx_preset = resolve_weather_code_and_preset(
            code=live_obs.get("code"),
            phenomenon=live_obs.get("phenomenon"),
            intensity=live_obs.get("intensity"),
            thunder=bool(live_obs.get("thunder")),
        )
        temp_c = live_obs["tempC"] if live_obs.get("tempC") is not None else (sensor_temp_c if sensor_temp_c is not None else (24.2 if 4 <= cur.month <= 9 else 8.5))
        wind_scale = int(live_obs.get("windScale") if live_obs.get("windScale") is not None else wx_preset["windScale"])
        wx_source = str(live_obs.get("source") or "open_meteo_live")
        obs_time = str(live_obs.get("obsTime") or cur.isoformat(timespec="minutes"))
        age_sec = int(live_obs.get("ageSec") or 0)
        stale = bool(live_obs.get("stale"))
        degraded = False
        phenom = str(live_obs.get("phenomenon") or "clear")
        inten = str(live_obs.get("intensity") or "none")
        thunder = bool(live_obs.get("thunder"))
        wind_speed_ms = float(live_obs.get("windSpeedMs") or 0.0)
        wind_dir_deg = float(live_obs.get("windDirDeg") or 0.0)
    else:
        temp_c = sensor_temp_c if sensor_temp_c is not None else (24.2 if 4 <= cur.month <= 9 else 8.5)
        if sensor_wx_code:
            wx_code, wx_preset = resolve_weather_code_and_preset(code=sensor_wx_code)
            phenom, inten, thunder = "cloudy", "none", wx_preset["id"] == "thunderstorm"
        elif temp_c <= -1.5:
            wx_preset = next((w for w in WEATHER_PRESET_CATALOG if w["id"] == "light_snow"), WEATHER_PRESET_CATALOG[0])
            wx_code, phenom, inten, thunder = wx_preset["code"], "snow", "light", False
        elif irradiance_wm2 is not None and period == "白天" and irradiance_wm2 < 260:
            wx_preset = next((w for w in WEATHER_PRESET_CATALOG if w["id"] == "partly_cloudy"), WEATHER_PRESET_CATALOG[0])
            wx_code, phenom, inten, thunder = wx_preset["code"], "cloudy", "none", False
        else:
            wx_preset = WEATHER_PRESET_CATALOG[0]
            wx_code, phenom, inten, thunder = wx_preset["code"], "clear", "none", False
        wind_scale = sensor_wind_scale if sensor_wind_scale is not None else int(wx_preset["windScale"])
        wx_source = "env_sensor" if (sensor_temp_c is not None or sensor_wx_code is not None) else "astronomy_fallback"
        obs_time = cur.isoformat(timespec="minutes")
        age_sec = 0
        stale = False
        degraded = sensor_wx_code is None
        wind_speed_ms = 0.0
        wind_dir_deg = 0.0

    word = format_weather_word(wx_code, wind_scale, wx_preset["label"])
    sunrise_str = _fmt_hhmm(sunrise_min)
    sunset_str = _fmt_hhmm(sunset_min)
    date_str = cur.strftime("%Y-%m-%d")

    return {
        "city": city,
        "latitude": lat,
        "longitude": lon,
        "timezone": tz_name,
        "dayOfYear": doy,
        "localMinutes": round(minutes_now, 1),
        "sunrise": sunrise_str,
        "sunset": sunset_str,
        "sunriseMin": round(sunrise_min, 1),
        "sunsetMin": round(sunset_min, 1),
        "solarNoonMin": round(solar_noon_min, 1),
        "periodMinutes": period_minutes,
        "solarElevationDeg": el_deg,
        "sunDir": sun_dir,
        "period": period,
        "periods": PERIOD_CATALOG,
        "weather": {
            "id": wx_preset["id"],
            "label": wx_preset["label"],
            "code": wx_code,
            "word": word or wx_preset["label"],
            "tempC": temp_c,
            "irradianceWm2": irradiance_wm2,
            "windScale": wind_scale,
            "windSpeedMs": wind_speed_ms,
            "windDirDeg": wind_dir_deg,
            "source": wx_source,
            "obsTime": obs_time,
            "ageSec": age_sec,
            "stale": stale,
            "degraded": degraded,
        },
        # 150 `weather-feed.js` native feed contract (`now` + `today` + `obsTime` + `ageSec` + `stale` + `degraded`)
        "now": {
            "code": wx_code,
            "id": wx_preset["id"],
            "phenomenon": phenom,
            "intensity": inten,
            "thunder": thunder,
            "text": wx_preset["label"],
            "word": word or wx_preset["label"],
            "temp": temp_c,
            "windScale": wind_scale,
            "windSpeedMs": wind_speed_ms,
            "windDirDeg": wind_dir_deg,
        },
        "today": {
            "date": date_str,
            "sunrise": sunrise_str,
            "sunset": sunset_str,
        },
        "obsTime": obs_time,
        "ageSec": age_sec,
        "stale": stale,
        "degraded": degraded,
        "source": wx_source,
        "presets": WEATHER_PRESET_CATALOG,
    }
