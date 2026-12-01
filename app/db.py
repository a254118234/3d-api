from __future__ import annotations

import json
import math
import os
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from app.services.heat_pump_dictionary import (
    HEAT_PUMP_FAULT_CODES,
    HEAT_PUMP_MEASURE_POINTS,
    HEAT_PUMP_RPC_METHODS,
    PRESET_DECLARATIVE_L1_WIDGETS,
    PRESET_HEAT_PUMP_WIDGET_TYPES,
    PUMP_FAN_RPC_METHODS,
    STANDARD_KEYS,
)

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "tb_mock.db"
SEED_DB_PATH = BASE_DIR / "data" / "tb_mock.seed.db"


def get_db_path() -> Path:
    env_path = os.environ.get("TB_MOCK_DB_PATH")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path == DEFAULT_DB_PATH and not db_path.exists() and SEED_DB_PATH.is_file():
        shutil.copy2(SEED_DB_PATH, db_path)
    conn = sqlite3.connect(str(db_path), timeout=15.0, check_same_thread=False)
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

-- 5. Studio Sandbox Code Override Layer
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

-- 6. Conversational Scene Co-Creation Chat & Skill Evolution Layer
CREATE TABLE IF NOT EXISTS scene_chat_message (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    action_json TEXT DEFAULT '{}',
    skill_delta_json TEXT DEFAULT '{}',
    created_time INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scene_chat_dash_time
    ON scene_chat_message (dashboard_id, created_time ASC);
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
        "role": "plc_controllers",
        "name": "群控PLC控制柜",
        "deviceTypes": ["PLC_CONTROLLER"],
        "multi": True,
        "required": False,
        "blocksCard": False,
        "description": "提供冷热站群控主站与水力联锁 PLC 在线从站数与通讯运行状态",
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
        "deviceTypes": ["SMART_METER", "SMART_METER"],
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
            "title": "冷热站总用电与负荷概览",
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


def build_declarative_hydronic_station_widgets() -> List[Dict[str, Any]]:
    """
    冷热站水力输配与总进线平衡监测模板（100% 聚焦冷热源水力与进线电压对称保护）
    """
    return [
        {
            "id": "w-pq-overview",
            "type": "power-quality-overview",
            "title": "冷热站总进线负荷监控",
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
            "title": "冷热站设备与水力实时告警",
            "slot": "right",
            "layout": {"x": 18, "y": 5, "w": 6, "h": 8, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"maxItems": 8},
        },
        {
            "id": "w-controlled-devices",
            "type": "controlled-devices-card",
            "title": "水力输配受控设备控台",
            "slot": "right",
            "layout": {"x": 18, "y": 13, "w": 6, "h": 7, "zIndex": 2},
            "dataSourceIds": [],
            "roleBindings": ["inlet_meter"],
            "props": {"onlyControllable": True},
        },
    ]


def _single_glb_scene(scene_id: str, include_customer1_proxies: bool = True) -> List[Dict[str, Any]]:
    is_chiller = scene_id == "scene-chiller-unit"
    if is_chiller:
        # Zero floating device pins in chiller scene; users hover/click 3D chillers, pumps & PLC cabinets directly
        proxies: List[Dict[str, Any]] = []
        overlays = [
            {"id": "ov-hp1-out", "entityId": "dev-chiller-001", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "1#模块出水", "unit": "°C", "anchor": [-3.0, 3.5, 0.0]},
            {"id": "ov-hp1-dt", "entityId": "dev-chiller-001", "role": "heat_pump_units", "telemetryKey": "water_delta_t_c", "label": "板换温差 ΔT", "unit": "°C", "anchor": [0.0, 3.5, 0.0]},
            {"id": "ov-hp1-dp", "entityId": "dev-chiller-001", "role": "heat_pump_units", "telemetryKey": "water_pressure_drop_kpa", "label": "水侧压降", "unit": "kPa", "anchor": [3.0, 3.5, 0.0]},
        ] if include_customer1_proxies else [
            {"id": "ov-tpl-out", "entityId": "", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "板换出水温度", "unit": "°C", "anchor": [0.0, 3.5, 0.0]},
        ]
        return [
            {
                "id": "scene-chiller-unit",
                "assetId": "asset-hvac-001" if include_customer1_proxies else "template-root",
                "name": "风冷热泵冷热机柜组",
                "modelType": "glb",
                "splatUrl": "",
                "modelUrl": "/models/tianjiao.glb",
                "camera": {"position": [0.0, 12.0, 24.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
                "plantEnv": {
                    "defaultTheme": "industrial-dark",
                    "branchUnitByPipe": {
                        "L-109": 0, "L-120": 0, "L-108": 1, "L-112": 1, "L-107": 2, "L-113": 2,
                        "L-106": 3, "L-114": 3, "L-110": 4, "L-115": 4, "L-104": 5, "L-116": 5,
                        "L-103": 6, "L-117": 6, "L-102": 7, "L-118": 7, "L-101-4": 8, "L-119": 8,
                    },
                },
                "spatialProxies": proxies,
                "overlays": overlays,
            }
        ]

    # Zero floating 3D pins on hospital campus scene; all 8 Bldg_* meshes support direct 3D hover highlight & click actions
    proxies_campus: List[Dict[str, Any]] = []
    overlays_campus = [
        {"id": "ov-meter-pwr", "entityId": "dev-meter-001", "role": "inlet_meter", "telemetryKey": "active_power_kw", "label": "全院总负荷", "unit": "kW", "anchor": [-4.0, 3.5, 0.0]},
        {"id": "ov-ch1-out", "entityId": "dev-chiller-001", "role": "heat_pump_units", "telemetryKey": "outlet_water_temp_c", "label": "供水干管温度", "unit": "°C", "anchor": [0.0, 3.5, 0.0]},
        {"id": "ov-env-amb", "entityId": "dev-env-001", "role": "env_sensor", "telemetryKey": "ambient_temp_c", "label": "院区室外环温", "unit": "°C", "anchor": [4.0, 3.5, 0.0]},
    ] if include_customer1_proxies else [
        {"id": "ov-tpl-pwr", "entityId": "", "role": "inlet_meter", "telemetryKey": "active_power_kw", "label": "冷热站总功率", "unit": "kW", "anchor": [-2.0, 3.5, 0.0]},
    ]
    return [
        {
            "id": "scene-sx5h-campus",
            "assetId": "asset-park-001" if include_customer1_proxies else "template-root",
            "name": "山西省第五人民医院 · 院区冷热源总览",
            "modelType": "glb",
            "splatUrl": "",
            "modelUrl": "/models/shanxi_5th_hospital.glb",
            "camera": {"position": [0.0, 28.0, 52.0], "target": [0.0, 1.0, 0.0], "fov": 45.0},
            "spatialProxies": proxies_campus,
            "overlays": overlays_campus,
        }
    ]


def _build_baseline_dashboard_config(
    dashboard_id: str,
    name: str,
    kind: str,
    readonly: bool,
    source_template_id: Optional[str] = None,
    active_scene_id: str = "scene-sx5h-campus",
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
    real_bindings = (
        [
            {
                "id": "ds-inv-001",
                "entityType": "DEVICE",
                "entityId": "dev-inv-001",
                "keys": ["running", "pv_power_kw", "pump_freq", "inverter_temp_c", "alarm_active"],
                "alias": "1# 立式管道离心泵",
                "role": "circulation_pumps",
            },
            {
                "id": "ds-inv-002",
                "entityType": "DEVICE",
                "entityId": "dev-inv-002",
                "keys": ["running", "pv_power_kw", "pump_freq", "inverter_temp_c", "alarm_active"],
                "alias": "2# 立式管道离心泵",
                "role": "circulation_pumps",
            },
            {
                "id": "ds-plc-001",
                "entityType": "DEVICE",
                "entityId": "dev-plc-001",
                "keys": ["running", "online_slaves", "sys_run_state", "alarm_active"],
                "alias": "1# 群控主站 PLC 控制柜",
                "role": "plc_controllers",
            },
            {
                "id": "ds-plc-002",
                "entityType": "DEVICE",
                "entityId": "dev-plc-002",
                "keys": ["running", "online_slaves", "sys_run_state", "alarm_active"],
                "alias": "2# 水力联锁 PLC 控制柜",
                "role": "plc_controllers",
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
                "alias": "冷热源中心总进线电表",
                "role": "inlet_meter",
            },
            {
                "id": "ds-env-001",
                "entityType": "DEVICE",
                "entityId": "dev-env-001",
                "keys": ["irradiance_wm2", "ambient_temp_c", "ambient_temp"],
                "alias": "院区屋顶室外气象站",
                "role": "env_sensor",
            },
        ]
        + [
            {
                "id": f"ds-chiller-00{idx}",
                "entityType": "DEVICE",
                "entityId": f"dev-chiller-00{idx}",
                "keys": hp_keys,
                "alias": f"模块机 {idx}#",
                "role": "heat_pump_units",
            }
            for idx in range(1, 10)
        ]
    ) if is_instance else []

    role_bindings = {
        "inlet_meter": ["dev-meter-001"],
        "heat_pump_units": [f"dev-chiller-00{idx}" for idx in range(1, 10)],
        "circulation_pumps": ["dev-inv-001", "dev-inv-002"],
        "plc_controllers": ["dev-plc-001", "dev-plc-002"],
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
            "siteName": "山西省第五人民医院" if is_instance else None,
            "rootAssetId": "asset-park-001" if is_instance else None,
            "regionLabel": "山西省第五人民医院",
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
            "lruMaxScenes": 2,
            "scenes": _single_glb_scene(active_scene_id, include_customer1_proxies=is_instance),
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


def _build_chiller_glb_hmi_bindings() -> List[Dict[str, Any]]:
    """
    Build complete `DeviceBinding` entries matching `tianjiao.glb` (`schema: "hmi-scene/1"`):
    - 9 air-cooled heat pump modules (`node: "1" .. "9"` -> `dev-chiller-001 .. 009`)
      with statusMapping (`sys_run_state`), nameplate telemetry (`温度/功率/开度/运行状态`),
      `spin:fan` & `blink:led` actions, AND v2 `SERVER_SCOPE` attribute points (`rated_cooling_kw`, `glycol_pct`, `nominal_water_dp_kpa`).
    - 2 vertical centrifugal pumps (`立式管道离心泵`, `立式管道离心泵_2` -> `dev-inv-001`, `dev-inv-002`) with `swing:gauge`.
    - 2 PLC control cabinets (`PLC控制柜`, `PLC控制柜_2` -> `dev-plc-001`, `dev-plc-002`) with `blink:led` & `swing:door`.
    - 9 motorized valves (`XV-101 .. XV-109`) & 4 butterfly valves (`V-101, V-103, V-105, V-106`) driving pipe 3-state water flow & `PI-101/102` gauges.
    """
    bindings: List[Dict[str, Any]] = []
    for idx in range(1, 10):
        node = str(idx)
        did = f"dev-chiller-00{idx}"
        dname = f"模块机 {idx}#"
        bindings.append({
            "id": f"bind-hp-module-{idx}",
            "sceneEntityId": node,
            "deviceId": did,
            "deviceName": dname,
            "target": {"entityType": "DEVICE", "entityId": did, "name": dname},
            "statusMapping": {
                "telemetryKey": "sys_run_state",
                "rules": [
                    {"operator": "eq", "value": 8, "state": "alarm"},
                    {"operator": "eq", "value": 7, "state": "warning"},
                    {"operator": "eq", "value": 1, "state": "offline"},
                    {"operator": "eq", "value": 5, "state": "normal"},
                ],
            },
            "telemetryMappings": [
                {"field": "温度", "telemetryKey": "water_out_temp", "label": "温度", "unit": "℃", "displayType": "number"},
                {"field": "功率", "telemetryKey": "power_total", "label": "功率", "unit": "kW", "displayType": "number"},
                {"field": "开度", "telemetryKey": "load_rate", "label": "开度", "unit": "%", "displayType": "number"},
                {"field": "运行状态", "telemetryKey": "sys_run_state", "label": "运行状态", "displayType": "text"},
                {"field": "进水温度", "telemetryKey": "water_in_temp", "label": "进水温度", "unit": "℃", "displayType": "number"},
                {"field": "排气温度", "telemetryKey": "discharge_temp_c", "label": "排气温度", "unit": "℃", "displayType": "number"},
                {"field": "板换压降", "telemetryKey": "water_pressure_drop_kpa", "label": "板换压降", "unit": "kPa", "displayType": "number"},
            ],
            "actionMappings": [
                {"actionId": "spin:fan", "label": "风扇转动", "clip": f"{idx}_spin_fan", "commandId": "setSystemPower"},
                {"actionId": "blink:led", "label": "指示灯闪烁", "clip": f"{idx}_blink_led", "telemetryKey": "alarm_active", "whenValue": True},
            ],
            "points": [
                {"slot": "nameplate.waterOutTemp", "source": "telemetry", "key": "water_out_temp", "unit": "℃", "displayType": "number"},
                {"slot": "nameplate.power", "source": "telemetry", "key": "power_total", "unit": "kW", "displayType": "number"},
                {"slot": "nameplate.loadRate", "source": "telemetry", "key": "load_rate", "unit": "%", "displayType": "number"},
                {"slot": "nameplate.runState", "source": "telemetry", "key": "sys_run_state", "displayType": "number"},
                {"slot": "spec.ratedCoolingKw", "source": "attribute", "scope": "SERVER_SCOPE", "key": "rated_cooling_kw", "unit": "kW", "displayType": "number"},
                {"slot": "spec.ratedInputPowerKw", "source": "attribute", "scope": "SERVER_SCOPE", "key": "rated_input_power_kw", "unit": "kW", "displayType": "number"},
                {"slot": "spec.waterFlowM3h", "source": "attribute", "scope": "SERVER_SCOPE", "key": "water_flow_m3h", "unit": "m³/h", "displayType": "number"},
                {"slot": "spec.refrigerant", "source": "attribute", "scope": "SERVER_SCOPE", "key": "refrigerant", "displayType": "text"},
                {"slot": "spec.glycolPct", "source": "attribute", "scope": "SERVER_SCOPE", "key": "glycol_pct", "unit": "%", "displayType": "number"},
                {"slot": "spec.nominalWaterDpKpa", "source": "attribute", "scope": "SERVER_SCOPE", "key": "nominal_water_dp_kpa", "unit": "kPa", "displayType": "number"},
            ],
        })
        xv_node = f"XV-10{idx}"
        bindings.append({
            "id": f"bind-valve-xv10{idx}",
            "sceneEntityId": xv_node,
            "deviceId": did,
            "deviceName": f"{xv_node} 支路电动阀 ({dname})",
            "telemetryMappings": [
                {"field": "阀门开闭", "telemetryKey": "valve_open", "label": "阀门开闭", "displayType": "boolean"},
            ],
            "actionMappings": [
                {"actionId": "open", "label": "打开阀门", "clip": f"{xv_node}_open", "telemetryKey": "valve_open", "whenValue": True},
                {"actionId": "close", "label": "关闭阀门", "clip": f"{xv_node}_close", "telemetryKey": "valve_open", "whenValue": False},
            ],
        })

    pump_specs = [
        ("立式管道离心泵", "dev-inv-001", "1# 立式管道离心泵", "立式管道离心泵_swing_gauge", [("V-103", "V-103_open", "V-103_close"), ("V-106", "V-106_open", "V-106_close")], "PI-102"),
        ("立式管道离心泵_2", "dev-inv-002", "2# 立式管道离心泵", "立式管道离心泵_2_swing_gauge", [("V-101", "V-101_open", "V-101_close"), ("V-105", "V-105_open", "V-105_close")], "PI-101"),
    ]
    for pnode, pdid, pname, gclip, pvalves, pi_node in pump_specs:
        bindings.append({
            "id": f"bind-pump-{pdid}",
            "sceneEntityId": pnode,
            "deviceId": pdid,
            "deviceName": pname,
            "statusMapping": {
                "telemetryKey": "running",
                "rules": [
                    {"operator": "eq", "value": False, "state": "offline"},
                    {"operator": "eq", "value": True, "state": "normal"},
                ],
            },
            "telemetryMappings": [
                {"field": "频率", "telemetryKey": "pump_freq", "label": "运行频率", "unit": "Hz", "displayType": "number"},
                {"field": "功率", "telemetryKey": "pv_power_kw", "label": "电机功率", "unit": "kW", "displayType": "number"},
                {"field": "绕组温度", "telemetryKey": "inverter_temp_c", "label": "电机温升", "unit": "℃", "displayType": "number"},
                {"field": "运行状态", "telemetryKey": "running", "label": "运行状态", "displayType": "boolean"},
            ],
            "actionMappings": [
                {"actionId": "swing:gauge", "label": "压力表指针摆动", "clip": gclip, "telemetryKey": "running", "whenValue": True},
            ],
            "points": [
                {"slot": "pump.freq", "source": "telemetry", "key": "pump_freq", "unit": "Hz", "displayType": "number"},
                {"slot": "pump.power", "source": "telemetry", "key": "pv_power_kw", "unit": "kW", "displayType": "number"},
                {"slot": "pump.ratedFlow", "source": "attribute", "scope": "SERVER_SCOPE", "key": "rated_flow_m3h", "unit": "m³/h", "displayType": "number"},
                {"slot": "pump.ratedHead", "source": "attribute", "scope": "SERVER_SCOPE", "key": "rated_head_m", "unit": "m", "displayType": "number"},
                {"slot": "pump.ratedPower", "source": "attribute", "scope": "SERVER_SCOPE", "key": "rated_input_power_kw", "unit": "kW", "displayType": "number"},
                {"slot": "pump.ratedSpeed", "source": "attribute", "scope": "SERVER_SCOPE", "key": "rated_speed_rpm", "unit": "rpm", "displayType": "number"},
            ],
        })
        for vnode, vopen, vclose in pvalves:
            bindings.append({
                "id": f"bind-valve-{vnode}",
                "sceneEntityId": vnode,
                "deviceId": pdid,
                "deviceName": f"{vnode} 主管蝶阀 ({pname})",
                "telemetryMappings": [
                    {"field": "阀门开闭", "telemetryKey": "valve_open", "label": "阀门开闭", "displayType": "boolean"},
                ],
                "actionMappings": [
                    {"actionId": "open", "label": "打开阀门", "clip": vopen, "telemetryKey": "valve_open", "whenValue": True},
                    {"actionId": "close", "label": "关闭阀门", "clip": vclose, "telemetryKey": "valve_open", "whenValue": False},
                ],
            })
        bindings.append({
            "id": f"bind-inst-{pi_node}",
            "sceneEntityId": pi_node,
            "deviceId": pdid,
            "deviceName": f"{pi_node} 主管压力表",
            "telemetryMappings": [
                {"field": "压力投运", "telemetryKey": "running", "label": "压力投运", "displayType": "boolean"},
            ],
            "actionMappings": [
                {"actionId": "on", "label": "压力表投运", "clip": f"{pi_node}_on", "telemetryKey": "running", "whenValue": True},
                {"actionId": "off", "label": "压力表归零", "clip": f"{pi_node}_off", "telemetryKey": "running", "whenValue": False},
            ],
        })

    plc_specs = [
        ("PLC控制柜", "dev-plc-001", "1# 群控主站 PLC 控制柜", "PLC控制柜_swing_door", "PLC控制柜_blink_led"),
        ("PLC控制柜_2", "dev-plc-002", "2# 水力联锁 PLC 控制柜", "PLC控制柜_2_swing_door", "PLC控制柜_2_blink_led"),
    ]
    for cnode, cdid, cname, dclip, lclip in plc_specs:
        bindings.append({
            "id": f"bind-plc-{cdid}",
            "sceneEntityId": cnode,
            "deviceId": cdid,
            "deviceName": cname,
            "statusMapping": {
                "telemetryKey": "running",
                "rules": [
                    {"operator": "eq", "value": False, "state": "offline"},
                    {"operator": "eq", "value": True, "state": "normal"},
                ],
            },
            "telemetryMappings": [
                {"field": "在线从站", "telemetryKey": "online_slaves", "label": "在线从机数", "unit": "台", "displayType": "number"},
                {"field": "运行状态", "telemetryKey": "running", "label": "通讯运行状态", "displayType": "boolean"},
            ],
            "actionMappings": [
                {"actionId": "blink:led", "label": "指示灯闪烁", "clip": lclip, "telemetryKey": "running", "whenValue": True},
                {"actionId": "swing:door", "label": "柜门开合", "clip": dclip, "telemetryKey": "cabinet_door_open", "whenValue": True},
            ],
            "points": [
                {"slot": "plc.protocol", "source": "attribute", "scope": "SERVER_SCOPE", "key": "protocol_spec", "displayType": "text"},
            ],
        })

    return bindings


def _build_campus_scene_widgets() -> Dict[str, Any]:
    scope = {"kind": "site", "siteId": "asset-park-001", "siteName": "天骄科技园"}
    return {
        "schemaVersion": "1.0.0",
        "templateId": "tpl-sx5h-campus",
        "templateVersion": 1,
        "glassOpacity": 0.28,
        "widgets": [
            {
                "id": "campus-title",
                "type": "title",
                "x": 22,
                "y": 1.4,
                "w": 56,
                "h": 6.5,
                "title": "天骄科技园 · 园区冷热源总览",
                "subtitle": "TIANJIAO TECH PARK · HVAC HYDRONIC NETWORK",
            },
            {
                "id": "campus-summary",
                "type": "summary-card",
                "x": 2,
                "y": 10.0,
                "w": 20.2,
                "h": 16.5,
                "title": "全院冷热源设备运行态势",
                "subtitle": "PLANT STATUS",
                "scope": scope,
            },
            {
                "id": "campus-hydronic-kpi",
                "type": "metric-card",
                "x": 2,
                "y": 27.8,
                "w": 20.2,
                "h": 21.0,
                "title": "院区冷热源总功率与干管水温",
                "subtitle": "SUPPLY & RETURN",
                "scope": scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "main", "label": "热泵群总功率", "telemetryKey": "power_total", "unit": "kW", "aggregate": "sum"},
                    {"key": "left", "label": "供水均温", "telemetryKey": "water_out_temp", "unit": "℃", "aggregate": "avg"},
                    {"key": "right", "label": "回水均温", "telemetryKey": "water_in_temp", "unit": "℃", "aggregate": "avg"},
                ],
            },
            {
                "id": "campus-unit-queue",
                "type": "device-list",
                "x": 2,
                "y": 50.0,
                "w": 20.2,
                "h": 46.5,
                "title": "1#~9# 模块机出力队列",
                "subtitle": "MODULE DISPATCH",
                "scope": scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "value", "label": "出水", "telemetryKey": "water_out_temp", "unit": "℃"},
                    {"key": "opening", "label": "负荷", "telemetryKey": "load_rate", "unit": "%", "render": "bar", "barMax": 100},
                    {"key": "state", "label": "状态", "telemetryKey": "sys_run_state", "displayType": "boolean"},
                ],
            },
            {
                "id": "campus-load-gauge",
                "type": "gauge-ring",
                "x": 77.8,
                "y": 10.0,
                "w": 20.2,
                "h": 20.5,
                "title": "群控平均负荷率与能效",
                "subtitle": "LOAD & EFFICIENCY",
                "scope": scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "value", "label": "平均加载率", "telemetryKey": "load_rate", "unit": "%", "aggregate": "avg"},
                    {"key": "max", "label": "额定满载", "constant": 100, "unit": "%"},
                ],
            },
            {
                "id": "campus-energy-kpi",
                "type": "metric-card",
                "x": 77.8,
                "y": 31.8,
                "w": 20.2,
                "h": 20.0,
                "title": "院区总进线负荷与室外环境",
                "subtitle": "INLET & AMBIENT",
                "slots": [
                    {"key": "main", "label": "总进线有功功率", "telemetryKey": "active_power_kw", "unit": "kW", "deviceId": "dev-meter-001"},
                    {"key": "left", "label": "室外干球温度", "telemetryKey": "ambient_temp", "unit": "℃", "deviceId": "dev-env-001"},
                    {"key": "right", "label": "乙二醇防冻配比", "source": "attribute", "assetId": "asset-park-001", "attributeKey": "glycolConcentrationPct", "attributeScope": "SERVER_SCOPE", "unit": "%"},
                ],
            },
            {
                "id": "campus-alarms",
                "type": "alarm-ticker",
                "x": 77.8,
                "y": 53.0,
                "w": 20.2,
                "h": 43.5,
                "title": "院区冷热源活跃告警",
                "subtitle": "ACTIVE ALARMS",
            },
            {
                "id": "campus-power-trend",
                "type": "trend-chart",
                "x": 23.6,
                "y": 78.5,
                "w": 25.6,
                "h": 18.0,
                "title": "热泵群控实时总功率趋势",
                "subtitle": "POWER TREND",
                "scope": scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "series-0", "label": "9台模块机总功率", "telemetryKey": "power_total", "unit": "kW", "aggregate": "sum"},
                ],
            },
            {
                "id": "campus-power-compare",
                "type": "bar-compare",
                "x": 50.6,
                "y": 78.5,
                "w": 25.8,
                "h": 18.0,
                "title": "模块机实时电功率均衡对比",
                "subtitle": "UNIT POWER BALANCE",
                "scope": scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "load", "label": "实时功率", "telemetryKey": "power_total", "unit": "kW"},
                ],
            },
        ],
    }


