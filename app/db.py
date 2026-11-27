from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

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

-- 4. IoT-Platform Alarms Layer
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

-- 5. Instance-Level WebCoding Sandbox Micro-Widget Layer + Tenant Reusable Library
CREATE TABLE IF NOT EXISTS dashboard_code_override (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    slot TEXT NOT NULL CHECK (slot IN ('left', 'right')),
    file_path TEXT NOT NULL,
    title TEXT NOT NULL,
    manifest_json TEXT DEFAULT '{}',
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

CREATE TABLE IF NOT EXISTS tenant_widget_library (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    plugin_id TEXT NOT NULL,
    title TEXT NOT NULL,
    slot TEXT NOT NULL CHECK (slot IN ('left', 'right')),
    description TEXT DEFAULT '',
    manifest_json TEXT DEFAULT '{}',
    source_code TEXT NOT NULL,
    actor TEXT NOT NULL,
    updated_time INTEGER NOT NULL,
    UNIQUE(tenant_id, plugin_id)
);

CREATE INDEX IF NOT EXISTS idx_code_override_dash ON dashboard_code_override (dashboard_id, updated_time DESC);
CREATE INDEX IF NOT EXISTS idx_code_rev_dash ON dashboard_code_revision (dashboard_id, file_path, revision DESC);
"""


STANDARD_INTERFACES: List[Dict[str, Any]] = [
    {
        "role": "inlet_meter",
        "name": "总进线电能质量表",
        "deviceTypes": ["POWER_QUALITY_ANALYZER", "SMART_METER"],
        "multi": False,
        "required": True,
        "blocksCard": True,
        "description": "提供总有功功率、功率因数、频率、谐波与三相不平衡度",
    },
    {
        "role": "heat_pump_units",
        "name": "冷热源主机群",
        "deviceTypes": ["HVAC_HEAT_PUMP"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "支持任意台数风冷热泵/冷机自动汇总冷热量、电功率与综合 COP",
    },
    {
        "role": "circulation_pumps",
        "name": "循环水泵组",
        "deviceTypes": ["HVAC_PUMP"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "提供冷冻/冷却水循环泵电功率与绕组温度",
    },
    {
        "role": "terminal_fans",
        "name": "末端新风/排风机组",
        "deviceTypes": ["HVAC_FAN"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "提供末端风柜开度与运行功率",
    },
    {
        "role": "env_sensor",
        "name": "室外环境气象站",
        "deviceTypes": ["ENV_SENSOR"],
        "multi": False,
        "required": False,
        "blocksCard": False,
        "description": "提供室外干球温度与辐照度",
    },
]


def build_declarative_hvac_pq_widgets() -> List[Dict[str, Any]]:
    """
    100% Declarative Screen Regions & Widgets (Zero hardcoded HTML cards or device IDs!).
    """
    return [
        {
            "id": "w-pq-overview",
            "type": "power-quality-overview",
            "title": "电能质量与用电总览",
            "slot": "left",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units"],
            "props": {"showUnbalance": True, "showThdu": True, "showDemand": True, "showSag": True},
        },
        {
            "id": "w-load-trend",
            "type": "load-trend-chart",
            "title": "总有功 vs 冷热源耗电趋势",
            "slot": "left",
            "layout": {"x": 0, "y": 7, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units"],
            "props": {"maxPoints": 20},
        },
        {
            "id": "w-energy-bars",
            "type": "energy-breakdown-bars",
            "title": "分项用电动态分布",
            "slot": "left",
            "layout": {"x": 0, "y": 13, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units", "circulation_pumps", "terminal_fans"],
            "props": {"showOtherLoad": True},
        },
        {
            "id": "w-hvac-overview",
            "type": "hvac-cluster-overview",
            "title": "冷热源主机群控指标",
            "slot": "right",
            "layout": {"x": 18, "y": 0, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"showModeBadge": True},
        },
        {
            "id": "w-load-gauge",
            "type": "load-rate-gauge",
            "title": "装机负载率与最高排气温度",
            "slot": "right",
            "layout": {"x": 18, "y": 6, "w": 6, "h": 5, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"dischargeWarnTempC": 92.0},
        },
        {
            "id": "w-alarm-ticker",
            "type": "alarm-ticker-card",
            "title": "区域实时设备告警",
            "slot": "right",
            "layout": {"x": 18, "y": 11, "w": 6, "h": 5, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units", "circulation_pumps"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "受控设备（按能力动态控台）",
            "slot": "right",
            "layout": {"x": 18, "y": 16, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units", "inlet_meter", "circulation_pumps", "terminal_fans"],
            "props": {"onlyControllable": True},
        },
    ]


def build_declarative_substation_widgets() -> List[Dict[str, Any]]:
    """
    Second Baseline Template: Pure High-Voltage Substation & Power Quality Template (NO HVAC cards!).
    Proves that templates genuinely control the entire screen layout rather than fixed HTML.
    """
    return [
        {
            "id": "w-pq-overview",
            "type": "power-quality-overview",
            "title": "高压进线电能质量总览",
            "slot": "left",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"showUnbalance": True, "showThdu": True, "showDemand": True, "showSag": True},
        },
        {
            "id": "w-three-phase-kpi",
            "type": "three-phase-balance-card",
            "title": "三相电压与电流对称度监测",
            "slot": "left",
            "layout": {"x": 0, "y": 8, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {},
        },
        {
            "id": "w-load-trend",
            "type": "load-trend-chart",
            "title": "总进线有功负荷实时曲线",
            "slot": "left",
            "layout": {"x": 0, "y": 15, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"maxPoints": 24},
        },
        {
            "id": "w-reactive-kpi",
            "type": "kpi-card",
            "title": "进线无功功率监测",
            "slot": "right",
            "layout": {"x": 18, "y": 0, "w": 6, "h": 5, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"slot": "right", "role": "inlet_meter", "metricKey": "reactive_power_kvar", "secondaryKey": "apparent_power_kva", "unit": "kvar", "precision": 1, "accentColor": "#c084fc"},
        },
        {
            "id": "w-alarm-ticker",
            "type": "alarm-ticker-card",
            "title": "配电室谐波与暂降告警",
            "slot": "right",
            "layout": {"x": 18, "y": 5, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "配电测控单元列表",
            "slot": "right",
            "layout": {"x": 18, "y": 13, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"onlyControllable": True},
        },
    ]


def _default_scenes(include_customer1_proxies: bool = True) -> List[Dict[str, Any]]:
    proxies_park = [
        {
            "id": "proxy-pv-001",
            "entityType": "ASSET",
            "entityId": "asset-pv-001",
            "label": "门诊楼水泵与末端区",
            "shape": "box",
            "position": [-12.0, 6.5, -4.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [14.0, 2.5, 10.0],
            "focusCamera": {"position": [-18.0, 16.0, 12.0], "target": [-12.0, 6.5, -4.0], "fov": 42.0},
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
            "focusCamera": {"position": [22.0, 11.0, 16.0], "target": [10.0, 3.0, 4.0], "fov": 40.0},
            "onClickAction": {
                "type": "navigate_dashboard",
                "targetDashboardId": "dash-inst-sub-001",
                "targetSceneId": "scene-substation-001",
                "targetAssetId": "asset-sub-001",
            },
        },
        {
            "id": "proxy-chiller-001",
            "entityType": "DEVICE",
            "entityId": "dev-chiller-001",
            "label": "1# 风冷热泵主机",
            "role": "heat_pump_units",
            "shape": "box",
            "position": [-3.8, 2.2, -5.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [3.5, 2.4, 2.5],
            "focusCamera": {"position": [3.0, 7.0, 2.0], "target": [-3.8, 2.2, -5.0], "fov": 38.0},
            "onClickAction": {"type": "focus_only", "targetDashboardId": None, "targetSceneId": None, "targetAssetId": "asset-hvac-001"},
        },
        {
            "id": "proxy-chiller-002",
            "entityType": "DEVICE",
            "entityId": "dev-chiller-002",
            "label": "2# 风冷热泵主机",
            "role": "heat_pump_units",
            "shape": "box",
            "position": [3.2, 2.2, -5.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [3.5, 2.4, 2.5],
            "focusCamera": {"position": [9.0, 7.0, 2.0], "target": [3.2, 2.2, -5.0], "fov": 38.0},
            "onClickAction": {"type": "focus_only", "targetDashboardId": None, "targetSceneId": None, "targetAssetId": "asset-hvac-001"},
        },
        {
            "id": "proxy-meter-001",
            "entityType": "DEVICE",
            "entityId": "dev-meter-001",
            "label": "总进线电能质量仪",
            "role": "inlet_meter",
            "shape": "box",
            "position": [9.5, 2.0, 2.5],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [1.8, 2.2, 1.4],
            "focusCamera": {"position": [14.0, 6.0, 8.0], "target": [9.5, 2.0, 2.5], "fov": 38.0},
            "onClickAction": {"type": "focus_only", "targetDashboardId": None, "targetSceneId": None, "targetAssetId": "asset-sub-001"},
        },
    ] if include_customer1_proxies else []

    overlays_park = [
        {"id": "ov-meter-pwr", "entityId": "dev-meter-001", "role": "inlet_meter", "telemetryKey": "active_power_kw", "label": "总进线有功", "unit": "kW", "anchor": [-4.0, 3.5, 0.0]},
        {"id": "ov-ch1-out", "entityId": "dev-chiller-001", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "1#主机出水", "unit": "°C", "anchor": [0.0, 3.5, 0.0]},
        {"id": "ov-ch2-out", "entityId": "dev-chiller-002", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "2#主机出水", "unit": "°C", "anchor": [4.0, 3.5, 0.0]},
    ] if include_customer1_proxies else [
        {"id": "ov-tpl-pwr", "entityId": "", "role": "inlet_meter", "telemetryKey": "active_power_kw", "label": "总进线有功", "unit": "kW", "anchor": [-4.0, 3.5, 0.0]},
        {"id": "ov-tpl-out", "entityId": "", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "系统出水温度", "unit": "°C", "anchor": [2.0, 3.5, 0.0]},
    ]

    return [
        {
            "id": "scene-park-001",
            "assetId": "asset-park-001" if include_customer1_proxies else "template-root",
            "name": "综合能源总站鸟瞰 (3DGS)",
            "modelType": "splat",
            "splatUrl": "/assets/splats/park_overview.splat",
            "modelUrl": "/assets/splats/park_overview.splat",
            "camera": {"position": [0.0, 32.0, 56.0], "target": [0.0, 2.0, 0.0], "fov": 45.0},
            "spatialProxies": proxies_park,
            "overlays": overlays_park,
        },
        {
            "id": "scene-hospital-001",
            "assetId": "asset-park-001" if include_customer1_proxies else "template-root",
            "name": "园区全景实景底图 (3DGS)",
            "modelType": "splat",
            "splatUrl": "/assets/splats/hospital_campus.splat",
            "modelUrl": "/assets/splats/hospital_campus.splat",
            "camera": {"position": [0.0, 28.0, 52.0], "target": [0.0, 1.5, 0.0], "fov": 45.0},
            "spatialProxies": proxies_park,
            "overlays": overlays_park,
        },
        {
            "id": "scene-glb-park-001",
            "assetId": "asset-park-001" if include_customer1_proxies else "template-root",
            "name": "实景冷热站三维模型 (GLB)",
            "modelType": "glb",
            "splatUrl": "",
            "modelUrl": "/assets/models/tianjiao_park.glb",
            "camera": {"position": [0.0, 26.0, 46.0], "target": [0.0, 1.0, 0.0], "fov": 45.0},
            "spatialProxies": proxies_park,
            "overlays": overlays_park,
        },
        {
            "id": "scene-chiller-001",
            "assetId": "asset-hvac-001" if include_customer1_proxies else "template-root",
            "name": "冷热源热泵机房实景 (3DGS)",
            "modelType": "splat",
            "splatUrl": "/assets/splats/chiller_module.splat",
            "modelUrl": "/assets/splats/chiller_module.splat",
            "camera": {"position": [0.0, 8.5, 18.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
            "spatialProxies": [p for p in proxies_park if p.get("role") == "heat_pump_units"],
            "overlays": [o for o in overlays_park if o.get("role") == "heat_pump_units"],
        },
        {
            "id": "scene-substation-001",
            "assetId": "asset-sub-001" if include_customer1_proxies else "template-root",
            "name": "高压配电室实景 (3DGS)",
            "modelType": "splat",
            "splatUrl": "/assets/splats/substation_room.splat",
            "modelUrl": "/assets/splats/substation_room.splat",
            "camera": {"position": [0.0, 7.5, 16.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
            "spatialProxies": [p for p in proxies_park if p.get("role") == "inlet_meter"],
            "overlays": [o for o in overlays_park if o.get("role") == "inlet_meter"],
        },
    ]


def _build_baseline_dashboard_config(
    dashboard_id: str,
    name: str,
    kind: str,
    readonly: bool,
    source_template_id: Optional[str] = None,
    active_scene_id: str = "scene-park-001",
    widgets: Optional[List[Dict[str, Any]]] = None,
    interfaces: Optional[List[Dict[str, Any]]] = None,
    description: Optional[str] = None,
) -> Dict[str, Any]:
    is_instance = kind == "instance"
    real_bindings = [
        {
            "id": "ds-inv-001",
            "entityType": "DEVICE",
            "entityId": "dev-inv-001",
            "keys": ["running", "pv_power_kw", "inverter_temp_c", "alarm_active"],
            "alias": "冷冻水循环泵 #1",
            "role": "circulation_pumps",
        },
        {
            "id": "ds-inv-002",
            "entityType": "DEVICE",
            "entityId": "dev-inv-002",
            "keys": ["running", "pv_power_kw", "inverter_temp_c", "alarm_active"],
            "alias": "冷冻水循环泵 #2",
            "role": "circulation_pumps",
        },
        {
            "id": "ds-meter-001",
            "entityType": "DEVICE",
            "entityId": "dev-meter-001",
            "keys": [
                "running", "active_power_kw", "load_power_kw", "reactive_power_kvar", "apparent_power_kva",
                "power_factor", "frequency_hz", "ua_v", "ub_v", "uc_v", "ia_a", "ib_a", "ic_a",
                "voltage_unbalance_pct", "current_unbalance_pct", "voltage_thd_pct", "current_thd_pct",
                "realtime_demand_kw", "active_energy_kwh", "total_energy_kwh", "voltage_sag_count", "alarm_active",
            ],
            "alias": "总进线电能质量仪",
            "role": "inlet_meter",
        },
        {
            "id": "ds-bms-001",
            "entityType": "DEVICE",
            "entityId": "dev-bms-001",
            "keys": ["running", "ess_soc_pct", "ess_power_kw", "alarm_active"],
            "alias": "末端新风/排风机 #1",
            "role": "terminal_fans",
        },
        {
            "id": "ds-env-001",
            "entityType": "DEVICE",
            "entityId": "dev-env-001",
            "keys": ["irradiance_wm2", "ambient_temp_c"],
            "alias": "室外环境温湿度站",
            "role": "env_sensor",
        },
        {
            "id": "ds-chiller-001",
            "entityType": "DEVICE",
            "entityId": "dev-chiller-001",
            "keys": [
                "running", "unit_status", "system_mode", "system_fault", "cooling_load_kw", "heating_load_kw",
                "system_power_kw", "power_kw", "cop", "inlet_water_temp_c", "outlet_water_temp_c",
                "chilled_supply_temp_c", "chilled_return_temp_c", "hot_supply_temp_c",
                "cool_setpoint_c", "discharge_temp_c", "alarm_active", "alarm_code",
            ],
            "alias": "1# 风冷热泵主机",
            "role": "heat_pump_units",
        },
        {
            "id": "ds-chiller-002",
            "entityType": "DEVICE",
            "entityId": "dev-chiller-002",
            "keys": [
                "running", "unit_status", "system_mode", "system_fault", "cooling_load_kw", "heating_load_kw",
                "system_power_kw", "power_kw", "cop", "inlet_water_temp_c", "outlet_water_temp_c",
                "chilled_supply_temp_c", "chilled_return_temp_c", "hot_supply_temp_c",
                "cool_setpoint_c", "discharge_temp_c", "alarm_active", "alarm_code",
            ],
            "alias": "2# 风冷热泵主机",
            "role": "heat_pump_units",
        },
    ] if is_instance else []

    role_bindings = {
        "inlet_meter": ["dev-meter-001"],
        "heat_pump_units": ["dev-chiller-001", "dev-chiller-002"],
        "circulation_pumps": ["dev-inv-001", "dev-inv-002"],
        "terminal_fans": ["dev-bms-001"],
        "env_sensor": ["dev-env-001"],
    } if is_instance else {}

    return {
        "schemaVersion": "2.0.0",
        "meta": {
            "id": dashboard_id,
            "name": name,
            "kind": kind,
            "readonly": readonly,
            "revision": 1,
            "sourceTemplateId": source_template_id,
            "description": description or "基于声明式区域槽位 + 语义角色契约构建，实例化时自动匹配场站与分区真实设备拓扑。",
            "tags": [],
        },
        "scope": {
            "siteId": "asset-park-001" if is_instance else None,
            "siteName": "智慧医院综合能源总站" if is_instance else None,
            "rootAssetId": "asset-park-001" if is_instance else None,
            "regionLabel": "全区总览",
        },
        "interfaces": interfaces or STANDARD_INTERFACES,
        "runtime": {
            "layout": {"mode": "grid", "cols": 24, "rowHeight": 32, "width": 1920, "height": 1080},
            "dataMode": "real",
            "activeSceneId": active_scene_id,
        },
        "dataSources": {
            "realBindings": real_bindings,
            "roleBindings": role_bindings,
            "demoSnapshotRef": "data/demo_snapshot.json",
            "historyWindowMs": 7200000,
            "timeOffsetMs": 0,
        },
        "scene3d": {
            "activeSceneId": active_scene_id,
            "lruMaxScenes": 3,
            "scenes": _default_scenes(include_customer1_proxies=is_instance),
        },
        "widgets": widgets or build_declarative_hvac_pq_widgets(),
    }


def _build_demo_snapshot(ts: int) -> Dict[str, Any]:
    return {
        "capturedAt": ts,
        "mode": "demo",
        "entities": {
            "dev-inv-001": {
                "name": "冷冻水循环泵 #1",
                "latest": {"pv_power_kw": [{"ts": ts, "value": 18.4}], "inverter_temp_c": [{"ts": ts, "value": 41.2}], "alarm_active": [{"ts": ts, "value": False}]},
            },
            "dev-meter-001": {
                "name": "总进线电能质量仪",
                "latest": {
                    "active_power_kw": [{"ts": ts, "value": 386.4}],
                    "load_power_kw": [{"ts": ts, "value": 386.4}],
                    "power_factor": [{"ts": ts, "value": 0.96}],
                    "frequency_hz": [{"ts": ts, "value": 50.01}],
                    "voltage_unbalance_pct": [{"ts": ts, "value": 0.82}],
                    "voltage_thd_pct": [{"ts": ts, "value": 2.24}],
                    "realtime_demand_kw": [{"ts": ts, "value": 378.0}],
                    "active_energy_kwh": [{"ts": ts, "value": 184230.5}],
                    "total_energy_kwh": [{"ts": ts, "value": 184230.5}],
                },
            },
            "dev-chiller-001": {
                "name": "1# 风冷热泵主机",
                "latest": {
                    "running": [{"ts": ts, "value": True}],
                    "system_mode": [{"ts": ts, "value": 0}],
                    "cooling_load_kw": [{"ts": ts, "value": 248.0}],
                    "system_power_kw": [{"ts": ts, "value": 76.5}],
                    "cop": [{"ts": ts, "value": 3.24}],
                    "inlet_water_temp_c": [{"ts": ts, "value": 11.9}],
                    "outlet_water_temp_c": [{"ts": ts, "value": 7.0}],
                    "cool_setpoint_c": [{"ts": ts, "value": 7.0}],
                    "discharge_temp_c": [{"ts": ts, "value": 79.4}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
            "dev-chiller-002": {
                "name": "2# 风冷热泵主机",
                "latest": {
                    "running": [{"ts": ts, "value": True}],
                    "system_mode": [{"ts": ts, "value": 0}],
                    "cooling_load_kw": [{"ts": ts, "value": 106.0}],
                    "system_power_kw": [{"ts": ts, "value": 31.8}],
                    "cop": [{"ts": ts, "value": 3.33}],
                    "inlet_water_temp_c": [{"ts": ts, "value": 11.8}],
                    "outlet_water_temp_c": [{"ts": ts, "value": 7.1}],
                    "cool_setpoint_c": [{"ts": ts, "value": 7.0}],
                    "discharge_temp_c": [{"ts": ts, "value": 77.2}],
                    "alarm_active": [{"ts": ts, "value": False}],
                },
            },
        },
    }


def _upsert_attr(conn: sqlite3.Connection, etype: str, eid: str, scope: str, key: str, val: Any, ts: int) -> None:
    typed = split_typed_value(val)
    conn.execute(
        """
        INSERT OR REPLACE INTO attribute_kv
        (entity_type, entity_id, attribute_type, attribute_key, str_v, long_v, dbl_v, bool_v, json_v, last_update_ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (etype, eid, scope, key, typed["str_v"], typed["long_v"], typed["dbl_v"], typed["bool_v"], typed["json_v"], ts),
    )


def _ensure_v2_architecture_migration(conn: sqlite3.Connection, ts: int) -> None:
    """
    Idempotent schema & seed migration for both existing `data/tb_mock.db` and fresh DBs:
    1. Adds `manifest_json` column to `dashboard_code_override` if missing.
    2. Ensures `customer-002` has full multi-region, 3-heat-pump + pump + fan topology & distinct site tariff.
    3. Ensures `SERVER_SCOPE` `tariff` & `rated_cooling_kw` attributes exist on sites & chillers.
    4. Adds second baseline template `dash-tpl-substation-001` (Pure Substation PQ template).
    5. Upgrades any v1.0.0 templates/instances lacking declarative `roleBindings` / `interfaces` to v2.0.0.
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(dashboard_code_override)").fetchall()}
    if "manifest_json" not in cols:
        conn.execute("ALTER TABLE dashboard_code_override ADD COLUMN manifest_json TEXT DEFAULT '{}'")

    # Ensure customer-002 rich isolated topology (3 chillers = 700kW total, sub-regions, pump, fan)
    c2_assets = [
        ("asset-park-002", "tenant-001", "customer-002", "ap-park", "科技园综合能源总站", "综合能源园区", "科技园综合能源总站"),
        ("asset-hvac-002", "tenant-001", "customer-002", "ap-hvac", "科技园集中冷热源机房", "风冷热泵机房", "科技园集中冷热源机房"),
        ("asset-sub-002", "tenant-001", "customer-002", "ap-sub", "科技园中心高压变电所", "高压配电室", "科技园中心高压变电所"),
        ("asset-bldg-002", "tenant-001", "customer-002", "ap-pv", "研发A座水泵与风柜区", "空调末端楼宇", "研发A座水泵与风柜区"),
    ]
    for aid, tid, cid, apid, nm, tp, lbl in c2_assets:
        conn.execute(
            "INSERT OR REPLACE INTO asset (id, tenant_id, customer_id, asset_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (aid, tid, cid, apid, nm, tp, lbl),
        )

    c2_devices = [
        ("dev-meter-002", "tenant-001", "customer-002", "dp-meter", "科技园总进线电能表", "POWER_QUALITY_ANALYZER", "科技园总进线电能表"),
        ("dev-chiller-201", "tenant-001", "customer-002", "dp-chiller", "科技园 1# 模块热泵主机", "HVAC_HEAT_PUMP", "1# 模块热泵主机"),
        ("dev-chiller-202", "tenant-001", "customer-002", "dp-chiller", "科技园 2# 模块热泵主机", "HVAC_HEAT_PUMP", "2# 模块热泵主机"),
        ("dev-chiller-203", "tenant-001", "customer-002", "dp-chiller", "科技园 3# 模块热泵主机", "HVAC_HEAT_PUMP", "3# 模块热泵主机"),
        ("dev-pump-201", "tenant-001", "customer-002", "dp-inv", "科技园一次冷冻水泵 #1", "HVAC_PUMP", "一次冷冻水泵 #1"),
        ("dev-fan-201", "tenant-001", "customer-002", "dp-bms", "研发A座新风机组 #1", "HVAC_FAN", "研发A座新风机组 #1"),
    ]
    for did, tid, cid, dpid, nm, tp, lbl in c2_devices:
        conn.execute(
            "INSERT OR REPLACE INTO device (id, tenant_id, customer_id, device_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (did, tid, cid, dpid, nm, tp, lbl),
        )

    c2_relations = [
        ("asset-park-002", "ASSET", "asset-hvac-002", "ASSET"),
        ("asset-park-002", "ASSET", "asset-sub-002", "ASSET"),
        ("asset-park-002", "ASSET", "asset-bldg-002", "ASSET"),
        ("asset-sub-002", "ASSET", "dev-meter-002", "DEVICE"),
        ("asset-hvac-002", "ASSET", "dev-chiller-201", "DEVICE"),
        ("asset-hvac-002", "ASSET", "dev-chiller-202", "DEVICE"),
        ("asset-hvac-002", "ASSET", "dev-chiller-203", "DEVICE"),
        ("asset-bldg-002", "ASSET", "dev-pump-201", "DEVICE"),
        ("asset-bldg-002", "ASSET", "dev-fan-201", "DEVICE"),
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO relation (from_id, from_type, to_id, to_type, relation_type_group, relation_type, additional_info) VALUES (?, ?, ?, ?, 'COMMON', 'Contains', '{}')",
        c2_relations,
    )

    # Site & Device SERVER_SCOPE attributes (Java backend tariff + rated capacities + scene bindings)
    attr_seeds = [
        ("ASSET", "asset-park-001", "tariff", {"peak": 1.15, "flat": 0.72, "valley": 0.35, "peakHours": [[9, 12], [18, 22]], "valleyHours": [[23, 24], [0, 7]], "currency": "¥"}),
        ("ASSET", "asset-park-001", "ratedCoolingKw", 430.0),
        ("ASSET", "asset-park-001", "baselineCop", 2.85),
        ("ASSET", "asset-park-002", "scene3d_id", "scene-glb-park-001"),
        ("ASSET", "asset-hvac-002", "scene3d_id", "scene-chiller-001"),
        ("ASSET", "asset-sub-002", "scene3d_id", "scene-substation-001"),
        ("ASSET", "asset-park-002", "tariff", {"peak": 1.24, "flat": 0.78, "valley": 0.31, "peakHours": [[9, 12], [18, 22]], "valleyHours": [[23, 24], [0, 7]], "currency": "¥"}),
        ("ASSET", "asset-park-002", "ratedCoolingKw", 700.0),
        ("ASSET", "asset-park-002", "baselineCop", 3.05),
        ("DEVICE", "dev-chiller-001", "rated_cooling_kw", 300.0),
        ("DEVICE", "dev-chiller-002", "rated_cooling_kw", 130.0),
        ("DEVICE", "dev-chiller-201", "rated_cooling_kw", 260.0),
        ("DEVICE", "dev-chiller-202", "rated_cooling_kw", 260.0),
        ("DEVICE", "dev-chiller-203", "rated_cooling_kw", 180.0),
    ]
    for etype, eid, key, val in attr_seeds:
        _upsert_attr(conn, etype, eid, "SERVER_SCOPE", key, val, ts)

    # Ensure second baseline template `dash-tpl-substation-001` exists
    sub_tpl = conn.execute("SELECT id FROM dashboard WHERE id = 'dash-tpl-substation-001'").fetchone()
    if not sub_tpl:
        sub_tpl_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-tpl-substation-001",
            name="高压配电室与电能质量专项模板",
            kind="template",
            readonly=True,
            active_scene_id="scene-substation-001",
            widgets=build_declarative_substation_widgets(),
            interfaces=[STANDARD_INTERFACES[0]],
            description="纯供配电与 Class A 电能质量监控基线模板（不含空调卡片），适用于配电房/变电所场景。",
        )
        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES ('dash-tpl-substation-001', 'tenant-001', NULL, ?, 'template', 1, NULL, 1, ?, ?)
            """,
            (sub_tpl_cfg["meta"]["name"], json.dumps(sub_tpl_cfg, ensure_ascii=False), ts),
        )

    # Upgrade legacy v1.0.0 dashboards on disk so they carry declarative widgets + semantic interfaces/roleBindings
    for row in conn.execute("SELECT id, title, kind, readonly, customer_id, source_template_id, configuration FROM dashboard").fetchall():
        cfg = json.loads(row["configuration"])
        if cfg.get("schemaVersion") == "2.0.0" and cfg.get("interfaces"):
            continue
        active_sid = cfg.get("runtime", {}).get("activeSceneId", "scene-park-001")
        upgraded = _build_baseline_dashboard_config(
            dashboard_id=row["id"],
            name=row["title"],
            kind=row["kind"],
            readonly=bool(row["readonly"]),
            source_template_id=row["source_template_id"],
            active_scene_id=active_sid,
        )
        upgraded["meta"]["revision"] = cfg.get("meta", {}).get("revision", 1)
        conn.execute(
            "UPDATE dashboard SET configuration = ? WHERE id = ?",
            (json.dumps(upgraded, ensure_ascii=False), row["id"]),
        )

    # Seed a reusable L2 widget into `tenant_widget_library` if empty
    lib_cnt = conn.execute("SELECT COUNT(*) AS cnt FROM tenant_widget_library").fetchone()["cnt"]
    if lib_cnt == 0:
        conn.execute(
            """
            INSERT INTO tenant_widget_library
            (id, tenant_id, plugin_id, title, slot, description, manifest_json, source_code, actor, updated_time)
            VALUES (?, 'tenant-001', 'PeakValleyTariffPlugin', '峰谷电价与实时电费核算', 'left',
                    '读取场站服务端电价属性与语义角色功率，支持任意客户零改码复用', ?, ?, 'system@preset', ?)
            """,
            (
                "wlib-preset-tariff",
                json.dumps({"pluginId": "PeakValleyTariffPlugin", "requiredRoles": ["inlet_meter", "heat_pump_units"], "usesSiteAttrs": ["tariff"]}, ensure_ascii=False),
                """export function render(ctx) {
  const meter = ctx.roleFirst("inlet_meter");
  const totalKw = Number(meter.active_power_kw ?? meter.load_power_kw ?? 0);
  const hvacKw = ctx.roleSum("heat_pump_units", "system_power_kw");
  const t = (ctx.siteAttrs && ctx.siteAttrs.tariff) || {};
  const peak = Number(t.peak ?? 1.15);
  const flat = Number(t.flat ?? 0.72);
  const valley = Number(t.valley ?? 0.35);
  const hour = new Date().getHours();
  const isPeak = (hour >= 9 && hour < 12) || (hour >= 18 && hour < 22);
  const isValley = hour >= 23 || hour < 7;
  const price = isPeak ? peak : isValley ? valley : flat;
  const periodLabel = isPeak ? `峰段 ${peak}元` : isValley ? `谷段 ${valley}元` : `平段 ${flat}元`;
  const periodColor = isPeak ? "#f87171" : isValley ? "#4ade80" : "#fbbf24";
  const hourlyCost = totalKw * price;
  const hvacPct = totalKw > 0 ? (hvacKw / totalKw) * 100 : 0;
  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">场站实时电价</span>
        <span style="font-size:11px;font-weight:700;color:${periodColor};">${periodLabel}/kWh</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">每小时总电费</div>
          <div style="font-size:16px;font-weight:700;color:#fbbf24;">¥ ${ctx.formatNum(hourlyCost, 1)}</div>
        </div>
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">冷热源占比 (${ctx.formatNum(hvacPct, 0)}%)</div>
          <div style="font-size:16px;font-weight:700;color:#38bdf8;">¥ ${ctx.formatNum(hvacKw * price, 1)}</div>
        </div>
      </div>
    </div>`;
}
""",
                ts,
            ),
        )


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(DDL_STATEMENTS)


