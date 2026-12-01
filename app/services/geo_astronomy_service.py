from __future__ import annotations

import datetime as dt
import gzip
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.db import extract_typed_value, get_conn

# 150 `QWeatherProvider.java` & `EnvWeatherService.java` aligned defaults:
# `${gtems.weather.qweather.host:${QWEATHER_HOST:nk4nmwmf8g.yun.qweatherapi.com}}`
DEFAULT_QWEATHER_API_HOST = "https://nk4nmwmf8g.yun.qweatherapi.com"
DEFAULT_QWEATHER_KEYCHAIN_SERVICE = "grokbot-qweather-key"
DEFAULT_QWEATHER_KEYCHAIN_ACCOUNT = "fengguoqiang"
DEFAULT_SX5H_QWEATHER_LOCATION = "112.56,37.81"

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

# Cache keyed by (provider_sig, round(lat, 2), round(lon, 2)) -> {"ts": epoch_s, "obs": dict}
_LIVE_WEATHER_CACHE: Dict[Tuple[str, float, float], Dict[str, Any]] = {}
_QWEATHER_TODAY_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}
_KEYCHAIN_SECRET_CACHE: Dict[str, Any] = {"ts": 0.0, "key": ""}

LIVE_WEATHER_TTL_SEC = 600.0
QWEATHER_TODAY_TTL_SEC = 21600.0  # 6h aligned with 150 `QWeatherProvider.TODAY_TTL`
LIVE_WEATHER_MAX_STALE_SEC = 10800.0  # 180 min aligned with 150 `weather-feed.js`


def clear_live_weather_cache() -> None:
    _LIVE_WEATHER_CACHE.clear()
    _QWEATHER_TODAY_CACHE.clear()
    _KEYCHAIN_SECRET_CACHE["ts"] = 0.0


