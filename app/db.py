from __future__ import annotations

import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from app.services.heat_pump_dictionary import (
    HEAT_PUMP_FAULT_CODES,
    HEAT_PUMP_MEASURE_POINTS,
    HEAT_PUMP_RPC_METHODS,
    PRESET_HEAT_PUMP_WIDGET_TYPES,
    PUMP_FAN_RPC_METHODS,
    STANDARD_KEYS,
)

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
    """Map a Python value into ThingsBoard's multi-column typed storage (`attribute_kv` / `ts_kv`)."""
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
-- 1. Multi-tenant, Asset Topology & Device Layer (ThingsBoard Isomorphic)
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

-- 2. Attributes & Time-Series Telemetry Layer (ThingsBoard `attribute_kv`, `ts_kv`, `ts_kv_latest`)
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

-- 3. Dashboard Templates, Instances & Version Snapshots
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

-- 4. ThingsBoard Alarms Layer (`alarm`)
CREATE TABLE IF NOT EXISTS alarm (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    customer_id TEXT,
    originator_id TEXT NOT NULL,
    originator_type TEXT NOT NULL,
    type TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'MAJOR', 'MINOR', 'WARNING', 'INDETERMINATE')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE_UNACK', 'ACTIVE_ACK', 'CLEARED_UNACK', 'CLEARED_ACK')),
    assignee_id TEXT,
    start_ts INTEGER NOT NULL,
    end_ts INTEGER NOT NULL,
    ack_ts INTEGER DEFAULT 0,
    clear_ts INTEGER DEFAULT 0,
    details TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_alarm_lookup ON alarm (tenant_id, status, start_ts DESC);

-- 5. ThingsBoard Native Widget Bundles (`widgets_bundle` + `widget_type`) & Studio Sandbox Layer
CREATE TABLE IF NOT EXISTS widgets_bundle (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    alias TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    created_time INTEGER NOT NULL,
    UNIQUE(tenant_id, alias)
);

