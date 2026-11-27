from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException

from app.db import extract_typed_value, get_conn, now_ms
from app.models.dashboard import DashboardConfig
from app.models.tb_models import AuthContext, UserRole

# =============================================================================
# 1. Platform-Level Telemetry Dictionary & Capability Contracts (Zero UI Hardcode)
# =============================================================================

TELEMETRY_DICTIONARY: Dict[str, Dict[str, Any]] = {
    "active_power_kw": {"label": "总有功功率", "unit": "kW", "precision": 1, "category": "power"},
    "load_power_kw": {"label": "总负荷功率", "unit": "kW", "precision": 1, "category": "power"},
    "reactive_power_kvar": {"label": "无功功率", "unit": "kvar", "precision": 1, "category": "power"},
    "apparent_power_kva": {"label": "视在功率", "unit": "kVA", "precision": 1, "category": "power"},
    "power_factor": {"label": "功率因数", "unit": "", "precision": 3, "category": "power"},
    "frequency_hz": {"label": "电网频率", "unit": "Hz", "precision": 2, "category": "power"},
    "ua_v": {"label": "A相电压", "unit": "V", "precision": 1, "category": "power"},
    "ub_v": {"label": "B相电压", "unit": "V", "precision": 1, "category": "power"},
    "uc_v": {"label": "C相电压", "unit": "V", "precision": 1, "category": "power"},
    "ia_a": {"label": "A相电流", "unit": "A", "precision": 1, "category": "power"},
    "ib_a": {"label": "B相电流", "unit": "A", "precision": 1, "category": "power"},
    "ic_a": {"label": "C相电流", "unit": "A", "precision": 1, "category": "power"},
    "voltage_unbalance_pct": {"label": "三相电压不平衡度", "unit": "%", "precision": 2, "category": "pq"},
    "current_unbalance_pct": {"label": "三相电流不平衡度", "unit": "%", "precision": 2, "category": "pq"},
    "voltage_thd_pct": {"label": "电压谐波畸变率 THDu", "unit": "%", "precision": 2, "category": "pq"},
    "current_thd_pct": {"label": "电流谐波畸变率 THDi", "unit": "%", "precision": 2, "category": "pq"},
    "realtime_demand_kw": {"label": "实时用电需量", "unit": "kW", "precision": 1, "category": "power"},
    "active_energy_kwh": {"label": "累计有功电能", "unit": "kWh", "precision": 1, "category": "energy"},
    "total_energy_kwh": {"label": "累计总电能", "unit": "kWh", "precision": 1, "category": "energy"},
    "voltage_sag_count": {"label": "电压暂降事件", "unit": "次", "precision": 0, "category": "pq"},
    "cooling_load_kw": {"label": "实时制冷量", "unit": "kW", "precision": 1, "category": "hvac"},
    "heating_load_kw": {"label": "实时制热量", "unit": "kW", "precision": 1, "category": "hvac"},
    "system_power_kw": {"label": "主机输入功率", "unit": "kW", "precision": 1, "category": "hvac"},
    "power_kw": {"label": "设备电功率", "unit": "kW", "precision": 1, "category": "hvac"},
    "cop": {"label": "实时能效比 COP", "unit": "", "precision": 2, "category": "hvac"},
    "inlet_water_temp_c": {"label": "系统进水温度", "unit": "°C", "precision": 1, "category": "hvac"},
    "outlet_water_temp_c": {"label": "系统出水温度", "unit": "°C", "precision": 1, "category": "hvac"},
    "cool_setpoint_c": {"label": "出水设定温度", "unit": "°C", "precision": 1, "category": "hvac"},
    "discharge_temp_c": {"label": "压缩机排气温度", "unit": "°C", "precision": 1, "category": "hvac"},
    "alarm_code": {"label": "设备故障码", "unit": "", "precision": 0, "category": "alarm"},
    "pv_power_kw": {"label": "水泵/支路功率", "unit": "kW", "precision": 1, "category": "pump"},
    "inverter_temp_c": {"label": "电机绕组温度", "unit": "°C", "precision": 1, "category": "pump"},
    "ess_soc_pct": {"label": "风阀开度/负载比", "unit": "%", "precision": 1, "category": "fan"},
    "ess_power_kw": {"label": "风机运行功率", "unit": "kW", "precision": 1, "category": "fan"},
    "irradiance_wm2": {"label": "太阳辐照度", "unit": "W/m²", "precision": 0, "category": "env"},
    "ambient_temp_c": {"label": "室外环境温度", "unit": "°C", "precision": 1, "category": "env"},
}