def mask_secret_key(raw_key: str) -> str:
    k = str(raw_key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return f"{k[:2]}***{k[-2:]}" if len(k) >= 4 else "****"
    return f"{k[:4]}...{k[-4:]}"


def normalize_qweather_api_host(raw_host: Optional[str]) -> str:
    s = str(raw_host or "").strip()
    if not s:
        return DEFAULT_QWEATHER_API_HOST
    if not re.match(r"^https?://", s, flags=re.I):
        s = f"https://{s}"
    parsed = urllib.parse.urlsplit(s)
    netloc = parsed.netloc.strip()
    path = parsed.path or ""
    # Strip pasted endpoint suffixes like `/v7/weather/now` or `/v7` so base host always composes cleanly
    path = re.sub(r"/v7(?:/.*)?$", "", path, flags=re.I).rstrip("/")
    scheme = (parsed.scheme or "https").lower()
    if not netloc:
        return DEFAULT_QWEATHER_API_HOST
    return f"{scheme}://{netloc}{path}"


def _probe_150_qweather_file_config() -> Dict[str, str]:
    """
    Non-blocking auto-discovery of QWeather credentials from local 150 workspace config files
    (`GTEMS_150_ENV_FILE`, `gtems-150源码-20261130/etc/energy-platform/env`, `application-150.yml`, or `.env`).
    Never spawns external OS processes or touches system keychain binaries.
    """
    if os.environ.get("DISABLE_SIMULATOR") == "1" or os.environ.get("DISABLE_LIVE_WEATHER_FETCH") == "1":
        return {}
    now_s = time.time()
    if (now_s - float(_KEYCHAIN_SECRET_CACHE.get("ts") or 0.0)) < 300.0:
        cached_info = _KEYCHAIN_SECRET_CACHE.get("info")
        return dict(cached_info) if isinstance(cached_info, dict) else {}

    repo_root = Path(__file__).resolve().parents[2]
    ws_root = repo_root.parent
    candidates: List[Path] = []
    env_fp = os.environ.get("GTEMS_150_ENV_FILE", "").strip()
    if env_fp:
        candidates.append(Path(env_fp))
    candidates.extend(
        [
            repo_root / ".env",
            ws_root / "gtems-150源码-20261130" / "etc" / "energy-platform" / "env",
            ws_root / "gtems-150源码-20261130" / "opt" / "energy-platform" / "app" / "java" / "application-150.yml",
        ]
    )
    found: Dict[str, str] = {}
    for fp in candidates:
        try:
            if not fp.is_file() or fp.stat().st_size > 200_000:
                continue
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            for line in txt.splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                m_env = re.match(r"^(?:export\s+)?(QWEATHER_API_KEY|QWEATHER_KEY|QWEATHER_APPKEY|GTEMS_WEATHER_QWEATHER_KEY)\s*=\s*['\"]?([^'\"#\s]+)['\"]?", s)
                if m_env and "CHANGE_ME" not in m_env.group(2) and not found.get("key"):
                    found["key"] = m_env.group(2).strip()
                m_host = re.match(r"^(?:export\s+)?(QWEATHER_API_HOST|QWEATHER_HOST|GTEMS_WEATHER_QWEATHER_HOST)\s*=\s*['\"]?([^'\"#\s]+)['\"]?", s)
                if m_host and not found.get("host"):
                    found["host"] = m_host.group(2).strip()
        except Exception:
            continue
    _KEYCHAIN_SECRET_CACHE.update({"ts": now_s, "info": found})
    return dict(found)


def resolve_tenant_weather_config(
    conn: Optional[sqlite3.Connection] = None,
    tenant_id: str = "tenant-001",
    weather_provider: Optional[str] = None,
    qweather_api_host: Optional[str] = None,
    qweather_api_key: Optional[str] = None,
    qweather_enabled: Optional[bool] = None,
    allow_keychain_probe: bool = True,
) -> Dict[str, Any]:
    """
    Resolve system-level meteorological provider & QWeather credentials (mirroring `resolve_tenant_llm_config`):
    1. Explicit arguments -> 2. `TENANT` `SERVER_SCOPE` `attribute_kv` -> 3. `tenant.additional_info.settings`
    -> 4. Environment variables (`QWEATHER_HOST` / `QWEATHER_KEY` / `QWEATHER_API_KEY`) -> 5. 150 workspace config files.
    """
    saved_attrs: Dict[str, Any] = {}
    t_settings: Dict[str, Any] = {}

    def _load_from_conn(c: sqlite3.Connection) -> None:
        nonlocal saved_attrs, t_settings
        rows = c.execute(
            """
            SELECT attribute_key, str_v, long_v, dbl_v, bool_v, json_v
            FROM attribute_kv
            WHERE entity_type = 'TENANT' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'
              AND attribute_key IN (
                'weather_provider', 'qweather_api_host', 'qweather_base_url',
                'qweather_api_key', 'qweather_appkey', 'qweather_enabled'
              )
            """,
            (tenant_id,),
        ).fetchall()
        saved_attrs = {r["attribute_key"]: extract_typed_value(r) for r in rows}
        t_row = c.execute("SELECT additional_info FROM tenant WHERE id = ?", (tenant_id,)).fetchone()
        if t_row:
            t_info = json.loads(t_row["additional_info"] or "{}")
            t_settings = t_info.get("settings") or {}

    if conn is not None:
        _load_from_conn(conn)
    else:
        try:
            with get_conn() as c:
                _load_from_conn(c)
        except Exception:
            pass

    file_150 = _probe_150_qweather_file_config() if allow_keychain_probe else {}

    raw_prov = (
        weather_provider
        or saved_attrs.get("weather_provider")
        or t_settings.get("weather_provider")
        or os.environ.get("WEATHER_PROVIDER")
        or "qweather"
    )
    prov = str(raw_prov).strip().lower()
    if prov not in {"qweather", "open_meteo", "sensor_only"}:
        prov = "qweather"

    if qweather_enabled is not None:
        enabled = bool(qweather_enabled)
    elif "qweather_enabled" in saved_attrs and saved_attrs["qweather_enabled"] is not None:
        enabled = bool(saved_attrs["qweather_enabled"])
    elif "qweather_enabled" in t_settings and t_settings["qweather_enabled"] is not None:
        enabled = bool(t_settings["qweather_enabled"])
    else:
        enabled = prov == "qweather"

    raw_host = (
        qweather_api_host
        or saved_attrs.get("qweather_api_host")
        or saved_attrs.get("qweather_base_url")
        or t_settings.get("qweather_api_host")
        or t_settings.get("qweather_base_url")
        or os.environ.get("QWEATHER_API_HOST")
        or os.environ.get("QWEATHER_HOST")
        or os.environ.get("GTEMS_WEATHER_QWEATHER_HOST")
        or file_150.get("host")
        or DEFAULT_QWEATHER_API_HOST
    )
    api_host = normalize_qweather_api_host(str(raw_host))

    key_source = "none"
    api_key = ""
    if qweather_api_key is not None and str(qweather_api_key).strip():
        api_key = str(qweather_api_key).strip()
        key_source = "request"
    else:
        db_key = str(
            saved_attrs.get("qweather_api_key")
            or saved_attrs.get("qweather_appkey")
            or t_settings.get("qweather_api_key")
            or t_settings.get("qweather_appkey")
            or ""
        ).strip()
        if db_key:
            api_key = db_key
            key_source = "tenant_settings"
        else:
            env_key = str(
                os.environ.get("QWEATHER_API_KEY")
                or os.environ.get("QWEATHER_KEY")
                or os.environ.get("QWEATHER_APPKEY")
                or os.environ.get("GTEMS_WEATHER_QWEATHER_KEY")
                or ""
            ).strip()
            if env_key:
                api_key = env_key
                key_source = "env"
            elif file_150.get("key"):
                api_key = str(file_150["key"]).strip()
                key_source = "150_config"

    return {
        "provider": prov,
        "enabled": bool(enabled and prov != "sensor_only"),
        "api_host": api_host,
        "api_key": api_key,
        "configured": bool(api_key),
        "key_source": key_source,
        "masked_key": mask_secret_key(api_key),
    }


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


def qweather_code_to_phenomenon(code: str) -> Tuple[str, str, bool]:
    """Aligned with 150 `EnvWeatherPhenomenon.java` (`phenomenon`, `intensity`, `thunder`)."""
    c = str(code or "100").strip()
    if c in {"100", "150"}:
        return "clear", "none", False
    if c in {"101", "102", "103", "151", "152", "153"}:
        return "cloudy", "none", False
    if c == "104":
        return "overcast", "none", False
    if c in {"302", "303", "304"}:
        return "rain", ("heavy" if c in {"303", "304"} else "moderate"), True
    if c in {"300", "305", "309", "314", "399"}:
        return "rain", "light", False
    if c in {"306", "315"}:
        return "rain", "moderate", False
    if c in {"301", "307", "308", "310", "311", "312", "316", "317", "318"}:
        return "rain", ("extreme" if c in {"310", "311", "312", "318"} else "heavy"), False
    if c in {"313", "404", "405", "406"}:
        return "sleet", "light", False
    if c in {"400", "407", "408", "499"}:
        return "snow", "light", False
    if c in {"401", "409"}:
        return "snow", "moderate", False
    if c in {"402", "403", "410"}:
        return "snow", "heavy", False
    if c in {"500", "501"}:
        return "fog", "light", False
    if c in {"509", "510", "514", "515"}:
        return "fog", "heavy", False
    if c in {"502", "511", "512", "513"}:
        return "haze", ("heavy" if c in {"512", "513"} else "moderate"), False
    if c in {"208", "503", "504", "507", "508"}:
        return "dust", ("heavy" if c in {"507", "508"} else "moderate"), False
    return "clear", "none", False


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


def _decode_http_bytes_maybe_gzip(raw_bytes: bytes, content_encoding: str = "") -> str:
    if raw_bytes[:2] == b"\x1f\x8b" or "gzip" in (content_encoding or "").lower():
        try:
            raw_bytes = gzip.decompress(raw_bytes)
        except Exception:
            pass
    return raw_bytes.decode("utf-8", errors="replace")


def _default_http_json_fetcher(
    url: str,
    timeout_sec: float = 2.8,
    headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    req_headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": "3d-ngx-weather-feed/1.2",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        c_enc = resp.headers.get("Content-Encoding", "") if resp.headers else ""
        text = _decode_http_bytes_maybe_gzip(resp.read(), c_enc)
        return json.loads(text)


def _invoke_fetcher(
    fetcher: Callable[..., Dict[str, Any]],
    url: str,
    timeout_sec: float,
    headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    if fetcher is _default_http_json_fetcher:
        return _default_http_json_fetcher(url, timeout_sec, headers=headers)
    try:
        return fetcher(url, timeout_sec, headers)
    except TypeError:
        return fetcher(url, timeout_sec)


def _safe_float(v: Any, default: Optional[float] = None) -> Optional[float]:
    if v is None or v == "":
        return default
    try:
        val = float(v)
        return val if math.isfinite(val) else default
    except Exception:
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    if v is None or v == "":
        return default
    try:
        s = str(v).strip()
        if "-" in s and not s.startswith("-"):
            s = s.split("-")[-1]
        return int(round(float(s)))
    except Exception:
        return default


def fetch_qweather_observation(
    lat: float,
    lon: float,
    api_host: str,
    api_key: str,
    qweather_location: Optional[str] = None,
    timeout_sec: float = 3.2,
    fetcher: Optional[Callable[..., Dict[str, Any]]] = None,
    include_today: bool = True,
    now_epoch: Optional[float] = None,
) -> Dict[str, Any]:
    """
    150 `QWeatherProvider.java` aligned QWeather v7 client:
    - Calls `{host}/v7/weather/now?location={lon,lat}&lang=zh&unit=m`
    - Sends `X-QW-Api-Key` header + `Accept-Encoding: gzip` (and falls back to `&key=` query param if needed)
    - Optionally fetches `/v7/weather/3d` (cached 6h) for `tempMax/tempMin/sunrise/sunset`.
    """
    clean_key = str(api_key or "").strip()
    if not clean_key:
        raise ValueError("qweather_not_configured")

    norm_host = normalize_qweather_api_host(api_host)
    loc = str(qweather_location or "").strip() or f"{float(lon):.2f},{float(lat):.2f}"
    do_fetch = fetcher or _default_http_json_fetcher
    now_s = float(now_epoch if now_epoch is not None else time.time())

    q_str = urllib.parse.urlencode({"location": loc, "lang": "zh", "unit": "m"})
    now_url = f"{norm_host}/v7/weather/now?{q_str}"
    auth_headers = {"X-QW-Api-Key": clean_key}

    payload: Optional[Dict[str, Any]] = None
    last_err: Optional[Exception] = None
    candidate_calls: List[Tuple[str, Optional[Dict[str, str]]]] = [
        (now_url, auth_headers),
        (f"{now_url}&{urllib.parse.urlencode({'key': clean_key})}", None),
    ]
    # If default 150 host rejected a standard/dev key, transparently probe QWeather public hosts once
    if "nk4nmwmf8g.yun.qweatherapi.com" in norm_host:
        for alt_host in ("https://devapi.qweather.com", "https://api.qweather.com"):
            candidate_calls.append((f"{alt_host}/v7/weather/now?{q_str}", auth_headers))

    used_host = norm_host
    for cand_url, cand_hdrs in candidate_calls:
        try:
            res = _invoke_fetcher(do_fetch, cand_url, timeout_sec, cand_hdrs)
            if isinstance(res, dict) and str(res.get("code") or "") == "200" and isinstance(res.get("now"), dict):
                payload = res
                p_split = urllib.parse.urlsplit(cand_url)
                used_host = f"{p_split.scheme}://{p_split.netloc}"
                break
            if isinstance(res, dict) and str(res.get("code") or "") not in {"401", "402", "403", "404"}:
                last_err = RuntimeError(f"和风天气返回状态码 code={res.get('code')}")
                break
            last_err = RuntimeError(f"和风天气鉴权或地址未匹配 (code={res.get('code') if isinstance(res, dict) else 'unknown'})")
        except urllib.error.HTTPError as he:
            body_preview = ""
            try:
                body_preview = _decode_http_bytes_maybe_gzip(
                    he.read(),
                    he.headers.get("Content-Encoding", "") if he.headers else "",
                )[:240]
            except Exception:
                pass
            last_err = RuntimeError(f"HTTP {he.code}: {body_preview or he.reason}")
            if he.code not in (400, 401, 403, 404):
                break
        except Exception as exc:
            last_err = exc
            break

    if not payload or not isinstance(payload.get("now"), dict):
        raise RuntimeError(str(last_err or "和风天气未返回有效 now 数据"))

    now_blk = payload["now"]
    icon_code = str(now_blk.get("icon") or now_blk.get("code") or "100").strip()
    phenom, inten, is_thunder = qweather_code_to_phenomenon(icon_code)
    q_code, preset = resolve_weather_code_and_preset(
        code=icon_code,
        phenomenon=phenom,
        intensity=inten,
        thunder=is_thunder,
    )
    wind_kmh = _safe_float(now_blk.get("windSpeed"), 0.0) or 0.0
    wind_ms = round(wind_kmh / 3.6, 1)
    wind_scale = _safe_int(now_blk.get("windScale"), ms_to_beaufort(wind_ms))
    wind_deg = _safe_float(now_blk.get("wind360"), _safe_float(now_blk.get("windDeg"), 0.0)) or 0.0
    temp_c = _safe_float(now_blk.get("temp"))
    feels_c = _safe_float(now_blk.get("feelsLike"))
    humidity = _safe_int(now_blk.get("humidity"), 0)
    precip_mm = _safe_float(now_blk.get("precip"), 0.0) or 0.0
    vis_km = _safe_float(now_blk.get("vis"), preset["visKm"])
    cloud_pct = _safe_int(now_blk.get("cloud"), int(round(preset["cloud"] * 100)))
    obs_time = str(now_blk.get("obsTime") or payload.get("updateTime") or "")
    raw_text = str(now_blk.get("text") or preset["label"]).strip()

    today_info: Optional[Dict[str, Any]] = None
    if include_today:
        t_cache_key = (used_host, loc)
        cached_today = _QWEATHER_TODAY_CACHE.get(t_cache_key)
        if cached_today and (now_s - cached_today["ts"]) < QWEATHER_TODAY_TTL_SEC and fetcher is None:
            today_info = cached_today["today"]
        else:
            try:
                d3_url = f"{used_host}/v7/weather/3d?{q_str}"
                d3_res = _invoke_fetcher(do_fetch, d3_url, min(timeout_sec, 2.5), {"X-QW-Api-Key": clean_key})
                daily_arr = d3_res.get("daily") if isinstance(d3_res, dict) and str(d3_res.get("code") or "") == "200" else None
                if isinstance(daily_arr, list) and daily_arr:
                    d0 = daily_arr[0]
                    today_info = {
                        "date": str(d0.get("fxDate") or ""),
                        "tempMax": _safe_float(d0.get("tempMax")),
                        "tempMin": _safe_float(d0.get("tempMin")),
                        "codeDay": str(d0.get("iconDay") or "100"),
                        "textDay": str(d0.get("textDay") or "晴"),
                        "codeNight": str(d0.get("iconNight") or "150"),
                        "textNight": str(d0.get("textNight") or "晴"),
                        "sunrise": str(d0.get("sunrise") or ""),
                        "sunset": str(d0.get("sunset") or ""),
                    }
                    _QWEATHER_TODAY_CACHE[t_cache_key] = {"ts": now_s, "today": today_info}
            except Exception:
                today_info = None

    return {
        "code": q_code,
        "presetId": preset["id"],
        "label": preset["label"],
        "text": raw_text,
        "phenomenon": phenom,
        "intensity": inten,
        "thunder": is_thunder,
        "tempC": round(float(temp_c), 1) if temp_c is not None else None,
        "feelsLikeC": round(float(feels_c), 1) if feels_c is not None else None,
        "humidity": humidity,
        "windDir": str(now_blk.get("windDir") or ""),
        "windScale": wind_scale,
        "windSpeedKmh": round(wind_kmh, 1),
        "windSpeedMs": wind_ms,
        "windDirDeg": round(wind_deg, 0),
        "precipMm": round(precip_mm, 2),
        "visKm": vis_km,
        "cloudPct": cloud_pct,
        "obsTime": obs_time,
        "today": today_info,
        "apiHost": used_host,
        "location": loc,
        "source": "qweather_live",
    }


def fetch_live_meteorology_by_coords(
    lat: float,
    lon: float,
    tz_name: str = "Asia/Shanghai",
    allow_remote: Optional[bool] = None,
    fetcher: Optional[Callable[..., Dict[str, Any]]] = None,
    now_epoch: Optional[float] = None,
    weather_cfg: Optional[Dict[str, Any]] = None,
    qweather_location: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Zero-hardcoding live meteorological feed resolver for ANY site coordinates (`lat`, `lon`).
    Prioritizes QWeather v7 (`qweather_live`) when enabled & configured, with automatic fallback
    to `LIVE_WEATHER_API_URL` or Open-Meteo WMO feed, 10-minute TTL cache and 180-minute stale window.
    """
    eff_cfg = weather_cfg or {"provider": "open_meteo", "enabled": True, "configured": False, "api_host": DEFAULT_QWEATHER_API_HOST, "api_key": ""}
    prov = str(eff_cfg.get("provider") or "qweather").lower()
    if prov == "sensor_only" or not eff_cfg.get("enabled", True):
        return None

    use_qweather = prov == "qweather" and bool(eff_cfg.get("configured")) and bool(eff_cfg.get("api_key"))
    prov_sig = f"qw:{eff_cfg.get('api_host')}" if use_qweather else prov
    now_s = float(now_epoch if now_epoch is not None else time.time())
    key = (prov_sig, round(float(lat), 2), round(float(lon), 2))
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

    # 1. Primary: QWeather v7 real-time feed when enabled & configured
    if use_qweather:
        try:
            qw_obs = fetch_qweather_observation(
                lat=lat,
                lon=lon,
                api_host=str(eff_cfg.get("api_host") or DEFAULT_QWEATHER_API_HOST),
                api_key=str(eff_cfg.get("api_key") or ""),
                qweather_location=qweather_location,
                timeout_sec=3.0,
                fetcher=fetcher,
                include_today=True,
                now_epoch=now_s,
            )
            _LIVE_WEATHER_CACHE[key] = {"ts": now_s, "obs": qw_obs}
            return {**qw_obs, "ageSec": 0, "stale": False}
        except Exception:
            if cached and (now_s - cached["ts"]) < LIVE_WEATHER_MAX_STALE_SEC:
                age = max(0, int(round(now_s - cached["ts"])))
                return {**cached["obs"], "ageSec": age, "stale": True}
            # Fall through to Open-Meteo if QWeather is temporarily unreachable

    # 2. Custom upstream or Open-Meteo fallback
    custom_upstream = os.environ.get("LIVE_WEATHER_API_URL", "").strip()
    try:
        if custom_upstream:
            sep = "&" if "?" in custom_upstream else "?"
            url = f"{custom_upstream}{sep}{urllib.parse.urlencode({'lat': round(lat, 4), 'lon': round(lon, 4)})}"
            payload = _invoke_fetcher(do_fetch, url, 2.4)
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
                    "text": str(now_blk.get("text") or preset["label"]),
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
        om_data = _invoke_fetcher(do_fetch, om_url, 2.4)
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
                "text": preset["label"],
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


def test_qweather_connection(
    tenant_id: str = "tenant-001",
    weather_provider: Optional[str] = None,
    qweather_api_host: Optional[str] = None,
    qweather_api_key: Optional[str] = None,
    location: Optional[str] = None,
    city: str = "山西省第五人民医院（太原）",
    fetcher: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Interactive connectivity test for `POST /api/ai-studio/weather/test` (mirrors `test_llm_connection`):
    Verifies real-time QWeather v7 API Host + AppKey/API Key or Open-Meteo fallback against Shanxi 5th Hospital coordinates.
    """
    cfg = resolve_tenant_weather_config(
        tenant_id=tenant_id,
        weather_provider=weather_provider,
        qweather_api_host=qweather_api_host,
        qweather_api_key=qweather_api_key,
        qweather_enabled=True,
    )
    prov = cfg["provider"]
    loc = str(location or DEFAULT_SX5H_QWEATHER_LOCATION).strip()
    parts = [p.strip() for p in loc.split(",")]
    lon = float(parts[0]) if len(parts) == 2 else 112.5618
    lat = float(parts[1]) if len(parts) == 2 else 37.8081

    t0 = time.perf_counter()
    if prov == "sensor_only":
        return {
            "ok": True,
            "provider": "sensor_only",
            "apiHost": cfg["api_host"],
            "maskedKey": cfg["masked_key"],
            "keySource": cfg["key_source"],
            "city": city,
            "location": loc,
            "latencyMs": 1,
            "reply": "当前设置为「仅场站气象站传感 + 本地天文日照」，不发起外部气象请求。",
        }

    if prov == "open_meteo":
        obs = fetch_live_meteorology_by_coords(
            lat=lat,
            lon=lon,
            allow_remote=True,
            fetcher=fetcher,
            weather_cfg={**cfg, "provider": "open_meteo", "configured": False},
        )
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        if not obs:
            raise HTTPException(status_code=502, detail="Open-Meteo 气象网关暂不可达，请检查网络或切换和风天气。")
        return {
            "ok": True,
            "provider": "open_meteo",
            "apiHost": "https://api.open-meteo.com",
            "maskedKey": "",
            "keySource": "public",
            "city": city,
            "location": loc,
            "latencyMs": elapsed_ms,
            "weather": obs,
            "reply": f"{city} 实况：{obs.get('label')}（代码 {obs.get('code')}）· {obs.get('tempC')}℃ · {obs.get('windScale')}级风",
        }

    if not cfg["api_key"]:
        raise HTTPException(
            status_code=400,
            detail=(
                f"尚未填写和风天气 AppKey / API Key（当前已预置 150 接口地址 {cfg['api_host']}）。"
                "请在上方输入和风天气 API Key 后点击「测试天气连通性」或「保存气象设置」。"
            ),
        )

    try:
        obs = fetch_qweather_observation(
            lat=lat,
            lon=lon,
            api_host=cfg["api_host"],
            api_key=cfg["api_key"],
            qweather_location=loc,
            timeout_sec=5.0,
            fetcher=fetcher,
            include_today=True,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"和风天气接口连接失败（Host: {cfg['api_host']}，Key: {cfg['masked_key']}）：{exc}",
        ) from exc

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    cache_key = (f"qw:{obs.get('apiHost') or cfg['api_host']}", round(lat, 2), round(lon, 2))
    _LIVE_WEATHER_CACHE[cache_key] = {"ts": time.time(), "obs": obs}

    wind_txt = f"{obs.get('windDir') or ''}{obs.get('windScale')}级".strip()
    today_blk = obs.get("today") or {}
    sun_txt = (
        f" · 日出 {today_blk['sunrise']} / 日落 {today_blk['sunset']}"
        if today_blk.get("sunrise") and today_blk.get("sunset")
        else ""
    )
    return {
        "ok": True,
        "provider": "qweather",
        "apiHost": obs.get("apiHost") or cfg["api_host"],
        "maskedKey": cfg["masked_key"],
        "keySource": cfg["key_source"],
        "city": city,
        "location": loc,
        "latencyMs": elapsed_ms,
        "weather": obs,
        "today": today_blk,
        "reply": (
            f"{city} 实况：{obs.get('text') or obs.get('label')}（图标码 {obs.get('code')}）· "
            f"气温 {obs.get('tempC')}℃（体感 {obs.get('feelsLikeC')}℃）· 湿度 {obs.get('humidity')}% · {wind_txt}{sun_txt}"
        ),
    }


def _fmt_hhmm(minutes_from_midnight: float) -> str:
    total = int(round(minutes_from_midnight)) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def compute_site_geo_weather(
    conn: sqlite3.Connection,
    site_attrs: Dict[str, Any],
    env_device_ids: Optional[List[str]] = None,
    now_dt: Optional[dt.datetime] = None,
    allow_remote_weather: Optional[bool] = None,
    weather_fetcher: Optional[Callable[..., Dict[str, Any]]] = None,
    tenant_id: str = "tenant-001",
    include_admin_meta: bool = True,
) -> Dict[str, Any]:
    """
    Zero-hardcoding geographic astronomy & meteorological context resolver:
    Reads `latitude`, `longitude`, `city`, `timezone`, `weatherProvider`, `qweatherEnabled`, `qweatherLocation`
    from `siteAttrs` (`SERVER_SCOPE` on any site `ASSET`) + system-level QWeather config on `TENANT`,
    merges QWeather v7 live observation when configured (default open on 山西省第五人民医院), and seamlessly
    falls back to Open-Meteo / bound `env_sensor` telemetry + NOAA solar astronomy when unconfigured or offline.
    """
    lat = float(site_attrs.get("latitude") or 37.8081)
    lon = float(site_attrs.get("longitude") or 112.5618)
    city = str(site_attrs.get("city") or "太原")
    tz_name = str(site_attrs.get("timezone") or "Asia/Shanghai")
    site_wx_provider = str(site_attrs.get("weatherProvider") or "").strip().lower()
    site_qw_enabled = site_attrs.get("qweatherEnabled")
    site_qw_loc = str(site_attrs.get("qweatherLocation") or "").strip() or None

    tenant_wx_cfg = resolve_tenant_weather_config(conn=conn, tenant_id=tenant_id)
    site_default_qweather = bool(site_wx_provider == "qweather" or site_qw_enabled is True)

    eff_cfg = dict(tenant_wx_cfg)
    if site_qw_enabled is False or site_wx_provider == "sensor_only":
        eff_cfg["provider"] = "sensor_only"
        eff_cfg["enabled"] = False
    elif site_default_qweather and eff_cfg["provider"] != "sensor_only":
        # 山西省第五人民医院 (`asset-park-002`) explicitly opens QWeather by default
        eff_cfg["provider"] = "qweather"
        eff_cfg["enabled"] = True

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
        weather_cfg=eff_cfg,
        qweather_location=site_qw_loc,
    )

    sunrise_str = _fmt_hhmm(sunrise_min)
    sunset_str = _fmt_hhmm(sunset_min)
    date_str = cur.strftime("%Y-%m-%d")
    today_extra: Dict[str, Any] = {}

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
        wind_dir_txt = str(live_obs.get("windDir") or "")
        humidity_val = live_obs.get("humidity")
        feels_like_c = live_obs.get("feelsLikeC")
        wx_text = str(live_obs.get("text") or wx_preset["label"])
        if isinstance(live_obs.get("today"), dict):
            today_extra = dict(live_obs["today"])
            if today_extra.get("sunrise"):
                sunrise_str = str(today_extra["sunrise"])
            if today_extra.get("sunset"):
                sunset_str = str(today_extra["sunset"])
    else:
        temp_c = sensor_temp_c if sensor_temp_c is not None else (24.2 if 4 <= cur.month <= 9 else 8.5)
        if sensor_wx_code:
            wx_code, wx_preset = resolve_weather_code_and_preset(code=sensor_wx_code)
            phenom, inten, thunder = qweather_code_to_phenomenon(wx_code)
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
        wind_dir_txt = ""
        humidity_val = None
        feels_like_c = None
        wx_text = wx_preset["label"]

    word = format_weather_word(wx_code, wind_scale, wx_text or wx_preset["label"])

    result: Dict[str, Any] = {
        "site": str(site_attrs.get("weatherSite") or "campus"),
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
            "text": wx_text,
            "code": wx_code,
            "word": word or wx_preset["label"],
            "tempC": temp_c,
            "feelsLikeC": feels_like_c,
            "humidity": humidity_val,
            "irradianceWm2": irradiance_wm2,
            "windDir": wind_dir_txt,
            "windScale": wind_scale,
            "windSpeedMs": wind_speed_ms,
            "windDirDeg": wind_dir_deg,
            "source": wx_source,
            "obsTime": obs_time,
            "ageSec": age_sec,
            "stale": stale,
            "degraded": degraded,
        },
        # 150 `weather-feed.js` & `QWeatherProvider` native feed contract (`now` + `today` + `obsTime` + `ageSec` + `stale` + `degraded`)
        "now": {
            "code": wx_code,
            "id": wx_preset["id"],
            "phenomenon": phenom,
            "intensity": inten,
            "thunder": thunder,
            "text": wx_text,
            "word": word or wx_preset["label"],
            "temp": temp_c,
            "feelsLike": feels_like_c,
            "humidity": humidity_val,
            "windDir": wind_dir_txt,
            "windScale": wind_scale,
            "windSpeedMs": wind_speed_ms,
            "windDirDeg": wind_dir_deg,
        },
        "today": {
            "date": today_extra.get("date") or date_str,
            "sunrise": sunrise_str,
            "sunset": sunset_str,
            **({k: v for k, v in today_extra.items() if k in {"tempMax", "tempMin", "codeDay", "textDay", "codeNight", "textNight"} and v is not None}),
        },
        "obsTime": obs_time,
        "ageSec": age_sec,
        "stale": stale,
        "degraded": degraded,
        "source": wx_source,
        "presets": WEATHER_PRESET_CATALOG,
    }
    if include_admin_meta:
        result["weatherConfig"] = {
            "provider": eff_cfg["provider"],
            "enabled": eff_cfg["enabled"],
            "siteDefaultQweather": site_default_qweather,
            "qweatherConfigured": eff_cfg["configured"],
            "keySource": eff_cfg["key_source"],
            "apiHost": eff_cfg["api_host"],
        }
    return result