def seed_db() -> None:
    """Idempotently insert baseline IoT-Platform seed data + run v2 zero-hardcoding migration."""
    ts = now_ms()
    with get_conn() as conn:
        existing = conn.execute("SELECT COUNT(*) AS cnt FROM tenant").fetchone()["cnt"]
        if existing > 0:
            _ensure_v2_architecture_migration(conn, ts)
            return

        conn.execute(
            "INSERT INTO tenant (id, title, created_time, additional_info) VALUES (?, ?, ?, ?)",
            ("tenant-001", "智慧能源数字孪生租户", ts, json.dumps({"region": "East China"}, ensure_ascii=False)),
        )
        conn.executemany(
            "INSERT INTO customer (id, tenant_id, title, additional_info) VALUES (?, ?, ?, ?)",
            [
                (
                    "customer-001",
                    "tenant-001",
                    "智慧医院后勤客户",
                    json.dumps({"industry": "医院暖通与供配电", "defaultDashboardId": "dash-inst-001"}, ensure_ascii=False),
                ),
                (
                    "customer-002",
                    "tenant-001",
                    "科技园物业客户",
                    json.dumps({"industry": "园区集中冷热站与配电", "defaultDashboardId": None}, ensure_ascii=False),
                ),
            ],
        )

        conn.executemany(
            "INSERT INTO asset_profile (id, tenant_id, name, default_rule_chain_id, description) VALUES (?, ?, ?, ?, ?)",
            [
                ("ap-park", "tenant-001", "综合能源园区", "rc-root", "园区级空调冷热源与供配电根资产"),
                ("ap-pv", "tenant-001", "空调末端楼宇", "rc-pv", "门诊/办公楼空调末端与水泵站"),
                ("ap-sub", "tenant-001", "高压配电室", "rc-sub", "10kV/0.4kV 配电房与 Class A 电能质量监测"),
                ("ap-ess", "tenant-001", "水力模块站", "rc-ess", "冷冻/热水循环泵与定压补水装置"),
                ("ap-hvac", "tenant-001", "风冷热泵机房", "rc-hvac", "变频风冷热泵主机群控区"),
            ],
        )
        conn.executemany(
            "INSERT INTO device_profile (id, tenant_id, name, type, transport_type) VALUES (?, ?, ?, ?, ?)",
            [
                ("dp-inv", "tenant-001", "空调循环水泵", "HVAC_PUMP", "MODBUS"),
                ("dp-meter", "tenant-001", "电能质量分析仪", "POWER_QUALITY_ANALYZER", "MODBUS_TCP"),
                ("dp-bms", "tenant-001", "冷却/末端风机", "HVAC_FAN", "MODBUS"),
                ("dp-env", "tenant-001", "室外环境温湿度站", "ENV_SENSOR", "DEFAULT"),
                ("dp-chiller", "tenant-001", "变频风冷热泵机组", "HVAC_HEAT_PUMP", "MODBUS_RTU"),
            ],
        )

        conn.executemany(
            "INSERT INTO asset (id, tenant_id, customer_id, asset_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("asset-park-001", "tenant-001", "customer-001", "ap-park", "智慧医院综合能源总站", "综合能源园区", "智慧医院综合能源总站"),
                ("asset-pv-001", "tenant-001", "customer-001", "ap-pv", "门诊楼水泵与末端区", "空调末端楼宇", "门诊楼水泵与末端区"),
                ("asset-sub-001", "tenant-001", "customer-001", "ap-sub", "1号高压配电室", "高压配电室", "1号高压配电室"),
                ("asset-ess-001", "tenant-001", "customer-001", "ap-ess", "1号水力定压模块站", "水力模块站", "1号水力定压模块站"),
                ("asset-hvac-001", "tenant-001", "customer-001", "ap-hvac", "冷热源热泵机房", "风冷热泵机房", "冷热源热泵机房"),
                ("asset-park-002", "tenant-001", "customer-002", "ap-park", "科技园综合能源总站", "综合能源园区", "科技园综合能源总站"),
            ],
        )

        conn.executemany(
            "INSERT INTO device (id, tenant_id, customer_id, device_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("dev-inv-001", "tenant-001", "customer-001", "dp-inv", "冷冻水循环泵 #1", "HVAC_PUMP", "冷冻水循环泵 #1"),
                ("dev-inv-002", "tenant-001", "customer-001", "dp-inv", "冷冻水循环泵 #2", "HVAC_PUMP", "冷冻水循环泵 #2"),
                ("dev-meter-001", "tenant-001", "customer-001", "dp-meter", "总进线电能质量仪", "POWER_QUALITY_ANALYZER", "总进线电能质量仪"),
                ("dev-bms-001", "tenant-001", "customer-001", "dp-bms", "末端新风/排风机 #1", "HVAC_FAN", "末端新风/排风机 #1"),
                ("dev-env-001", "tenant-001", "customer-001", "dp-env", "室外环境温湿度站", "ENV_SENSOR", "室外环境温湿度站"),
                ("dev-chiller-001", "tenant-001", "customer-001", "dp-chiller", "1# 风冷热泵主机", "HVAC_HEAT_PUMP", "1# 风冷热泵主机"),
                ("dev-chiller-002", "tenant-001", "customer-001", "dp-chiller", "2# 风冷热泵主机", "HVAC_HEAT_PUMP", "2# 风冷热泵主机"),
                ("dev-meter-002", "tenant-001", "customer-002", "dp-meter", "科技园总进线电能表", "POWER_QUALITY_ANALYZER", "科技园总进线电能表"),
            ],
        )

        conn.executemany(
            """
            INSERT INTO alarm (id, tenant_id, customer_id, originator_id, originator_type, type, severity, status, start_ts, end_ts, ack_ts, clear_ts, details)
            VALUES (?, 'tenant-001', 'customer-001', ?, 'DEVICE', ?, ?, ?, ?, ?, 0, 0, ?)
            """,
            [
                (
                    "alarm-seed-pq",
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
                    json.dumps({"message": "1# 风冷热泵主机 历史排气温度偏高预警（RT823，支持远程复位）", "code": "RT823", "modbusResetReg": "40057"}, ensure_ascii=False),
                ),
            ],
        )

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
        ]
        conn.executemany(
            """
            INSERT INTO relation (from_id, from_type, to_id, to_type, relation_type_group, relation_type, additional_info)
            VALUES (?, ?, ?, ?, 'COMMON', 'Contains', '{}')
            """,
            relations,
        )

        attrs = [
            ("ASSET", "asset-park-001", "SERVER_SCOPE", "scene3d_id", "scene-park-001"),
            ("ASSET", "asset-park-001", "SERVER_SCOPE", "scene3d_splat_url", "/assets/splats/park_overview.splat"),
            ("ASSET", "asset-park-001", "SERVER_SCOPE", "scene3d_glb_url", "/assets/models/tianjiao_park.glb"),
            ("ASSET", "asset-sub-001", "SERVER_SCOPE", "scene3d_id", "scene-substation-001"),
            ("ASSET", "asset-sub-001", "SERVER_SCOPE", "scene3d_splat_url", "/assets/splats/substation_room.splat"),
            ("ASSET", "asset-hvac-001", "SERVER_SCOPE", "scene3d_id", "scene-chiller-001"),
            ("ASSET", "asset-hvac-001", "SERVER_SCOPE", "scene3d_splat_url", "/assets/splats/chiller_module.splat"),
        ]
        for etype, eid, scope, key, val in attrs:
            _upsert_attr(conn, etype, eid, scope, key, val, ts)

        # Complete customer-002 topology, tariffs, rated capacities & second template
        _ensure_v2_architecture_migration(conn, ts)

        # Seed 2 hours of historical telemetry + ts_kv_latest
        latest_values: Dict[tuple[str, str], tuple[int, Any]] = {}
        for i in range(12, -1, -1):
            point_ts = ts - i * 600_000
            phase = (12 - i) / 12.0
            pv1 = round(18.0 + 4.0 * math.sin(phase * math.pi), 2)
            pv2 = round(16.5 + 3.5 * math.sin(phase * math.pi), 2)
            load_kw = round(385.0 + 35.0 * math.cos(phase * math.pi), 2)
            c2_load_kw = round(520.0 + 40.0 * math.sin(phase * math.pi), 2)
            soc = round(68.0 + 6.5 * phase, 2)
            ess_kw = round(11.5 + 2.0 * math.sin(phase * math.pi), 2)
            rows_to_write = [
                ("dev-inv-001", "pv_power_kw", pv1),
                ("dev-inv-001", "inverter_temp_c", round(41.0 + pv1 * 0.1, 2)),
                ("dev-inv-001", "alarm_active", False),
                ("dev-inv-002", "pv_power_kw", pv2),
                ("dev-inv-002", "inverter_temp_c", round(40.0 + pv2 * 0.1, 2)),
                ("dev-inv-002", "alarm_active", False),
                ("dev-meter-001", "active_power_kw", load_kw),
                ("dev-meter-001", "load_power_kw", load_kw),
                ("dev-meter-001", "power_factor", 0.96),
                ("dev-meter-001", "frequency_hz", 50.00),
                ("dev-meter-001", "voltage_unbalance_pct", 0.85),
                ("dev-meter-001", "voltage_thd_pct", 2.35),
                ("dev-meter-001", "realtime_demand_kw", round(load_kw * 0.98, 1)),
                ("dev-meter-001", "active_energy_kwh", round(184100.0 + (12 - i) * 11.5, 2)),
                ("dev-meter-001", "total_energy_kwh", round(184100.0 + (12 - i) * 11.5, 2)),
                ("dev-bms-001", "ess_soc_pct", soc),
                ("dev-bms-001", "ess_power_kw", ess_kw),
                ("dev-bms-001", "alarm_active", False),
                ("dev-env-001", "irradiance_wm2", round(620.0 + 180.0 * math.sin(phase * math.pi), 1)),
                ("dev-env-001", "ambient_temp_c", round(23.0 + 2.0 * phase, 1)),
                ("dev-chiller-001", "running", True),
                ("dev-chiller-001", "system_mode", 0),
                ("dev-chiller-001", "cooling_load_kw", 242.0),
                ("dev-chiller-001", "system_power_kw", 74.8),
                ("dev-chiller-001", "cop", 3.24),
                ("dev-chiller-001", "inlet_water_temp_c", 11.9),
                ("dev-chiller-001", "outlet_water_temp_c", 7.0),
                ("dev-chiller-001", "cool_setpoint_c", 7.0),
                ("dev-chiller-001", "discharge_temp_c", 78.6),
                ("dev-chiller-002", "running", True),
                ("dev-chiller-002", "system_mode", 0),
                ("dev-chiller-002", "cooling_load_kw", 104.0),
                ("dev-chiller-002", "system_power_kw", 31.2),
                ("dev-chiller-002", "cop", 3.33),
                ("dev-chiller-002", "inlet_water_temp_c", 11.8),
                ("dev-chiller-002", "outlet_water_temp_c", 7.1),
                ("dev-chiller-002", "cool_setpoint_c", 7.0),
                ("dev-chiller-002", "discharge_temp_c", 76.8),
                ("dev-meter-002", "active_power_kw", c2_load_kw),
                ("dev-meter-002", "load_power_kw", c2_load_kw),
                ("dev-meter-002", "power_factor", 0.97),
                ("dev-meter-002", "frequency_hz", 50.01),
                ("dev-meter-002", "voltage_unbalance_pct", 0.68),
                ("dev-meter-002", "voltage_thd_pct", 1.95),
                ("dev-meter-002", "realtime_demand_kw", round(c2_load_kw * 0.97, 1)),
                ("dev-meter-002", "active_energy_kwh", 268400.0),
                ("dev-chiller-201", "running", True),
                ("dev-chiller-201", "system_mode", 0),
                ("dev-chiller-201", "cooling_load_kw", 215.0),
                ("dev-chiller-201", "system_power_kw", 64.2),
                ("dev-chiller-201", "cop", 3.35),
                ("dev-chiller-201", "inlet_water_temp_c", 12.1),
                ("dev-chiller-201", "outlet_water_temp_c", 7.0),
                ("dev-chiller-201", "cool_setpoint_c", 7.0),
                ("dev-chiller-201", "discharge_temp_c", 77.5),
                ("dev-chiller-202", "running", True),
                ("dev-chiller-202", "system_mode", 0),
                ("dev-chiller-202", "cooling_load_kw", 208.0),
                ("dev-chiller-202", "system_power_kw", 62.5),
                ("dev-chiller-202", "cop", 3.33),
                ("dev-chiller-202", "inlet_water_temp_c", 12.0),
                ("dev-chiller-202", "outlet_water_temp_c", 7.1),
                ("dev-chiller-202", "cool_setpoint_c", 7.0),
                ("dev-chiller-202", "discharge_temp_c", 76.9),
                ("dev-chiller-203", "running", True),
                ("dev-chiller-203", "system_mode", 0),
                ("dev-chiller-203", "cooling_load_kw", 142.0),
                ("dev-chiller-203", "system_power_kw", 41.8),
                ("dev-chiller-203", "cop", 3.40),
                ("dev-chiller-203", "inlet_water_temp_c", 11.9),
                ("dev-chiller-203", "outlet_water_temp_c", 7.0),
                ("dev-chiller-203", "cool_setpoint_c", 7.0),
                ("dev-chiller-203", "discharge_temp_c", 75.4),
                ("dev-pump-201", "running", True),
                ("dev-pump-201", "pv_power_kw", 21.6),
                ("dev-pump-201", "inverter_temp_c", 42.3),
                ("dev-fan-201", "running", True),
                ("dev-fan-201", "ess_soc_pct", 82.0),
                ("dev-fan-201", "ess_power_kw", 14.2),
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

        tpl_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-tpl-energy-001",
            name="综合冷热源与供配电标准模板",
            kind="template",
            readonly=True,
        )
        inst_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-001",
            name="智慧医院空调与用电总览大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )
        sub_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-sub-001",
            name="1号高压配电室专项大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-substation-001",
            active_scene_id="scene-substation-001",
            widgets=build_declarative_substation_widgets(),
        )
        pv_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-pv-001",
            name="门诊楼水泵与末端专项大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )

        dash_rows = [
            ("dash-tpl-energy-001", "tenant-001", None, tpl_cfg["meta"]["name"], "template", 1, None, 1, json.dumps(tpl_cfg, ensure_ascii=False), ts),
            ("dash-inst-001", "tenant-001", "customer-001", inst_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(inst_cfg, ensure_ascii=False), ts),
            ("dash-inst-sub-001", "tenant-001", "customer-001", sub_cfg["meta"]["name"], "instance", 0, "dash-tpl-substation-001", 1, json.dumps(sub_cfg, ensure_ascii=False), ts),
            ("dash-inst-pv-001", "tenant-001", "customer-001", pv_cfg["meta"]["name"], "instance", 0, "dash-tpl-energy-001", 1, json.dumps(pv_cfg, ensure_ascii=False), ts),
        ]
        conn.executemany(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            dash_rows,
        )

        demo_payload = json.dumps(_build_demo_snapshot(ts), ensure_ascii=False)
        for did, *_ in dash_rows:
            conn.execute(
                """
                INSERT INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
                VALUES (?, ?, 'tenant-001', 'demo', ?, 0, ?)
                """,
                (f"snap-demo-{did}", did, demo_payload, ts),
            )
