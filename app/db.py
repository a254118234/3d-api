from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "tb_mock.db"


def get_db_path() -> Path:
    env_path = os.environ.get("TB_MOCK_DB_PATH")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now_ms() -> int:
    return int(time.time() * 1000)


def split_typed_value(value: Any) -> Dict[str, Any]:
    """Map a Python value into the platform's multi-column typed storage."""
    cols = {
        "bool_v": None,
        "str_v": None,
        "long_v": None,
        "dbl_v": None,
        "json_v": None,
    }
    if isinstance(value, bool):
        cols["bool_v"] = 1 if value else 0
    elif isinstance(value, int):
        cols["long_v"] = value
    elif isinstance(value, float):
        cols["dbl_v"] = value
    elif isinstance(value, str):
        cols["str_v"] = value
    elif value is not None:
        cols["json_v"] = json.dumps(value, ensure_ascii=False)
    return cols


def extract_typed_value(row: sqlite3.Row) -> Any:
    if row["bool_v"] is not None:
        return bool(row["bool_v"])
    if row["long_v"] is not None:
        return int(row["long_v"])
    if row["dbl_v"] is not None:
        return float(row["dbl_v"])
    if row["str_v"] is not None:
        return str(row["str_v"])
    if row["json_v"] is not None:
        try:
            return json.loads(row["json_v"])
        except Exception:
            return row["json_v"]
    return None


DDL_STATEMENTS = """
-- 1. Multi-tenant, Asset Topology & Device Layer (IoT Isomorphic)
CREATE TABLE IF NOT EXISTS tenant (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_time INTEGER NOT NULL,
    additional_info TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS customer (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    title TEXT NOT NULL,
    additional_info TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS asset_profile (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    default_rule_chain_id TEXT,
    description TEXT
);

CREATE TABLE IF NOT EXISTS device_profile (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    transport_type TEXT NOT NULL DEFAULT 'DEFAULT'
);

CREATE TABLE IF NOT EXISTS asset (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    customer_id TEXT,
    asset_profile_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    label TEXT
);

CREATE TABLE IF NOT EXISTS device (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    customer_id TEXT,
    device_profile_id TEXT NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    label TEXT
);

CREATE TABLE IF NOT EXISTS relation (
    from_id TEXT NOT NULL,
    from_type TEXT NOT NULL,
    to_id TEXT NOT NULL,
    to_type TEXT NOT NULL,
    relation_type_group TEXT NOT NULL DEFAULT 'COMMON',
    relation_type TEXT NOT NULL DEFAULT 'Contains',
    additional_info TEXT DEFAULT '{}',
    PRIMARY KEY (from_id, from_type, to_id, to_type, relation_type_group, relation_type)
);

-- 2. Attributes & Time-Series Telemetry Layer
CREATE TABLE IF NOT EXISTS attribute_kv (
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    attribute_type TEXT NOT NULL,
    attribute_key TEXT NOT NULL,
    str_v TEXT,
    long_v INTEGER,
    dbl_v REAL,
    bool_v INTEGER,
    json_v TEXT,
    last_update_ts INTEGER NOT NULL,
    PRIMARY KEY (entity_type, entity_id, attribute_type, attribute_key)
);

CREATE TABLE IF NOT EXISTS ts_kv (
    entity_id TEXT NOT NULL,
    key TEXT NOT NULL,
    ts INTEGER NOT NULL,
    bool_v INTEGER,
    str_v TEXT,
    long_v INTEGER,
    dbl_v REAL,
    json_v TEXT,
    PRIMARY KEY (entity_id, key, ts)
);

CREATE INDEX IF NOT EXISTS idx_ts_kv_lookup ON ts_kv (entity_id, key, ts DESC);

CREATE TABLE IF NOT EXISTS ts_kv_latest (
    entity_id TEXT NOT NULL,
    key TEXT NOT NULL,
    ts INTEGER NOT NULL,
    bool_v INTEGER,
    str_v TEXT,
    long_v INTEGER,
    dbl_v REAL,
    json_v TEXT,
    PRIMARY KEY (entity_id, key)
);

-- 3. Dashboard Templates, Instances & Version Snapshots (3d-ngx Extensions)
CREATE TABLE IF NOT EXISTS dashboard (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    customer_id TEXT,
    title TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('template', 'instance', 'mirror')),
    readonly INTEGER NOT NULL DEFAULT 0,
    source_template_id TEXT,
    revision INTEGER NOT NULL DEFAULT 1,
    configuration TEXT NOT NULL,
    updated_time INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dashboard_snapshot (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    snapshot_type TEXT NOT NULL CHECK (snapshot_type IN ('demo', 'release_mirror')),
    payload TEXT NOT NULL,
    desensitized INTEGER NOT NULL DEFAULT 0,
    created_time INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dashboard_revision (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    patch_json TEXT NOT NULL,
    snapshot_before TEXT NOT NULL,
    actor TEXT NOT NULL,
    summary TEXT NOT NULL,
    created_time INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dashboard_revision_lookup
    ON dashboard_revision (dashboard_id, revision DESC);

-- 4. IoT-Platform Alarms Layer (风冷热泵 / 电能质量分析仪 Real Fault Codes)
CREATE TABLE IF NOT EXISTS alarm (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    customer_id TEXT,
    originator_id TEXT NOT NULL,
    originator_type TEXT NOT NULL,
    type TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'MAJOR', 'MINOR', 'WARNING', 'INDETERMINATE')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE_UNACK', 'ACTIVE_ACK', 'CLEARED_UNACK', 'CLEARED_ACK')),
    start_ts INTEGER NOT NULL,
    end_ts INTEGER NOT NULL,
    ack_ts INTEGER DEFAULT 0,
    clear_ts INTEGER DEFAULT 0,
    details TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_alarm_lookup ON alarm (tenant_id, status, start_ts DESC);

-- 5. Instance-Level WebCoding Code Override Layer (Copy-on-Write + Revision Rollback)
CREATE TABLE IF NOT EXISTS dashboard_code_override (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    slot TEXT NOT NULL CHECK (slot IN ('left', 'right')),
    file_path TEXT NOT NULL,
    title TEXT NOT NULL,
    source_code TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    actor TEXT NOT NULL,
    updated_time INTEGER NOT NULL,
    UNIQUE(dashboard_id, file_path)
);

CREATE TABLE IF NOT EXISTS dashboard_code_revision (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    file_path TEXT NOT NULL,
    revision INTEGER NOT NULL,
    summary TEXT NOT NULL,
    source_code TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_time INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_code_override_dash ON dashboard_code_override (dashboard_id, updated_time DESC);
CREATE INDEX IF NOT EXISTS idx_code_rev_dash ON dashboard_code_revision (dashboard_id, file_path, revision DESC);
"""


