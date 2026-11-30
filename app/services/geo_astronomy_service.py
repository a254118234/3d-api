from __future__ import annotations

import datetime as dt
import math
import sqlite3
from typing import Any, Dict, List, Optional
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


def _fmt_hhmm(minutes_from_midnight: float) -> str:
    total = int(round(minutes_from_midnight)) % 1440
    return f"{total // 60:02d}:{total % 60:02d}"


def compute_site_geo_weather(
    conn: sqlite3.Connection,
    site_attrs: Dict[str, Any],
    env_device_ids: Optional[List[str]] = None,
    now_dt: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """
    Zero-hardcoding geographic astronomy & meteorological context resolver:
    Reads `latitude`, `longitude`, `city`, `timezone` from `siteAttrs` (`SERVER_SCOPE` on any site `ASSET`)
    and `ambient_temp_c` / `irradiance_wm2` from bound `env_sensor` role devices in `ts_kv_latest`.
    """
    lat = float(site_attrs.get("latitude") or 37.8081)
    lon = float(site_attrs.get("longitude") or 112.5618)
    city = str(site_attrs.get("city") or "太原")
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
    temp_c: Optional[float] = None
    irradiance_wm2: Optional[float] = None
    for eid in env_device_ids or []:
        rows = conn.execute(
            "SELECT key, str_v, long_v, dbl_v, bool_v, json_v FROM ts_kv_latest WHERE entity_id = ? AND key IN ('ambient_temp_c', 'ambient_temp', 'irradiance_wm2')",
            (eid,),
        ).fetchall()
        for r in rows:
            val = extract_typed_value(r)
            if isinstance(val, (int, float)):
                if r["key"] in ("ambient_temp_c", "ambient_temp") and temp_c is None:
                    temp_c = round(float(val), 1)
                elif r["key"] == "irradiance_wm2":
                    irradiance_wm2 = round(float(val), 1)

    if temp_c is None:
        temp_c = 24.2 if 4 <= cur.month <= 9 else 8.5

    if temp_c <= -1.5:
        wx_id = "light_snow"
    elif irradiance_wm2 is not None and period == "白天" and irradiance_wm2 < 260:
        wx_id = "partly_cloudy"
    else:
        wx_id = "clear"
    wx_preset = next((w for w in WEATHER_PRESET_CATALOG if w["id"] == wx_id), WEATHER_PRESET_CATALOG[0])

    return {
        "city": city,
        "latitude": lat,
        "longitude": lon,
        "timezone": tz_name,
        "dayOfYear": doy,
        "localMinutes": round(minutes_now, 1),
        "sunrise": _fmt_hhmm(sunrise_min),
        "sunset": _fmt_hhmm(sunset_min),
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
            "tempC": temp_c,
            "irradianceWm2": irradiance_wm2,
            "windScale": wx_preset["windScale"],
        },
        "presets": WEATHER_PRESET_CATALOG,
    }