DEVICE_CAPABILITIES_BY_TYPE: Dict[str, Dict[str, Any]] = {
    "HVAC_HEAT_PUMP": {
        "controllable": True,
        "capabilities": ["start_stop", "mode_switch", "setpoint_adjust", "fault_reset"],
        "setpoint": {"key": "cool_setpoint_c", "step": 0.5, "coolRange": [5.0, 25.0], "heatRange": [30.0, 55.0]},
        "primaryKeys": [
            "cooling_load_kw", "heating_load_kw", "system_power_kw", "cop",
            "inlet_water_temp_c", "outlet_water_temp_c", "cool_setpoint_c", "discharge_temp_c", "alarm_code",
        ],
    },
    "POWER_QUALITY_ANALYZER": {
        "controllable": True,
        "capabilities": ["start_stop", "fault_reset"],
        "primaryKeys": [
            "active_power_kw", "reactive_power_kvar", "apparent_power_kva", "power_factor", "frequency_hz",
            "ua_v", "ub_v", "uc_v", "ia_a", "ib_a", "ic_a",
            "voltage_unbalance_pct", "voltage_thd_pct", "realtime_demand_kw", "active_energy_kwh", "voltage_sag_count",
        ],
    },
    "HVAC_PUMP": {
        "controllable": True,
        "capabilities": ["start_stop"],
        "primaryKeys": ["pv_power_kw", "inverter_temp_c"],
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
        "running", "unit_status", "system_mode", "system_fault", "cooling_load_kw", "heating_load_kw",
        "system_power_kw", "power_kw", "cop", "inlet_water_temp_c", "outlet_water_temp_c",
        "cool_setpoint_c", "discharge_temp_c", "alarm_active", "alarm_code",
    ],
    "POWER_QUALITY_ANALYZER": [
        "running", "active_power_kw", "load_power_kw", "reactive_power_kvar", "apparent_power_kva",
        "power_factor", "frequency_hz", "ua_v", "ub_v", "uc_v", "ia_a", "ib_a", "ic_a",
        "voltage_unbalance_pct", "current_unbalance_pct", "voltage_thd_pct", "current_thd_pct",
        "realtime_demand_kw", "active_energy_kwh", "total_energy_kwh", "voltage_sag_count", "alarm_active",
    ],
    "HVAC_PUMP": ["running", "pv_power_kw", "inverter_temp_c", "alarm_active"],
    "HVAC_FAN": ["running", "ess_soc_pct", "ess_power_kw", "alarm_active"],
    "ENV_SENSOR": ["irradiance_wm2", "ambient_temp_c"],
}


def display_name_of(label: Optional[str], name: Optional[str], fallback_id: str = "") -> str:
    """
    Naming Iron Law (PRODUCT-CHARTER §2.2):
    Technical `name` belongs to platform uniqueness; `label` belongs to human display.
    If `label` is a spec string (containing '·' or long parameter specs) while `name` is clean Chinese,
    prefer clean short human title; otherwise prefer `label` -> stripped `name` -> `fallback_id`.
    """
    lbl = (label or "").strip()
    nm = (name or "").strip()
    # Strip platform uniqueness suffix like '·平台演示中心' from name if present
    clean_nm = nm.split("·")[0].strip() if "·" in nm else nm
    if lbl and len(lbl) <= 18 and "kW(" not in lbl and "点/周波" not in lbl:
        return lbl
    if clean_nm:
        return clean_nm
    return lbl or fallback_id