def _build_baseline_dashboard_config(
    dashboard_id: str,
    name: str,
    kind: str,
    readonly: bool,
    source_template_id: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "schemaVersion": "1.0.0",
        "meta": {
            "id": dashboard_id,
            "name": name,
            "kind": kind,
            "readonly": readonly,
            "revision": 1,
            "sourceTemplateId": source_template_id,
        },
        "runtime": {
            "layout": {
                "mode": "grid",
                "cols": 24,
                "rowHeight": 32,
                "width": 1920,
                "height": 1080,
            },
            "dataMode": "real",
            "activeSceneId": "scene-park-001",
        },
        "dataSources": {
            "realBindings": [
                {
                    "id": "ds-inv-001",
                    "entityType": "DEVICE",
                    "entityId": "dev-inv-001",
                    "keys": ["pv_power_kw", "inverter_temp_c", "alarm_active"],
                    "alias": "1# 光伏逆变器",
                },
                {
                    "id": "ds-inv-002",
                    "entityType": "DEVICE",
                    "entityId": "dev-inv-002",
                    "keys": ["pv_power_kw", "inverter_temp_c", "alarm_active"],
                    "alias": "2# 光伏逆变器",
                },
                {
                    "id": "ds-meter-001",
                    "entityType": "DEVICE",
                    "entityId": "dev-meter-001",
                    "keys": [
                        "running", "active_power_kw", "load_power_kw", "reactive_power_kvar", "apparent_power_kva",
                        "power_factor", "frequency_hz", "ua_v", "ub_v", "uc_v", "ia_a", "ib_a", "ic_a",
                        "voltage_unbalance_pct", "current_unbalance_pct", "voltage_thd_pct", "current_thd_pct",
                        "realtime_demand_kw", "active_energy_kwh", "total_energy_kwh", "voltage_sag_count", "alarm_active"
                    ],
                    "alias": "总进线 电能质量分析仪",
                },
                {
                    "id": "ds-bms-001",
                    "entityType": "DEVICE",
                    "entityId": "dev-bms-001",
                    "keys": ["running", "ess_soc_pct", "ess_power_kw", "alarm_active"],
                    "alias": "冷却塔风机 #1",
                },
                {
                    "id": "ds-env-001",
                    "entityType": "DEVICE",
                    "entityId": "dev-env-001",
                    "keys": ["irradiance_wm2", "ambient_temp_c"],
                    "alias": "室外环境温湿度站",
                },
                {
                    "id": "ds-chiller-001",
                    "entityType": "DEVICE",
                    "entityId": "dev-chiller-001",
                    "keys": [
                        "running", "unit_status", "system_mode", "system_fault", "cooling_load_kw", "heating_load_kw",
                        "system_power_kw", "power_kw", "cop", "inlet_water_temp_c", "outlet_water_temp_c",
                        "chilled_supply_temp_c", "chilled_return_temp_c", "hot_supply_temp_c",
                        "cool_setpoint_c", "discharge_temp_c", "alarm_active", "alarm_code"
                    ],
                    "alias": "1# 风冷热泵机组",
                },
                {
                    "id": "ds-chiller-002",
                    "entityType": "DEVICE",
                    "entityId": "dev-chiller-002",
                    "keys": [
                        "running", "unit_status", "system_mode", "system_fault", "cooling_load_kw", "heating_load_kw",
                        "system_power_kw", "power_kw", "cop", "inlet_water_temp_c", "outlet_water_temp_c",
                        "chilled_supply_temp_c", "chilled_return_temp_c", "hot_supply_temp_c",
                        "cool_setpoint_c", "discharge_temp_c", "alarm_active", "alarm_code"
                    ],
                    "alias": "2# 风冷热泵机组",
                },
            ],
            "demoSnapshotRef": "data/demo_snapshot.json",
            "historyWindowMs": 7200000,
            "timeOffsetMs": 0,
        },
        "scene3d": {
            "activeSceneId": "scene-park-001",
            "lruMaxScenes": 3,
            "scenes": [
                {
                    "id": "scene-park-001",
                    "assetId": "asset-park-001",
                    "name": "天骄能源园区全景",
                    "splatUrl": "/assets/splats/park_overview.splat",
                    "camera": {
                        "position": [0.0, 32.0, 56.0],
                        "target": [0.0, 2.0, 0.0],
                        "fov": 45.0,
                    },
                    "spatialProxies": [
                        {
                            "id": "proxy-pv-001",
                            "entityType": "ASSET",
                            "entityId": "asset-pv-001",
                            "label": "A区屋顶光伏阵列",
                            "shape": "box",
                            "position": [-12.0, 6.5, -4.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [14.0, 2.5, 10.0],
                            "focusCamera": {
                                "position": [-18.0, 16.0, 12.0],
                                "target": [-12.0, 6.5, -4.0],
                                "fov": 42.0,
                            },
                            "onClickAction": {
                                "type": "navigate_dashboard",
                                "targetDashboardId": "dash-inst-pv-001",
                                "targetSceneId": "scene-park-001",
                                "targetAssetId": "asset-pv-001",
                            },
                        },
                        {
                            "id": "proxy-sub-001",
                            "entityType": "ASSET",
                            "entityId": "asset-sub-001",
                            "label": "1号高压配电室",
                            "shape": "box",
                            "position": [10.0, 3.0, 4.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [8.0, 5.0, 7.0],
                            "focusCamera": {
                                "position": [22.0, 11.0, 16.0],
                                "target": [10.0, 3.0, 4.0],
                                "fov": 40.0,
                            },
                            "onClickAction": {
                                "type": "navigate_dashboard",
                                "targetDashboardId": "dash-inst-sub-001",
                                "targetSceneId": "scene-substation-001",
                                "targetAssetId": "asset-sub-001",
                            },
                        },
                        {
                            "id": "proxy-ess-001",
                            "entityType": "DEVICE",
                            "entityId": "dev-bms-001",
                            "label": "1# 储能集装箱 BMS",
                            "shape": "box",
                            "position": [16.0, 2.2, -10.0],
                            "rotation": [0.0, 15.0, 0.0],
                            "scale": [6.5, 3.2, 3.0],
                            "focusCamera": {
                                "position": [26.0, 8.0, -2.0],
                                "target": [16.0, 2.2, -10.0],
                                "fov": 38.0,
                            },
                            "onClickAction": {
                                "type": "focus_only",
                                "targetDashboardId": None,
                                "targetSceneId": None,
                                "targetAssetId": "asset-ess-001",
                            },
                        },
                        {
                            "id": "proxy-hvac-001",
                            "entityType": "ASSET",
                            "entityId": "asset-hvac-001",
                            "label": "1号冷热机组模块机房",
                            "shape": "box",
                            "position": [-2.0, 4.0, 12.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [9.0, 4.5, 6.0],
                            "focusCamera": {
                                "position": [0.0, 12.0, 24.0],
                                "target": [-2.0, 4.0, 12.0],
                                "fov": 42.0,
                            },
                            "onClickAction": {
                                "type": "navigate_dashboard",
                                "targetDashboardId": "dash-inst-hvac-001",
                                "targetSceneId": "scene-chiller-001",
                                "targetAssetId": "asset-hvac-001",
                            },
                        },
                    ],
                    "overlays": [
                        {
                            "id": "ov-pv-power",
                            "entityId": "dev-inv-001",
                            "telemetryKey": "pv_power_kw",
                            "label": "1# 光伏出力",
                            "unit": "kW",
                            "anchor": [-12.0, 9.5, -4.0],
                            "alarmThreshold": None,
                        },
                        {
                            "id": "ov-ess-soc",
                            "entityId": "dev-bms-001",
                            "telemetryKey": "ess_soc_pct",
                            "label": "储能 SOC",
                            "unit": "%",
                            "anchor": [16.0, 5.2, -10.0],
                            "alarmThreshold": 15.0,
                        },
                    ],
                },
                {
                    "id": "scene-glb-park-001",
                    "assetId": "asset-park-001",
                    "name": "天骄科技园 GLB 冷热站实景",
                    "modelType": "glb",
                    "splatUrl": "",
                    "modelUrl": "/assets/models/tianjiao_park.glb",
                    "camera": {
                        "position": [0.0, 18.0, 32.0],
                        "target": [0.0, 0.0, 0.0],
                        "fov": 45.0,
                    },
                    "spatialProxies": [
                        {
                            "id": "proxy-glb-chiller-1",
                            "entityType": "ASSET",
                            "entityId": "asset-hvac-001",
                            "label": "1号冷热机组模块机房",
                            "shape": "box",
                            "position": [-6.0, 3.0, 2.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [6.0, 4.0, 5.0],
                            "onClickAction": {
                                "type": "navigate_dashboard",
                                "targetDashboardId": "dash-inst-hvac-001",
                                "targetSceneId": "scene-chiller-001",
                                "targetAssetId": "asset-hvac-001",
                            },
                        },
                        {
                            "id": "proxy-glb-sub-1",
                            "entityType": "ASSET",
                            "entityId": "asset-sub-001",
                            "label": "1号高压配电室",
                            "shape": "box",
                            "position": [8.0, 3.0, -3.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [6.0, 4.0, 5.0],
                            "onClickAction": {
                                "type": "navigate_dashboard",
                                "targetDashboardId": "dash-inst-sub-001",
                                "targetSceneId": "scene-substation-001",
                                "targetAssetId": "asset-sub-001",
                            },
                        },
                    ],
                    "overlays": [
                        {
                            "id": "ov-glb-cool",
                            "entityId": "dev-chiller-001",
                            "telemetryKey": "cooling_load_kw",
                            "label": "1# 机组制冷负荷",
                            "unit": "kW",
                            "anchor": [-6.0, 5.0, 2.0],
                            "alarmThreshold": None,
                        },
                        {
                            "id": "ov-glb-cop",
                            "entityId": "dev-chiller-001",
                            "telemetryKey": "cop",
                            "label": "冷热站综合 COP",
                            "unit": "",
                            "anchor": [0.0, 5.0, 0.0],
                            "alarmThreshold": None,
                        },
                    ],
                },
                {
                    "id": "scene-chiller-001",
                    "assetId": "asset-hvac-001",
                    "name": "1号冷热机组模块机房 (3DGS)",
                    "modelType": "splat",
                    "splatUrl": "/assets/splats/chiller_module.splat",
                    "modelUrl": "/assets/splats/chiller_module.splat",
                    "camera": {
                        "position": [0.0, 4.5, 11.0],
                        "target": [0.0, 0.5, 0.0],
                        "fov": 46.0,
                    },
                    "spatialProxies": [
                        {
                            "id": "proxy-chiller-001",
                            "entityType": "DEVICE",
                            "entityId": "dev-chiller-001",
                            "label": "1# 磁悬浮冷热机组",
                            "shape": "box",
                            "position": [-2.6, 1.2, -0.8],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [3.2, 2.0, 1.5],
                            "onClickAction": {
                                "type": "focus_only",
                                "targetDashboardId": None,
                                "targetSceneId": None,
                                "targetAssetId": "dev-chiller-001",
                            },
                        },
                        {
                            "id": "proxy-chiller-002",
                            "entityType": "DEVICE",
                            "entityId": "dev-chiller-002",
                            "label": "2# 螺杆式热泵机组",
                            "shape": "box",
                            "position": [2.4, 1.2, -0.8],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [3.2, 2.0, 1.5],
                            "onClickAction": {
                                "type": "focus_only",
                                "targetDashboardId": None,
                                "targetSceneId": None,
                                "targetAssetId": "dev-chiller-002",
                            },
                        },
                        {
                            "id": "proxy-chiller-back-glb",
                            "entityType": "ASSET",
                            "entityId": "asset-park-001",
                            "label": "返回天骄科技园 GLB 总览",
                            "shape": "box",
                            "position": [4.2, 1.6, 1.6],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [1.0, 2.1, 0.8],
                            "onClickAction": {
                                "type": "navigate_dashboard",
                                "targetDashboardId": "dash-inst-glb-001",
                                "targetSceneId": "scene-glb-park-001",
                                "targetAssetId": "asset-park-001",
                            },
                        },
                    ],
                    "overlays": [
                        {
                            "id": "ov-chilled-temp",
                            "entityId": "dev-chiller-001",
                            "telemetryKey": "chilled_supply_temp_c",
                            "label": "冷冻供水温度",
                            "unit": "°C",
                            "anchor": [-2.6, 2.6, -0.8],
                            "alarmThreshold": 8.2,
                        },
                        {
                            "id": "ov-cool-load",
                            "entityId": "dev-chiller-001",
                            "telemetryKey": "cooling_load_kw",
                            "label": "制冷负荷",
                            "unit": "kW",
                            "anchor": [-2.6, 3.4, -0.8],
                            "alarmThreshold": None,
                        },
                        {
                            "id": "ov-hot-temp",
                            "entityId": "dev-chiller-002",
                            "telemetryKey": "hot_supply_temp_c",
                            "label": "热泵供水温度",
                            "unit": "°C",
                            "anchor": [2.4, 2.6, -0.8],
                            "alarmThreshold": 49.0,
                        },
                    ],
                },
                {
                    "id": "scene-substation-001",
                    "assetId": "asset-sub-001",
                    "name": "1号高压配电室内部",
                    "modelType": "splat",
                    "splatUrl": "/assets/splats/substation_room.splat",
                    "modelUrl": "/assets/splats/substation_room.splat",
                    "camera": {
                        "position": [0.0, 4.5, 12.0],
                        "target": [0.0, 1.5, 0.0],
                        "fov": 48.0,
                    },
                    "spatialProxies": [
                        {
                            "id": "proxy-meter-001",
                            "entityType": "DEVICE",
                            "entityId": "dev-meter-001",
                            "label": "总进线智能电表",
                            "shape": "box",
                            "position": [-2.5, 1.8, 0.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [1.2, 2.2, 1.0],
                            "focusCamera": {
                                "position": [-2.5, 2.2, 4.0],
                                "target": [-2.5, 1.8, 0.0],
                                "fov": 38.0,
                            },
                        },
                        {
                            "id": "proxy-inv-001",
                            "entityType": "DEVICE",
                            "entityId": "dev-inv-001",
                            "label": "1# 光伏逆变器",
                            "shape": "box",
                            "position": [3.0, 1.6, -1.0],
                            "rotation": [0.0, 0.0, 0.0],
                            "scale": [1.5, 2.0, 1.2],
                            "focusCamera": {
                                "position": [3.0, 2.0, 3.5],
                                "target": [3.0, 1.6, -1.0],
                                "fov": 38.0,
                            },
                        },
                    ],
                    "overlays": [
                        {
                            "id": "ov-load-power",
                            "entityId": "dev-meter-001",
                            "telemetryKey": "load_power_kw",
                            "label": "园区总负荷",
                            "unit": "kW",
                            "anchor": [-2.5, 3.2, 0.0],
                            "alarmThreshold": 850.0,
                        }
                    ],
                },
            ],
        },
        "widgets": [
            {
                "id": "w-viewport-3d",
                "type": "playcanvas-viewport",
                "title": "园区 3DGS 数字孪生视口",
                "layout": {"x": 5, "y": 0, "w": 14, "h": 22, "zIndex": 1},
                "dataSourceIds": ["ds-inv-001", "ds-meter-001", "ds-bms-001"],
                "props": {
                    "sceneConfigRef": "scene3d.json",
                    "enableSpatialProxyPick": True,
                    "enableLruEviction": True,
                    "showFloatingOverlays": True,
                },
            },
            {
                "id": "w-kpi-pv",
                "type": "kpi-card",
                "title": "光伏实时发电功率",
                "layout": {"x": 0, "y": 0, "w": 5, "h": 6, "zIndex": 2},
                "dataSourceIds": ["ds-inv-001", "ds-inv-002"],
                "props": {
                    "metricKey": "pv_power_kw",
                    "unit": "kW",
                    "aggregation": "sum",
                    "precision": 1,
                    "accentColor": "#22c55e",
                },
            },
            {
                "id": "w-kpi-load",
                "type": "kpi-card",
                "title": "园区总负荷与功率因数",
                "layout": {"x": 0, "y": 6, "w": 5, "h": 6, "zIndex": 2},
                "dataSourceIds": ["ds-meter-001"],
                "props": {
                    "metricKey": "load_power_kw",
                    "secondaryKey": "power_factor",
                    "unit": "kW",
                    "precision": 1,
                    "accentColor": "#38bdf8",
                },
            },
            {
                "id": "w-entity-detail",
                "type": "entity-detail-card",
                "title": "选中 3D 元素实时遥测",
                "layout": {"x": 0, "y": 12, "w": 5, "h": 10, "zIndex": 2},
                "dataSourceIds": ["ds-inv-001", "ds-meter-001", "ds-bms-001"],
                "props": {
                    "follow3DSelection": True,
                },
            },
            {
                "id": "w-chart-trend",
                "type": "timeseries-line-chart",
                "title": "光储负荷功率趋势（2小时）",
                "layout": {"x": 19, "y": 0, "w": 5, "h": 11, "zIndex": 2},
                "dataSourceIds": ["ds-inv-001", "ds-meter-001", "ds-bms-001"],
                "props": {
                    "series": [
                        {"entityId": "dev-inv-001", "key": "pv_power_kw", "label": "光伏出力(kW)"},
                        {"entityId": "dev-meter-001", "key": "load_power_kw", "label": "园区负荷(kW)"},
                        {"entityId": "dev-bms-001", "key": "ess_power_kw", "label": "储能功率(kW)"},
                    ],
                    "smooth": True,
                },
            },
            {
                "id": "w-ess-status",
                "type": "ess-soc-gauge",
                "title": "储能系统 SOC 与告警监控",
                "layout": {"x": 19, "y": 11, "w": 5, "h": 11, "zIndex": 2},
                "dataSourceIds": ["ds-bms-001", "ds-inv-001"],
                "props": {
                    "socKey": "ess_soc_pct",
                    "tempKey": "inverter_temp_c",
                    "alarmKey": "alarm_active",
                },
            },
        ],
    }


def _build_demo_snapshot(ts: int) -> Dict[str, Any]:
    return {
        "capturedAt": ts,
        "mode": "demo",
        "entities": {
            "dev-inv-001": {
                "name": "1# 光伏逆变器",
                "latest": {
                    "pv_power_kw": [{"ts": ts, "value": 186.4}],
                    "inverter_temp_c": [{"ts": ts, "value": 46.2}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
            "dev-inv-002": {
                "name": "2# 光伏逆变器",
                "latest": {
                    "pv_power_kw": [{"ts": ts, "value": 174.8}],
                    "inverter_temp_c": [{"ts": ts, "value": 44.9}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
            "dev-meter-001": {
                "name": "总进线智能电表",
                "latest": {
                    "load_power_kw": [{"ts": ts, "value": 512.6}],
                    "power_factor": [{"ts": ts, "value": 0.96}],
                    "total_energy_kwh": [{"ts": ts, "value": 184230.5}],
                },
            },
            "dev-bms-001": {
                "name": "1# 储能电池堆 BMS",
                "latest": {
                    "ess_soc_pct": [{"ts": ts, "value": 74.5}],
                    "ess_power_kw": [{"ts": ts, "value": -65.0}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
            "dev-env-001": {
                "name": "园区气象环境站",
                "latest": {
                    "irradiance_wm2": [{"ts": ts, "value": 742.0}],
                    "ambient_temp_c": [{"ts": ts, "value": 24.3}],
                },
            },
            "dev-chiller-001": {
                "name": "1# 磁悬浮冷热机组",
                "latest": {
                    "chilled_supply_temp_c": [{"ts": ts, "value": 7.1}],
                    "chilled_return_temp_c": [{"ts": ts, "value": 12.0}],
                    "cooling_load_kw": [{"ts": ts, "value": 415.0}],
                    "cop": [{"ts": ts, "value": 5.65}],
                    "power_kw": [{"ts": ts, "value": 73.5}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
            "dev-chiller-002": {
                "name": "2# 螺杆式热泵机组",
                "latest": {
                    "hot_supply_temp_c": [{"ts": ts, "value": 45.2}],
                    "heating_load_kw": [{"ts": ts, "value": 235.0}],
                    "cop": [{"ts": ts, "value": 4.42}],
                    "power_kw": [{"ts": ts, "value": 53.2}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
        },
    }


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(DDL_STATEMENTS)


def seed_db() -> None:
    """Idempotently insert baseline IoT-Platform energy park seed data."""
    ts = now_ms()
    with get_conn() as conn:
        existing = conn.execute("SELECT COUNT(*) AS cnt FROM tenant").fetchone()["cnt"]
        if existing > 0:
            return

        # Tenants & Customers
        conn.execute(
            "INSERT INTO tenant (id, title, created_time, additional_info) VALUES (?, ?, ?, ?)",
            ("tenant-001", "天骄能源平台租户", ts, json.dumps({"region": "East China"}, ensure_ascii=False)),
        )
        conn.executemany(
            "INSERT INTO customer (id, tenant_id, title, additional_info) VALUES (?, ?, ?, ?)",
            [
                (
                    "customer-001",
                    "tenant-001",
                    "华东光伏示范客户",
                    json.dumps({"industry": "PV & Park", "defaultDashboardId": "dash-inst-001"}, ensure_ascii=False),
                ),
                (
                    "customer-002",
                    "tenant-001",
                    "苏州储能工业园客户",
                    json.dumps({"industry": "ESS Park", "defaultDashboardId": None}, ensure_ascii=False),
                ),
            ],
        )

        # Asset Profiles & Device Profiles
        conn.executemany(
            "INSERT INTO asset_profile (id, tenant_id, name, default_rule_chain_id, description) VALUES (?, ?, ?, ?, ?)",
            [
                ("ap-park", "tenant-001", "综合能源园区", "rc-root", "园区级空调冷热源与供配电根资产"),
                ("ap-pv", "tenant-001", "空调末端楼宇", "rc-pv", "办公/门诊楼空调末端与水泵站"),
                ("ap-sub", "tenant-001", "高压配电室", "rc-sub", "10kV/0.4kV 配电房与 Class A 电能质量监测"),
                ("ap-ess", "tenant-001", "水力模块站", "rc-ess", "冷冻/热水循环泵与定压补水装置"),
                ("ap-hvac", "tenant-001", "风冷热泵机房", "rc-hvac", "风冷热泵 变频涡旋风冷热泵机组区"),
            ],
        )
        conn.executemany(
            "INSERT INTO device_profile (id, tenant_id, name, type, transport_type) VALUES (?, ?, ?, ?, ?)",
            [
                ("dp-inv", "tenant-001", "空调循环水泵", "HVAC_PUMP", "MODBUS"),
                ("dp-meter", "tenant-001", "电能质量分析仪", "POWER_QUALITY_ANALYZER", "MODBUS_TCP"),
                ("dp-bms", "tenant-001", "冷却/末端风机", "HVAC_FAN", "MODBUS"),
                ("dp-env", "tenant-001", "室外环境温湿度站", "ENV_SENSOR", "DEFAULT"),
                ("dp-chiller", "tenant-001", "变频风冷热泵 变频风冷热泵", "HVAC_HEAT_PUMP", "MODBUS_RTU"),
            ],
        )

        # Assets
        conn.executemany(
            "INSERT INTO asset (id, tenant_id, customer_id, asset_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("asset-park-001", "tenant-001", "customer-001", "ap-park", "天骄科技园空调与用电中心", "综合能源园区", "风冷热泵 + 电能质量分析仪 示范站"),
                ("asset-pv-001", "tenant-001", "customer-001", "ap-pv", "A区空调末端与水泵房", "空调末端楼宇", "冷冻水一次泵站"),
                ("asset-sub-001", "tenant-001", "customer-001", "ap-sub", "1号高压配电室（电能质量监测）", "高压配电室", "Class A 电能质量监测站"),
                ("asset-ess-001", "tenant-001", "customer-001", "ap-ess", "1号水力模块与定压站", "水力模块站", "水力模块集成区"),
                ("asset-hvac-001", "tenant-001", "customer-001", "ap-hvac", "风冷热泵机房", "风冷热泵机房", "双机风冷热泵机组"),
                ("asset-park-002", "tenant-001", "customer-002", "ap-park", "苏州高新空调托管园区", "综合能源园区", "客户隔离测试园区"),
            ],
        )

        # Devices (aligned with 风冷热泵 & 电能质量分析仪 manuals)
        conn.executemany(
            "INSERT INTO device (id, tenant_id, customer_id, device_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("dev-inv-001", "tenant-001", "customer-001", "dp-inv", "冷冻水循环泵 #1", "HVAC_PUMP", "变频离心水泵 22kW"),
                ("dev-inv-002", "tenant-001", "customer-001", "dp-inv", "冷冻水循环泵 #2", "HVAC_PUMP", "变频离心水泵 22kW"),
                ("dev-meter-001", "tenant-001", "customer-001", "dp-meter", "总进线 电能质量分析仪", "POWER_QUALITY_ANALYZER", "Class A 级 · 1024点/周波 · 2~63次谐波 · 0.2S"),
                ("dev-bms-001", "tenant-001", "customer-001", "dp-bms", "末端新风/排风机 #1", "HVAC_FAN", "变频风柜 15kW"),
                ("dev-env-001", "tenant-001", "customer-001", "dp-env", "室外环境温湿度站", "ENV_SENSOR", "室外干湿球温度（上限48℃）"),
                ("dev-chiller-001", "tenant-001", "customer-001", "dp-chiller", "1# 风冷热泵机组", "HVAC_HEAT_PUMP", "制冷300kW(92.8kW) / 制热300kW(88kW) · R410A"),
                ("dev-chiller-002", "tenant-001", "customer-001", "dp-chiller", "2# 风冷热泵机组", "HVAC_HEAT_PUMP", "制冷130kW(35.8kW) / 制热136kW(38.2kW) · R410A"),
                ("dev-meter-002", "tenant-001", "customer-002", "dp-meter", "苏州园区 电能质量分析仪", "POWER_QUALITY_ANALYZER", "隔离客户电能质量分析仪"),
            ],
        )

        # Seed 2 realistic IoT alarms aligned with 风冷热泵 & 电能质量分析仪 manuals
        conn.executemany(
            """
            INSERT INTO alarm (id, tenant_id, customer_id, originator_id, originator_type, type, severity, status, start_ts, end_ts, ack_ts, clear_ts, details)
            VALUES (?, 'tenant-001', 'customer-001', ?, 'DEVICE', ?, ?, ?, ?, ?, 0, 0, ?)
            """,
            [
                (
                    "alarm-seed-pq-001",
                    "dev-meter-001",
                    "PQ_UNBALANCE_HIGH",
                    "MAJOR",
                    "ACTIVE_UNACK",
                    ts - 180000,
                    ts - 180000,
                    json.dumps({"message": "电能质量分析仪监测到三相电压不平衡度 2.18% 超过风冷热泵 2.0% 保护限值", "value": 2.18, "limit": 2.0}, ensure_ascii=False),
                ),
                (
                    "alarm-seed-rt823",
                    "dev-chiller-001",
                    "RT823",
                    "WARNING",
                    "ACTIVE_ACK",
                    ts - 600000,
                    ts - 600000,
                    json.dumps({"message": "1# 风冷热泵机组 历史排气温度偏高预警（RT823，Modbus 40057 可复位）", "code": "RT823", "modbusResetReg": "40057"}, ensure_ascii=False),
                ),
            ],
        )

        # Relations (Park -> Sub-assets -> Devices)
        relations = [
            ("asset-park-001", "ASSET", "asset-pv-001", "ASSET"),
            ("asset-park-001", "ASSET", "asset-sub-001", "ASSET"),
            ("asset-park-001", "ASSET", "asset-ess-001", "ASSET"),
            ("asset-park-001", "ASSET", "asset-hvac-001", "ASSET"),
            ("asset-park-001", "ASSET", "dev-env-001", "DEVICE"),
            ("asset-pv-001", "ASSET", "dev-inv-001", "DEVICE"),
            ("asset-pv-001", "ASSET", "dev-inv-002", "DEVICE"),
            ("asset-sub-001", "ASSET", "dev-meter-001", "DEVICE"),
            ("asset-ess-001", "ASSET", "dev-bms-001", "DEVICE"),
            ("asset-hvac-001", "ASSET", "dev-chiller-001", "DEVICE"),
            ("asset-hvac-001", "ASSET", "dev-chiller-002", "DEVICE"),
            ("asset-park-002", "ASSET", "dev-meter-002", "DEVICE"),
        ]
        conn.executemany(
            """
            INSERT INTO relation (from_id, from_type, to_id, to_type, relation_type_group, relation_type, additional_info)
            VALUES (?, ?, ?, ?, 'COMMON', 'Contains', '{}')
            """,
            relations,
        )

        # Attributes (3DGS scene entry URLs + Spatial Proxy transforms)
        attrs = [
            ("ASSET", "asset-park-001", "SERVER_SCOPE", "scene3d_id", "scene-park-001"),
            ("ASSET", "asset-park-001", "SERVER_SCOPE", "scene3d_splat_url", "/assets/splats/park_overview.splat"),
            ("ASSET", "asset-park-001", "SERVER_SCOPE", "scene3d_glb_url", "/assets/models/tianjiao_park.glb"),
            ("ASSET", "asset-sub-001", "SERVER_SCOPE", "scene3d_id", "scene-substation-001"),
            ("ASSET", "asset-sub-001", "SERVER_SCOPE", "scene3d_splat_url", "/assets/splats/substation_room.splat"),
            ("ASSET", "asset-hvac-001", "SERVER_SCOPE", "scene3d_id", "scene-chiller-001"),
            ("ASSET", "asset-hvac-001", "SERVER_SCOPE", "scene3d_splat_url", "/assets/splats/chiller_module.splat"),
            (
                "ASSET",
                "asset-pv-001",
                "SERVER_SCOPE",
                "spatial_proxy_transform",
                {"shape": "box", "position": [-12.0, 6.5, -4.0], "rotation": [0, 0, 0], "scale": [14.0, 2.5, 10.0]},
            ),
            (
                "DEVICE",
                "dev-bms-001",
                "SERVER_SCOPE",
                "spatial_proxy_transform",
                {"shape": "box", "position": [16.0, 2.2, -10.0], "rotation": [0, 15, 0], "scale": [6.5, 3.2, 3.0]},
            ),
            (
                "DEVICE",
                "dev-meter-001",
                "SERVER_SCOPE",
                "spatial_proxy_transform",
                {"shape": "box", "position": [-2.5, 1.8, 0.0], "rotation": [0, 0, 0], "scale": [1.2, 2.2, 1.0]},
            ),
            ("DEVICE", "dev-inv-001", "SERVER_SCOPE", "rated_capacity_kw", 250.0),
            ("DEVICE", "dev-inv-002", "SERVER_SCOPE", "rated_capacity_kw", 250.0),
        ]
        for etype, eid, scope, key, val in attrs:
            typed = split_typed_value(val)
            conn.execute(
                """
                INSERT INTO attribute_kv
                (entity_type, entity_id, attribute_type, attribute_key, str_v, long_v, dbl_v, bool_v, json_v, last_update_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (etype, eid, scope, key, typed["str_v"], typed["long_v"], typed["dbl_v"], typed["bool_v"], typed["json_v"], ts),
            )

        # Seed 2 hours of historical telemetry (12 points, 10-min interval) + ts_kv_latest
        latest_values: Dict[tuple[str, str], tuple[int, Any]] = {}
        for i in range(12, -1, -1):
            point_ts = ts - i * 600_000
            phase = (12 - i) / 12.0
            pv1 = round(140.0 + 60.0 * math.sin(phase * math.pi), 2)
            pv2 = round(132.0 + 55.0 * math.sin(phase * math.pi), 2)
            load_kw = round(480.0 + 45.0 * math.cos(phase * math.pi), 2)
            soc = round(68.0 + 6.5 * phase, 2)
            ess_kw = round(-55.0 - 10.0 * math.sin(phase * math.pi), 2)
            rows_to_write = [
                ("dev-inv-001", "pv_power_kw", pv1),
                ("dev-inv-001", "inverter_temp_c", round(42.0 + pv1 * 0.03, 2)),
                ("dev-inv-001", "alarm_active", False),
                ("dev-inv-002", "pv_power_kw", pv2),
                ("dev-inv-002", "inverter_temp_c", round(41.0 + pv2 * 0.03, 2)),
                ("dev-inv-002", "alarm_active", False),
                ("dev-meter-001", "load_power_kw", load_kw),
                ("dev-meter-001", "power_factor", 0.96),
                ("dev-meter-001", "total_energy_kwh", round(184100.0 + (12 - i) * 11.5, 2)),
                ("dev-bms-001", "ess_soc_pct", soc),
                ("dev-bms-001", "ess_power_kw", ess_kw),
                ("dev-bms-001", "alarm_active", False),
                ("dev-env-001", "irradiance_wm2", round(620.0 + 180.0 * math.sin(phase * math.pi), 1)),
                ("dev-env-001", "ambient_temp_c", round(23.0 + 2.0 * phase, 1)),
                ("dev-meter-002", "load_power_kw", round(310.0 + 20.0 * phase, 2)),
            ]
            for eid, k, v in rows_to_write:
                typed = split_typed_value(v)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO ts_kv (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (eid, k, point_ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                )
                latest_values[(eid, k)] = (point_ts, v)

        for (eid, k), (l_ts, v) in latest_values.items():
            typed = split_typed_value(v)
            conn.execute(
                """
                INSERT OR REPLACE INTO ts_kv_latest (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (eid, k, l_ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
            )

        # Baseline Readonly Template + Park Overview Instance + Dedicated Sub-Asset Dashboards
        tpl_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-tpl-energy-001",
            name="工业光储充一体化基线模板",
            kind="template",
            readonly=True,
        )
        inst_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-001",
            name="华东光伏示范园区总览大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )
        sub_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-sub-001",
            name="1号高压配电室专项大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )
        sub_cfg["runtime"]["activeSceneId"] = "scene-substation-001"
        sub_cfg["scene3d"]["activeSceneId"] = "scene-substation-001"

        pv_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-pv-001",
            name="A区屋顶光伏阵列专项大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )

        glb_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-glb-001",
            name="天骄科技园 GLB 实景冷热站大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )
        glb_cfg["runtime"]["activeSceneId"] = "scene-glb-park-001"
        glb_cfg["scene3d"]["activeSceneId"] = "scene-glb-park-001"

        hvac_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-hvac-001",
            name="1号冷热机组模块专项大屏（3DGS）",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )
        hvac_cfg["runtime"]["activeSceneId"] = "scene-chiller-001"
        hvac_cfg["scene3d"]["activeSceneId"] = "scene-chiller-001"

        dash_rows = [
            ("dash-tpl-energy-001", "tenant-001", None, tpl_cfg["meta"]["name"], "template", 1, None, 1, json.dumps(tpl_cfg, ensure_ascii=False), ts),
            ("dash-inst-001", "tenant-001", "customer-001", inst_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(inst_cfg, ensure_ascii=False), ts),
            ("dash-inst-glb-001", "tenant-001", "customer-001", glb_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(glb_cfg, ensure_ascii=False), ts),
            ("dash-inst-hvac-001", "tenant-001", "customer-001", hvac_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(hvac_cfg, ensure_ascii=False), ts),
            ("dash-inst-sub-001", "tenant-001", "customer-001", sub_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(sub_cfg, ensure_ascii=False), ts),
            ("dash-inst-pv-001", "tenant-001", "customer-001", pv_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(pv_cfg, ensure_ascii=False), ts),
        ]
        conn.executemany(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            dash_rows,
        )

        # Demo Snapshots
        demo_snap = json.dumps(_build_demo_snapshot(ts), ensure_ascii=False)
        conn.executemany(
            """
            INSERT INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("snap-demo-tpl-001", "dash-tpl-energy-001", "tenant-001", "demo", demo_snap, 1, ts),
                ("snap-demo-inst-001", "dash-inst-001", "tenant-001", "demo", demo_snap, 0, ts),
                ("snap-demo-glb-001", "dash-inst-glb-001", "tenant-001", "demo", demo_snap, 0, ts),
                ("snap-demo-hvac-001", "dash-inst-hvac-001", "tenant-001", "demo", demo_snap, 0, ts),
                ("snap-demo-sub-001", "dash-inst-sub-001", "tenant-001", "demo", demo_snap, 0, ts),
                ("snap-demo-pv-001", "dash-inst-pv-001", "tenant-001", "demo", demo_snap, 0, ts),
            ],
        )