CREATE TABLE IF NOT EXISTS widget_type (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    bundle_alias TEXT NOT NULL,
    alias TEXT NOT NULL,
    name TEXT NOT NULL,
    descriptor TEXT NOT NULL,
    created_time INTEGER NOT NULL,
    UNIQUE(tenant_id, bundle_alias, alias)
);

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
        "role": "heat_pump_units",
        "name": "风冷热泵主机群",
        "deviceTypes": ["HVAC_HEAT_PUMP"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "支持任意台数风冷热泵模块自动汇总冷热量、电功率、进出水温差、冷媒压力与综合 COP",
    },
    {
        "role": "circulation_pumps",
        "name": "循环水泵组",
        "deviceTypes": ["HVAC_PUMP"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "提供冷冻/热水循环泵运行功率、频率与电机绕组温度",
    },
    {
        "role": "terminal_fans",
        "name": "末端新风/排风机组",
        "deviceTypes": ["HVAC_FAN"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "提供末端空调箱风阀开度与运行功率",
    },
    {
        "role": "inlet_meter",
        "name": "冷热站总进线电表",
        "deviceTypes": ["POWER_QUALITY_ANALYZER", "SMART_METER"],
        "multi": False,
        "required": False,
        "blocksCard": False,
        "description": "提供冷热站总有功功率、累计电量与三相供电对称度（手册要求不平衡度 < 2%）",
    },
    {
        "role": "env_sensor",
        "name": "室外环境气象站",
        "deviceTypes": ["ENV_SENSOR"],
        "multi": False,
        "required": False,
        "blocksCard": False,
        "description": "提供室外环境干球温度（包络与防冻判据）及太阳辐照度",
    },
]


def build_declarative_hvac_pq_widgets() -> List[Dict[str, Any]]:
    """
    Baseline Template 1 (`dash-tpl-energy-001`):
    风冷热泵冷热站综合运行标准模板（100% Declarative Semantic Roles, Zero PQ Bloat）.
    """
    return [
        {
            "id": "w-pq-overview",
            "type": "power-quality-overview",
            "title": "冷热站用电与供电对称总览",
            "slot": "left",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units"],
            "props": {"showUnbalance": True, "showDemand": True},
        },
        {
            "id": "w-load-trend",
            "type": "load-trend-chart",
            "title": "总负荷 vs 热泵群控功率趋势",
            "slot": "left",
            "layout": {"x": 0, "y": 7, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units"],
            "props": {"maxPoints": 20},
        },
        {
            "id": "w-energy-bars",
            "type": "energy-breakdown-bars",
            "title": "冷热站分项用电动态分布",
            "slot": "left",
            "layout": {"x": 0, "y": 13, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter", "heat_pump_units", "circulation_pumps", "terminal_fans"],
            "props": {"showOtherLoad": True},
        },
        {
            "id": "w-hvac-overview",
            "type": "hvac-cluster-overview",
            "title": "风冷热泵主机群控指标",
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
            "roleBindings": ["heat_pump_units", "circulation_pumps", "inlet_meter"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "受控设备（按能力动态控台）",
            "slot": "right",
            "layout": {"x": 18, "y": 16, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units", "circulation_pumps", "terminal_fans", "inlet_meter"],
            "props": {"onlyControllable": True},
        },
    ]


def build_declarative_hydronic_antifreeze_widgets() -> List[Dict[str, Any]]:
    """
    Baseline Template 2 (`dash-tpl-hydronic-001`):
    冷热源水力温差 ΔT 与冬季防冻保护模板（Grounded in Manual §6.1~§6.5, §7.7, §8.6, §9）.
    """
    return [
        {
            "id": "w-hydronic-env",
            "type": "hvac-hydronic-envelope-card",
            "title": "水侧换热温差 ΔT 与板换压降包络",
            "slot": "left",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"deltaTMin": 2.8, "deltaTMax": 8.0, "dpRange": [40.0, 85.0]},
        },
        {
            "id": "w-antifreeze-guard",
            "type": "hvac-antifreeze-guard-card",
            "title": "板换冬季防冻裕度与乙二醇校核",
            "slot": "left",
            "layout": {"x": 0, "y": 8, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units", "env_sensor"],
            "props": {"minMarginK": 5.0},
        },
        {
            "id": "w-pump-power-kpi",
            "type": "kpi-card",
            "title": "一次循环水泵群总功率",
            "slot": "left",
            "layout": {"x": 0, "y": 15, "w": 6, "h": 5, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["circulation_pumps"],
            "props": {"slot": "left", "role": "circulation_pumps", "metricKey": "pv_power_kw", "aggregation": "sum", "unit": "kW", "precision": 1, "accentColor": "#38bdf8"},
        },
        {
            "id": "w-hvac-overview",
            "type": "hvac-cluster-overview",
            "title": "风冷热泵群控水温与能效",
            "slot": "right",
            "layout": {"x": 18, "y": 0, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"showModeBadge": True},
        },
        {
            "id": "w-alarm-ticker",
            "type": "alarm-ticker-card",
            "title": "水力流量与防冻保护告警",
            "slot": "right",
            "layout": {"x": 18, "y": 6, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units", "circulation_pumps"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "水系统与热泵远程联锁控台",
            "slot": "right",
            "layout": {"x": 18, "y": 13, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units", "circulation_pumps"],
            "props": {"onlyControllable": True},
        },
    ]


def build_declarative_compressor_diag_widgets() -> List[Dict[str, Any]]:
    """
    Baseline Template 3 (`dash-tpl-compressor-diag-001`):
    涡旋压缩机冷媒回路与变频驱动诊断模板（Grounded in Manual §11, §17, §18）.
    """
    return [
        {
            "id": "w-comp-ref",
            "type": "compressor-refrigerant-card",
            "title": "冷媒吸排气压力与变频 IPM 诊断",
            "slot": "left",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"hpLimitKpa": 4200.0, "ipmLimitC": 98.0, "dischargeLimitC": 96.0},
        },
        {
            "id": "w-load-gauge",
            "type": "load-rate-gauge",
            "title": "压缩机加载容量与最高排气监测",
            "slot": "left",
            "layout": {"x": 0, "y": 8, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"dischargeWarnTempC": 92.0},
        },
        {
            "id": "w-load-trend",
            "type": "load-trend-chart",
            "title": "热泵群控输入功率趋势",
            "slot": "left",
            "layout": {"x": 0, "y": 14, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units", "inlet_meter"],
            "props": {"maxPoints": 20},
        },
        {
            "id": "w-manual-fault-advisor",
            "type": "manual-fault-diagnostic-card",
            "title": "风冷热泵手册故障码诊断与复位指引",
            "slot": "right",
            "layout": {"x": 18, "y": 0, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"defaultPreviewCode": "SW754"},
        },
        {
            "id": "w-alarm-ticker",
            "type": "alarm-ticker-card",
            "title": "压缩机与变频驱动实时告警",
            "slot": "right",
            "layout": {"x": 18, "y": 8, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "模块主机启停与 40057 故障复位",
            "slot": "right",
            "layout": {"x": 18, "y": 14, "w": 6, "h": 6, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["heat_pump_units"],
            "props": {"onlyControllable": True},
        },
    ]


def build_declarative_substation_widgets() -> List[Dict[str, Any]]:
    """
    Backward-compatible Substation Distribution Template (`dash-tpl-substation-001`, NO HVAC cards, NO harmonic bloat).
    """
    return [
        {
            "id": "w-pq-overview",
            "type": "power-quality-overview",
            "title": "配电间进线负荷总览",
            "slot": "left",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"showUnbalance": True, "showDemand": True},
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
            "title": "进线有功负荷实时曲线",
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
            "title": "配电室供电对称告警",
            "slot": "right",
            "layout": {"x": 18, "y": 5, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "配电计量测控单元",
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
            "label": "冷热站进线电表",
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
        {"id": "ov-meter-pwr", "entityId": "dev-meter-001", "role": "inlet_meter", "telemetryKey": "active_power_kw", "label": "冷热站总功率", "unit": "kW", "anchor": [-4.0, 3.5, 0.0]},
        {"id": "ov-ch1-out", "entityId": "dev-chiller-001", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "1#主机出水", "unit": "°C", "anchor": [0.0, 3.5, 0.0]},
        {"id": "ov-ch2-out", "entityId": "dev-chiller-002", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "2#主机出水", "unit": "°C", "anchor": [4.0, 3.5, 0.0]},
    ] if include_customer1_proxies else [
        {"id": "ov-tpl-pwr", "entityId": "", "role": "inlet_meter", "telemetryKey": "active_power_kw", "label": "冷热站总功率", "unit": "kW", "anchor": [-4.0, 3.5, 0.0]},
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
            "name": "冷热站配电间实景 (3DGS)",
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
    hp_keys = [
        "sys_run_state", "sys_switch", "sys_mode", "sys_fault_level", "power_total", "sys_setpoint",
        "water_in_temp", "water_out_temp", "ambient_temp", "load_rate", "pump_freq", "compressor_state",
        "running", "unit_status", "system_mode", "system_fault", "cooling_load_kw", "heating_load_kw",
        "load_capacity_pct", "system_power_kw", "power_kw", "cop", "inlet_water_temp_c", "outlet_water_temp_c",
        "water_delta_t_c", "water_pressure_drop_kpa", "cool_setpoint_c", "discharge_temp_c",
        "suction_pressure_kpa", "discharge_pressure_kpa", "ipm_temp_c", "dc_bus_voltage_v",
        "glycol_pct", "antifreeze_margin_c", "alarm_active", "alarm_code",
    ]
    real_bindings = [
        {
            "id": "ds-inv-001",
            "entityType": "DEVICE",
            "entityId": "dev-inv-001",
            "keys": ["running", "pv_power_kw", "pump_freq", "inverter_temp_c", "alarm_active"],
            "alias": "冷冻水循环泵 #1",
            "role": "circulation_pumps",
        },
        {
            "id": "ds-inv-002",
            "entityType": "DEVICE",
            "entityId": "dev-inv-002",
            "keys": ["running", "pv_power_kw", "pump_freq", "inverter_temp_c", "alarm_active"],
            "alias": "冷冻水循环泵 #2",
            "role": "circulation_pumps",
        },
        {
            "id": "ds-meter-001",
            "entityType": "DEVICE",
            "entityId": "dev-meter-001",
            "keys": [
                "running", "active_power_kw", "load_power_kw", "power_total", "reactive_power_kvar",
                "apparent_power_kva", "power_factor", "frequency_hz", "ua_v", "ub_v", "uc_v",
                "ia_a", "ib_a", "ic_a", "voltage_unbalance_pct", "realtime_demand_kw",
                "active_energy_kwh", "total_energy_kwh", "alarm_active",
            ],
            "alias": "冷热站进线电表",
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
            "keys": ["irradiance_wm2", "ambient_temp_c", "ambient_temp"],
            "alias": "室外环境温湿度站",
            "role": "env_sensor",
        },
        {
            "id": "ds-chiller-001",
            "entityType": "DEVICE",
            "entityId": "dev-chiller-001",
            "keys": hp_keys,
            "alias": "1# 风冷热泵主机",
            "role": "heat_pump_units",
        },
        {
            "id": "ds-chiller-002",
            "entityType": "DEVICE",
            "entityId": "dev-chiller-002",
            "keys": hp_keys,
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
            "description": description or "基于声明式区域槽位 + 语义角色契约构建，实例化时自动匹配场站与分区真实热泵设备拓扑。",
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
                "latest": {"pv_power_kw": [{"ts": ts, "value": 18.4}], "pump_freq": [{"ts": ts, "value": 46.5}], "inverter_temp_c": [{"ts": ts, "value": 41.2}], "alarm_active": [{"ts": ts, "value": False}]},
            },
            "dev-meter-001": {
                "name": "冷热站进线电表",
                "latest": {
                    "active_power_kw": [{"ts": ts, "value": 386.4}],
                    "load_power_kw": [{"ts": ts, "value": 386.4}],
                    "power_factor": [{"ts": ts, "value": 0.96}],
                    "frequency_hz": [{"ts": ts, "value": 50.01}],
                    "voltage_unbalance_pct": [{"ts": ts, "value": 0.82}],
                    "realtime_demand_kw": [{"ts": ts, "value": 378.0}],
                    "active_energy_kwh": [{"ts": ts, "value": 184230.5}],
                    "total_energy_kwh": [{"ts": ts, "value": 184230.5}],
                },
            },
            "dev-chiller-001": {
                "name": "1# 风冷热泵主机",
                "latest": {
                    "running": [{"ts": ts, "value": True}],
                    "sys_run_state": [{"ts": ts, "value": 5}],
                    "sys_mode": [{"ts": ts, "value": 0}],
                    "system_mode": [{"ts": ts, "value": 0}],
                    "cooling_load_kw": [{"ts": ts, "value": 248.0}],
                    "system_power_kw": [{"ts": ts, "value": 76.5}],
                    "power_total": [{"ts": ts, "value": 76.5}],
                    "cop": [{"ts": ts, "value": 3.24}],
                    "water_in_temp": [{"ts": ts, "value": 11.9}],
                    "water_out_temp": [{"ts": ts, "value": 7.0}],
                    "inlet_water_temp_c": [{"ts": ts, "value": 11.9}],
                    "outlet_water_temp_c": [{"ts": ts, "value": 7.0}],
                    "water_delta_t_c": [{"ts": ts, "value": 4.9}],
                    "water_pressure_drop_kpa": [{"ts": ts, "value": 64.2}],
                    "cool_setpoint_c": [{"ts": ts, "value": 7.0}],
                    "discharge_temp_c": [{"ts": ts, "value": 79.4}],
                    "discharge_pressure_kpa": [{"ts": ts, "value": 3180.0}],
                    "suction_pressure_kpa": [{"ts": ts, "value": 915.0}],
                    "ipm_temp_c": [{"ts": ts, "value": 68.5}],
                    "dc_bus_voltage_v": [{"ts": ts, "value": 538.0}],
                    "glycol_pct": [{"ts": ts, "value": 10.0}],
                    "antifreeze_margin_c": [{"ts": ts, "value": 11.0}],
                    "alarm_active": [{"ts": ts, "value": False}],
                    "alarm_code": [{"ts": ts, "value": "NONE"}],
                },
            },
            "dev-chiller-002": {
                "name": "2# 风冷热泵主机",
                "latest": {
                    "running": [{"ts": ts, "value": True}],
                    "sys_run_state": [{"ts": ts, "value": 5}],
                    "sys_mode": [{"ts": ts, "value": 0}],
                    "system_mode": [{"ts": ts, "value": 0}],
                    "cooling_load_kw": [{"ts": ts, "value": 106.0}],
                    "system_power_kw": [{"ts": ts, "value": 31.8}],
                    "power_total": [{"ts": ts, "value": 31.8}],
                    "cop": [{"ts": ts, "value": 3.33}],
                    "water_in_temp": [{"ts": ts, "value": 11.8}],
                    "water_out_temp": [{"ts": ts, "value": 7.1}],
                    "inlet_water_temp_c": [{"ts": ts, "value": 11.8}],
                    "outlet_water_temp_c": [{"ts": ts, "value": 7.1}],
                    "water_delta_t_c": [{"ts": ts, "value": 4.7}],
                    "water_pressure_drop_kpa": [{"ts": ts, "value": 61.5}],
                    "cool_setpoint_c": [{"ts": ts, "value": 7.0}],
                    "discharge_temp_c": [{"ts": ts, "value": 77.2}],
                    "discharge_pressure_kpa": [{"ts": ts, "value": 3110.0}],
                    "suction_pressure_kpa": [{"ts": ts, "value": 920.0}],
                    "ipm_temp_c": [{"ts": ts, "value": 65.2}],
                    "dc_bus_voltage_v": [{"ts": ts, "value": 539.0}],
                    "glycol_pct": [{"ts": ts, "value": 10.0}],
                    "antifreeze_margin_c": [{"ts": ts, "value": 11.1}],
                    "alarm_active": [{"ts": ts, "value": False}],
                    "alarm_code": [{"ts": ts, "value": "NONE"}],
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


def _ensure_tb_alignment_and_heat_pump_migration(conn: sqlite3.Connection, ts: int) -> None:
    """
    Idempotent schema & data migration aligning `3d-api` with ThingsBoard (`guard-server` + `guard-energy`)
    and focusing baseline templates + widget bundles 100% on Air-Cooled Heat Pump diagnostics:
    1. Schema migrations (`manifest_json`, `alarm.assignee_id`, `widgets_bundle`, `widget_type`).
    2. Purge obsolete Power Quality harmonic/flicker keys & PQ-only templates/widgets if any existed.
    3. Seed ThingsBoard `ASSET(type='energy_dictionary')` (`standardKeys` + `diagnosis`) and
       `ASSET(type='device_model')` (`faultCodes`), plus `SERVER_SCOPE` `rpcMethods` & `measurePoints` on devices.
    4. Seed Heat Pump baseline templates (`dash-tpl-hydronic-001`, `dash-tpl-compressor-diag-001`) and
       ThingsBoard `widgets_bundle` / `widget_type` (`heat_pump_diagnostics` <-> `tenant_widget_library`).
    """
    ov_cols = {r["name"] for r in conn.execute("PRAGMA table_info(dashboard_code_override)").fetchall()}
    if "manifest_json" not in ov_cols:
        conn.execute("ALTER TABLE dashboard_code_override ADD COLUMN manifest_json TEXT DEFAULT '{}'")

    alarm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(alarm)").fetchall()}
    if "assignee_id" not in alarm_cols:
        conn.execute("ALTER TABLE alarm ADD COLUMN assignee_id TEXT")

    # Purge obsolete PQ harmonic/flicker/SEMI-F47 keys & widgets if any were written previously
    obsolete_pq_keys = (
        "h3_pct", "h5_pct", "h7_pct", "h11_pct", "h13_pct", "odd_thd_pct", "even_thd_pct",
        "interharmonic_pct", "k_factor", "crest_factor", "pst_flicker", "plt_flicker",
        "rvc_count", "semi_f47_compliance_pct", "transient_overvoltage_count", "short_interrupt_count",
    )
    ph = ",".join("?" for _ in obsolete_pq_keys)
    conn.execute(f"DELETE FROM ts_kv_latest WHERE key IN ({ph})", obsolete_pq_keys)
    conn.execute(f"DELETE FROM ts_kv WHERE key IN ({ph})", obsolete_pq_keys)
    conn.execute("DELETE FROM tenant_widget_library WHERE plugin_id IN ('PowerQualityScoreCard', 'HarmonicSpectrumWidget', 'FlickerSagWidget')")

    # Normalize customer-001 asset labels away from stale Power Quality analyzer labels
    conn.execute("UPDATE asset SET name = '智慧医院综合能源总站', label = '智慧医院综合能源总站' WHERE id = 'asset-park-001'")
    conn.execute("UPDATE asset SET name = '1号冷热站配电室', label = '1号冷热站配电室' WHERE id = 'asset-sub-001'")

    # Ensure customer-002 rich isolated topology (3 heat pumps = 700kW total, sub-regions, pump, fan)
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
        ("dev-meter-002", "tenant-001", "customer-002", "dp-meter", "科技园总进线电能表", "SMART_METER", "科技园总进线电能表"),
        ("dev-chiller-201", "tenant-001", "customer-002", "dp-chiller", "科技园 1# 模块热泵主机", "HVAC_HEAT_PUMP", "1# 模块热泵主机"),
        ("dev-chiller-202", "tenant-001", "customer-002", "dp-chiller", "科技园 2# 模块热泵主机", "科技园 2# 模块热泵主机", "2# 模块热泵主机"),
    ]
    # Write clean customer-002 devices
    c2_devices_clean = [
        ("dev-meter-002", "tenant-001", "customer-002", "dp-meter", "科技园总进线电能表", "POWER_QUALITY_ANALYZER", "科技园总进线电能表"),
        ("dev-chiller-201", "tenant-001", "customer-002", "dp-chiller", "科技园 1# 模块热泵主机", "HVAC_HEAT_PUMP", "1# 模块热泵主机"),
        ("dev-chiller-202", "tenant-001", "customer-002", "dp-chiller", "科技园 2# 模块热泵主机", "HVAC_HEAT_PUMP", "2# 模块热泵主机"),
        ("dev-chiller-203", "tenant-001", "customer-002", "dp-chiller", "科技园 3# 模块热泵主机", "HVAC_HEAT_PUMP", "3# 模块热泵主机"),
        ("dev-pump-201", "tenant-001", "customer-002", "dp-inv", "科技园一次冷冻水泵 #1", "HVAC_PUMP", "一次冷冻水泵 #1"),
        ("dev-fan-201", "tenant-001", "customer-002", "dp-bms", "研发A座新风机组 #1", "HVAC_FAN", "研发A座新风机组 #1"),
    ]
    for did, tid, cid, dpid, nm, tp, lbl in c2_devices_clean:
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

    # ThingsBoard System Assets: `energy_dictionary` + `device_model` (`twin-unit-maindata-plan.md` §4.6 & §33)
    conn.executemany(
        "INSERT OR REPLACE INTO asset_profile (id, tenant_id, name, default_rule_chain_id, description) VALUES (?, ?, ?, ?, ?)",
        [
            ("ap-dict", "tenant-001", "能源标准字典资产", "rc-root", "承载 ThingsBoard standardKeys 与工况判据"),
            ("ap-model", "tenant-001", "设备型号主数据资产", "rc-root", "承载型号级 faultCodes 与点位协议模板"),
        ],
    )
    conn.executemany(
        "INSERT OR REPLACE INTO asset (id, tenant_id, customer_id, asset_profile_id, name, type, label) VALUES (?, ?, NULL, ?, ?, ?, ?)",
        [
            ("asset-dict-energy", "tenant-001", "ap-dict", "冷热源标准点位与工况判据字典", "energy_dictionary", "冷热源标准点位字典"),
            ("asset-model-vhs-hp", "tenant-001", "ap-model", "变频涡旋风冷热泵通用型号", "device_model", "变频风冷热泵通用型号"),
        ],
    )
    _upsert_attr(conn, "ASSET", "asset-dict-energy", "SERVER_SCOPE", "version", 15, ts)
    _upsert_attr(conn, "ASSET", "asset-dict-energy", "SERVER_SCOPE", "standardKeys", STANDARD_KEYS, ts)
    _upsert_attr(conn, "ASSET", "asset-model-vhs-hp", "SERVER_SCOPE", "faultCodes", HEAT_PUMP_FAULT_CODES, ts)

    # Site & Device `SERVER_SCOPE` attributes (`tariff`, `rated_cooling_kw`, `rpcMethods`, `measurePoints`, `modelId`)
    attr_seeds = [
        ("ASSET", "asset-park-001", "tariff", {"peak": 1.15, "flat": 0.72, "valley": 0.35, "peakHours": [[9, 12], [18, 22]], "valleyHours": [[23, 24], [0, 7]], "currency": "¥"}),
        ("ASSET", "asset-park-001", "ratedCoolingKw", 430.0),
        ("ASSET", "asset-park-001", "baselineCop", 2.85),
        ("ASSET", "asset-park-001", "glycolConcentrationPct", 10.0),
        ("ASSET", "asset-park-001", "hydronicDeltaTMinC", 2.8),
        ("ASSET", "asset-park-001", "hydronicDeltaTMaxC", 8.0),
        ("ASSET", "asset-park-001", "hydronicPressureDropMaxKpa", 100.0),
        ("ASSET", "asset-park-001", "voltageUnbalanceLimitPct", 2.0),
        ("ASSET", "asset-park-002", "scene3d_id", "scene-glb-park-001"),
        ("ASSET", "asset-hvac-002", "scene3d_id", "scene-chiller-001"),
        ("ASSET", "asset-sub-002", "scene3d_id", "scene-substation-001"),
        ("ASSET", "asset-park-002", "tariff", {"peak": 1.24, "flat": 0.78, "valley": 0.31, "peakHours": [[9, 12], [18, 22]], "valleyHours": [[23, 24], [0, 7]], "currency": "¥"}),
        ("ASSET", "asset-park-002", "ratedCoolingKw", 700.0),
        ("ASSET", "asset-park-002", "baselineCop", 3.05),
        ("ASSET", "asset-park-002", "glycolConcentrationPct", 20.0),
        ("ASSET", "asset-park-002", "hydronicDeltaTMinC", 2.8),
        ("ASSET", "asset-park-002", "hydronicDeltaTMaxC", 8.0),
        ("ASSET", "asset-park-002", "hydronicPressureDropMaxKpa", 100.0),
        ("ASSET", "asset-park-002", "voltageUnbalanceLimitPct", 2.0),
        ("DEVICE", "dev-chiller-001", "rated_cooling_kw", 300.0),
        ("DEVICE", "dev-chiller-001", "glycol_pct", 10.0),
        ("DEVICE", "dev-chiller-002", "rated_cooling_kw", 130.0),
        ("DEVICE", "dev-chiller-002", "glycol_pct", 10.0),
        ("DEVICE", "dev-chiller-201", "rated_cooling_kw", 260.0),
        ("DEVICE", "dev-chiller-201", "glycol_pct", 20.0),
        ("DEVICE", "dev-chiller-202", "rated_cooling_kw", 260.0),
        ("DEVICE", "dev-chiller-202", "glycol_pct", 20.0),
        ("DEVICE", "dev-chiller-203", "rated_cooling_kw", 180.0),
        ("DEVICE", "dev-chiller-203", "glycol_pct", 20.0),
    ]
    for etype, eid, key, val in attr_seeds:
        _upsert_attr(conn, etype, eid, "SERVER_SCOPE", key, val, ts)

    for d_row in conn.execute("SELECT id, type FROM device").fetchall():
        did, dtype = d_row["id"], d_row["type"]
        if dtype == "HVAC_HEAT_PUMP":
            _upsert_attr(conn, "DEVICE", did, "SERVER_SCOPE", "modelId", "asset-model-vhs-hp", ts)
            _upsert_attr(conn, "DEVICE", did, "SERVER_SCOPE", "rpcMethods", HEAT_PUMP_RPC_METHODS, ts)
            _upsert_attr(conn, "DEVICE", did, "SERVER_SCOPE", "measurePoints", HEAT_PUMP_MEASURE_POINTS, ts)
        elif dtype in ("HVAC_PUMP", "HVAC_FAN", "POWER_QUALITY_ANALYZER", "SMART_METER"):
            _upsert_attr(conn, "DEVICE", did, "SERVER_SCOPE", "rpcMethods", PUMP_FAN_RPC_METHODS, ts)

    # Seed Baseline Templates (Pure Heat Pump Focus + Backward-Compatible Substation Template)
    baseline_templates = [
        (
            "dash-tpl-hydronic-001",
            "冷热源水力温差 ΔT 与冬季防冻保护模板",
            "scene-chiller-001",
            build_declarative_hydronic_antifreeze_widgets(),
            [STANDARD_INTERFACES[0], STANDARD_INTERFACES[1], STANDARD_INTERFACES[4]],
            "依据风冷热泵手册 §6.1~§6.5、§8.6、§9 构建：聚焦进出水温差 ΔT（2.8~8.0°C）、板换水压降（40~85kPa）与乙二醇冬季防冻裕度监控。",
        ),
        (
            "dash-tpl-compressor-diag-001",
            "涡旋压缩机冷媒回路与变频驱动诊断模板",
            "scene-chiller-001",
            build_declarative_compressor_diag_widgets(),
            [STANDARD_INTERFACES[0], STANDARD_INTERFACES[3]],
            "依据风冷热泵手册 §11、§17、§18 构建：聚焦吸排气压力（高压开关 4200kPa）、压缩机排气温度（≤96°C）、变频 IPM 温升（≤98°C）及手册故障码根因与复位指引。",
        ),
        (
            "dash-tpl-substation-001",
            "冷热站进线配电与三相平衡监控模板",
            "scene-substation-001",
            build_declarative_substation_widgets(),
            [STANDARD_INTERFACES[3]],
            "冷热站进线负荷与三相电压对称度基线模板（符合热泵电源不平衡度 < 2.0% 要求）。",
        ),
    ]
    for tpl_id, tpl_name, scene_id, tpl_widgets, tpl_ifaces, tpl_desc in baseline_templates:
        tpl_cfg = _build_baseline_dashboard_config(
            dashboard_id=tpl_id,
            name=tpl_name,
            kind="template",
            readonly=True,
            active_scene_id=scene_id,
            widgets=tpl_widgets,
            interfaces=tpl_ifaces,
            description=tpl_desc,
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, 'tenant-001', NULL, ?, 'template', 1, NULL, 1, ?, ?)
            """,
            (tpl_id, tpl_name, json.dumps(tpl_cfg, ensure_ascii=False), ts),
        )

    # Ensure primary baseline template `dash-tpl-energy-001` has clean Heat Pump title & widgets
    main_tpl = _build_baseline_dashboard_config(
        dashboard_id="dash-tpl-energy-001",
        name="风冷热泵冷热站综合运行标准模板",
        kind="template",
        readonly=True,
        description="风冷热泵群控负荷、进出水温、COP 能效与冷热站分项用电综合监控基线模板。",
    )
    conn.execute(
        """
        UPDATE dashboard SET title = ?, configuration = ? WHERE id = 'dash-tpl-energy-001' AND kind = 'template'
        """,
        (main_tpl["meta"]["name"], json.dumps(main_tpl, ensure_ascii=False)),
    )

    # Upgrade any legacy v1.0.0 dashboards on disk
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

    # Seed ThingsBoard Native `widgets_bundle` + `widget_type` AND sync with `tenant_widget_library`
    conn.execute(
        """
        INSERT OR REPLACE INTO widgets_bundle (id, tenant_id, alias, title, description, created_time)
        VALUES ('wb-heat-pump-diag', 'tenant-001', 'heat_pump_diagnostics', '风冷热泵运行与故障诊断微件包',
                '对齐 ThingsBoard Widget Bundle 规范，内置水力温差包络、防冻裕度、压缩机驱动温升、手册故障码指引与分时电价核算微件', ?)
        """,
        (ts,),
    )
    for w_def in PRESET_HEAT_PUMP_WIDGET_TYPES:
        descriptor = {
            "type": "latest",
            "sizeX": 6,
            "sizeY": 4,
            "resources": [],
            "templateHtml": "<div class='ngx-tb-sandbox-widget'></div>",
            "templateCss": "",
            "controllerScript": w_def["source_code"],
            "settingsSchema": "{}",
            "dataKeySettingsSchema": "{}",
            "defaultConfig": json.dumps(
                {
                    "title": w_def["title"],
                    "slot": w_def["slot"],
                    "pluginId": w_def["plugin_id"],
                    "manifest": w_def["manifest"],
                },
                ensure_ascii=False,
            ),
        }
        conn.execute(
            """
            INSERT OR REPLACE INTO widget_type (id, tenant_id, bundle_alias, alias, name, descriptor, created_time)
            VALUES (?, 'tenant-001', 'heat_pump_diagnostics', ?, ?, ?, ?)
            """,
            (
                f"wt-{w_def['alias']}",
                w_def["alias"],
                w_def["title"],
                json.dumps(descriptor, ensure_ascii=False),
                ts,
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO tenant_widget_library
            (id, tenant_id, plugin_id, title, slot, description, manifest_json, source_code, actor, updated_time)
            VALUES (?, 'tenant-001', ?, ?, ?, ?, ?, ?, 'system@preset', ?)
            """,
            (
                f"wlib-{w_def['alias']}",
                w_def["plugin_id"],
                w_def["title"],
                w_def["slot"],
                w_def["description"],
                json.dumps(w_def["manifest"], ensure_ascii=False),
                w_def["source_code"],
                ts,
            ),
        )


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(DDL_STATEMENTS)


def seed_db() -> None:
    """Idempotently insert baseline ThingsBoard-isomorphic seed data + run Heat Pump & TB parity migration."""
    ts = now_ms()
    with get_conn() as conn:
        existing = conn.execute("SELECT COUNT(*) AS cnt FROM tenant").fetchone()["cnt"]
        if existing > 0:
            _ensure_tb_alignment_and_heat_pump_migration(conn, ts)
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
                    json.dumps({"industry": "医院冷热源与暖通", "defaultDashboardId": "dash-inst-001"}, ensure_ascii=False),
                ),
                (
                    "customer-002",
                    "tenant-001",
                    "科技园物业客户",
                    json.dumps({"industry": "园区集中冷热站", "defaultDashboardId": None}, ensure_ascii=False),
                ),
            ],
        )

        conn.executemany(
            "INSERT INTO asset_profile (id, tenant_id, name, default_rule_chain_id, description) VALUES (?, ?, ?, ?, ?)",
            [
                ("ap-park", "tenant-001", "综合能源园区", "rc-root", "园区级空调冷热源根资产"),
                ("ap-pv", "tenant-001", "空调末端楼宇", "rc-pv", "门诊/办公楼空调末端与水泵站"),
                ("ap-sub", "tenant-001", "高压配电室", "rc-sub", "冷热站进线供配电监测"),
                ("ap-ess", "tenant-001", "水力模块站", "rc-ess", "冷冻/热水循环泵与定压补水装置"),
                ("ap-hvac", "tenant-001", "风冷热泵机房", "rc-hvac", "变频风冷热泵主机群控区"),
            ],
        )
        conn.executemany(
            "INSERT INTO device_profile (id, tenant_id, name, type, transport_type) VALUES (?, ?, ?, ?, ?)",
            [
                ("dp-inv", "tenant-001", "空调循环水泵", "HVAC_PUMP", "MODBUS"),
                ("dp-meter", "tenant-001", "智能进线电表", "POWER_QUALITY_ANALYZER", "MODBUS_TCP"),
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
                ("dev-meter-001", "tenant-001", "customer-001", "dp-meter", "冷热站进线电表", "POWER_QUALITY_ANALYZER", "冷热站进线电表"),
                ("dev-bms-001", "tenant-001", "customer-001", "dp-bms", "末端新风/排风机 #1", "HVAC_FAN", "末端新风/排风机 #1"),
                ("dev-env-001", "tenant-001", "customer-001", "dp-env", "室外环境温湿度站", "ENV_SENSOR", "室外环境温湿度站"),
                ("dev-chiller-001", "tenant-001", "customer-001", "dp-chiller", "1# 风冷热泵主机", "HVAC_HEAT_PUMP", "1# 风冷热泵主机"),
                ("dev-chiller-002", "tenant-001", "customer-001", "dp-chiller", "2# 风冷热泵主机", "HVAC_HEAT_PUMP", "2# 风冷热泵主机"),
                ("dev-meter-002", "tenant-001", "customer-002", "dp-meter", "科技园总进线电能表", "POWER_QUALITY_ANALYZER", "科技园总进线电能表"),
            ],
        )

        conn.executemany(
            """
            INSERT INTO alarm (id, tenant_id, customer_id, originator_id, originator_type, type, severity, status, assignee_id, start_ts, end_ts, ack_ts, clear_ts, details)
            VALUES (?, 'tenant-001', 'customer-001', ?, 'DEVICE', ?, ?, ?, NULL, ?, ?, 0, 0, ?)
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
                    json.dumps({"message": "冷热站进线三相电压不平衡度 2.18% 超过风冷热泵手册 §7.2 规定的 2.0% 保护红线", "value": 2.18, "limit": 2.0}, ensure_ascii=False),
                ),
                (
                    "alarm-seed-rt823",
                    "dev-chiller-001",
                    "RT823",
                    "WARNING",
                    "ACTIVE_ACK",
                    ts - 600000,
                    ts - 600000,
                    json.dumps({"message": "1# 风冷热泵主机 涡旋压缩机排气温度偏高预警（RT823，支持 Modbus 40057 远程复位）", "code": "RT823", "modbusResetReg": "40057"}, ensure_ascii=False),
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

        tpl_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-tpl-energy-001",
            name="风冷热泵冷热站综合运行标准模板",
            kind="template",
            readonly=True,
        )
        inst_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-001",
            name="智慧医院冷热源与暖通总览大屏",
            kind="instance",
            readonly=False,
            source_template_id="dash-tpl-energy-001",
        )
        sub_cfg = _build_baseline_dashboard_config(
            dashboard_id="dash-inst-sub-001",
            name="1号配电室进线对称监控大屏",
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

        # Seed TB dictionaries, model faultCodes, additional Heat Pump templates & widget_type bundle
        _ensure_tb_alignment_and_heat_pump_migration(conn, ts)

        # Seed 2 hours of historical telemetry + ts_kv_latest (ThingsBoard standardKeys + aliases)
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
            amb_t = round(23.0 + 2.0 * phase, 1)
            rows_to_write = [
                ("dev-inv-001", "pv_power_kw", pv1),
                ("dev-inv-001", "pump_freq", 46.5),
                ("dev-inv-001", "inverter_temp_c", round(41.0 + pv1 * 0.1, 2)),
                ("dev-inv-001", "alarm_active", False),
                ("dev-inv-002", "pv_power_kw", pv2),
                ("dev-inv-002", "pump_freq", 45.8),
                ("dev-inv-002", "inverter_temp_c", round(40.0 + pv2 * 0.1, 2)),
                ("dev-inv-002", "alarm_active", False),
                ("dev-meter-001", "active_power_kw", load_kw),
                ("dev-meter-001", "load_power_kw", load_kw),
                ("dev-meter-001", "power_total", load_kw),
                ("dev-meter-001", "power_factor", 0.96),
                ("dev-meter-001", "frequency_hz", 50.00),
                ("dev-meter-001", "voltage_unbalance_pct", 0.82),
                ("dev-meter-001", "realtime_demand_kw", round(load_kw * 0.98, 1)),
                ("dev-meter-001", "active_energy_kwh", round(184100.0 + (12 - i) * 11.5, 2)),
                ("dev-meter-001", "total_energy_kwh", round(184100.0 + (12 - i) * 11.5, 2)),
                ("dev-bms-001", "ess_soc_pct", soc),
                ("dev-bms-001", "ess_power_kw", ess_kw),
                ("dev-bms-001", "alarm_active", False),
                ("dev-env-001", "irradiance_wm2", round(620.0 + 180.0 * math.sin(phase * math.pi), 1)),
                ("dev-env-001", "ambient_temp_c", amb_t),
                ("dev-env-001", "ambient_temp", amb_t),
            ]
            hp_seeds = [
                ("dev-chiller-001", 242.0, 74.8, 3.24, 11.9, 7.0, 64.2, 78.6, 3160.0, 912.0, 68.4, 10.0),
                ("dev-chiller-002", 104.0, 31.2, 3.33, 11.8, 7.1, 61.5, 76.8, 3090.0, 918.0, 65.1, 10.0),
                ("dev-chiller-201", 215.0, 64.2, 3.35, 12.1, 7.0, 66.0, 77.5, 3140.0, 910.0, 67.2, 20.0),
                ("dev-chiller-202", 208.0, 62.5, 3.33, 12.0, 7.1, 65.2, 76.9, 3120.0, 914.0, 66.8, 20.0),
                ("dev-chiller-203", 142.0, 41.8, 3.40, 11.9, 7.0, 59.8, 75.4, 3050.0, 922.0, 64.0, 20.0),
            ]
            for cid, cool_kw, pwr_kw, cop_v, in_t, out_t, dp_kpa, dis_t, dis_p, suc_p, ipm_t, gly in hp_seeds:
                freeze_pt = -9.0 if gly >= 20 else -4.0
                rows_to_write.extend([
                    (cid, "running", True),
                    (cid, "sys_run_state", 5),
                    (cid, "unit_status", 5),
                    (cid, "sys_switch", 1),
                    (cid, "sys_mode", 0),
                    (cid, "system_mode", 0),
                    (cid, "sys_fault_level", 0),
                    (cid, "system_fault", 0),
                    (cid, "power_total", pwr_kw),
                    (cid, "system_power_kw", pwr_kw),
                    (cid, "power_kw", pwr_kw),
                    (cid, "cooling_load_kw", cool_kw),
                    (cid, "heating_load_kw", 0.0),
                    (cid, "load_rate", 78.0),
                    (cid, "load_capacity_pct", 78.0),
                    (cid, "pump_freq", 45.5),
                    (cid, "cop", cop_v),
                    (cid, "water_in_temp", in_t),
                    (cid, "water_out_temp", out_t),
                    (cid, "inlet_water_temp_c", in_t),
                    (cid, "outlet_water_temp_c", out_t),
                    (cid, "water_delta_t_c", round(in_t - out_t, 2)),
                    (cid, "water_pressure_drop_kpa", dp_kpa),
                    (cid, "sys_setpoint", 7.0),
                    (cid, "cool_setpoint_c", 7.0),
                    (cid, "ambient_temp", amb_t),
                    (cid, "discharge_temp_c", dis_t),
                    (cid, "discharge_pressure_kpa", dis_p),
                    (cid, "suction_pressure_kpa", suc_p),
                    (cid, "ipm_temp_c", ipm_t),
                    (cid, "dc_bus_voltage_v", 538.0),
                    (cid, "glycol_pct", gly),
                    (cid, "antifreeze_margin_c", round(out_t - freeze_pt, 1)),
                    (cid, "alarm_active", False),
                    (cid, "alarm_code", "NONE"),
                ])
            rows_to_write.extend([
                ("dev-meter-002", "active_power_kw", c2_load_kw),
                ("dev-meter-002", "load_power_kw", c2_load_kw),
                ("dev-meter-002", "power_total", c2_load_kw),
                ("dev-meter-002", "power_factor", 0.97),
                ("dev-meter-002", "frequency_hz", 50.01),
                ("dev-meter-002", "voltage_unbalance_pct", 0.68),
                ("dev-meter-002", "realtime_demand_kw", round(c2_load_kw * 0.97, 1)),
                ("dev-meter-002", "active_energy_kwh", 268400.0),
                ("dev-pump-201", "running", True),
                ("dev-pump-201", "pv_power_kw", 21.6),
                ("dev-pump-201", "pump_freq", 47.0),
                ("dev-pump-201", "inverter_temp_c", 42.3),
                ("dev-fan-201", "running", True),
                ("dev-fan-201", "ess_soc_pct", 82.0),
                ("dev-fan-201", "ess_power_kw", 14.2),
            ])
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

        demo_payload = json.dumps(_build_demo_snapshot(ts), ensure_ascii=False)
        for row_d in conn.execute("SELECT id FROM dashboard").fetchall():
            did = row_d["id"]
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
                VALUES (?, ?, 'tenant-001', 'demo', ?, 0, ?)
                """,
                (f"snap-demo-{did}", did, demo_payload, ts),
            )