def get_scene_catalog() -> List[Dict[str, Any]]:
    """Return dynamically discovered 3DGS (.splat) and GLB (.glb) base scenes."""
    base_dir = Path(__file__).resolve().parent.parent
    splat_dir = base_dir / "static" / "splats"
    glb_path = Path("/Volumes/Data/workspace/3d-ngx/天骄科技园.glb")

    catalog: List[Dict[str, Any]] = []
    preset_meta = {
        "hospital_campus.splat": ("scene-hospital-001", "园区全景实景底图 (3DGS)", [0.0, 28.0, 52.0]),
        "park_overview.splat": ("scene-park-001", "综合能源总站鸟瞰 (3DGS)", [0.0, 32.0, 56.0]),
        "chiller_module.splat": ("scene-chiller-001", "冷热源热泵机房实景 (3DGS)", [0.0, 8.5, 18.0]),
        "substation_room.splat": ("scene-substation-001", "高压配电室实景 (3DGS)", [0.0, 7.5, 16.0]),
    }
    if splat_dir.exists():
        for f in sorted(splat_dir.glob("*.splat")):
            sid, title, cam_pos = preset_meta.get(
                f.name,
                (f"scene-{f.stem}", f"{f.stem} 实景模型 (3DGS)", [0.0, 24.0, 45.0]),
            )
            catalog.append({
                "id": sid,
                "name": title,
                "modelType": "splat",
                "splatUrl": f"/assets/splats/{f.name}",
                "modelUrl": f"/assets/splats/{f.name}",
                "camera": {"position": cam_pos, "target": [0.0, 1.5, 0.0], "fov": 45.0},
            })
    if glb_path.exists():
        catalog.insert(
            1 if catalog else 0,
            {
                "id": "scene-glb-park-001",
                "name": "实景冷热站三维模型 (GLB)",
                "modelType": "glb",
                "splatUrl": "",
                "modelUrl": "/assets/models/tianjiao_park.glb",
                "camera": {"position": [0.0, 26.0, 46.0], "target": [0.0, 1.0, 0.0], "fov": 45.0},
            },
        )
    if not catalog:
        catalog.append({
            "id": "scene-park-001",
            "name": "默认园区三维场景",
            "modelType": "splat",
            "splatUrl": "/assets/splats/park_overview.splat",
            "modelUrl": "/assets/splats/park_overview.splat",
            "camera": {"position": [0.0, 30.0, 52.0], "target": [0.0, 1.5, 0.0], "fov": 45.0},
        })
    return catalog


def _load_entity_attrs(conn) -> Dict[Tuple[str, str], Dict[str, Any]]:
    attrs: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for r in conn.execute("SELECT * FROM attribute_kv").fetchall():
        attrs.setdefault((r["entity_type"], r["entity_id"]), {})[r["attribute_key"]] = extract_typed_value(r)
    return attrs


def _collect_subtree_ids(
    root_asset_id: str,
    children_map: Dict[str, List[Tuple[str, str]]],
) -> Tuple[Set[str], List[str]]:
    """Return (asset_ids_in_scope, ordered_device_ids_in_scope) under root_asset_id."""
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


def get_customer_sites_with_regions(conn, tenant_id: str, customer_id: str) -> List[Dict[str, Any]]:
    """
    Build dynamic Site -> Sub-Region tree for a customer directly from `asset` + `relation`.
    Zero hardcoded '门诊与办公区' strings in frontend!
    """
    assets = conn.execute(
        "SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
        (tenant_id, customer_id),
    ).fetchall()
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
                "defaultSceneId": s_attrs.get("scene3d_id") or "scene-hospital-001",
            }
        ]
        for ctype, cid in children_map.get(sid, []):
            if ctype == "ASSET" and cid in asset_map:
                c_row = asset_map[cid]
                c_disp = display_name_of(c_row.get("label"), c_row.get("name"), cid)
                _, r_devs = _collect_subtree_ids(cid, children_map)
                c_attrs = attrs.get(("ASSET", cid), {})
                regions.append({
                    "id": cid,
                    "name": f"{c_disp}（{len(r_devs)} 台设备）",
                    "regionLabel": c_disp,
                    "isFullSite": False,
                    "deviceCount": len(r_devs),
                    "defaultSceneId": c_attrs.get("scene3d_id") or s_attrs.get("scene3d_id") or "scene-hospital-001",
                })
        sites.append({
            "id": sid,
            "name": s_disp,
            "rawName": s_row["name"],
            "type": s_row["type"],
            "label": s_row["label"],
            "deviceCount": len(all_devs),
            "defaultSceneId": s_attrs.get("scene3d_id") or "scene-hospital-001",
            "regions": regions,
        })
    return sites