def _build_chiller_unit_scene_widgets() -> Dict[str, Any]:
    scope = {"kind": "topology", "topologyId": "inst-sx5h-chiller", "topologyName": "天骄科技园 · 风冷热泵冷热机柜组"}
    site_scope = {"kind": "site", "siteId": "asset-park-001", "siteName": "天骄科技园"}
    return {
        "schemaVersion": "1.0.0",
        "templateId": "tpl-chiller-unit",
        "templateVersion": 24,
        "glassOpacity": 0.28,
        "widgets": [
            {
                "id": "chiller-title",
                "type": "title",
                "x": 22,
                "y": 1.4,
                "w": 56,
                "h": 6.5,
                "title": "风冷热泵冷热机柜组 · 实景运行与手册诊断",
                "subtitle": "30RQ(B)065-750VHS · HVAC-3D-SHOWCASE & HMI SCHEMA TWIN",
            },
            {
                "id": "chiller-hydronic-card",
                "type": "metric-card",
                "x": 2,
                "y": 10.0,
                "w": 20.2,
                "h": 20.5,
                "title": "群控总功率与板换水力包络",
                "subtitle": "SYSTEM POWER & ΔT",
                "scope": site_scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "main", "label": "9台群控总功率", "telemetryKey": "power_total", "unit": "kW", "aggregate": "sum"},
                    {"key": "left", "label": "换热温差 ΔT", "telemetryKey": "water_delta_t_c", "unit": "℃", "deviceId": "dev-chiller-001"},
                    {"key": "right", "label": "水压降(40~85)", "telemetryKey": "water_pressure_drop_kpa", "unit": "kPa", "deviceId": "dev-chiller-001"},
                ],
            },
            {
                "id": "chiller-antifreeze-card",
                "type": "metric-card",
                "x": 2,
                "y": 31.8,
                "w": 20.2,
                "h": 19.5,
                "title": "冬季防冻裕度与水泵联锁",
                "subtitle": "GLYCOL ANTIFREEZE §8.6",
                "slots": [
                    {"key": "main", "label": "板换防冻安全裕度(≥10K)", "telemetryKey": "antifreeze_margin_c", "unit": "K", "deviceId": "dev-chiller-001"},
                    {"key": "left", "label": "乙二醇浓度", "source": "attribute", "assetId": "asset-park-001", "attributeKey": "glycolConcentrationPct", "attributeScope": "SERVER_SCOPE", "unit": "%"},
                    {"key": "right", "label": "循环泵频率", "telemetryKey": "pump_freq", "unit": "Hz", "deviceId": "dev-inv-001"},
                ],
            },
            {
                "id": "chiller-module-list",
                "type": "device-list",
                "x": 2,
                "y": 52.5,
                "w": 20.2,
                "h": 44.0,
                "title": "1#~9# 模块机与水泵状态",
                "subtitle": "HMI DEVICES",
                "scope": site_scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "value", "label": "出水", "telemetryKey": "water_out_temp", "unit": "℃"},
                    {"key": "opening", "label": "开度", "telemetryKey": "load_rate", "unit": "%", "render": "bar", "barMax": 100},
                    {"key": "state", "label": "运行", "telemetryKey": "sys_run_state", "displayType": "boolean"},
                ],
            },
            {
                "id": "chiller-refrigerant-card",
                "type": "metric-card",
                "x": 77.8,
                "y": 10.0,
                "w": 20.2,
                "h": 20.0,
                "title": "R410A 涡旋压缩机冷媒回路",
                "subtitle": "SCROLL COMPRESSOR",
                "slots": [
                    {"key": "main", "label": "排气温度(≤96℃)", "telemetryKey": "discharge_temp_c", "unit": "℃", "deviceId": "dev-chiller-001"},
                    {"key": "left", "label": "高压(≤4200)", "telemetryKey": "discharge_pressure_kpa", "unit": "kPa", "deviceId": "dev-chiller-001"},
                    {"key": "right", "label": "低压吸气", "telemetryKey": "suction_pressure_kpa", "unit": "kPa", "deviceId": "dev-chiller-001"},
                ],
            },
            {
                "id": "chiller-vfd-card",
                "type": "metric-card",
                "x": 77.8,
                "y": 31.2,
                "w": 20.2,
                "h": 19.5,
                "title": "变频驱动 IPM 与电源对称度",
                "subtitle": "VFD & POWER <2%",
                "slots": [
                    {"key": "main", "label": "变频器 IPM 温升(≤98℃)", "telemetryKey": "ipm_temp_c", "unit": "℃", "deviceId": "dev-chiller-001"},
                    {"key": "left", "label": "直流母线电压", "telemetryKey": "dc_bus_voltage_v", "unit": "V", "deviceId": "dev-chiller-001"},
                    {"key": "right", "label": "三相不平衡", "telemetryKey": "voltage_unbalance_pct", "unit": "%", "deviceId": "dev-chiller-001"},
                ],
            },
            {
                "id": "chiller-modbus-ctrl",
                "type": "control-bar",
                "x": 77.8,
                "y": 51.9,
                "w": 20.2,
                "h": 13.5,
                "title": "Modbus §17 远程启停与复位",
                "subtitle": "40051 / 40057 RPC",
                "controls": [
                    {
                        "key": "hp1-power",
                        "label": "1# 主模块启停",
                        "deviceId": "dev-chiller-001",
                        "commandId": "setSystemPower",
                        "kind": "toggle",
                        "stateKey": "sys_run_state",
                        "onParams": {"running": True},
                        "offParams": {"running": False},
                        "confirmText": "确认通过 Modbus 40051 切换 1# 模块机运行状态？",
                    },
                    {
                        "key": "hp9-power",
                        "label": "9# 备用机投切",
                        "deviceId": "dev-chiller-009",
                        "commandId": "setSystemPower",
                        "kind": "toggle",
                        "stateKey": "sys_run_state",
                        "onParams": {"running": True},
                        "offParams": {"running": False},
                    },
                    {
                        "key": "hp1-reset",
                        "label": "40057 故障复位",
                        "deviceId": "dev-chiller-001",
                        "commandId": "resetAlarm",
                        "kind": "button",
                        "params": {"reset": True},
                    },
                ],
            },
            {
                "id": "chiller-alarms",
                "type": "alarm-ticker",
                "x": 77.8,
                "y": 66.6,
                "w": 20.2,
                "h": 29.9,
                "title": "手册 §18 故障代码诊断窗",
                "subtitle": "FAULT CODES",
            },
            {
                "id": "chiller-water-trend",
                "type": "trend-chart",
                "x": 23.6,
                "y": 78.5,
                "w": 25.6,
                "h": 18.0,
                "title": "板换进出水温度实时曲线",
                "subtitle": "30007 / 30008 TEMP",
                "slots": [
                    {"key": "series-0", "label": "出水温度 30008", "telemetryKey": "water_out_temp", "unit": "℃", "deviceId": "dev-chiller-001"},
                    {"key": "series-1", "label": "进水温度 30007", "telemetryKey": "water_in_temp", "unit": "℃", "deviceId": "dev-chiller-001"},
                ],
            },
            {
                "id": "chiller-load-compare",
                "type": "bar-compare",
                "x": 50.6,
                "y": 78.5,
                "w": 25.8,
                "h": 18.0,
                "title": "1#~9# 模块机加载容量 (30010)",
                "subtitle": "CAPACITY %",
                "scope": site_scope,
                "filterText": "模块机",
                "slots": [
                    {"key": "load", "label": "加载容量", "telemetryKey": "load_rate", "unit": "%"},
                ],
            },
        ],
    }


