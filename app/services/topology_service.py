from __future__ import annotations

import copy
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException

from app.db import extract_typed_value, get_conn, now_ms
from app.models.dashboard import DashboardConfig
from app.models.tb_models import AuthContext, UserRole
from app.services.heat_pump_dictionary import HEAT_PUMP_FAULT_CODES, STANDARD_KEYS

# =============================================================================
# 1. ThingsBoard (`guard-energy`) Aligned Telemetry Dictionary & Capabilities
#    Focused 100% on Air-Cooled Heat Pump & Cold/Hot Water Plant (Zero PQ Bloat)
# =============================================================================


def _build_telemetry_dict() -> Dict[str, Dict[str, Any]]:
    base: Dict[str, Dict[str, Any]] = {
        "running": {"label": "启停运行状态", "unit": "", "precision": 0, "category": "hvac_state"},
        "runtime_status": {"label": "六态运行状态", "unit": "", "precision": 0, "category": "hvac_state"},
        "unit_status": {"label": "系统运行状态码", "unit": "", "precision": 0, "category": "hvac_state"},
        "flow_m3h": {"label": "实时水流量", "unit": "m³/h", "precision": 1, "category": "hvac"},
        "pressure_mpa": {"label": "水泵出口压力", "unit": "MPa", "precision": 2, "category": "hvac"},
        "fan_freq_hz": {"label": "冷却塔风机频率", "unit": "Hz", "precision": 1, "category": "hvac"},
        "vessel_pressure_mpa": {"label": "系统定压压力", "unit": "MPa", "precision": 2, "category": "hvac"},
        "tank_level_pct": {"label": "水箱/药箱液位", "unit": "%", "precision": 1, "category": "hvac"},
        "water_hardness_mmol": {"label": "软化水残余硬度", "unit": "mmol/L", "precision": 3, "category": "hvac"},
        "dosing_rate_lh": {"label": "自动加药速率", "unit": "L/h", "precision": 1, "category": "hvac"},
        "header_temp_c": {"label": "分集水母管水温", "unit": "℃", "precision": 1, "category": "hvac"},
        "header_pressure_mpa": {"label": "分集水母管压力", "unit": "MPa", "precision": 2, "category": "hvac"},
        "system_mode": {"label": "制冷/制热模式", "unit": "", "precision": 0, "category": "hvac_state"},
        "system_fault": {"label": "系统故障等级", "unit": "", "precision": 0, "category": "alarm"},
        "load_power_kw": {"label": "冷热站总负荷", "unit": "kW", "precision": 1, "category": "power"},
        "reactive_power_kvar": {"label": "进线无功功率", "unit": "kvar", "precision": 1, "category": "power"},
        "apparent_power_kva": {"label": "进线视在功率", "unit": "kVA", "precision": 1, "category": "power"},
        "power_factor": {"label": "功率因数", "unit": "", "precision": 3, "category": "power"},
        "frequency_hz": {"label": "供电频率", "unit": "Hz", "precision": 2, "category": "power"},
        "ua_v": {"label": "A相电压", "unit": "V", "precision": 1, "category": "power"},
        "ub_v": {"label": "B相电压", "unit": "V", "precision": 1, "category": "power"},
        "uc_v": {"label": "C相电压", "unit": "V", "precision": 1, "category": "power"},
        "ia_a": {"label": "A相电流", "unit": "A", "precision": 1, "category": "power"},
        "ib_a": {"label": "B相电流", "unit": "A", "precision": 1, "category": "power"},
        "ic_a": {"label": "C相电流", "unit": "A", "precision": 1, "category": "power"},
        "realtime_demand_kw": {"label": "实时用电需量", "unit": "kW", "precision": 1, "category": "power"},
        "total_energy_kwh": {"label": "累计总电能", "unit": "kWh", "precision": 1, "category": "energy"},
        "load_capacity_pct": {"label": "压缩机加载容量比", "unit": "%", "precision": 1, "category": "hvac"},
        "power_kw": {"label": "设备输入功率", "unit": "kW", "precision": 1, "category": "hvac"},
        "cool_setpoint_c": {"label": "出水目标设定值", "unit": "°C", "precision": 1, "category": "hvac"},
        "compressor_state": {"label": "压缩机运行状态", "unit": "", "precision": 0, "category": "refrigerant"},
        "irradiance_wm2": {"label": "太阳辐照度", "unit": "W/m²", "precision": 0, "category": "env"},
    }
    for item in STANDARD_KEYS:
        base[item["code"]] = {
            "label": item["name"],
            "unit": item.get("unit", ""),
            "precision": item.get("precision", 1),
            "category": item.get("category", "hvac"),
            "modbusReg": item.get("modbusReg", ""),
        }
    return base


TELEMETRY_DICTIONARY: Dict[str, Dict[str, Any]] = _build_telemetry_dict()