def auto_bind_instance_to_topology(
    conn,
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
    Matches template semantic `interfaces` to real customer devices inside `root_asset_id`,
    populates `roleBindings`, `realBindings`, `scope`, and customer-scoped 3D `spatialProxies` + `overlays`.
    """
    out = copy.deepcopy(cfg)
    sites = get_customer_sites_with_regions(conn, tenant_id, customer_id)
    chosen_site = next((s for s in sites if s["id"] == site_id), sites[0] if sites else None)

    resolved_site_id = chosen_site["id"] if chosen_site else (site_id or "")
    resolved_site_name = chosen_site["name"] if chosen_site else (site_id or "默认场站")
    resolved_root_id = root_asset_id or resolved_site_id

    chosen_region = None
    if chosen_site:
        chosen_region = next((r for r in chosen_site["regions"] if r["id"] == resolved_root_id), chosen_site["regions"][0])
        resolved_root_id = chosen_region["id"]

    resolved_region_label = region_label or (chosen_region["regionLabel"] if chosen_region else "全区总览")

    out["scope"] = {
        "siteId": resolved_site_id or None,
        "siteName": resolved_site_name or None,
        "rootAssetId": resolved_root_id or None,
        "regionLabel": resolved_region_label,
    }

    # Collect customer devices inside resolved_root_id (fallback to all customer devices if no relations)
    dev_rows = conn.execute(
        "SELECT * FROM device WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
        (tenant_id, customer_id),
    ).fetchall()
    dev_map = {r["id"]: dict(r) for r in dev_rows}

    asset_rows = conn.execute(
        "SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
        (tenant_id, customer_id),
    ).fetchall()
    asset_map = {r["id"]: dict(r) for r in asset_rows}

    rels = conn.execute("SELECT from_id, from_type, to_id, to_type FROM relation WHERE relation_type = 'Contains'").fetchall()
    children_map: Dict[str, List[Tuple[str, str]]] = {}
    for rel in rels:
        if rel["from_type"] == "ASSET":
            children_map.setdefault(rel["from_id"], []).append((rel["to_type"], rel["to_id"]))

    attrs = _load_entity_attrs(conn)

    if resolved_root_id and resolved_root_id in asset_map:
        scoped_asset_ids, scoped_dev_ids = _collect_subtree_ids(resolved_root_id, children_map)
        scoped_devices = [dev_map[did] for did in scoped_dev_ids if did in dev_map]
        # If selecting a narrow sub-region without a main meter, still allow fallback lookup of site-level main meter ONLY for inlet_meter if needed?
        # Wait: keeping strict region scoping is cleaner; if a sub-region has no meter, bindingGaps reports it transparently, OR if root == site all devices are included!
    else:
        scoped_asset_ids = set(asset_map.keys())
        scoped_devices = list(dev_map.values())

    interfaces = out.get("interfaces") or [
        {"role": "inlet_meter", "name": "总进线电能质量表", "deviceTypes": ["POWER_QUALITY_ANALYZER", "SMART_METER"], "multi": False, "required": False, "blocksCard": False},
        {"role": "heat_pump_units", "name": "冷热源主机群", "deviceTypes": ["HVAC_HEAT_PUMP"], "multi": True, "required": False, "blocksCard": False},
        {"role": "circulation_pumps", "name": "循环水泵组", "deviceTypes": ["HVAC_PUMP"], "multi": True, "required": False, "blocksCard": False},
        {"role": "terminal_fans", "name": "末端风机组", "deviceTypes": ["HVAC_FAN"], "multi": True, "required": False, "blocksCard": False},
        {"role": "env_sensor", "name": "环境监测站", "deviceTypes": ["ENV_SENSOR"], "multi": False, "required": False, "blocksCard": False},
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

    # Ensure any remaining scoped devices are also subscribed in realBindings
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

    # Build dynamic 3D scene list from catalog + scoped spatial proxies & overlays (zero cross-customer leakage!)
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

    # Auto-arrange spatial proxies for scoped devices & sub-assets
    proxies: List[Dict[str, Any]] = []
    total_d = max(1, len(scoped_devices))
    for idx, d in enumerate(scoped_devices):
        d_attr = attrs.get(("DEVICE", d["id"]), {})
        tf = d_attr.get("spatial_proxy_transform")
        angle_offset = (idx - (total_d - 1) / 2.0) * 4.8
        pos = tf.get("position") if isinstance(tf, dict) and tf.get("position") else [round(angle_offset, 2), 1.8, round((idx % 2) * 3.2 - 1.6, 2)]
        proxies.append({
            "id": f"proxy-{d['id']}",
            "entityType": "DEVICE",
            "entityId": d["id"],
            "label": display_name_of(d.get("label"), d.get("name"), d["id"]),
            "role": next((r for r, ids in role_bindings.items() if d["id"] in ids), None),
            "shape": "box",
            "position": pos,
            "rotation": [0.0, 0.0, 0.0],
            "scale": [2.2, 2.0, 2.0],
            "focusCamera": {"position": [pos[0] + 6.0, pos[1] + 5.0, pos[2] + 8.0], "target": pos, "fov": 40.0},
            "onClickAction": {"type": "focus_only", "targetDashboardId": None, "targetSceneId": None, "targetAssetId": resolved_root_id or None},
        })

    overlays: List[Dict[str, Any]] = []
    if role_bindings.get("inlet_meter"):
        mid = role_bindings["inlet_meter"][0]
        overlays.append({
            "id": f"ov-{mid}-pwr",
            "entityId": mid,
            "role": "inlet_meter",
            "telemetryKey": "active_power_kw",
            "label": "总进线有功",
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

    rebuilt_scenes: List[Dict[str, Any]] = []
    for c in catalog:
        rebuilt_scenes.append({
            "id": c["id"],
            "assetId": resolved_root_id or resolved_site_id or "asset-root",
            "name": c["name"],
            "modelType": c["modelType"],
            "splatUrl": c["splatUrl"],
            "modelUrl": c["modelUrl"],
            "camera": c["camera"],
            "spatialProxies": copy.deepcopy(proxies),
            "overlays": copy.deepcopy(overlays),
        })

    out["scene3d"] = {
        "activeSceneId": default_scene,
        "lruMaxScenes": out.get("scene3d", {}).get("lruMaxScenes", 3),
        "scenes": rebuilt_scenes,
    }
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
    Assemble complete zero-hardcoding runtime metadata for a dashboard:
    - `scope`: resolved site & region
    - `siteAttrs`: tariff, rated capacities, carbon factor, PQ thresholds from `attribute_kv`
    - `roles`: semantic role -> device descriptor list (with capabilities & clean displayName)
    - `devices`: all scoped/bound devices keyed by entityId
    - `telemetryDict`: Chinese telemetry key labels & units
    - `bindingGaps`: unfulfilled template role interfaces
    """
    with get_conn() as conn:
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

        # Merge default site business attributes + DB `SERVER_SCOPE` attributes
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
            "thduLimitPct": 5.0,
            "baselineCop": 2.85,
        }
        if site_id and ("ASSET", site_id) in attrs:
            site_attrs.update(attrs[("ASSET", site_id)])
        if root_asset_id and root_asset_id != site_id and ("ASSET", root_asset_id) in attrs:
            site_attrs.update(attrs[("ASSET", root_asset_id)])

        # Resolve roleBindings (fallback dynamically by deviceType if legacy dashboard lacks roleBindings)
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

        return {
            "dashboardId": dashboard_id,
            "kind": row["kind"],
            "readonly": bool(row["readonly"]),
            "customerId": customer_id,
            "scope": scope,
            "siteAttrs": site_attrs,
            "roles": roles_out,
            "devices": devices_out,
            "telemetryDict": TELEMETRY_DICTIONARY,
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
    Reverse Flywheel: Strip all customer/site/device IDs from a customized instance
    (preserving its layout, declarative widgets, and L2 sandbox widgets) and save it
    as a reusable readonly Baseline Template in the Tenant Template Library.
    """
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")

        cfg = copy.deepcopy(json.loads(row["configuration"]))
        tpl_id = f"dash-tpl-{uuid.uuid4().hex[:8]}"

        cfg["meta"] = {
            "id": tpl_id,
            "name": title.strip(),
            "kind": "template",
            "readonly": True,
            "revision": 1,
            "sourceTemplateId": row["source_template_id"] or dashboard_id,
            "description": (description or "").strip() or f"由实例「{row['title']}」脱敏沉淀的可复用基线模板",
            "tags": ["promoted-template"],
        }
        # Strip customer-specific scope & concrete device IDs
        cfg["scope"] = {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"}
        cfg.setdefault("dataSources", {})
        cfg["dataSources"]["realBindings"] = []
        cfg["dataSources"]["roleBindings"] = {}

        # Strip any residual entityId in widget props while keeping roleBindings & thresholds intact
        for w in cfg.get("widgets") or []:
            w["dataSourceIds"] = []
            if isinstance(w.get("props"), dict):
                w["props"].pop("entityId", None)

        # Strip concrete entity IDs in 3D scenes (re-populated by L1 Auto-Bind on instantiation)
        for s in cfg.get("scene3d", {}).get("scenes") or []:
            s["assetId"] = "template-asset-root"
            s["spatialProxies"] = []
            s["overlays"] = []

        validated = DashboardConfig.model_validate(cfg).model_dump()

        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, NULL, ?, 'template', 1, ?, 1, ?, ?)
            """,
            (tpl_id, tenant_id, title.strip(), dashboard_id, json.dumps(validated, ensure_ascii=False), ts),
        )

        # Copy any L2 sandbox overrides attached to this instance onto the template so derived instances inherit them!
        overrides = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchall()
        for ov in overrides:
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_code_override
                (id, dashboard_id, tenant_id, slot, file_path, title, source_code, revision, actor, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    f"ov-{uuid.uuid4().hex[:10]}",
                    tpl_id,
                    tenant_id,
                    ov["slot"],
                    ov["file_path"],
                    ov["title"],
                    ov["source_code"],
                    actor,
                    ts,
                ),
            )

    return {
        "template_id": tpl_id,
        "title": title.strip(),
        "source_instance_id": dashboard_id,
        "copied_widget_count": len(validated.get("widgets", [])),
        "copied_l2_plugin_count": len(overrides),
        "readonly": True,
    }