def _seed_focused_two_scenes(conn: sqlite3.Connection, ts: int) -> None:
    conn.execute("DELETE FROM customer WHERE id NOT IN ('customer-001', 'customer-002')")
    conn.execute("DELETE FROM asset WHERE customer_id IS NOT NULL AND customer_id NOT IN ('customer-001', 'customer-002')")
    conn.execute("DELETE FROM device WHERE customer_id IS NOT NULL AND customer_id NOT IN ('customer-001', 'customer-002')")
    conn.execute("DELETE FROM asset WHERE id IN ('asset-sub-001')")
    conn.execute("DELETE FROM dashboard WHERE id IN ('dash-tpl-energy-001', 'dash-tpl-hydronic-001', 'dash-tpl-compressor-diag-001', 'dash-inst-001', 'dash-inst-002')")

    conn.execute(
        "INSERT OR REPLACE INTO customer (id, tenant_id, title, additional_info) VALUES (?, ?, ?, ?)",
        (
            "customer-001",
            "tenant-001",
            "山西省第五人民医院",
            json.dumps(
                {
                    "industry": "三甲医院集中冷热源与水力输配",
                    "address": "山西省太原市迎泽区双塔西街29号",
                    "defaultTopologyId": "inst-sx5h-campus",
                },
                ensure_ascii=False,
            ),
        ),
    )

    conn.executemany(
        "INSERT OR REPLACE INTO asset_profile (id, tenant_id, name, default_rule_chain_id, description) VALUES (?, ?, ?, ?, ?)",
        [
            ("ap-park", "tenant-001", "综合能源园区", "rc-root", "医院院区级冷热源根资产"),
            ("ap-hvac", "tenant-001", "风冷热泵机房", "rc-hvac", "变频风冷热泵冷热机柜组区"),
            ("ap-ess", "tenant-001", "水力模块站", "rc-ess", "板式换热与立式管道离心泵组"),
            ("ap-pv", "tenant-001", "空调末端楼宇", "rc-pv", "门诊医技与住院病房空调末端区"),
            ("ap-dict", "tenant-001", "能源标准字典资产", "rc-root", "承载 ThingsBoard standardKeys 与工况判据"),
            ("ap-model", "tenant-001", "设备型号主数据资产", "rc-root", "承载型号级 faultCodes 与点位协议模板"),
            ("ap-grp-lib", "tenant-001", "能源分组库", "rc-root", "ThingsBoard 用能区域/空间位置/配电分项三层分组库"),
        ],
    )
    conn.executemany(
        "INSERT OR REPLACE INTO device_profile (id, tenant_id, name, type, transport_type) VALUES (?, ?, ?, ?, ?)",
        [
            ("dp-chiller", "tenant-001", "变频风冷热泵模块机", "HVAC_HEAT_PUMP", "MODBUS_RTU"),
            ("dp-inv", "tenant-001", "立式管道离心泵", "HVAC_PUMP", "MODBUS"),
            ("dp-plc", "tenant-001", "冷热站群控PLC控制柜", "PLC_CONTROLLER", "MODBUS_TCP"),
            ("dp-meter", "tenant-001", "智能总进线电表", "SMART_METER", "MODBUS_TCP"),
            ("dp-env", "tenant-001", "室外环境温湿度站", "ENV_SENSOR", "DEFAULT"),
        ],
    )

    conn.executemany(
        "INSERT OR REPLACE INTO asset (id, tenant_id, customer_id, asset_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("asset-park-001", "tenant-001", "customer-001", "ap-park", "山西省第五人民医院", "综合能源园区", "山西省第五人民医院"),
            ("asset-hvac-001", "tenant-001", "customer-001", "ap-hvac", "风冷热泵冷热机柜组", "风冷热泵机房", "风冷热泵冷热机柜组"),
            ("asset-ess-001", "tenant-001", "customer-001", "ap-ess", "板式换热与水力输配站", "水力模块站", "板式换热与水力输配站"),
            ("asset-pv-001", "tenant-001", "customer-001", "ap-pv", "门诊医技与住院空调区", "空调末端楼宇", "门诊医技与住院空调区"),
            # ThingsBoard 3-Layer Asset Grouping Libraries (PRODUCT-CHARTER §2.3: area / space / item)
            ("lib-area-001", "tenant-001", None, "ap-grp-lib", "用能区域·平台演示中心", "energy_area_library", "用能区域库"),
            ("grp-site-area-001", "tenant-001", "customer-001", "ap-grp-lib", "用能区域·山西省第五人民医院", "energy_group_site", "用能区域·五院"),
            ("asset-area-inpatient", "tenant-001", "customer-001", "ap-grp-lib", "用能区域-住院医疗区·五院", "energy_group_node", "住院医疗用能区"),
            ("asset-area-outpatient", "tenant-001", "customer-001", "ap-grp-lib", "用能区域-门诊医技区·五院", "energy_group_node", "门诊医技用能区"),
            ("asset-area-logistics", "tenant-001", "customer-001", "ap-grp-lib", "用能区域-后勤动力区·五院", "energy_group_node", "冷热源与后勤保障区"),
            ("lib-space-001", "tenant-001", None, "ap-grp-lib", "空间位置·平台演示中心", "energy_space_library", "空间位置库"),
            ("grp-site-space-001", "tenant-001", "customer-001", "ap-grp-lib", "空间位置·山西省第五人民医院", "energy_group_site", "空间位置·五院"),
            ("lib-item-001", "tenant-001", None, "ap-grp-lib", "用能分项·平台演示中心", "energy_item_library", "冷热与配电分项库"),
            ("grp-site-item-001", "tenant-001", "customer-001", "ap-grp-lib", "用能分项·山西省第五人民医院", "energy_group_site", "冷热与配电分项·五院"),
            ("asset-item-heatpump", "tenant-001", "customer-001", "ap-grp-lib", "用能分项-冷热源主机动力·五院", "energy_group_node", "冷热源主机动力分项"),
            ("asset-item-hydronic", "tenant-001", "customer-001", "ap-grp-lib", "用能分项-二次水力输配·五院", "energy_group_node", "二次水力输配分项"),
            ("asset-item-inlet", "tenant-001", "customer-001", "ap-grp-lib", "用能分项-总进线配电计量·五院", "energy_group_node", "总进线配电计量分项"),
            ("asset-dict-energy", "tenant-001", None, "ap-dict", "冷热源标准点位与工况判据字典", "energy_dictionary", "冷热源标准点位字典"),
            ("asset-model-vhs-hp", "tenant-001", None, "ap-model", "30RBRQ065-750VHS变频涡旋风冷热泵", "device_model", "30RBRQ065-750VHS变频风冷热泵"),
        ],
    )

    device_rows = [
        (f"dev-chiller-00{idx}", "tenant-001", "customer-001", "dp-chiller", f"模块机 {idx}#", "HVAC_HEAT_PUMP", f"模块机 {idx}#")
        for idx in range(1, 10)
    ] + [
        ("dev-inv-001", "tenant-001", "customer-001", "dp-inv", "1# 立式管道离心泵", "HVAC_PUMP", "1# 立式管道离心泵"),
        ("dev-inv-002", "tenant-001", "customer-001", "dp-inv", "2# 立式管道离心泵", "HVAC_PUMP", "2# 立式管道离心泵"),
        ("dev-plc-001", "tenant-001", "customer-001", "dp-plc", "1# 群控主站 PLC 控制柜", "PLC_CONTROLLER", "1# 群控主站 PLC 控制柜"),
        ("dev-plc-002", "tenant-001", "customer-001", "dp-plc", "2# 水力联锁 PLC 控制柜", "PLC_CONTROLLER", "2# 水力联锁 PLC 控制柜"),
        ("dev-meter-001", "tenant-001", "customer-001", "dp-meter", "冷热源中心总进线电表", "SMART_METER", "冷热源中心总进线电表"),
        ("dev-env-001", "tenant-001", "customer-001", "dp-env", "院区屋顶室外气象站", "ENV_SENSOR", "院区屋顶室外气象站"),
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO device (id, tenant_id, customer_id, device_profile_id, name, type, label) VALUES (?, ?, ?, ?, ?, ?, ?)",
        device_rows,
    )

    conn.execute("DELETE FROM relation")
    rel_rows = [
        ("asset-park-001", "ASSET", "asset-hvac-001", "ASSET"),
        ("asset-park-001", "ASSET", "asset-ess-001", "ASSET"),
        ("asset-park-001", "ASSET", "asset-pv-001", "ASSET"),
        ("asset-park-001", "ASSET", "dev-env-001", "DEVICE"),
        ("asset-park-001", "ASSET", "dev-meter-001", "DEVICE"),
        ("asset-ess-001", "ASSET", "dev-inv-001", "DEVICE"),
        ("asset-ess-001", "ASSET", "dev-inv-002", "DEVICE"),
        ("asset-hvac-001", "ASSET", "dev-plc-001", "DEVICE"),
        ("asset-hvac-001", "ASSET", "dev-plc-002", "DEVICE"),
    ] + [
        ("asset-hvac-001", "ASSET", f"dev-chiller-00{idx}", "DEVICE")
        for idx in range(1, 10)
    ] + [
        ("lib-area-001", "ASSET", "grp-site-area-001", "ASSET"),
        ("grp-site-area-001", "ASSET", "asset-park-001", "ASSET"),
        ("grp-site-area-001", "ASSET", "asset-area-inpatient", "ASSET"),
        ("grp-site-area-001", "ASSET", "asset-area-outpatient", "ASSET"),
        ("grp-site-area-001", "ASSET", "asset-area-logistics", "ASSET"),
        ("asset-area-inpatient", "ASSET", "dev-chiller-001", "DEVICE"),
        ("asset-area-inpatient", "ASSET", "dev-chiller-002", "DEVICE"),
        ("asset-area-inpatient", "ASSET", "dev-chiller-003", "DEVICE"),
        ("asset-area-outpatient", "ASSET", "dev-chiller-004", "DEVICE"),
        ("asset-area-outpatient", "ASSET", "dev-chiller-005", "DEVICE"),
        ("asset-area-outpatient", "ASSET", "dev-chiller-006", "DEVICE"),
        ("asset-area-logistics", "ASSET", "dev-meter-001", "DEVICE"),
        ("asset-area-logistics", "ASSET", "dev-env-001", "DEVICE"),
        ("asset-area-logistics", "ASSET", "dev-inv-001", "DEVICE"),
        ("lib-space-001", "ASSET", "grp-site-space-001", "ASSET"),
        ("grp-site-space-001", "ASSET", "asset-hvac-001", "ASSET"),
        ("grp-site-space-001", "ASSET", "asset-ess-001", "ASSET"),
        ("grp-site-space-001", "ASSET", "asset-pv-001", "ASSET"),
        ("lib-item-001", "ASSET", "grp-site-item-001", "ASSET"),
        ("grp-site-item-001", "ASSET", "asset-item-heatpump", "ASSET"),
        ("grp-site-item-001", "ASSET", "asset-item-hydronic", "ASSET"),
        ("grp-site-item-001", "ASSET", "asset-item-inlet", "ASSET"),
        ("asset-item-hydronic", "ASSET", "dev-inv-001", "DEVICE"),
        ("asset-item-hydronic", "ASSET", "dev-inv-002", "DEVICE"),
        ("asset-item-hydronic", "ASSET", "dev-plc-001", "DEVICE"),
        ("asset-item-hydronic", "ASSET", "dev-plc-002", "DEVICE"),
        ("asset-item-inlet", "ASSET", "dev-meter-001", "DEVICE"),
    ] + [
        ("asset-item-heatpump", "ASSET", f"dev-chiller-00{idx}", "DEVICE")
        for idx in range(1, 10)
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO relation (from_id, from_type, to_id, to_type, relation_type_group, relation_type, additional_info) VALUES (?, ?, ?, ?, 'COMMON', 'Contains', '{}')",
        rel_rows,
    )

    for gs_id, gk in (("grp-site-area-001", "area"), ("grp-site-space-001", "space"), ("grp-site-item-001", "item")):
        _upsert_attr(conn, "ASSET", gs_id, "SERVER_SCOPE", "siteId", "asset-park-001", ts)
        _upsert_attr(conn, "ASSET", gs_id, "SERVER_SCOPE", "groupKind", gk, ts)

    _upsert_attr(conn, "ASSET", "asset-dict-energy", "SERVER_SCOPE", "version", 17, ts)
    _upsert_attr(conn, "ASSET", "asset-dict-energy", "SERVER_SCOPE", "standardKeys", STANDARD_KEYS, ts)
    _upsert_attr(conn, "ASSET", "asset-model-vhs-hp", "SERVER_SCOPE", "faultCodes", HEAT_PUMP_FAULT_CODES, ts)
    _upsert_attr(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "address", "山西省太原市迎泽区双塔西街29号", ts)
    _upsert_attr(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "tariff", {"peak": 1.12, "flat": 0.71, "valley": 0.34, "peakHours": [[9, 12], [18, 22]], "valleyHours": [[23, 24], [0, 7]], "currency": "¥"}, ts)
    _upsert_attr(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "ratedCoolingKw", 1170.0, ts)
    _upsert_attr(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "glycolConcentrationPct", 20.0, ts)
    _upsert_attr(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "minWaterVolumeLPerKw", 3.5, ts)
    _upsert_attr(conn, "ASSET", "asset-park-001", "SERVER_SCOPE", "voltageUnbalanceLimitPct", 2.0, ts)

    for idx in range(1, 10):
        cid = f"dev-chiller-00{idx}"
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "rated_cooling_kw", 130.0, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "rated_input_power_kw", 42.0, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "air_flow_m3h", "2 × 20000", ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "water_flow_m3h", 22.0, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "fan_count", 2, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "fan_type", "双轴流", ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "refrigerant", "R410A", ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "glycol_pct", 20.0, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "nominal_water_dp_kpa", 45.0, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "modbus_slave_addr", idx, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "modelId", "asset-model-vhs-hp", ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "rpcMethods", HEAT_PUMP_RPC_METHODS, ts)
        _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "measurePoints", HEAT_PUMP_MEASURE_POINTS, ts)
        if idx == 9:
            _upsert_attr(conn, "DEVICE", cid, "SERVER_SCOPE", "initial_status", "standby", ts)

    _upsert_attr(conn, "DEVICE", "dev-meter-001", "SERVER_SCOPE", "base_building_kw", 240.0, ts)
    _upsert_attr(conn, "DEVICE", "dev-meter-001", "SERVER_SCOPE", "initial_energy_kwh", 184230.5, ts)

    for pid in ("dev-inv-001", "dev-inv-002"):
        _upsert_attr(conn, "DEVICE", pid, "SERVER_SCOPE", "rated_flow_m3h", 200.0, ts)
        _upsert_attr(conn, "DEVICE", pid, "SERVER_SCOPE", "rated_head_m", 32.0, ts)
        _upsert_attr(conn, "DEVICE", pid, "SERVER_SCOPE", "rated_input_power_kw", 22.0, ts)
        _upsert_attr(conn, "DEVICE", pid, "SERVER_SCOPE", "rated_speed_rpm", 1450, ts)
        _upsert_attr(conn, "DEVICE", pid, "SERVER_SCOPE", "rpcMethods", PUMP_FAN_RPC_METHODS, ts)

    for plcid in ("dev-plc-001", "dev-plc-002"):
        _upsert_attr(conn, "DEVICE", plcid, "SERVER_SCOPE", "protocol_spec", "Modbus RTU 9600 8N1 (1主8从)", ts)
        _upsert_attr(conn, "DEVICE", plcid, "SERVER_SCOPE", "rpcMethods", PUMP_FAN_RPC_METHODS, ts)

    tpl_campus = _build_baseline_dashboard_config(
        dashboard_id="tpl-sx5h-campus",
        name="山西省第五人民医院 · 院区冷热源可视化模板",
        kind="template",
        readonly=True,
        widgets=build_declarative_hydronic_antifreeze_widgets(),
        description="全院区建筑群与室外空调供回水管网三维可视化模板（shanxi_5th_hospital.glb），支持楼宇冷热供需监测与一键科技感转场进入冷热机柜组。",
    )
    tpl_campus["ngxTemplateMeta"] = {
        "templateVersion": "1.0.0",
        "stylePack": "campus-daynight-v1@1.0.0",
        "packId": "campus-daynight-v1",
        "packVersion": "1.0.0",
        "hasModel": True,
        "glbObjectKey": "scene-template/tenant-001/tpl-sx5h-campus/shanxi_5th_hospital.glb",
        "glbFileName": "shanxi_5th_hospital.glb",
    }

    tpl_chiller = _build_baseline_dashboard_config(
        dashboard_id="tpl-chiller-unit",
        name="风冷热泵冷热机柜组 · 可视化模板",
        kind="template",
        readonly=True,
        active_scene_id="scene-chiller-unit",
        widgets=build_declarative_compressor_diag_widgets(),
        description="内置 hvac-3d-showcase SKILL 套件（17 份模板资源包）与 hmi-scene/1 标准 Schema：支持供回水红蓝分色、管道三态（实体/透明/剖面）、6 态指示灯、单体设备隔离及 30RBRQ065-750VHS 手册工况诊断。",
    )
    tpl_chiller["ngxTemplateMeta"] = {
        "templateVersion": "1.0.24",
        "stylePack": "hvac-hud-v1@1.0.0",
        "packId": "hvac-hud-v1",
        "packVersion": "1.0.0",
        "hasModel": True,
        "glbObjectKey": "scene-template/tenant-001/tpl-chiller-unit/tianjiao.glb",
        "glbFileName": "tianjiao.glb",
        "skillSuite": "hvac-3d-showcase",
        "listPolicy": {"exclude": ["building", "pipe", "pipe-fitting", "valve", "support"]},
        "renderStandards": {
            "lighting": "neutral-white-aces-1.05",
            "background": "#0B1728",
            "pipeColors": {"supply": "#C8312C", "return": "#3E7CA6"},
            "pipeLookModes": ["solid", "glass", "cut"],
            "led6States": {"running": "#3CCF6A", "standby": "#6ACAA3", "idle": "#8A96A3", "fault": "#E05D61", "alarm": "#F28C28", "maint": "#DCB084"},
        },
    }

    inst_campus = _build_baseline_dashboard_config(
        dashboard_id="inst-sx5h-campus",
        name="山西省第五人民医院 · 院区冷热源总览",
        kind="instance",
        readonly=False,
        source_template_id="tpl-sx5h-campus",
        widgets=build_declarative_hydronic_antifreeze_widgets(),
        description="山西省第五人民医院全院区冷热源总览与室外供回水管网监控大屏。",
    )
    inst_campus["scope"] = {
        "siteId": "asset-park-001",
        "siteName": "山西省第五人民医院",
        "rootAssetId": "asset-park-001",
        "regionLabel": "山西省第五人民医院",
        "groupKind": "area",
    }
    inst_campus["ngxTopologyMeta"] = {
        "siteId": "asset-park-001",
        "siteName": "山西省第五人民医院",
        "viewType": "area",
        "groupKind": "area",
        "roots": ["asset-park-001"],
        "rootNames": ["山西省第五人民医院"],
        "packId": "campus-daynight-v1",
        "packVersion": "1.0.0",
        "stylePack": "campus-daynight-v1@1.0.0",
        "sceneInstance": True,
        "publishState": "published",
        "templateId": "tpl-sx5h-campus",
        "templateVersion": "1.0.0",
        "glb": {
            "objectKey": "topology/tenant-001/inst-sx5h-campus/shanxi_5th_hospital.glb",
            "fileName": "shanxi_5th_hospital.glb",
            "url": "/models/shanxi_5th_hospital.glb",
        },
    }

    inst_chiller = _build_baseline_dashboard_config(
        dashboard_id="inst-sx5h-chiller",
        name="山西省第五人民医院 · 风冷热泵冷热机柜组",
        kind="instance",
        readonly=False,
        source_template_id="tpl-chiller-unit",
        active_scene_id="scene-chiller-unit",
        widgets=build_declarative_compressor_diag_widgets(),
        description="山西省第五人民医院风冷热泵冷热机柜组三维孪生大屏（1#~9# 模块机、离心泵、PLC 柜、电动阀与管道水流全量绑定遥测与属性）。",
    )
    inst_chiller["scope"] = {
        "siteId": "asset-park-001",
        "siteName": "山西省第五人民医院",
        "rootAssetId": "asset-hvac-001",
        "regionLabel": "风冷热泵冷热机柜组",
        "groupKind": "space",
    }
    inst_chiller["ngxTopologyMeta"] = {
        "siteId": "asset-park-001",
        "siteName": "山西省第五人民医院",
        "viewType": "space",
        "groupKind": "space",
        "roots": ["asset-hvac-001"],
        "rootNames": ["风冷热泵冷热机柜组"],
        "packId": "hvac-hud-v1",
        "packVersion": "1.0.0",
        "stylePack": "hvac-hud-v1@1.0.0",
        "sceneInstance": True,
        "publishState": "published",
        "templateId": "tpl-chiller-unit",
        "templateVersion": "1.0.24",
        "glb": {
            "objectKey": "topology/tenant-001/inst-sx5h-chiller/tianjiao.glb",
            "fileName": "tianjiao.glb",
            "url": "/models/tianjiao.glb",
        },
    }

    conn.executemany(
        """
        INSERT OR IGNORE INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
        VALUES (?, 'tenant-001', ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        [
            ("tpl-sx5h-campus", None, tpl_campus["meta"]["name"], "template", 1, None, json.dumps(tpl_campus, ensure_ascii=False), ts),
            ("tpl-chiller-unit", None, tpl_chiller["meta"]["name"], "template", 1, None, json.dumps(tpl_chiller, ensure_ascii=False), ts),
            ("inst-sx5h-campus", "customer-001", inst_campus["meta"]["name"], "instance", 0, "tpl-sx5h-campus", json.dumps(inst_campus, ensure_ascii=False), ts),
            ("inst-sx5h-chiller", "customer-001", inst_chiller["meta"]["name"], "instance", 0, "tpl-chiller-unit", json.dumps(inst_chiller, ensure_ascii=False), ts),
        ],
    )

    # Bidirectional sceneJumps matching exact GLB node names in `shanxi_5th_hospital.glb` & `tianjiao.glb`
    _upsert_attr(
        conn,
        "ASSET",
        "inst-sx5h-campus",
        "SERVER_SCOPE",
        "sceneJumps",
        {
            "jumps": [
                {
                    "toId": "inst-sx5h-chiller",
                    "toName": "山西省第五人民医院 · 风冷热泵冷热机柜组",
                    "targets": [
                        {"objectId": "Bldg_HVAC_冷热源风冷热泵机房", "label": "山西省第五人民医院 · 风冷热泵冷热机柜组"},
                        {"objectId": "Bldg_HYD_板式换热与水力输配站", "label": "山西省第五人民医院 · 风冷热泵冷热机柜组"},
                    ],
                }
            ]
        },
        ts,
    )
    _upsert_attr(
        conn,
        "ASSET",
        "inst-sx5h-chiller",
        "SERVER_SCOPE",
        "sceneJumps",
        {
            "jumps": [
                {
                    "toId": "inst-sx5h-campus",
                    "toName": "山西省第五人民医院 · 院区冷热源总览",
                    "targets": [
                        {"objectId": "Portal_Campus_Overview", "label": "山西省第五人民医院 · 院区冷热源总览"},
                    ],
                }
            ]
        },
        ts,
    )

    # Campus GLB bindings
    _upsert_attr(
        conn,
        "ASSET",
        "inst-sx5h-campus",
        "SERVER_SCOPE",
        "sceneBindings",
        {
            "schemaVersion": "1.0.0",
            "bindings": [
                {
                    "id": "bind-campus-hvac",
                    "sceneEntityId": "Bldg_HVAC_冷热源风冷热泵机房",
                    "deviceId": "dev-chiller-001",
                    "deviceName": "风冷热泵冷热机柜组",
                    "statusMapping": {"telemetryKey": "sys_run_state", "rules": [{"operator": "eq", "value": 8, "state": "alarm"}, {"operator": "eq", "value": 5, "state": "normal"}]},
                    "telemetryMappings": [
                        {"field": "供水温度", "telemetryKey": "water_out_temp", "label": "供水温度", "unit": "℃", "displayType": "number"},
                        {"field": "回水温度", "telemetryKey": "water_in_temp", "label": "回水温度", "unit": "℃", "displayType": "number"},
                        {"field": "功率", "telemetryKey": "power_total", "label": "主模块功率", "unit": "kW", "displayType": "number"},
                    ],
                    "actionMappings": [],
                },
                {
                    "id": "bind-campus-hyd",
                    "sceneEntityId": "Bldg_HYD_板式换热与水力输配站",
                    "deviceId": "dev-inv-001",
                    "deviceName": "板式换热与水力输配站",
                    "telemetryMappings": [
                        {"field": "水泵频率", "telemetryKey": "pump_freq", "label": "循环泵频率", "unit": "Hz", "displayType": "number"},
                        {"field": "水泵功率", "telemetryKey": "pv_power_kw", "label": "循环泵功率", "unit": "kW", "displayType": "number"},
                    ],
                    "actionMappings": [],
                },
                {
                    "id": "bind-campus-inpatient",
                    "sceneEntityId": "Bldg_NW_11F住院主楼",
                    "deviceId": "dev-meter-001",
                    "deviceName": "11F住院主楼总负荷",
                    "telemetryMappings": [
                        {"field": "总有功功率", "telemetryKey": "active_power_kw", "label": "全院总负荷", "unit": "kW", "displayType": "number"},
                    ],
                    "actionMappings": [],
                },
            ],
        },
        ts,
    )

    # Chiller Cabinet Group GLB (`tianjiao.glb`) full HMI Schema Bindings (devices + actions + valves + instruments + SERVER_SCOPE attributes)
    _upsert_attr(
        conn,
        "ASSET",
        "inst-sx5h-chiller",
        "SERVER_SCOPE",
        "sceneBindings",
        {"schemaVersion": "1.0.0", "bindings": _build_chiller_glb_hmi_bindings()},
        ts,
    )

    # Rationalized SceneWidgets for both scenes
    _upsert_attr(conn, "ASSET", "inst-sx5h-campus", "SERVER_SCOPE", "sceneWidgets", _build_campus_scene_widgets(), ts)
    _upsert_attr(conn, "ASSET", "inst-sx5h-chiller", "SERVER_SCOPE", "sceneWidgets", _build_chiller_unit_scene_widgets(), ts)

    # Seed Tenant Reusable Widget Library (10 L2 Semantic Sandbox Widgets + 12 L1 Declarative Semantic Cards = 22 Widgets)
    all_lib_widgets = list(PRESET_HEAT_PUMP_WIDGET_TYPES) + list(PRESET_DECLARATIVE_L1_WIDGETS)
    for idx, w in enumerate(all_lib_widgets):
        mf = dict(w.get("manifest") or {})
        if w.get("category") and "category" not in mf:
            mf["category"] = w["category"]
        mf.setdefault("kind", "l1_declarative" if str(w["plugin_id"]).startswith("l1:") else "l2_widget")
        conn.execute(
            """
            INSERT OR REPLACE INTO tenant_widget_library
            (id, tenant_id, plugin_id, title, slot, description, manifest_json, source_code, actor, updated_time)
            VALUES (?, 'tenant-001', ?, ?, ?, ?, ?, ?, 'system-preset', ?)
            """,
            (
                f"wlib-preset-{idx + 1:02d}",
                w["plugin_id"],
                w["title"],
                w["slot"],
                w.get("description", ""),
                json.dumps(mf, ensure_ascii=False),
                w["source_code"],
                ts - idx,
            ),
        )

    from app.services.sx5h_hospital_seed import seed_tianjiao_rename_and_sx5h_hospital_scenes

    seed_tianjiao_rename_and_sx5h_hospital_scenes(
        conn=conn,
        ts=ts,
        upsert_attr_fn=_upsert_attr,
        split_typed_value_fn=split_typed_value,
        campus_widgets=build_declarative_hydronic_antifreeze_widgets(),
        chiller_widgets=build_declarative_compressor_diag_widgets(),
        standard_interfaces=STANDARD_INTERFACES,
    )


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(DDL_STATEMENTS)


def seed_db() -> None:
    ts = now_ms()
    with get_conn() as conn:
        existing_tenant = conn.execute("SELECT additional_info FROM tenant WHERE id = 'tenant-001'").fetchone()
        tenant_info = json.loads(existing_tenant["additional_info"] or "{}") if existing_tenant else {"region": "Shanxi"}
        conn.execute(
            "INSERT OR REPLACE INTO tenant (id, title, created_time, additional_info) VALUES (?, ?, ?, ?)",
            ("tenant-001", "智慧医院冷热源数字孪生租户", ts, json.dumps(tenant_info, ensure_ascii=False)),
        )
        existing_trans_cfg = conn.execute(
            "SELECT 1 FROM attribute_kv WHERE entity_type = 'TENANT' AND entity_id = 'tenant-001' AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'sceneTransitionConfig'"
        ).fetchone()
        if not existing_trans_cfg:
            default_trans_cfg = (tenant_info.get("settings") or {}).get("sceneTransitionConfig") or {
                "version": 1,
                "enabled": True,
                "durationMs": 3000,
                "triggerOnInitialEnter": True,
                "triggerOnSceneSwitch": True,
                "selectionMode": "cycle",
                "activeAnimationId": "hvac-system",
                "sceneBindings": {
                    "inst-sx5h-campus": "env-monitoring",
                    "inst-sx5h-chiller": "hvac-system",
                    "inst-sx5h-hospital": "city-cyan-rift",
                    "inst-sx5h-basement": "hvac-system",
                },
                "customAnimations": [],
            }
            _upsert_attr(conn, "TENANT", "tenant-001", "SERVER_SCOPE", "sceneTransitionConfig", default_trans_cfg, ts)
        for wx_k, wx_v in (
            ("weather_provider", "qweather"),
            ("qweather_enabled", True),
            ("qweather_api_host", "https://nk4nmwmf8g.yun.qweatherapi.com"),
            ("qweather_base_url", "https://nk4nmwmf8g.yun.qweatherapi.com"),
        ):
            has_wx_k = conn.execute(
                "SELECT 1 FROM attribute_kv WHERE entity_type = 'TENANT' AND entity_id = 'tenant-001' AND attribute_type = 'SERVER_SCOPE' AND attribute_key = ?",
                (wx_k,),
            ).fetchone()
            if not has_wx_k:
                _upsert_attr(conn, "TENANT", "tenant-001", "SERVER_SCOPE", wx_k, wx_v, ts)
        _seed_focused_two_scenes(conn, ts)

        existing_ts = conn.execute("SELECT COUNT(*) AS cnt FROM ts_kv_latest WHERE entity_id = 'dev-chiller-009'").fetchone()["cnt"]
        if existing_ts > 0:
            return

        conn.execute("DELETE FROM alarm")
        conn.executemany(
            """
            INSERT INTO alarm (id, tenant_id, customer_id, originator_id, originator_type, type, severity, status, assignee_id, start_ts, end_ts, ack_ts, clear_ts, details)
            VALUES (?, 'tenant-001', 'customer-001', ?, 'DEVICE', ?, ?, ?, NULL, ?, ?, 0, 0, ?)
            """,
            [
                (
                    "alarm-seed-rt823",
                    "dev-chiller-001",
                    "RT823",
                    "WARNING",
                    "ACTIVE_UNACK",
                    ts - 360000,
                    ts - 120000,
                    json.dumps({"message": "模块机 1# 涡旋压缩机排气温度接近预警阈值（手册 §18 代码 RT823，支持 Modbus 40057 远程复位）", "code": "RT823", "modbusResetReg": "40057"}, ensure_ascii=False),
                ),
                (
                    "alarm-seed-wp804",
                    "dev-chiller-005",
                    "WP804",
                    "MINOR",
                    "ACTIVE_ACK",
                    ts - 900000,
                    ts - 480000,
                    json.dumps({"message": "模块机 5# 板式换热器水侧压差偏高提醒（手册 §18 代码 WP804，建议巡检 20 目水过滤器）", "code": "WP804", "modbusResetReg": "40054"}, ensure_ascii=False),
                ),
            ],
        )

        latest_values: Dict[tuple[str, str], tuple[int, Any]] = {}
        for i in range(12, -1, -1):
            point_ts = ts - i * 600_000
            phase = (12 - i) / 12.0
            pv1 = round(18.5 + 2.4 * math.sin(phase * math.pi), 2)
            pv2 = round(17.4 + 2.2 * math.sin(phase * math.pi), 2)
            amb_t = round(24.2 + 1.6 * phase, 1)

            rows_to_write = [
                ("dev-inv-001", "running", True),
                ("dev-inv-001", "valve_open", True),
                ("dev-inv-001", "pv_power_kw", pv1),
                ("dev-inv-001", "pump_freq", 46.5),
                ("dev-inv-001", "inverter_temp_c", round(41.0 + pv1 * 0.1, 2)),
                ("dev-inv-001", "alarm_active", False),
                ("dev-inv-002", "running", True),
                ("dev-inv-002", "valve_open", True),
                ("dev-inv-002", "pv_power_kw", pv2),
                ("dev-inv-002", "pump_freq", 45.8),
                ("dev-inv-002", "inverter_temp_c", round(40.2 + pv2 * 0.1, 2)),
                ("dev-inv-002", "alarm_active", False),
                ("dev-plc-001", "running", True),
                ("dev-plc-001", "sys_run_state", 5),
                ("dev-plc-001", "cabinet_door_open", False),
                ("dev-plc-001", "modbus_comm_ok", True),
                ("dev-plc-001", "online_slaves", 9),
                ("dev-plc-001", "alarm_active", False),
                ("dev-plc-002", "running", True),
                ("dev-plc-002", "sys_run_state", 5),
                ("dev-plc-002", "cabinet_door_open", False),
                ("dev-plc-002", "modbus_comm_ok", True),
                ("dev-plc-002", "online_slaves", 2),
                ("dev-plc-002", "alarm_active", False),
                ("dev-env-001", "irradiance_wm2", round(640.0 + 160.0 * math.sin(phase * math.pi), 1)),
                ("dev-env-001", "ambient_temp_c", amb_t),
                ("dev-env-001", "ambient_temp", amb_t),
            ]

            total_hp_kw = 0.0
            for idx in range(1, 10):
                cid = f"dev-chiller-00{idx}"
                is_run = idx <= 8
                load_r = round(84.0 - idx * 2.3 + 3.0 * math.sin(phase * math.pi + idx * 0.4), 1) if is_run else 0.0
                cool_kw = round(130.0 * (load_r / 100.0), 1) if is_run else 0.0
                pwr_kw = round(cool_kw / 3.32, 2) if is_run else 0.0
                cop_v = round(cool_kw / pwr_kw, 2) if is_run and pwr_kw > 0 else 0.0
                out_t = round(7.0 + (idx % 3) * 0.1, 2) if is_run else 15.6
                in_t = round(out_t + (4.8 - idx * 0.08), 2) if is_run else 15.8
                dp_kpa = round(58.0 + load_r * 0.16, 1) if is_run else 0.0
                dis_t = round(76.5 + (idx % 4) * 1.4, 1) if is_run else 29.0
                dis_p = round(3080.0 + load_r * 1.8, 0) if is_run else 1460.0
                suc_p = round(915.0 + (idx % 3) * 6.0, 0) if is_run else 1440.0
                ipm_t = round(64.0 + load_r * 0.08, 1) if is_run else 28.5
                total_hp_kw += pwr_kw

                rows_to_write.extend([
                    (cid, "running", is_run),
                    (cid, "valve_open", is_run),
                    (cid, "temperature", out_t),
                    (cid, "sys_run_state", 5 if is_run else 4),
                    (cid, "unit_status", 5 if is_run else 4),
                    (cid, "sys_switch", 1 if is_run else 0),
                    (cid, "sys_mode", 0),
                    (cid, "system_mode", 0),
                    (cid, "sys_fault_level", 0),
                    (cid, "system_fault", 0),
                    (cid, "power_total", pwr_kw),
                    (cid, "system_power_kw", pwr_kw),
                    (cid, "power_kw", pwr_kw),
                    (cid, "cooling_load_kw", cool_kw),
                    (cid, "heating_load_kw", 0.0),
                    (cid, "load_rate", load_r),
                    (cid, "load_capacity_pct", load_r),
                    (cid, "pump_freq", 46.2 if is_run else 0.0),
                    (cid, "cop", cop_v),
                    (cid, "water_in_temp", in_t),
                    (cid, "water_out_temp", out_t),
                    (cid, "inlet_water_temp_c", in_t),
                    (cid, "outlet_water_temp_c", out_t),
                    (cid, "water_delta_t_c", round(abs(in_t - out_t), 2)),
                    (cid, "water_pressure_drop_kpa", dp_kpa),
                    (cid, "sys_setpoint", 7.0),
                    (cid, "cool_setpoint_c", 7.0),
                    (cid, "ambient_temp", amb_t),
                    (cid, "discharge_temp_c", dis_t),
                    (cid, "discharge_pressure_kpa", dis_p),
                    (cid, "suction_pressure_kpa", suc_p),
                    (cid, "ipm_temp_c", ipm_t),
                    (cid, "dc_bus_voltage_v", 538.0),
                    (cid, "voltage_unbalance_pct", 0.74),
                    (cid, "glycol_pct", 20.0),
                    (cid, "antifreeze_margin_c", round(out_t - (-9.0), 1)),
                    (cid, "alarm_active", False),
                    (cid, "alarm_code", "NONE"),
                ])

            load_kw = round(220.0 + total_hp_kw + pv1 + pv2 + 12.0 * math.cos(phase * math.pi), 2)
            rows_to_write.extend([
                ("dev-meter-001", "running", True),
                ("dev-meter-001", "active_power_kw", load_kw),
                ("dev-meter-001", "load_power_kw", load_kw),
                ("dev-meter-001", "power_total", load_kw),
                ("dev-meter-001", "power_factor", 0.97),
                ("dev-meter-001", "frequency_hz", 50.00),
                ("dev-meter-001", "voltage_unbalance_pct", 0.76),
                ("dev-meter-001", "realtime_demand_kw", round(load_kw * 0.98, 1)),
                ("dev-meter-001", "active_energy_kwh", round(184100.0 + (12 - i) * 18.5, 2)),
                ("dev-meter-001", "total_energy_kwh", round(184100.0 + (12 - i) * 18.5, 2)),
            ])

            for eid, k, v in rows_to_write:
                typed = split_typed_value(v)
                conn.execute(
                    "INSERT OR REPLACE INTO ts_kv (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (eid, k, point_ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                )
                latest_values[(eid, k)] = (point_ts, v)

        for (eid, k), (l_ts, v) in latest_values.items():
            typed = split_typed_value(v)
            conn.execute(
                "INSERT OR REPLACE INTO ts_kv_latest (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (eid, k, l_ts, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
            )