def _build_fault_catalog_map(fault_list: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for entry in fault_list:
        codes = entry.get("codes") or ([entry["code"]] if entry.get("code") else [])
        for c in codes:
            code_str = str(c).strip().upper()
            if not code_str:
                continue
            out[code_str] = {
                "code": code_str,
                "codes": codes,
                "targetRole": "heat_pump_units",
                "category": entry.get("category", "设备保护"),
                "severity": entry.get("severity", "MAJOR"),
                "title": entry.get("desc", code_str),
                "desc": entry.get("desc", code_str),
                "cause": entry.get("analysis", ""),
                "analysis": entry.get("analysis", ""),
                "solution": entry.get("solution", ""),
                "docRef": entry.get("docRef", "风冷热泵运行维护手册 §18"),
                "modbusResetReg": entry.get("modbusResetReg", "40057"),
            }
    return out


MANUAL_ALARM_CATALOG: Dict[str, Dict[str, Any]] = _build_fault_catalog_map(HEAT_PUMP_FAULT_CODES)


DEVICE_CAPABILITIES_BY_TYPE: Dict[str, Dict[str, Any]] = {
    "HVAC_HEAT_PUMP": {
        "controllable": True,
        "capabilities": ["start_stop", "mode_switch", "setpoint_adjust", "fault_reset"],
        "setpoint": {"key": "cool_setpoint_c", "step": 0.5, "coolRange": [5.0, 25.0], "heatRange": [15.0, 55.0]},
        "primaryKeys": [
            "cooling_load_kw",
            "heating_load_kw",
            "system_power_kw",
            "cop",
            "inlet_water_temp_c",
            "outlet_water_temp_c",
            "water_delta_t_c",
            "water_pressure_drop_kpa",
            "cool_setpoint_c",
            "discharge_temp_c",
            "discharge_pressure_kpa",
            "suction_pressure_kpa",
            "ipm_temp_c",
            "dc_bus_voltage_v",
            "antifreeze_margin_c",
            "alarm_code",
        ],
    },
    "POWER_QUALITY_ANALYZER": {
        "controllable": True,
        "capabilities": ["start_stop"],
        "primaryKeys": [
            "active_power_kw",
            "power_factor",
            "frequency_hz",
            "ua_v",
            "ub_v",
            "uc_v",
            "voltage_unbalance_pct",
            "realtime_demand_kw",
            "active_energy_kwh",
        ],
    },
    "SMART_METER": {
        "controllable": True,
        "capabilities": ["start_stop"],
        "primaryKeys": [
            "active_power_kw",
            "power_factor",
            "frequency_hz",
            "voltage_unbalance_pct",
            "realtime_demand_kw",
            "active_energy_kwh",
        ],
    },
    "HVAC_PUMP": {
        "controllable": True,
        "capabilities": ["start_stop"],
        "primaryKeys": ["pv_power_kw", "pump_freq", "inverter_temp_c"],
    },
    "PLC_CONTROLLER": {
        "controllable": True,
        "capabilities": ["start_stop"],
        "primaryKeys": ["online_slaves", "sys_run_state"],
    },
    "HVAC_FAN": {
        "controllable": True,
        "capabilities": ["start_stop"],
        "primaryKeys": ["ess_soc_pct", "ess_power_kw"],
    },
    "ENV_SENSOR": {
        "controllable": False,
        "capabilities": [],
        "primaryKeys": ["ambient_temp_c", "irradiance_wm2"],
    },
}

DEFAULT_KEYS_BY_TYPE: Dict[str, List[str]] = {
    "HVAC_HEAT_PUMP": [
        "sys_run_state",
        "sys_switch",
        "sys_mode",
        "sys_fault_level",
        "power_total",
        "sys_setpoint",
        "water_in_temp",
        "water_out_temp",
        "ambient_temp",
        "load_rate",
        "pump_freq",
        "compressor_state",
        "running",
        "unit_status",
        "system_mode",
        "system_fault",
        "cooling_load_kw",
        "heating_load_kw",
        "load_capacity_pct",
        "system_power_kw",
        "power_kw",
        "cop",
        "inlet_water_temp_c",
        "outlet_water_temp_c",
        "water_delta_t_c",
        "water_pressure_drop_kpa",
        "cool_setpoint_c",
        "discharge_temp_c",
        "suction_pressure_kpa",
        "discharge_pressure_kpa",
        "ipm_temp_c",
        "dc_bus_voltage_v",
        "glycol_pct",
        "antifreeze_margin_c",
        "alarm_active",
        "alarm_code",
    ],
    "POWER_QUALITY_ANALYZER": [
        "running",
        "active_power_kw",
        "load_power_kw",
        "power_total",
        "reactive_power_kvar",
        "apparent_power_kva",
        "power_factor",
        "frequency_hz",
        "ua_v",
        "ub_v",
        "uc_v",
        "ia_a",
        "ib_a",
        "ic_a",
        "voltage_unbalance_pct",
        "realtime_demand_kw",
        "active_energy_kwh",
        "total_energy_kwh",
        "alarm_active",
    ],
    "SMART_METER": [
        "running",
        "active_power_kw",
        "load_power_kw",
        "power_total",
        "reactive_power_kvar",
        "apparent_power_kva",
        "power_factor",
        "frequency_hz",
        "voltage_unbalance_pct",
        "realtime_demand_kw",
        "active_energy_kwh",
        "total_energy_kwh",
        "alarm_active",
    ],
    "HVAC_PUMP": ["running", "runtime_status", "sys_run_state", "pv_power_kw", "power_total", "pump_freq", "flow_m3h", "pressure_mpa", "inverter_temp_c", "alarm_active"],
    "PLC_CONTROLLER": ["running", "runtime_status", "online_slaves", "sys_run_state", "vessel_pressure_mpa", "tank_level_pct", "water_hardness_mmol", "dosing_rate_lh", "header_temp_c", "header_pressure_mpa", "alarm_active"],
    "HVAC_FAN": ["running", "runtime_status", "sys_run_state", "ess_soc_pct", "ess_power_kw", "power_total", "fan_freq_hz", "water_in_temp", "water_out_temp", "alarm_active"],
    "ENV_SENSOR": ["irradiance_wm2", "ambient_temp_c", "ambient_temp"],
}

INTERNAL_SYSTEM_ASSET_TYPES = {
    "device_model",
    "energy_dictionary",
    "scene_template",
    "topology",
    "energy_area_library",
    "energy_space_library",
    "energy_item_library",
    "energy_group_site",
    "energy_group_node",
}


def display_name_of(label: Optional[str], name: Optional[str], fallback_id: str = "") -> str:
    """
    Naming Iron Law (PRODUCT-CHARTER §2.2):
    Technical `name` belongs to platform uniqueness; `label` belongs to human display.
    """
    lbl = (label or "").strip()
    nm = (name or "").strip()
    clean_nm = nm.split("·")[0].strip() if "·" in nm else nm
    if lbl and len(lbl) <= 18 and "kW(" not in lbl and "点/周波" not in lbl:
        return lbl
    if clean_nm:
        return clean_nm
    return lbl or fallback_id


# =============================================================================
# 2. ThingsBoard (`guard-energy`) Core Dictionary & Fault Code Readers
#    Reads directly from `attribute_kv` (`SERVER_SCOPE`) on TB `ASSET` entities!
# =============================================================================


def load_tb_core_dictionaries(conn: sqlite3.Connection, tenant_id: str = "tenant-001") -> Dict[str, Any]:
    """
    Aligns with ThingsBoard `GET /api/energy/core-dictionaries` (`twin-unit-maindata-plan.md` §4.6):
    Reads `standardKeys` + `version` from `ASSET(type='energy_dictionary')` `SERVER_SCOPE` attributes.
    """
    dict_asset = conn.execute(
        "SELECT id FROM asset WHERE tenant_id = ? AND type = 'energy_dictionary' LIMIT 1",
        (tenant_id,),
    ).fetchone()
    std_keys = STANDARD_KEYS
    version = 15
    if dict_asset:
        rows = conn.execute(
            """
            SELECT attribute_key, str_v, long_v, dbl_v, bool_v, json_v
            FROM attribute_kv
            WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'
            """,
            (dict_asset["id"],),
        ).fetchall()
        for r in rows:
            val = extract_typed_value(r)
            if r["attribute_key"] == "standardKeys" and isinstance(val, list) and val:
                std_keys = val
            elif r["attribute_key"] == "version" and isinstance(val, int):
                version = val
    return {
        "version": version,
        "standardKeys": std_keys,
        "telemetryDict": TELEMETRY_DICTIONARY,
    }


def query_tb_fault_codes(
    conn: sqlite3.Connection,
    tenant_id: str = "tenant-001",
    code: Optional[str] = None,
    device_id: Optional[str] = None,
    category: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Aligns with ThingsBoard `GET /api/energy/fault-codes` (`twin-unit-maindata-plan.md` §33):
    Resolves `modelId` from `DEVICE` `SERVER_SCOPE` attribute -> reads `faultCodes` from `ASSET(type='device_model')`.
    """
    model_asset_ids: List[str] = []
    if device_id:
        m_row = conn.execute(
            """
            SELECT str_v, long_v, dbl_v, bool_v, json_v FROM attribute_kv
            WHERE entity_type = 'DEVICE' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'modelId'
            """,
            (device_id,),
        ).fetchone()
        if m_row:
            mid = extract_typed_value(m_row)
            if isinstance(mid, str) and mid:
                model_asset_ids.append(mid)

    if not model_asset_ids:
        m_assets = conn.execute(
            "SELECT id FROM asset WHERE tenant_id = ? AND type = 'device_model' ORDER BY id ASC",
            (tenant_id,),
        ).fetchall()
        model_asset_ids = [r["id"] for r in m_assets]

    merged: List[Dict[str, Any]] = []
    for mid in model_asset_ids:
        f_row = conn.execute(
            """
            SELECT str_v, long_v, dbl_v, bool_v, json_v FROM attribute_kv
            WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'faultCodes'
            """,
            (mid,),
        ).fetchone()
        if f_row:
            val = extract_typed_value(f_row)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, dict):
                        merged.append({**item, "modelAssetId": mid})

    if not merged:
        merged = [dict(x, modelAssetId="asset-model-vhs-hp") for x in HEAT_PUMP_FAULT_CODES]

    q_code = (code or "").strip().upper()
    q_cat = (category or "").strip()
    filtered: List[Dict[str, Any]] = []
    for item in merged:
        codes_upper = [str(c).strip().upper() for c in (item.get("codes") or [item.get("code", "")]) if c]
        if q_code and q_code not in codes_upper and not any(q_code in c for c in codes_upper):
            continue
        if q_cat and q_cat not in str(item.get("category", "")):
            continue
        filtered.append(item)

    return {
        "total": len(filtered),
        "deviceId": device_id,
        "code": q_code or None,
        "items": filtered,
    }


def _custom_models_sidecar_path() -> Path:
    from app.db import get_db_path
    d = get_db_path().parent / "object_store"
    d.mkdir(parents=True, exist_ok=True)
    return d / "custom_models.json"


def load_custom_scene_models() -> List[Dict[str, Any]]:
    fp = _custom_models_sidecar_path()
    if not fp.is_file():
        return []
    try:
        items = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            return []
        return [
            it
            for it in items
            if isinstance(it, dict)
            and it.get("id")
            and it.get("modelType") in {"glb", "splat"}
            and (it.get("modelUrl") or it.get("splatUrl"))
        ]
    except Exception:
        return []


def register_custom_scene_model(entry: Dict[str, Any]) -> Dict[str, Any]:
    fp = _custom_models_sidecar_path()
    items = [it for it in load_custom_scene_models() if it.get("id") != entry.get("id")]
    items.append(entry)
    fp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return entry


def remove_custom_scene_model(scene_id: str) -> Optional[Dict[str, Any]]:
    fp = _custom_models_sidecar_path()
    items = load_custom_scene_models()
    removed = next((it for it in items if it.get("id") == scene_id), None)
    if not removed:
        return None
    kept = [it for it in items if it.get("id") != scene_id]
    fp.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
    return removed


def get_scene_catalog() -> List[Dict[str, Any]]:
    """Return the built-in pure GLB scenes (Tianjiao Tech Park + Shanxi 5th Hospital Campus & Basement) plus uploaded models."""
    builtin = [
        {
            "id": "scene-sx5h-campus",
            "name": "天骄科技园 · 园区冷热源总览 (shanxi_5th_hospital.glb)",
            "fileName": "shanxi_5th_hospital.glb",
            "builtin": True,
            "modelType": "glb",
            "splatUrl": "",
            "modelUrl": "/models/shanxi_5th_hospital.glb",
            "camera": {"position": [0.0, 28.0, 52.0], "target": [0.0, 1.0, 0.0], "fov": 45.0},
        },
        {
            "id": "scene-chiller-unit",
            "name": "天骄科技园 · 风冷热泵冷热机柜组 (tianjiao.glb)",
            "fileName": "tianjiao.glb",
            "builtin": True,
            "modelType": "glb",
            "splatUrl": "",
            "modelUrl": "/models/tianjiao.glb",
            "camera": {"position": [0.0, 12.0, 24.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
        },
        {
            "id": "scene-sx5h-real-campus",
            "name": "山西省第五人民医院 · 全院区实景导航模型 (sx5h_real_campus.glb)",
            "fileName": "sx5h_real_campus.glb",
            "builtin": True,
            "modelType": "glb",
            "splatUrl": "",
            "modelUrl": "/models/sx5h_real_campus.glb",
            "camera": {"position": [0.0, 26.0, 48.0], "target": [0.0, 1.5, 0.0], "fov": 45.0},
        },
        {
            "id": "scene-sx5h-basement",
            "name": "山西省第五人民医院 · 10号楼地下冷热源机房 (sx5h_basement_plant.glb)",
            "fileName": "sx5h_basement_plant.glb",
            "builtin": True,
            "modelType": "glb",
            "splatUrl": "",
            "modelUrl": "/models/sx5h_basement_plant.glb",
            "camera": {"position": [2.2, 16.0, 28.0], "target": [2.2, 2.0, 0.0], "fov": 45.0},
        },
    ]
    return builtin + load_custom_scene_models()


def _load_entity_attrs(conn: sqlite3.Connection) -> Dict[Tuple[str, str], Dict[str, Any]]:
    attrs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM attribute_kv").fetchall():
        attrs.setdefault((r["entity_type"], r["entity_id"]), {})[r["attribute_key"]] = extract_typed_value(r)
    return attrs


def _collect_subtree_ids(
    root_asset_id: str,
    children_map: Dict[str, List[Tuple[str, str]]],
) -> Tuple[Set[str], List[str]]:
    visited_assets: Set[str] = set()
    ordered_devices: List[str] = []
    seen_devs: Set[str] = set()

    def walk(aid: str) -> None:
        if aid in visited_assets:
            return
        visited_assets.add(aid)
        for ctype, cid in children_map.get(aid, []):
            if ctype == "ASSET":
                walk(cid)
            elif ctype == "DEVICE" and cid not in seen_devs:
                seen_devs.add(cid)
                ordered_devices.append(cid)

    walk(root_asset_id)
    return visited_assets, ordered_devices


def get_customer_sites_with_regions(conn: sqlite3.Connection, tenant_id: str, customer_id: str) -> List[Dict[str, Any]]:
    """
    Build dynamic Site -> Sub-Region tree for a customer directly from `asset` + `relation`.
    Filters out internal platform dictionary/model/topology assets.
    """
    assets = conn.execute(
        "SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
        (tenant_id, customer_id),
    ).fetchall()
    assets = [r for r in assets if r["type"] not in INTERNAL_SYSTEM_ASSET_TYPES]
    if not assets:
        return []
    asset_map = {r["id"]: dict(r) for r in assets}
    rels = conn.execute("SELECT from_id, from_type, to_id, to_type FROM relation WHERE relation_type = 'Contains'").fetchall()
    attrs = _load_entity_attrs(conn)

    children_map: Dict[str, List[Tuple[str, str]]] = {}
    child_asset_ids: Set[str] = set()
    for rel in rels:
        if rel["from_type"] == "ASSET" and rel["from_id"] in asset_map:
            children_map.setdefault(rel["from_id"], []).append((rel["to_type"], rel["to_id"]))
            if rel["to_type"] == "ASSET" and rel["to_id"] in asset_map:
                child_asset_ids.add(rel["to_id"])

    root_ids = [aid for aid in asset_map if aid not in child_asset_ids] or list(asset_map.keys())
    sites: List[Dict[str, Any]] = []
    for sid in root_ids:
        s_row = asset_map[sid]
        s_disp = display_name_of(s_row.get("label"), s_row.get("name"), sid)
        _, all_devs = _collect_subtree_ids(sid, children_map)
        s_attrs = attrs.get(("ASSET", sid), {})
        regions: List[Dict[str, Any]] = [
            {
                "id": sid,
                "name": f"全区总览（{len(all_devs)} 台设备）",
                "regionLabel": "全区总览",
                "isFullSite": True,
                "deviceCount": len(all_devs),
                "defaultSceneId": "scene-sx5h-campus",
            }
        ]
        for ctype, cid in children_map.get(sid, []):
            if ctype == "ASSET" and cid in asset_map:
                c_row = asset_map[cid]
                c_disp = display_name_of(c_row.get("label"), c_row.get("name"), cid)
                _, r_devs = _collect_subtree_ids(cid, children_map)
                default_sc = "scene-chiller-unit" if ("hvac" in cid or "热泵" in c_disp or "机柜" in c_disp) else "scene-sx5h-campus"
                regions.append({
                    "id": cid,
                    "name": f"{c_disp}（{len(r_devs)} 台设备）",
                    "regionLabel": c_disp,
                    "isFullSite": False,
                    "deviceCount": len(r_devs),
                    "defaultSceneId": default_sc,
                })
        sites.append({
            "id": sid,
            "name": s_disp,
            "rawName": s_row["name"],
            "type": s_row["type"],
            "label": s_row["label"],
            "deviceCount": len(all_devs),
            "defaultSceneId": "scene-sx5h-campus",
            "regions": regions,
        })
    return sites


def auto_bind_instance_to_topology(
    conn: sqlite3.Connection,
    cfg: Dict[str, Any],
    tenant_id: str,
    customer_id: str,
    site_id: Optional[str] = None,
    root_asset_id: Optional[str] = None,
    region_label: Optional[str] = None,
    active_scene_id: Optional[str] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    L1 Auto-Bind Engine:
    Matches template semantic `interfaces` to real customer devices inside `root_asset_id`.
    """
    out = copy.deepcopy(cfg)
    sites = get_customer_sites_with_regions(conn, tenant_id, customer_id)
    chosen_site = next((s for s in sites if s["id"] == site_id), sites[0] if sites else None)

    resolved_site_id = chosen_site["id"] if chosen_site else (site_id or "")
    resolved_site_name = chosen_site["name"] if chosen_site else (site_id or "默认场站")
    resolved_root_id = root_asset_id or resolved_site_id

    all_cust_asset_rows = conn.execute(
        "SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
        (tenant_id, customer_id),
    ).fetchall()
    all_cust_asset_map = {r["id"]: dict(r) for r in all_cust_asset_rows}

    chosen_region = None
    if chosen_site:
        chosen_region = next((r for r in chosen_site["regions"] if r["id"] == resolved_root_id), None)
        if chosen_region is None and resolved_root_id not in all_cust_asset_map:
            chosen_region = chosen_site["regions"][0]
            resolved_root_id = chosen_region["id"]

    direct_root_asset = all_cust_asset_map.get(resolved_root_id)
    resolved_region_label = region_label or (
        chosen_region["regionLabel"]
        if chosen_region
        else (display_name_of(direct_root_asset.get("label"), direct_root_asset.get("name"), resolved_root_id) if direct_root_asset else "全区总览")
    )

    prev_scope = cfg.get("scope") or {}
    out["scope"] = {
        **prev_scope,
        "siteId": resolved_site_id or None,
        "siteName": resolved_site_name or None,
        "rootAssetId": resolved_root_id or None,
        "regionLabel": resolved_region_label,
    }

    dev_rows = conn.execute(
        "SELECT * FROM device WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
        (tenant_id, customer_id),
    ).fetchall()
    dev_map = {r["id"]: dict(r) for r in dev_rows}

    # Allow both physical sub-assets AND 3-layer group leaf nodes (`energy_group_node`) to collect Contains devices!
    asset_map = {
        aid: row
        for aid, row in all_cust_asset_map.items()
        if row["type"] not in {"device_model", "energy_dictionary", "scene_template", "topology"}
    }

    rels = conn.execute("SELECT from_id, from_type, to_id, to_type FROM relation WHERE relation_type = 'Contains'").fetchall()
    children_map: Dict[str, List[Tuple[str, str]]] = {}
    for rel in rels:
        if rel["from_type"] == "ASSET":
            children_map.setdefault(rel["from_id"], []).append((rel["to_type"], rel["to_id"]))

    attrs = _load_entity_attrs(conn)

    if resolved_root_id and resolved_root_id in asset_map:
        _, scoped_dev_ids = _collect_subtree_ids(resolved_root_id, children_map)
        scoped_devices = [dev_map[did] for did in scoped_dev_ids if did in dev_map]
    else:
        scoped_devices = list(dev_map.values())

    interfaces = out.get("interfaces") or [
        {"role": "heat_pump_units", "name": "风冷热泵主机群", "deviceTypes": ["HVAC_HEAT_PUMP"], "multi": True, "required": False, "blocksCard": False},
        {"role": "circulation_pumps", "name": "循环水泵组", "deviceTypes": ["HVAC_PUMP"], "multi": True, "required": False, "blocksCard": False},
        {"role": "terminal_fans", "name": "末端风机组", "deviceTypes": ["HVAC_FAN"], "multi": True, "required": False, "blocksCard": False},
        {"role": "inlet_meter", "name": "冷热站进线电表", "deviceTypes": ["POWER_QUALITY_ANALYZER", "SMART_METER"], "multi": False, "required": False, "blocksCard": False},
        {"role": "env_sensor", "name": "室外环境气象站", "deviceTypes": ["ENV_SENSOR"], "multi": False, "required": False, "blocksCard": False},
    ]
    out["interfaces"] = interfaces

    role_bindings: Dict[str, List[str]] = {}
    real_bindings: List[Dict[str, Any]] = []
    bound_dev_set: Set[str] = set()
    gaps: List[Dict[str, Any]] = []

    for iface in interfaces:
        role = iface["role"]
        dtypes = set(iface.get("deviceTypes") or [])
        matched = [d for d in scoped_devices if d["type"] in dtypes]
        if not iface.get("multi", True) and matched:
            matched = matched[:1]
        role_bindings[role] = [d["id"] for d in matched]
        if not matched:
            gaps.append({
                "role": role,
                "name": iface.get("name", role),
                "blocksCard": bool(iface.get("blocksCard", False)),
                "message": f"当前所选区域「{resolved_region_label}」未发现 {iface.get('name', role)} 类型设备",
            })
        for d in matched:
            if d["id"] not in bound_dev_set:
                bound_dev_set.add(d["id"])
                real_bindings.append({
                    "id": f"ds-{d['id']}",
                    "entityType": "DEVICE",
                    "entityId": d["id"],
                    "keys": DEFAULT_KEYS_BY_TYPE.get(d["type"], ["running", "alarm_active"]),
                    "alias": display_name_of(d.get("label"), d.get("name"), d["id"]),
                    "role": role,
                })

    for d in scoped_devices:
        if d["id"] not in bound_dev_set:
            bound_dev_set.add(d["id"])
            real_bindings.append({
                "id": f"ds-{d['id']}",
                "entityType": "DEVICE",
                "entityId": d["id"],
                "keys": DEFAULT_KEYS_BY_TYPE.get(d["type"], ["running", "alarm_active"]),
                "alias": display_name_of(d.get("label"), d.get("name"), d["id"]),
                "role": "auxiliary",
            })

    out.setdefault("dataSources", {})
    out["dataSources"]["roleBindings"] = role_bindings
    out["dataSources"]["realBindings"] = real_bindings

    catalog = get_scene_catalog()
    default_scene = (
        active_scene_id
        or (chosen_region.get("defaultSceneId") if chosen_region else None)
        or out.get("runtime", {}).get("activeSceneId")
        or catalog[0]["id"]
    )
    scene_ids_in_cat = {c["id"] for c in catalog}
    if default_scene not in scene_ids_in_cat:
        default_scene = catalog[0]["id"]

    # Pure GLB scenes use direct 3D building/equipment mesh hover highlight & click (zero floating 3D pins)
    proxies: List[Dict[str, Any]] = []

    overlays: List[Dict[str, Any]] = []
    if role_bindings.get("inlet_meter"):
        mid = role_bindings["inlet_meter"][0]
        overlays.append({
            "id": f"ov-{mid}-pwr",
            "entityId": mid,
            "role": "inlet_meter",
            "telemetryKey": "active_power_kw",
            "label": "冷热站进线功率",
            "unit": "kW",
            "anchor": [-4.0, 3.5, 0.0],
        })
    for idx, cid in enumerate(role_bindings.get("heat_pump_units", [])[:4]):
        d_obj = dev_map.get(cid, {})
        overlays.append({
            "id": f"ov-{cid}-out",
            "entityId": cid,
            "role": "heat_pump_units",
            "telemetryKey": "outlet_water_temp_c",
            "label": f"{display_name_of(d_obj.get('label'), d_obj.get('name'), cid)}出水",
            "unit": "°C",
            "anchor": [idx * 3.0, 3.5, 0.0],
        })

    chosen_cat = next((c for c in catalog if c["id"] == default_scene), catalog[0])
    chosen_mtype = "splat" if chosen_cat.get("modelType") == "splat" else "glb"
    chosen_murl = str(chosen_cat.get("modelUrl") or chosen_cat.get("splatUrl") or "")
    rebuilt_scenes: List[Dict[str, Any]] = [
        {
            "id": chosen_cat["id"],
            "assetId": resolved_root_id or resolved_site_id or "asset-root",
            "name": chosen_cat["name"],
            "modelType": chosen_mtype,
            "splatUrl": str(chosen_cat.get("splatUrl") or chosen_murl) if chosen_mtype == "splat" else "",
            "modelUrl": chosen_murl,
            "camera": chosen_cat["camera"],
            "spatialProxies": copy.deepcopy(proxies),
            "hitVolumes": copy.deepcopy(chosen_cat.get("hitVolumes") or []),
            "overlays": copy.deepcopy(overlays),
        }
    ]

    out["scene3d"] = {
        "activeSceneId": chosen_cat["id"],
        "lruMaxScenes": 2,
        "scenes": rebuilt_scenes,
    }
    default_scene = chosen_cat["id"]
    out.setdefault("runtime", {})
    out["runtime"]["activeSceneId"] = default_scene

    report = {
        "siteId": resolved_site_id,
        "siteName": resolved_site_name,
        "rootAssetId": resolved_root_id,
        "regionLabel": resolved_region_label,
        "boundDeviceCount": len(scoped_devices),
        "roleSummary": {k: len(v) for k, v in role_bindings.items()},
        "gaps": gaps,
    }
    return out, report


def build_dashboard_runtime_context(dashboard_id: str, auth: AuthContext) -> Dict[str, Any]:
    """
    Assemble complete zero-hardcoding runtime metadata aligned with ThingsBoard (`guard-energy`):
    - `scope`: resolved site & region
    - `siteAttrs`: tariff, rated capacities, Heat Pump manual operating envelope from `SERVER_SCOPE` `attribute_kv`
    - `roles` & `devices`: semantic role -> device descriptor list (with TB `rpcMethods`, `measurePoints`, `modelId`)
    - `standardKeys`: ThingsBoard `core-dictionaries` standard keys with mode-aware `diagnosis`
    - `faultCodes` / `alarmCatalog`: ThingsBoard model-level `faultCodes` (`ASSET(type='device_model')`)
    """
    from app.services.sx5h_hospital_seed import ensure_sx5h_seed_up_to_date

    with get_conn() as conn:
        ensure_sx5h_seed_up_to_date(conn)
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and (row["kind"] != "instance" or row["customer_id"] != auth.customer_id):
            raise HTTPException(status_code=403, detail="Forbidden")

        cfg = json.loads(row["configuration"])
        attrs = _load_entity_attrs(conn)
        core_dict = load_tb_core_dictionaries(conn, auth.tenant_id)
        fault_res = query_tb_fault_codes(conn, auth.tenant_id)
        fault_catalog_map = _build_fault_catalog_map(fault_res["items"])

        customer_id = row["customer_id"]
        if customer_id:
            dev_rows = conn.execute(
                "SELECT * FROM device WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
                (auth.tenant_id, customer_id),
            ).fetchall()
        else:
            dev_rows = conn.execute(
                "SELECT * FROM device WHERE tenant_id = ? ORDER BY id ASC",
                (auth.tenant_id,),
            ).fetchall()
        dev_map = {r["id"]: dict(r) for r in dev_rows}

        scope = cfg.get("scope") or {}
        site_id = scope.get("siteId")
        root_asset_id = scope.get("rootAssetId") or site_id

        # Air-Cooled Heat Pump Manual Operating Envelope + Site Tariff (`SERVER_SCOPE`)
        site_attrs: Dict[str, Any] = {
            "tariff": {
                "peak": 1.15,
                "flat": 0.72,
                "valley": 0.35,
                "peakHours": [[9, 12], [18, 22]],
                "valleyHours": [[23, 24], [0, 7]],
                "currency": "¥",
            },
            "carbonFactorKgPerKwh": 0.5703,
            "voltageUnbalanceLimitPct": 2.0,
            "currentUnbalanceLimitPct": 10.0,
            "baselineCop": 2.85,
            "waterDeltaTMinC": 2.8,
            "waterDeltaTRangeC": [3.0, 7.0],
            "waterDeltaTMaxC": 8.0,
            "platePressureDropRangeKpa": [40.0, 85.0],
            "platePressureDropMaxKpa": 100.0,
            "highPressureSwitchKpa": 4200.0,
            "ipmTempLimitC": 98.0,
            "dischargeTempLimitC": 96.0,
            "antifreezeMarginMinK": 5.0,
        }
        if site_id and ("ASSET", site_id) in attrs:
            site_attrs.update(attrs[("ASSET", site_id)])
        if root_asset_id and root_asset_id != site_id and ("ASSET", root_asset_id) in attrs:
            site_attrs.update(attrs[("ASSET", root_asset_id)])

        role_bindings: Dict[str, List[str]] = dict(cfg.get("dataSources", {}).get("roleBindings") or {})
        bound_ids = [b["entityId"] for b in cfg.get("dataSources", {}).get("realBindings") or [] if b.get("entityId")]

        if not role_bindings and bound_ids:
            for bid in bound_ids:
                d = dev_map.get(bid)
                if not d:
                    continue
                if d["type"] in ("POWER_QUALITY_ANALYZER", "SMART_METER"):
                    role_bindings.setdefault("inlet_meter", []).append(bid)
                elif d["type"] == "HVAC_HEAT_PUMP":
                    role_bindings.setdefault("heat_pump_units", []).append(bid)
                elif d["type"] == "HVAC_PUMP":
                    role_bindings.setdefault("circulation_pumps", []).append(bid)
                elif d["type"] == "HVAC_FAN":
                    role_bindings.setdefault("terminal_fans", []).append(bid)
                elif d["type"] == "ENV_SENSOR":
                    role_bindings.setdefault("env_sensor", []).append(bid)

        all_relevant_ids: List[str] = []
        for ids in role_bindings.values():
            for eid in ids:
                if eid not in all_relevant_ids and eid in dev_map:
                    all_relevant_ids.append(eid)
        for eid in bound_ids:
            if eid not in all_relevant_ids and eid in dev_map:
                all_relevant_ids.append(eid)

        devices_out: Dict[str, Dict[str, Any]] = {}
        total_rated_cooling_kw = 0.0
        for eid in all_relevant_ids:
            d = dev_map[eid]
            d_attrs = attrs.get(("DEVICE", eid), {})
            cap_spec = DEVICE_CAPABILITIES_BY_TYPE.get(d["type"], {"controllable": False, "capabilities": [], "primaryKeys": []})
            rated_cool = float(d_attrs.get("rated_cooling_kw", 0.0) or 0.0)
            if d["type"] == "HVAC_HEAT_PUMP":
                total_rated_cooling_kw += rated_cool if rated_cool > 0 else 200.0
            devices_out[eid] = {
                "id": eid,
                "name": d["name"],
                "label": d["label"],
                "displayName": display_name_of(d.get("label"), d.get("name"), eid),
                "specNote": d["label"] if (d.get("label") and len(d["label"]) > 18) else d_attrs.get("spec_note", ""),
                "type": d["type"],
                "controllable": cap_spec["controllable"],
                "capabilities": cap_spec["capabilities"],
                "setpointConfig": cap_spec.get("setpoint"),
                "primaryKeys": cap_spec["primaryKeys"],
                "rpcMethods": d_attrs.get("rpcMethods", []),
                "measurePoints": d_attrs.get("measurePoints", []),
                "modelId": d_attrs.get("modelId"),
                "attributes": d_attrs,
            }

        if "ratedCoolingKw" not in site_attrs or not site_attrs["ratedCoolingKw"]:
            site_attrs["ratedCoolingKw"] = round(total_rated_cooling_kw, 1) if total_rated_cooling_kw > 0 else 430.0

        roles_out: Dict[str, List[Dict[str, Any]]] = {}
        for role, ids in role_bindings.items():
            roles_out[role] = [devices_out[eid] for eid in ids if eid in devices_out]

        gaps: List[Dict[str, Any]] = []
        if row["kind"] == "instance":
            for iface in cfg.get("interfaces") or []:
                r_key = iface.get("role")
                if r_key and not roles_out.get(r_key):
                    gaps.append({
                        "role": r_key,
                        "name": iface.get("name", r_key),
                        "blocksCard": bool(iface.get("blocksCard", False)),
                    })

        from app.services.geo_astronomy_service import compute_site_geo_weather

        geo_weather = compute_site_geo_weather(
            conn=conn,
            site_attrs=site_attrs,
            env_device_ids=role_bindings.get("env_sensor"),
        )

        return {
            "dashboardId": dashboard_id,
            "kind": row["kind"],
            "readonly": bool(row["readonly"]),
            "customerId": customer_id,
            "scope": scope,
            "siteAttrs": site_attrs,
            "geoWeather": geo_weather,
            "roles": roles_out,
            "devices": devices_out,
            "telemetryDict": TELEMETRY_DICTIONARY,
            "standardKeys": core_dict["standardKeys"],
            "faultCodes": fault_res["items"],
            "alarmCatalog": fault_catalog_map,
            "bindingGaps": gaps,
        }


def promote_instance_to_template(
    dashboard_id: str,
    title: str,
    description: Optional[str],
    tenant_id: str,
    actor: str,
) -> Dict[str, Any]:
    """
    Reverse Flywheel with Downward Skill Inheritance:
    1. Strip all customer/site/device IDs from a customized instance.
    2. Desensitize & compile all accumulated `inheritedSkills + learnedSkills` (plus 3D bindings & L2 micro-widgets)
       directly into the new template's `ngxTemplateMeta.evolvedSkills`, `SKILL.md`, and `PROMPT-模板提示词.md`
       so downstream derived instances automatically inherit all evolved domain knowledge!
    """
    from app.services.scene_skill_chat_service import compile_template_inherited_skill_files
    from app.services.template_spec_service import default_template_markdown_files, merged_template_text_files

    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")

        overrides = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchall()

        raw_cfg = json.loads(row["configuration"])
        cfg = copy.deepcopy(raw_cfg)
        inst_extra = dict(raw_cfg.get("ngxTopologyMeta") or {})
        obj_bindings = copy.deepcopy(raw_cfg.get("objectBindings") or [])
        tpl_id = f"dash-tpl-{uuid.uuid4().hex[:8]}"

        src_tpl_id = row["source_template_id"] or (raw_cfg.get("meta") or {}).get("sourceTemplateId")
        parent_tpl_row = None
        if src_tpl_id:
            parent_tpl_row = conn.execute(
                "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
                (src_tpl_id, tenant_id),
            ).fetchone()

        if parent_tpl_row:
            parent_tpl_cfg = json.loads(parent_tpl_row["configuration"] or "{}")
            parent_texts = merged_template_text_files(parent_tpl_row["id"], parent_tpl_row, parent_tpl_cfg)
            parent_evolved = list((parent_tpl_cfg.get("ngxTemplateMeta") or {}).get("evolvedSkills") or [])
        else:
            hint = "tpl-chiller-unit" if "chiller" in str(src_tpl_id or dashboard_id) else "tpl-sx5h-campus"
            parent_texts = default_template_markdown_files(title.strip(), description or "", hint)
            parent_evolved = []

        inherited_from_inst = parent_evolved + list(inst_extra.get("inheritedSkills") or [])
        learned_on_inst = list(inst_extra.get("learnedSkills") or [])

        scenes_list = (cfg.get("scene3d") or {}).get("scenes") or []
        lead_hvs = list((scenes_list[0].get("hitVolumes") if scenes_list else None) or [])

        merged_evolved_skills, evolved_text_files = compile_template_inherited_skill_files(
            parent_text_files=parent_texts,
            new_tpl_title=title.strip(),
            source_instance_id=dashboard_id,
            source_instance_title=row["title"],
            inherited_skills=inherited_from_inst,
            learned_skills=learned_on_inst,
            object_bindings=obj_bindings,
            hit_volumes=lead_hvs,
            l2_overrides=[dict(o) for o in overrides],
        )

        prev_policy = str(
            inst_extra.get("assetPolicy")
            or (cfg.get("meta") or {}).get("assetPolicy")
            or "pure-glb"
        )
        if prev_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
            prev_policy = "pure-glb"

        style_pack = str(inst_extra.get("stylePack") or "hvac-hud-v1@1.0.0")
        lead_murl = str((scenes_list[0].get("modelUrl") if scenes_list else "") or "/models/tianjiao.glb")
        glb_fname = Path(lead_murl).name or "tianjiao.glb"

        cfg.pop("ngxTopologyMeta", None)
        cfg["meta"] = {
            "id": tpl_id,
            "name": title.strip(),
            "kind": "template",
            "assetPolicy": prev_policy,
            "readonly": True,
            "revision": 1,
            "sourceTemplateId": src_tpl_id or dashboard_id,
            "description": (description or "").strip()
            or f"由实例「{row['title']}」脱敏沉淀的可复用母本（含 {len(merged_evolved_skills)} 项演进场景 Skills）",
            "tags": ["promoted-template", "skill-evolved"],
        }
        ngx_tpl_meta = {
            "templateVersion": "1.0.0",
            "assetPolicy": prev_policy,
            "stylePack": style_pack,
            "packId": style_pack.split("@")[0],
            "packVersion": style_pack.split("@")[1] if "@" in style_pack else "1.0.0",
            "hasModel": True,
            "glbObjectKey": f"scene-template/{tenant_id}/{tpl_id}/{glb_fname}",
            "glbFileName": glb_fname,
            "evolvedSkills": merged_evolved_skills,
            "textFiles": {
                k: v for k, v in evolved_text_files.items() if k not in {"manifest.json", "template.json"}
            },
        }
        cfg["ngxTemplateMeta"] = ngx_tpl_meta
        cfg["scope"] = {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"}
        cfg.setdefault("dataSources", {})
        cfg["dataSources"]["realBindings"] = []
        cfg["dataSources"]["roleBindings"] = {}

        for w in cfg.get("widgets") or []:
            w["dataSourceIds"] = []
            if isinstance(w.get("props"), dict):
                w["props"].pop("entityId", None)

        for s in cfg.get("scene3d", {}).get("scenes") or []:
            s["assetId"] = "template-asset-root"
            s["spatialProxies"] = []
            s["overlays"] = []
            for hv in s.get("hitVolumes") or []:
                if isinstance(hv, dict):
                    hv["targetDashboardId"] = None

        validated = DashboardConfig.model_validate(cfg).model_dump()
        validated["ngxTemplateMeta"] = ngx_tpl_meta
        if obj_bindings:
            validated["objectBindings"] = obj_bindings

        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, NULL, ?, 'template', 1, ?, 1, ?, ?)
            """,
            (tpl_id, tenant_id, title.strip(), dashboard_id, json.dumps(validated, ensure_ascii=False), ts),
        )

        for ov in overrides:
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_code_override
                (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    f"ov-{uuid.uuid4().hex[:10]}",
                    tpl_id,
                    tenant_id,
                    ov["slot"],
                    ov["file_path"],
                    ov["title"],
                    ov["manifest_json"] if "manifest_json" in ov.keys() else "{}",
                    ov["source_code"],
                    actor,
                    ts,
                ),
            )

    from app.services.template_disk_sync_service import safe_auto_export_template

    safe_auto_export_template(tpl_id, tenant_id)
    return {
        "template_id": tpl_id,
        "title": title.strip(),
        "source_instance_id": dashboard_id,
        "copied_widget_count": len(validated.get("widgets", [])),
        "copied_l2_plugin_count": len(overrides),
        "inherited_skill_count": len(merged_evolved_skills),
        "readonly": True,
    }


GROUP_KIND_META: Dict[str, Dict[str, str]] = {
    "area": {"label": "用能区域", "libraryType": "energy_area_library", "shortLabel": "用能区域"},
    "space": {"label": "空间位置", "libraryType": "energy_space_library", "shortLabel": "空间位置"},
    "item": {"label": "冷热与配电分项", "libraryType": "energy_item_library", "shortLabel": "配电分项"},
    "physical": {"label": "物理结构", "libraryType": "physical_contains", "shortLabel": "物理结构"},
}


def build_site_asset_scene_index(
    conn: sqlite3.Connection,
    tenant_id: str,
    site_id: str,
    current_topology_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    PRODUCT-CHARTER §2.3 Reverse Asset -> Scene Index & Sibling Group Resolver:
    1. Builds `reverseMap: {assetId: [SceneSummary, ...]}` across all `kind='instance'` topologies.
    2. Resolves sibling asset groups under `area` (`energy_area_library`), `space` (`energy_space_library`),
       `item` (`energy_item_library`), and `physical` (`Contains` children), gracefully falling back to
       site `Contains` children for any new site without dedicated library wrappers.
    3. Explicitly marks groups without a bound scene as `hasScene=False, statusLabel='未建场景'` (never hides them),
       and formats every asset/scene name via `display_name_of` (`label` first).
    """
    site_row = conn.execute("SELECT * FROM asset WHERE id = ? AND tenant_id = ?", (site_id, tenant_id)).fetchone()
    if not site_row:
        raise HTTPException(status_code=404, detail=f"场站资产 '{site_id}' 不存在")

    customer_id = site_row["customer_id"]
    site_label = display_name_of(site_row["label"], site_row["name"], site_id)
    attrs = _load_entity_attrs(conn)

    all_assets = conn.execute("SELECT * FROM asset WHERE tenant_id = ? ORDER BY id ASC", (tenant_id,)).fetchall()
    asset_by_id = {r["id"]: dict(r) for r in all_assets}
    rels = conn.execute("SELECT from_id, from_type, to_id, to_type FROM relation WHERE relation_type = 'Contains'").fetchall()
    children_map: Dict[str, List[Tuple[str, str]]] = {}
    for rel in rels:
        if rel["from_type"] == "ASSET":
            children_map.setdefault(rel["from_id"], []).append((rel["to_type"], rel["to_id"]))

    # Build Reverse Index: assetId -> bound scene instances
    dash_rows = conn.execute(
        "SELECT * FROM dashboard WHERE tenant_id = ? AND kind = 'instance' ORDER BY updated_time DESC",
        (tenant_id,),
    ).fetchall()
    reverse_map: Dict[str, List[Dict[str, Any]]] = {}
    for dr in dash_rows:
        if customer_id and dr["customer_id"] and dr["customer_id"] != customer_id:
            continue
        dcfg = json.loads(dr["configuration"] or "{}")
        extra = dcfg.get("ngxTopologyMeta") or {}
        dscope = dcfg.get("scope") or {}
        eff_site = extra.get("siteId") or dscope.get("siteId") or site_id
        if eff_site != site_id:
            continue
        eff_gk = str(extra.get("groupKind") or dscope.get("groupKind") or extra.get("viewType") or "area")
        roots: List[str] = []
        for r_cand in (extra.get("roots") or []) + ([dscope.get("rootAssetId")] if dscope.get("rootAssetId") else []):
            if r_cand and r_cand not in roots:
                roots.append(str(r_cand))
        if not roots:
            roots = [site_id]
        sc_summary = {
            "id": dr["id"],
            "title": dr["title"],
            "groupKind": eff_gk,
            "viewType": extra.get("viewType") or eff_gk,
            "stylePack": extra.get("stylePack") or "hvac-hud-v1@1.0.0",
            "templateId": dr["source_template_id"],
            "roots": roots,
            "isCurrent": dr["id"] == current_topology_id,
        }
        for rid in roots:
            reverse_map.setdefault(rid, []).append(sc_summary)

    # Discover Physical Contains sub-assets (also used as fallback for newly created sites)
    physical_asset_ids: List[str] = [site_id]
    for ctype, cid in children_map.get(site_id, []):
        if ctype == "ASSET" and cid in asset_by_id and asset_by_id[cid]["type"] not in INTERNAL_SYSTEM_ASSET_TYPES:
            if cid not in physical_asset_ids:
                physical_asset_ids.append(cid)

    # Discover 3-Layer Library Group Trees (`energy_area_library`, `energy_space_library`, `energy_item_library`)
    lib_group_asset_ids: Dict[str, List[str]] = {"area": [], "space": [], "item": []}
    for aid, arow in asset_by_id.items():
        if arow["type"] != "energy_group_site":
            continue
        a_attrs = attrs.get(("ASSET", aid), {})
        if a_attrs.get("siteId") != site_id:
            continue
        gk = str(a_attrs.get("groupKind") or "")
        if gk in lib_group_asset_ids:
            for ctype, cid in children_map.get(aid, []):
                if ctype == "ASSET" and cid in asset_by_id and cid not in lib_group_asset_ids[gk]:
                    lib_group_asset_ids[gk].append(cid)

    # Fallback for any newly created site without explicit library wrapper rows
    if not lib_group_asset_ids["area"]:
        lib_group_asset_ids["area"] = list(physical_asset_ids)
    if not lib_group_asset_ids["space"]:
        lib_group_asset_ids["space"] = [aid for aid in physical_asset_ids if aid != site_id] or list(physical_asset_ids)
    if not lib_group_asset_ids["item"]:
        lib_group_asset_ids["item"] = [aid for aid in physical_asset_ids if aid != site_id] or list(physical_asset_ids)

    def _format_group_item(aid: str, gk: str) -> Dict[str, Any]:
        arow = asset_by_id[aid]
        raw_lbl = display_name_of(arow.get("label"), arow.get("name"), aid)
        lbl = f"{raw_lbl}（全院总览）" if (aid == site_id and gk in {"area", "physical"} and "总览" not in raw_lbl) else raw_lbl
        _, dev_ids = _collect_subtree_ids(aid, children_map)
        bound = reverse_map.get(aid, [])
        has_scene = len(bound) > 0
        is_curr = any(b.get("isCurrent") for b in bound)
        rec_tpl = "tpl-sx5h-campus" if (aid == site_id or gk == "area") else "tpl-chiller-unit"
        return {
            "assetId": aid,
            "label": lbl,
            "assetType": arow["type"],
            "groupKind": gk,
            "deviceCount": len(dev_ids),
            "hasScene": has_scene,
            "statusLabel": "已建场景" if has_scene else "未建场景",
            "isCurrent": is_curr,
            "primarySceneId": bound[0]["id"] if has_scene else None,
            "primarySceneTitle": bound[0]["title"] if has_scene else None,
            "recommendedTemplateId": rec_tpl,
            "boundScenes": bound,
        }

    groups_by_kind: Dict[str, Dict[str, Any]] = {}
    for gk, gmeta in GROUP_KIND_META.items():
        id_list = physical_asset_ids if gk == "physical" else lib_group_asset_ids.get(gk, [])
        # Also include any asset explicitly bound by a scene with matching groupKind so custom roots never disappear
        for r_aid, b_list in reverse_map.items():
            if r_aid in asset_by_id and r_aid not in id_list and any(b.get("groupKind") == gk for b in b_list):
                id_list.append(r_aid)
        items = [_format_group_item(aid, gk) for aid in id_list if aid in asset_by_id]
        bound_cnt = sum(1 for it in items if it["hasScene"])
        groups_by_kind[gk] = {
            "groupKind": gk,
            "label": gmeta["label"],
            "shortLabel": gmeta["shortLabel"],
            "libraryType": gmeta["libraryType"],
            "totalGroups": len(items),
            "boundGroupCount": bound_cnt,
            "unboundGroupCount": len(items) - bound_cnt,
            "groups": items,
        }

    return {
        "siteId": site_id,
        "siteLabel": site_label,
        "customerId": customer_id,
        "reverseMap": reverse_map,
        "groupsByKind": groups_by_kind,
    }
