from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from app.db import (
    build_declarative_compressor_diag_widgets,
    build_declarative_hvac_pq_widgets,
    build_declarative_hydronic_antifreeze_widgets,
    extract_typed_value,
    get_conn,
    get_db_path,
    now_ms,
    split_typed_value,
)
from app.models.tb_models import AuthContext, UserRole
from app.routers.tb_core import get_auth_context, require_tenant_admin
from app.services.topology_service import (
    INTERNAL_SYSTEM_ASSET_TYPES,
    auto_bind_instance_to_topology,
    build_dashboard_runtime_context,
    display_name_of,
    get_customer_sites_with_regions,
)

router = APIRouter(prefix="/api", tags=["Guard-Energy & 3D-NGX Native Scene/Topology APIs"])

CAMPUS_GLB_PATH = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/models/shanxi_5th_hospital.glb")
CHILLER_GLB_PATH = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/models/tianjiao.glb")
DEFAULT_GLB_PATH = CHILLER_GLB_PATH


def _resolve_builtin_glb_path(hint: str) -> Path:
    if any(k in (hint or "") for k in ("shanxi_5th_hospital", "sx5h-campus", "campus")):
        return CAMPUS_GLB_PATH if CAMPUS_GLB_PATH.exists() else DEFAULT_GLB_PATH
    return CHILLER_GLB_PATH

STYLE_PACKS_CATALOG: Dict[str, Any] = {
    "packs": [
        {
            "packId": "hvac-hud-v1",
            "packVersion": "1.0.0",
            "stylePack": "hvac-hud-v1@1.0.0",
            "label": "风冷热泵机房 HUD 套装",
            "description": "冷热源水力管三态流速、主机运行状态环、工况判据浮层与自适应钢结构底座",
            "suitability": "风冷热泵机房 / 集中冷热站",
            "defaultBaseType": "steel-rail",
            "requireWeatherSite": False,
            "render": {
                "pipe": {"flowSpeed": 1.0, "idleOpacity": 0.42},
                "valve": {"openColor": "#22c55e", "closedColor": "#ef4444", "tintClosed": True},
                "device": {"statusRing": True, "staleFadeMs": 180000},
            },
        },
        {
            "packId": "campus-daynight-v1",
            "packVersion": "1.0.0",
            "stylePack": "campus-daynight-v1@1.0.0",
            "label": "园区全景昼夜联动套装",
            "description": "院区/科技园室外昼夜光照与环境干球温度联动展示",
            "suitability": "综合能源园区总览",
            "defaultBaseType": "none",
            "requireWeatherSite": True,
            "render": {
                "pipe": {"flowSpeed": 0.85, "idleOpacity": 0.5},
                "valve": {"openColor": "#38bdf8", "closedColor": "#64748b", "tintClosed": False},
                "device": {"statusRing": True, "staleFadeMs": 300000},
            },
        },
    ],
    "baseTypes": [
        {"code": "auto", "label": "自动适配", "hint": "风冷热泵主机采用减振钢结构导轨，水泵采用混凝土基座"},
        {"code": "steel-rail", "label": "钢结构减振导轨"},
        {"code": "concrete-pad", "label": "混凝土惰性台座"},
        {"code": "none", "label": "无附加底座"},
    ],
    "maxBytes": 48 * 1024 * 1024,
    "storeEnabled": True,
}

TOPOLOGY_VIEWS: List[Dict[str, Any]] = [
    {"code": "area", "label": "用能区域", "scopeLabel": "具体分区", "allLabel": "该场站下全部用能区域"},
    {"code": "physical", "label": "物理结构", "scopeLabel": "", "allLabel": "覆盖整个场站"},
    {"code": "item", "label": "冷热与配电分项", "scopeLabel": "具体分项", "allLabel": "该场站下全部分项"},
    {"code": "space", "label": "空间位置", "scopeLabel": "具体机房/楼宇", "allLabel": "该场站下全部空间位置"},
]


def _object_store_dir() -> Path:
    d = get_db_path().parent / "object_store"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_obj_file(object_key: str) -> Path:
    digest = hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:24]
    ext = Path(object_key).suffix or ".bin"
    return _object_store_dir() / f"{digest}{ext}"


def _template_card_from_row(row: Any, tenant_id: str, include_keys: bool = True) -> Dict[str, Any]:
    cfg = json.loads(row["configuration"] or "{}")
    meta = cfg.get("meta") or {}
    extra = cfg.get("ngxTemplateMeta") or {}
    tpl_id = row["id"]
    style_pack = extra.get("stylePack") or "hvac-hud-v1@1.0.0"
    pack_id = extra.get("packId") or style_pack.split("@")[0]
    pack_ver = extra.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0")
    ver = extra.get("templateVersion") or f"1.{int(row['revision'] or 1)}.0"
    glb_key = extra.get("glbObjectKey") or f"scene-template/{tenant_id}/{tpl_id}/model.glb"
    glb_fname = extra.get("glbFileName") or ("shanxi_5th_hospital.glb" if "campus" in tpl_id else "tianjiao.glb")
    has_model = bool(extra.get("hasModel", True))
    card: Dict[str, Any] = {
        "id": tpl_id,
        "label": row["title"],
        "displayName": row["title"],
        "name": row["title"],
        "description": meta.get("description") or "基于风冷热泵手册标准点位与语义角色构建的可复用三维场景模板",
        "templateVersion": ver,
        "stylePack": style_pack,
        "packId": pack_id,
        "packVersion": pack_ver,
        "hasModel": has_model,
        "glbFileName": glb_fname,
        "sourceTemplateId": row["source_template_id"],
        "revision": row["revision"],
        "interfaces": cfg.get("interfaces", []),
        "widgetCount": len(cfg.get("widgets", [])),
        "updatedTime": row["updated_time"],
    }
    if include_keys and has_model:
        card["glbObjectKey"] = glb_key
        card["glb"] = {"objectKey": glb_key, "fileName": glb_fname}
        if extra.get("styleFiles"):
            card["styleFiles"] = extra["styleFiles"]
    return card


CHILLER_TEMPLATE_PACK_DIR = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/template-packs/tpl-chiller-unit")

CHILLER_PACK_ORDERED_FILES: List[str] = [
    "SKILL.md",
    "README-母本.md",
    "references/layout-spec.md",
    "references/pipeline-pitfalls.md",
    "references/bootstrap-checklist.md",
    "models/天骄科技园.md",
    "models/冷热源机房.md",
    "scada3d-seed.json",
    "template.json",
    "binding-plan.json",
    "scene-form.json",
    "object-binding.json",
    "gaps.json",
    "unit-manual-2026-04.md",
    "manifest.json",
]


def _load_chiller_template_pack_files() -> Dict[str, str]:
    out: Dict[str, str] = {}
    if CHILLER_TEMPLATE_PACK_DIR.exists():
        for rel in CHILLER_PACK_ORDERED_FILES:
            fp = CHILLER_TEMPLATE_PACK_DIR / rel
            if fp.is_file():
                out[rel] = fp.read_text(encoding="utf-8")
    return out


def _default_template_markdown_files(tpl_title: str, tpl_desc: str, template_id: str = "") -> Dict[str, str]:
    is_chiller = any(k in f"{template_id} {tpl_title}" for k in ("chiller", "机柜", "机组", "热泵")) and not any(
        k in f"{template_id} {tpl_title}" for k in ("医院", "院区", "campus")
    )
    req_md = f"""# {tpl_title} · 场景搭建需求说明

## 1. 监控对象与业务目标
- 聚焦风冷热泵冷热站群控运行状态、水侧进出水温差 ΔT（2.8~8.0°C）、板换压降（40~85 kPa）及冬季防冻裕度监控。
- {tpl_desc}

## 2. 核心标准点位口径
- 主机功率：`power_total` (kW)，负荷率：`load_rate` (%)
- 进/出水温度：`water_in_temp` / `water_out_temp` (°C)，换热温差：`water_delta_t_c` (°C)
- 压缩机与驱动：`discharge_temp_c` (≤96°C)、`discharge_pressure_kpa` (≤4200kPa)、`ipm_temp_c` (≤98°C)

## 3. 告警与远程控制边界
- 支持按 `standardKeys[].diagnosis` 制冷/制热双工况自动判读异常，并关联手册 §18 故障码与 40057/40054 复位指引。
"""
    if is_chiller:
        pack_files = _load_chiller_template_pack_files()
        pack_files["requirements.md"] = req_md
        return pack_files

    skill_md = f"""---
name: campus-hvac-3d-showcase
description: 综合医院/园区级冷热源纯 GLB 三维总览场景搭建、管网联动与二级机房下钻标准规范
---

# {tpl_title} · 三维构建与 AI 双轨编排规范 (SKILL)

## 1. 三条架构与视觉硬红线
1. **100% 纯 GLB 几何模型**：严禁加载 `.splat` / `.ply` 高斯泼溅资产；统一使用 1:500 CAD 重建的 `shanxi_5th_hospital.glb`，保持清晰建筑立面轮廓与低显存开销。
2. **零设备 UUID 硬编码**：所有卡片、3D 标签与告警联动一律绑定语义角色（`inlet_meter`、`heat_pump_units`、`circulating_pumps`）与标准点位 `code`，派生新院区实例时由拓扑自动绑定器完成挂接。
3. **极简顶栏与全楼体 GPU 悬停高亮**：3D 视口上方禁止堆叠横向场景切换卡片条；室外冷热干管支持供水红 `#C8312C` / 回水蓝 `#3E7CA6` 显隐切换，点击室外冷热机站触发 **3 秒（3000ms）WebGL2 真 3D 体积光智能装配过场**下钻至「风冷热泵冷热机柜组」二级场景。

## 2. 院区宏观监控指标体系
- **总进线与能效宏观层**：冷热站实时总有功功率 `power_total` (kW)、进线电压三相不平衡度、总供冷/供热负荷率 `load_rate` (%)、综合能效比 `cop`。
- **室外冷热干管水力层**：总供水温度 `water_out_temp` (°C)、总回水温度 `water_in_temp` (°C)、干管供回水温差 `water_delta_t_c` (标准包络 2.8~8.0°C)。
- **分楼宇冷热供需与告警层**：门诊医技楼、住院部大楼、感染楼、后勤楼分区负荷状态及活跃告警聚合，微观压缩机/四通阀/电子膨胀阀参数一律下钻至二级机柜组大屏查看。

## 3. AI 双轨构建（L1 + L2）准则
- **L1 声明式编排**：通过 RFC 6902 JSON Patch 调整左右悬浮玻璃栏槽位、角色绑定或标题，变更前必须生成 Diff 预览并写入版本回滚栈。
- **L2 隔离沙箱微件**：定制复杂 ECharts 图表或 SVG 管网图时输出 ES Module 至 `sandbox="allow-scripts"` 隔离容器，仅通过 `postMessage` 只读接收标准遥测快照。
"""
    readme_md = f"""# {tpl_title} · 母本说明 (README)

本模板包为园区/医院总览级三维数字孪生母本（`campus-daynight-v1@1.0.0`），与二级机房母本 `tpl-chiller-unit`（`hvac-hud-v1@1.0.0`）组成完整的「院区宏观总览 → 3 秒真 3D 过场下钻 → 9 模块风冷热泵机柜组精益诊断」双层标准交付包。

## 母本目录结构
- `SKILL.md`：园区级纯 GLB 三维视觉红线、语义角色规范与 AI 双轨构建准则
- `references/layout-spec.md`：左右 22% 悬浮毛玻璃栏 + 中央全幅 3D 视口栅格规范
- `references/pipeline-pitfalls.md`：1:500 CAD 建筑白模拔高、室外埋地/架空供回水管网防闪烁避坑指南
- `references/bootstrap-checklist.md`：新医院/园区实例克隆、场站拓扑挂接与下钻跳转 10 项验收清单
- `models/山西省第五人民医院院区.md`：GLB 建筑单体网格命名、室外机站锚点与相机预设
- `template.json` / `scada3d-seed.json` / `binding-plan.json` / `object-binding.json` / `scene-jumps.json`：完整声明式骨架、主数据母本种子与三维下钻契约
- `dictionaries/core-dictionaries.json` & `dictionaries/fault-codes.json`：双工况诊断阈值字典与手册 §18 故障码映射
"""
    layout_spec_md = """# 院区总览三维大屏布局规范 (layout-spec)

1. **视口比例**：100vw × 100vh 全屏三维底图，左侧栏与右侧栏各宽 `340px`（`backdrop-filter: blur(14px)`），中央保留完整院区建筑群鸟瞰视野。
2. **相机默认姿态**：`fov = 40°`，鸟瞰俯仰角 `32°~38°`，完整框入北侧住院大楼、中部医技门诊楼、东侧室外冷热源机站及院区环路。
3. **左栏职责**：全院冷热源总功率 KPI、进线电能质量（YDPQ200）谐波与三相平衡监测、主机群投运状态列表。
4. **右栏职责**：室外供回水干管温差与水力包络诊断、分楼宇负荷率对比、活跃故障告警闭环处置与一键下钻入口。
"""
    pitfalls_md = """# 院区 CAD 转纯 GLB 与管网渲染避坑指南 (pipeline-pitfalls)

1. **CAD 原点漂移归零**：DWG 施工图常带城市大地坐标（百万级偏移），导出 GLB 前必须将院区几何中心平移至 `(0, 0, 0)`，否则 WebGL 深度缓冲精度丢失会导致屋顶与路面剧烈闪烁。
2. **室外管网抬高与材质区分**：供水红（`#C8312C`）与回水蓝（`#3E7CA6`）干管底部至少高于院区路面 `0.18m`，避免与道路网格共面 Z-fighting。
3. **整栋楼宇悬停高亮**：对同一建筑单体的裙房、主塔楼与屋顶女儿墙归入同一父节点分组，确保鼠标悬停时整栋建筑同步高亮而非零碎面片闪烁。
"""
    checklist_md = """# 新客户院区场景派生与交付验收清单 (bootstrap-checklist)

- [ ] 1. 在 ThingsBoard 侧创建客户及 `综合能源园区` 根资产与下属机房/楼宇子资产
- [ ] 2. 从 `tpl-sx5h-campus` 派生院区总览实例，确认 `auto_bind_report` 已自动匹配 `inlet_meter` 与 `heat_pump_units`
- [ ] 3. 从 `tpl-chiller-unit` 派生二级冷热机柜组实例，并在 `scene-jumps.json` 校验下钻目标 ID
- [ ] 4. 检查院区各单体楼宇鼠标悬停高亮、室外供回水干管显隐开关正常
- [ ] 5. 点击「进入冷热机柜组」验证 3000ms WebGL2 真 3D 过场动画与返回上级导航栈闭环
"""
    campus_model_md = """# 山西省第五人民医院院区 · 1:500 CAD 重建纯 GLB 模型规范

- **模型文件**：`/models/shanxi_5th_hospital.glb`（纯 GLB 几何与建筑立面纹理贴图，零高斯泼溅）
- **原始图纸依据**：`提取自空调机房改造图纸.pdf`（1:500 总平面及室外空调冷热水管网改造图）
- **核心单体楼宇节点**：
  - `Building_Outpatient`：门诊医技综合楼
  - `Building_Inpatient`：住院部主楼
  - `Building_Infection`：感染性疾病楼
  - `Building_Logistics`：后勤保障与配电中心（内置 YDPQ200 进线电能质量监测）
  - `Station_HVAC_Chiller`：室外模块化风冷热泵冷热机站（支持点击下钻至 `tpl-chiller-unit`）
- **管网图层**：室外冷冻/采暖供水干管（红 `#C8312C`）与回水干管（蓝 `#3E7CA6`），支持顶栏一键显隐与流向指示
"""
    return {
        "SKILL.md": skill_md,
        "README-母本.md": readme_md,
        "references/layout-spec.md": layout_spec_md,
        "references/pipeline-pitfalls.md": pitfalls_md,
        "references/bootstrap-checklist.md": checklist_md,
        "models/山西省第五人民医院院区.md": campus_model_md,
        "requirements.md": req_md,
    }


def _resolve_instance_scope(conn: Any, row: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    cid = row["customer_id"]
    scope = cfg.get("scope") or {}
    site_id = scope.get("siteId")
    site_name = scope.get("siteName")
    root_id = scope.get("rootAssetId")
    region_label = scope.get("regionLabel")

    if not site_id and cid:
        s_row = conn.execute(
            "SELECT id, name, label FROM asset WHERE customer_id = ? AND type = '综合能源园区' ORDER BY id LIMIT 1",
            (cid,),
        ).fetchone()
        if s_row:
            site_id = s_row["id"]
            site_name = display_name_of(s_row["label"], s_row["name"], s_row["id"])

    if not root_id:
        if "sub" in row["id"]:
            sub = conn.execute(
                "SELECT id, name, label FROM asset WHERE customer_id = ? AND type = '高压配电室' LIMIT 1",
                (cid,),
            ).fetchone()
            if sub:
                root_id = sub["id"]
                region_label = display_name_of(sub["label"], sub["name"], sub["id"])
        elif "pv" in row["id"]:
            pv = conn.execute(
                "SELECT id, name, label FROM asset WHERE customer_id = ? AND type = '空调末端楼宇' LIMIT 1",
                (cid,),
            ).fetchone()
            if pv:
                root_id = pv["id"]
                region_label = display_name_of(pv["label"], pv["name"], pv["id"])

    root_id = root_id or site_id or "asset-park-001"
    if not site_name and site_id:
        sr = conn.execute("SELECT name, label FROM asset WHERE id = ?", (site_id,)).fetchone()
        if sr:
            site_name = display_name_of(sr["label"], sr["name"], site_id)
    if not region_label and root_id:
        rr = conn.execute("SELECT name, label FROM asset WHERE id = ?", (root_id,)).fetchone()
        if rr:
            region_label = display_name_of(rr["label"], rr["name"], root_id)

    return {
        "siteId": site_id or root_id,
        "siteName": site_name or "冷热源综合场站",
        "rootId": root_id,
        "rootName": region_label or site_name or "全区总览",
    }


def _topology_card_from_dashboard_row(conn: Any, row: Any) -> Dict[str, Any]:
    cfg = json.loads(row["configuration"] or "{}")
    extra = cfg.get("ngxTopologyMeta") or {}
    sc = _resolve_instance_scope(conn, row, cfg)
    tid = row["tenant_id"]
    did = row["id"]
    style_pack = extra.get("stylePack") or "hvac-hud-v1@1.0.0"
    pack_id = extra.get("packId") or style_pack.split("@")[0]
    pack_ver = extra.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0")
    roots = extra.get("roots") or [sc["rootId"]]
    root_names = extra.get("rootNames") or [sc["rootName"]]
    default_glb_file = "shanxi_5th_hospital.glb" if "campus" in did else "tianjiao.glb"
    glb_obj = extra.get("glb") or {
        "objectKey": f"topology/{tid}/{did}/{default_glb_file}",
        "fileName": default_glb_file,
        "url": f"/models/{default_glb_file}",
    }
    return {
        "id": did,
        "name": row["title"],
        "siteId": extra.get("siteId") or sc["siteId"],
        "siteName": extra.get("siteName") or sc["siteName"],
        "viewType": extra.get("viewType") or "area",
        "description": cfg.get("meta", {}).get("description") or f"{sc['siteName']} · {sc['rootName']} 三维数字孪生场景",
        "customerId": row["customer_id"],
        "roots": roots,
        "rootNames": root_names,
        "packId": pack_id,
        "packVersion": pack_ver,
        "stylePack": style_pack,
        "sceneInstance": True,
        "publishState": extra.get("publishState") or "published",
        "templateId": row["source_template_id"] or "dash-tpl-energy-001",
        "templateVersion": extra.get("templateVersion") or "1.1.0",
        "glb": glb_obj,
    }


def build_default_ngx_scene_widgets(topology_id: str, auth: AuthContext) -> Dict[str, Any]:
    """
    Synthesize a rich, valid `SceneWidgetLayout` (`tianjiao-heat-pump` style) for `3d-ngx`
    when a scene instance has no custom `sceneWidgets` saved yet, so opening any scene in
    `TwinRuntimePage` or `StudioEditorPage` immediately displays live Heat Pump telemetry!
    """
    with get_conn() as conn:
        dash = conn.execute("SELECT * FROM dashboard WHERE id = ?", (topology_id,)).fetchone()
    if not dash:
        return {"schemaVersion": "1.0.0", "widgets": []}
    ctx = build_dashboard_runtime_context(topology_id, auth)
    title = dash["title"]
    scope_ref = {"kind": "topology", "topologyId": topology_id, "topologyName": title}

    heat_pumps = ctx.get("roles", {}).get("heat_pump_units", [])
    meters = ctx.get("roles", {}).get("inlet_meter", [])
    lead_hp_id = heat_pumps[0]["id"] if heat_pumps else None
    meter_id = meters[0]["id"] if meters else lead_hp_id

    widgets: List[Dict[str, Any]] = []
    if meter_id:
        widgets.append(
            {
                "id": "plant-power-kpi",
                "type": "metric-card",
                "x": 2,
                "y": 9,
                "w": 20.4,
                "h": 14,
                "title": "冷热站实时总功率",
                "scope": scope_ref,
                "slots": [
                    {
                        "key": "main",
                        "label": "实时总功率",
                        "telemetryKey": "power_total",
                        "unit": "kW",
                        "deviceId": meter_id,
                    }
                ],
            }
        )
    if heat_pumps:
        widgets.extend(
            [
                {
                    "id": "hp-water-list",
                    "type": "device-list",
                    "x": 2,
                    "y": 25,
                    "w": 20.4,
                    "h": 34,
                    "title": "风冷热泵出水温度监控",
                    "filterText": "热泵",
                    "scope": scope_ref,
                    "slots": [{"key": "value", "label": "板换出水温度", "telemetryKey": "water_out_temp", "unit": "℃"}],
                },
                {
                    "id": "hp-delta-t-kpi",
                    "type": "metric-card",
                    "x": 2,
                    "y": 61,
                    "w": 20.4,
                    "h": 14,
                    "title": "水侧换热温差 ΔT (2.8~8℃)",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "进出水温差",
                            "telemetryKey": "water_delta_t_c",
                            "unit": "℃",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-cop-kpi",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 9,
                    "w": 20.4,
                    "h": 14,
                    "title": "主机实时能效比 COP",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "实时 COP",
                            "telemetryKey": "cop",
                            "unit": "",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-discharge-kpi",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 25,
                    "w": 20.4,
                    "h": 14,
                    "title": "涡旋压缩机排气温度 (≤96℃)",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "排气温度",
                            "telemetryKey": "discharge_temp_c",
                            "unit": "℃",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-antifreeze-kpi",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 41,
                    "w": 20.4,
                    "h": 14,
                    "title": "冬季板换防冻安全裕度",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "防冻裕度",
                            "telemetryKey": "antifreeze_margin_c",
                            "unit": "K",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-load-compare",
                    "type": "bar-compare",
                    "x": 51,
                    "y": 76,
                    "w": 47,
                    "h": 20,
                    "title": "热泵主机群输出负荷率对比",
                    "filterText": "热泵",
                    "scope": scope_ref,
                    "slots": [{"key": "load", "label": "输出负荷率", "telemetryKey": "load_rate", "unit": "%"}],
                },
            ]
        )
    return {
        "schemaVersion": "1.0.0",
        "templateId": dash["source_template_id"] or "dash-tpl-energy-001",
        "templateVersion": 1,
        "widgets": widgets,
    }


# =============================================================================
# 1. Scene Templates API (`/api/energy/scene-templates*`, `/api/energy/scene-template-assets`)
# =============================================================================


@router.get("/energy/scene-templates")
def list_scene_templates(
    page: int = Query(default=0, ge=0),
    pageSize: Optional[int] = Query(default=None, ge=1, le=500),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Any:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard WHERE tenant_id = ? AND kind = 'template' ORDER BY updated_time DESC",
            (auth.tenant_id,),
        ).fetchall()
    cards = [_template_card_from_row(r, auth.tenant_id, include_keys=True) for r in rows]
    if pageSize is not None:
        sliced = cards[page * pageSize : (page + 1) * pageSize]
        return {"items": sliced, "data": sliced, "total": len(cards), "totalElements": len(cards)}
    return cards


@router.get("/energy/scene-template-options")
def list_scene_template_options(
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard WHERE tenant_id = ? AND kind = 'template' ORDER BY updated_time DESC",
            (auth.tenant_id,),
        ).fetchall()
    cards = [_template_card_from_row(r, auth.tenant_id, include_keys=False) for r in rows]
    return {"items": cards, "data": cards, "total": len(cards)}


@router.get("/energy/scene-templates/{template_id}")
def get_scene_template(template_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    return _template_card_from_row(row, auth.tenant_id, include_keys=(auth.role == UserRole.TENANT_ADMIN))


@router.post("/energy/scene-templates")
def create_scene_template(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    name = str(payload.get("name") or "新建风冷热泵三维模板").strip()
    desc = str(payload.get("description") or "").strip()
    tpl_ver = str(payload.get("templateVersion") or "1.0.0").strip()
    style_pack = str(payload.get("stylePack") or "hvac-hud-v1@1.0.0").strip()
    tpl_id = f"dash-tpl-{uuid.uuid4().hex[:8]}"
    ts = now_ms()

    widgets = (
        build_declarative_hydronic_antifreeze_widgets()
        if ("水力" in name or "防冻" in name)
        else build_declarative_compressor_diag_widgets()
        if ("压缩机" in name or "冷媒" in name)
        else build_declarative_hvac_pq_widgets()
    )
    glb_in = payload.get("glb")
    glb_key = (
        glb_in.get("objectKey")
        if isinstance(glb_in, dict) and glb_in.get("objectKey")
        else f"scene-template/{auth.tenant_id}/{tpl_id}/model.glb"
    )
    cfg = {
        "schemaVersion": "2.0.0",
        "meta": {"id": tpl_id, "name": name, "kind": "template", "readonly": True, "revision": 1, "description": desc},
        "scope": {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"},
        "interfaces": [],
        "runtime": {"layout": {"mode": "grid", "cols": 24, "rowHeight": 30, "width": 1920, "height": 1080}, "dataMode": "real", "activeSceneId": "scene-chiller-unit"},
        "dataSources": {"realBindings": [], "roleBindings": {}, "demoSnapshotRef": "snap-hospital-baseline", "historyWindowMs": 3600000, "timeOffsetMs": 0},
        "scene3d": {"activeSceneId": "scene-chiller-unit", "lruMaxScenes": 2, "scenes": [{"id": "scene-chiller-unit", "assetId": "template-root", "name": name, "modelType": "glb", "modelUrl": "/models/tianjiao.glb", "camera": {"position": [18, 12, 22], "target": [0, 1.8, 0], "fov": 42}, "spatialProxies": [], "overlays": []}]},
        "widgets": widgets,
        "ngxTemplateMeta": {
            "templateVersion": tpl_ver,
            "stylePack": style_pack,
            "packId": payload.get("packId") or style_pack.split("@")[0],
            "packVersion": payload.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0"),
            "glbObjectKey": glb_key,
            "glbFileName": (glb_in.get("fileName") if isinstance(glb_in, dict) else None) or "tianjiao.glb",
            "hasModel": True,
            "styleFiles": payload.get("styleFiles") or [],
            "textFiles": _default_template_markdown_files(name, desc),
        },
    }
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, NULL, ?, 'template', 1, NULL, 1, ?, ?)
            """,
            (tpl_id, auth.tenant_id, name, json.dumps(cfg, ensure_ascii=False), ts),
        )
        row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (tpl_id,)).fetchone()
    return _template_card_from_row(row, auth.tenant_id, include_keys=True)


@router.post("/energy/scene-templates/{template_id}")
def update_scene_template(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        meta = cfg.setdefault("meta", {})
        extra = cfg.setdefault("ngxTemplateMeta", {})
        new_title = str(payload["name"]).strip() if "name" in payload and payload["name"] is not None else row["title"]
        meta["name"] = new_title
        if "description" in payload and payload["description"] is not None:
            meta["description"] = str(payload["description"])
        for k in ("templateVersion", "stylePack", "packId", "packVersion", "styleFiles"):
            if k in payload and payload[k] is not None:
                extra[k] = payload[k]
        if isinstance(payload.get("glb"), dict) and payload["glb"].get("objectKey"):
            extra["glbObjectKey"] = payload["glb"]["objectKey"]
            extra["glbFileName"] = payload["glb"].get("fileName") or "model.glb"
            extra["hasModel"] = True
        next_rev = int(row["revision"] or 1) + 1
        meta["revision"] = next_rev
        conn.execute(
            "UPDATE dashboard SET title = ?, revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (new_title, next_rev, json.dumps(cfg, ensure_ascii=False), ts, template_id),
        )
        updated = conn.execute("SELECT * FROM dashboard WHERE id = ?", (template_id,)).fetchone()
    return _template_card_from_row(updated, auth.tenant_id, include_keys=True)


@router.delete("/energy/scene-templates/{template_id}")
def delete_scene_template(template_id: str, auth: AuthContext = Depends(require_tenant_admin)) -> Dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    return {"ok": True, "deleted": template_id}


def _build_runtime_contract_files(template_id: str, row: Any, cfg: Dict[str, Any]) -> Dict[str, str]:
    from app.services.topology_service import load_tb_core_dictionaries, query_tb_fault_codes
    from app.services.webcoding_service import list_widget_library

    tenant_id = row["tenant_id"] or "tenant-001"
    extra = cfg.get("ngxTemplateMeta") or {}
    is_campus = "campus" in template_id or "院区" in (row["title"] or "")
    style_pack_id = "campus-daynight-v1" if is_campus else "hvac-hud-v1"
    pack_def = next((p for p in STYLE_PACKS_CATALOG["packs"] if p["packId"] == style_pack_id), STYLE_PACKS_CATALOG["packs"][0])

    with get_conn() as conn:
        core_dict = load_tb_core_dictionaries(conn, tenant_id)
        fault_dict = query_tb_fault_codes(conn, tenant_id)
    widget_lib = list_widget_library(tenant_id)

    contracts: Dict[str, str] = {}
    if is_campus:
        contracts["scada3d-seed.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "templateId": template_id,
            "siteArchetype": "综合能源医院院区",
            "assets": [
                {"role": "site_root", "type": "综合能源园区", "label": "医院院区总览"},
                {"role": "chiller_station", "type": "冷热源机房", "label": "室外模块化风冷热泵机站", "drillDownTemplateId": "tpl-chiller-unit"},
                {"role": "power_room", "type": "高压配电室", "label": "后勤配电中心"},
                {"role": "hvac_Zone_buildings", "type": "空调末端楼宇", "buildings": ["门诊医技综合楼", "住院部主楼", "感染性疾病楼", "后勤保障楼"]},
            ],
            "semanticInterfaces": cfg.get("interfaces", []),
        }, ensure_ascii=False, indent=2)
        contracts["template.json"] = json.dumps({
            "schemaVersion": cfg.get("schemaVersion", "2.0.0"),
            "meta": cfg.get("meta", {}),
            "interfaces": cfg.get("interfaces", []),
            "runtime": cfg.get("runtime", {}),
            "scene3d": cfg.get("scene3d", {}),
            "widgets": cfg.get("widgets", []),
        }, ensure_ascii=False, indent=2)
        contracts["binding-plan.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "strategy": "semantic-role-auto-bind",
            "zeroHardcodedDeviceIds": True,
            "roleMappings": [
                {"role": "inlet_meter", "deviceType": "POWER_QUALITY_ANALYZER", "requiredKeys": ["power_total", "voltage_unbalance_pct", "thd_current_pct"]},
                {"role": "heat_pump_units", "deviceType": "HVAC_HEAT_PUMP", "cardinality": "1..N", "requiredKeys": ["water_in_temp", "water_out_temp", "water_delta_t_c", "load_rate", "cop"]},
                {"role": "circulating_pumps", "deviceType": "HVAC_PUMP", "cardinality": "1..N", "requiredKeys": ["freq_hz", "power_kw", "running"]},
            ],
        }, ensure_ascii=False, indent=2)
        contracts["scene-form.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "defaultViewType": "area",
            "stylePack": "campus-daynight-v1@1.0.0",
            "requireSiteSelection": True,
            "autoBindSubAssets": True,
        }, ensure_ascii=False, indent=2)
        contracts["object-binding.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "glbFile": "shanxi_5th_hospital.glb",
            "meshBindings": [
                {"nodePrefix": "Building_Outpatient", "label": "门诊医技综合楼", "hoverHighlight": "whole-building"},
                {"nodePrefix": "Building_Inpatient", "label": "住院部主楼", "hoverHighlight": "whole-building"},
                {"nodePrefix": "Building_Infection", "label": "感染性疾病楼", "hoverHighlight": "whole-building"},
                {"nodePrefix": "Station_HVAC_Chiller", "label": "室外风冷热泵冷热机站", "action": "drilldown-chiller-scene"},
                {"nodePrefix": "Pipe_Supply", "medium": "chilled_or_hot_supply", "color": "#C8312C"},
                {"nodePrefix": "Pipe_Return", "medium": "chilled_or_hot_return", "color": "#3E7CA6"},
            ],
        }, ensure_ascii=False, indent=2)
        contracts["scene-jumps.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "jumps": [
                {
                    "triggerNode": "Station_HVAC_Chiller",
                    "buttonLabel": "进入冷热机柜组",
                    "targetTemplateId": "tpl-chiller-unit",
                    "transition": {"engine": "webgl2-volumetric-assembly", "durationMs": 3000},
                }
            ],
        }, ensure_ascii=False, indent=2)

    contracts["style-pack.json"] = json.dumps({
        **pack_def,
        "lighting": {"keyLight": "#FFFFFF", "keyIntensity": 1.3, "skyAmbient": "#8A96A0", "toneMapping": "ACES", "exposure": 1.05, "fovDeg": 35 if not is_campus else 40},
        "hudViewport": {"clearColor": "#0B1728", "opaqueGroundSlab": False, "adaptiveBaseGrid": {"major": "#3B5A80", "minor": "#22344D"}},
        "transition3d": {"enabled": True, "durationMs": 3000, "mode": "webgl2-aiot-smart-assembly"},
    }, ensure_ascii=False, indent=2)
    contracts["dictionaries/core-dictionaries.json"] = json.dumps(core_dict, ensure_ascii=False, indent=2)
    contracts["dictionaries/fault-codes.json"] = json.dumps(fault_dict, ensure_ascii=False, indent=2)
    contracts["widgets-catalog.json"] = json.dumps({
        "schemaVersion": "1.0.0",
        "totalWidgets": len(widget_lib),
        "items": [
            {
                "id": w.get("id"),
                "title": w.get("title"),
                "track": w.get("track"),
                "category": w.get("category"),
                "slot": w.get("default_slot") or w.get("slot"),
                "description": w.get("description"),
            }
            for w in widget_lib
        ],
    }, ensure_ascii=False, indent=2)
    if is_campus:
        contracts["manifest.json"] = json.dumps({
            "packageFormat": "idt-twin-template-package/v1",
            "templateId": template_id,
            "templateName": row["title"],
            "templateVersion": extra.get("templateVersion") or "1.0.0",
            "skillName": "campus-hvac-3d-showcase",
            "pureGlb": True,
            "glbFileName": extra.get("glbFileName") or "shanxi_5th_hospital.glb",
        }, ensure_ascii=False, indent=2)
    return contracts


def _merged_template_text_files(template_id: str, row: Any, cfg: Dict[str, Any]) -> Dict[str, str]:
    defaults = _default_template_markdown_files(row["title"], cfg.get("meta", {}).get("description", ""), template_id)
    runtime_contracts = _build_runtime_contract_files(template_id, row, cfg)
    saved = dict((cfg.get("ngxTemplateMeta") or {}).get("textFiles") or {})
    merged = dict(defaults)
    for k, v in runtime_contracts.items():
        merged.setdefault(k, v)
    for k, v in saved.items():
        if k == "SKILL.md" and k in defaults and len(str(v)) < 1200 < len(defaults["SKILL.md"]):
            continue
        merged[k] = v
    return merged


@router.get("/energy/scene-templates/{template_id}/files")
def list_scene_template_files(template_id: str, auth: AuthContext = Depends(require_tenant_admin)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    cfg = json.loads(row["configuration"] or "{}")
    extra = cfg.get("ngxTemplateMeta") or {}
    text_files = _merged_template_text_files(template_id, row, cfg)
    ordered_keys = list(text_files.keys())
    files: List[Dict[str, Any]] = []
    for fname in ordered_keys:
        ext = Path(fname).suffix.lstrip(".").lower() or "md"
        content_bytes = len(text_files[fname].encode("utf-8"))
        if "SKILL" in fname or fname.startswith(("references/", "models/")) or "母本" in fname:
            kind = "skill"
        elif fname.startswith("dictionaries/"):
            kind = "dict"
        else:
            kind = "pack"
        files.append({
            "name": fname,
            "kind": kind,
            "ext": ext,
            "size": content_bytes,
            "editable": ext in {"md", "json", "css", "js", "txt", "svg", "html"},
        })
    is_campus = "campus" in template_id or "院区" in (row["title"] or "")
    if is_campus:
        cad_p = Path("/Volumes/Data/workspace/平面图/提取自空调机房改造图纸.pdf")
        if cad_p.is_file():
            files.append({
                "name": "提取自空调机房改造图纸.pdf",
                "kind": "pdf",
                "ext": "pdf",
                "size": cad_p.stat().st_size,
                "editable": False,
                "downloadUrl": "/docs/campus-cad-plan.pdf",
            })
    else:
        pdf_p = Path("/Volumes/Data/workspace/设备文档/30RBRQ065-750VHS 2026-04 开机运行维护手册.pdf")
        if pdf_p.is_file():
            files.append({
                "name": "30RBRQ065-750VHS 2026-04 开机运行维护手册.pdf",
                "kind": "pdf",
                "ext": "pdf",
                "size": pdf_p.stat().st_size,
                "editable": False,
                "downloadUrl": "/docs/30RBRQ065-750VHS-manual.pdf",
            })
    pq_pdf = Path("/Volumes/Data/workspace/设备文档/YDPQ200电能质量分析仪-雅达技术说明书.pdf")
    if pq_pdf.is_file():
        files.append({
            "name": "YDPQ200电能质量分析仪-雅达技术说明书.pdf",
            "kind": "pdf",
            "ext": "pdf",
            "size": pq_pdf.stat().st_size,
            "editable": False,
            "downloadUrl": "/docs/YDPQ200-manual.pdf",
        })
    glb_name = extra.get("glbFileName") or ("shanxi_5th_hospital.glb" if is_campus else "tianjiao.glb")
    glb_path = _resolve_builtin_glb_path(f"{template_id} {glb_name}")
    files.append({
        "name": glb_name,
        "kind": "glb",
        "ext": "glb",
        "size": glb_path.stat().st_size if glb_path.is_file() else 0,
        "editable": False,
        "downloadUrl": f"/models/{glb_name}",
    })
    return {"files": files}


@router.get("/energy/scene-templates/{template_id}/files/content")
def read_scene_template_file_content(
    template_id: str,
    name: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ext = Path(name).suffix.lstrip(".").lower()
    if ext in {"glb", "zip"}:
        raise HTTPException(status_code=400, detail="二进制模型或压缩包不支持文本在线编辑")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    cfg = json.loads(row["configuration"] or "{}")
    text_files = _merged_template_text_files(template_id, row, cfg)
    if name not in text_files:
        raise HTTPException(status_code=404, detail=f"File '{name}' not found in template")
    content = text_files[name]
    return {"name": name, "ext": ext or "md", "size": len(content.encode("utf-8")), "content": content}


@router.post("/energy/scene-templates/{template_id}/files/content")
def write_scene_template_file_content(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    content = str(payload.get("content") or "")
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        extra = cfg.setdefault("ngxTemplateMeta", {})
        text_files = extra.setdefault("textFiles", _default_template_markdown_files(row["title"], cfg.get("meta", {}).get("description", "")))
        text_files[name] = content
        conn.execute(
            "UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?",
            (json.dumps(cfg, ensure_ascii=False), now_ms(), template_id),
        )
    return {"ok": True, "size": len(content.encode("utf-8"))}


@router.post("/energy/scene-templates/{template_id}/files")
def create_scene_template_file(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    content = str(payload.get("content") or "")
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        extra = cfg.setdefault("ngxTemplateMeta", {})
        text_files = extra.setdefault("textFiles", _default_template_markdown_files(row["title"], cfg.get("meta", {}).get("description", "")))
        if name in text_files:
            raise HTTPException(status_code=409, detail=f"文件 '{name}' 已存在")
        text_files[name] = content
        conn.execute(
            "UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?",
            (json.dumps(cfg, ensure_ascii=False), now_ms(), template_id),
        )
    return {"ok": True, "size": len(content.encode("utf-8"))}


@router.get("/energy/scene-template-options/{template_id}/model")
def download_scene_template_model(template_id: str, auth: AuthContext = Depends(get_auth_context)) -> Response:
    with get_conn() as conn:
        row = conn.execute("SELECT configuration FROM dashboard WHERE id = ? AND kind = 'template'", (template_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Template not found")
    cfg = json.loads(row["configuration"] or "{}")
    glb_key = (cfg.get("ngxTemplateMeta") or {}).get("glbObjectKey") or f"scene-template/{auth.tenant_id}/{template_id}/model.glb"
    custom_file = _safe_obj_file(glb_key)
    if custom_file.exists():
        return FileResponse(custom_file, media_type="model/gltf-binary")
    fallback_p = _resolve_builtin_glb_path(f"{locals().get('template_id', '')} {locals().get('objectKey', '')}")
    if fallback_p.exists():
        return FileResponse(fallback_p, media_type="model/gltf-binary")
    raise HTTPException(status_code=404, detail="Model file not found")


async def _extract_uploaded_bytes(request: Request, default_name: str) -> Tuple[bytes, str]:
    raw_body = await request.body()
    ctype = request.headers.get("content-type", "")
    m = re.search(r"boundary=([^;]+)", ctype)
    if not m:
        return raw_body, default_name
    boundary = m.group(1).strip().strip('"').encode("latin-1")
    for part in raw_body.split(b"--" + boundary):
        if b"Content-Disposition" not in part:
            continue
        sep = b"\r\n\r\n" if b"\r\n\r\n" in part else b"\n\n"
        if sep not in part:
            continue
        head, content = part.split(sep, 1)
        if content.endswith(b"\r\n"):
            content = content[:-2]
        fn_match = re.search(rb'filename="([^"]+)"', head)
        fname = fn_match.group(1).decode("utf-8", errors="ignore") if fn_match else default_name
        return content, fname
    return raw_body, default_name


@router.post("/energy/scene-template-assets")
async def upload_scene_template_asset(
    request: Request,
    kind: str = Query(default="glb"),
    templateId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    raw, fname = await _extract_uploaded_bytes(request, "model.glb" if kind == "glb" else "pack.zip")
    obj_key = (
        f"scene-template/{auth.tenant_id}/{templateId}/{fname}"
        if templateId
        else f"scene-template/{auth.tenant_id}/inbox/{uuid.uuid4().hex[:10]}-{fname}"
    )
    dest = _safe_obj_file(obj_key)
    dest.write_bytes(raw)
    return {
        "ok": True,
        "kind": kind,
        "objectKey": obj_key,
        "fileName": fname,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


@router.get("/energy/scene-template-assets")
def download_scene_template_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Response:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        return FileResponse(custom, media_type="model/gltf-binary")
    fallback_p = _resolve_builtin_glb_path(f"{locals().get('template_id', '')} {locals().get('objectKey', '')}")
    if fallback_p.exists():
        return FileResponse(fallback_p, media_type="model/gltf-binary")
    raise HTTPException(status_code=404, detail=f"Asset '{objectKey}' not found")


@router.delete("/energy/scene-template-assets")
def delete_scene_template_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        custom.unlink()
    return {"ok": True, "deleted": objectKey}


# =============================================================================
# 2. Topologies & 3D Scene Instances API (`/api/energy/topologies*`, `/api/energy/topology-*`)
# =============================================================================


@router.get("/energy/topology-style-packs")
def get_topology_style_packs(auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    return STYLE_PACKS_CATALOG


@router.get("/energy/topologies/views")
def get_topology_views(auth: AuthContext = Depends(get_auth_context)) -> List[Dict[str, Any]]:
    return TOPOLOGY_VIEWS


@router.get("/energy/topologies/scope-options")
def get_topology_scope_options(
    siteId: str = Query(...),
    viewType: str = Query(default="area"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        site_row = conn.execute("SELECT * FROM asset WHERE id = ? AND tenant_id = ?", (siteId, auth.tenant_id)).fetchone()
        if not site_row:
            return {"viewType": viewType, "scopeLabel": "具体分区", "allLabel": "覆盖整个场站", "options": []}
        if auth.role == UserRole.CUSTOMER_USER and site_row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        site_name = display_name_of(site_row["label"], site_row["name"], siteId)
        child_rows = conn.execute(
            """
            SELECT a.* FROM relation r
            JOIN asset a ON a.id = r.to_id AND r.to_type = 'ASSET'
            WHERE r.from_id = ? AND r.from_type = 'ASSET' AND r.relation_type = 'Contains'
            ORDER BY a.id ASC
            """,
            (siteId,),
        ).fetchall()
    options: List[Dict[str, Any]] = [
        {"id": siteId, "name": f"{site_name}（全站总览）", "path": site_name, "type": site_row["type"], "level": 0}
    ]
    for ch in child_rows:
        if ch["type"] in INTERNAL_SYSTEM_ASSET_TYPES:
            continue
        cname = display_name_of(ch["label"], ch["name"], ch["id"])
        options.append({"id": ch["id"], "name": cname, "path": f"{site_name} / {cname}", "type": ch["type"], "level": 1})
    return {"viewType": viewType, "scopeLabel": "具体分区", "allLabel": "覆盖整个场站", "options": options}


@router.get("/energy/topologies")
def list_energy_topologies(
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=100, ge=1, le=500),
    siteId: Optional[str] = Query(default=None),
    customerId: Optional[str] = Query(default=None),
    sceneInstance: Optional[bool] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        if auth.role == UserRole.CUSTOMER_USER:
            eff_cid = auth.customer_id
        else:
            eff_cid = customerId

        site_clauses = ["tenant_id = ?", "type = '综合能源园区'"]
        site_params: List[Any] = [auth.tenant_id]
        if eff_cid:
            site_clauses.append("customer_id = ?")
            site_params.append(eff_cid)
        site_rows = conn.execute(f"SELECT id, name, label FROM asset WHERE {' AND '.join(site_clauses)} ORDER BY id", site_params).fetchall()
        sites = [{"id": s["id"], "name": display_name_of(s["label"], s["name"], s["id"])} for s in site_rows]

        dash_clauses = ["tenant_id = ?", "kind = 'instance'"]
        dash_params: List[Any] = [auth.tenant_id]
        if eff_cid:
            dash_clauses.append("customer_id = ?")
            dash_params.append(eff_cid)
        rows = conn.execute(f"SELECT * FROM dashboard WHERE {' AND '.join(dash_clauses)} ORDER BY updated_time DESC", dash_params).fetchall()
        cards = [_topology_card_from_dashboard_row(conn, r) for r in rows]

    if siteId:
        cards = [c for c in cards if c.get("siteId") == siteId]
    if sceneInstance is False:
        cards = []
    total = len(cards)
    sliced = cards[page * pageSize : (page + 1) * pageSize]
    return {"sites": sites, "items": sliced, "data": sliced, "total": total, "totalElements": total}


@router.post("/energy/topologies")
def create_energy_topology(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ts = now_ms()
    site_id = str(payload.get("siteId") or payload.get("site_id") or "asset-park-001").strip()
    name = str(payload.get("name") or payload.get("title") or "新建风冷热泵三维场景").strip()
    roots = payload.get("roots") or ([payload.get("root_asset_id")] if payload.get("root_asset_id") else [site_id])
    root_id = str(roots[0]) if roots else site_id
    tpl_id = str(payload.get("templateId") or payload.get("template_id") or "tpl-chiller-unit").strip()
    default_sc = "scene-sx5h-campus" if "campus" in tpl_id else "scene-chiller-unit"
    active_scene_id = str(payload.get("activeSceneId") or payload.get("active_scene_id") or default_sc).strip()
    new_id = f"inst-{uuid.uuid4().hex[:8]}"

    with get_conn() as conn:
        site_row = conn.execute("SELECT * FROM asset WHERE id = ?", (site_id,)).fetchone()
        cid = str(payload.get("customerId") or payload.get("customer_id") or (site_row["customer_id"] if site_row else None) or "customer-001")

        tpl_row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND kind = 'template'", (tpl_id,)).fetchone()
        if not tpl_row:
            tpl_row = conn.execute("SELECT * FROM dashboard WHERE kind = 'template' ORDER BY updated_time DESC LIMIT 1").fetchone()
        base_cfg = json.loads(tpl_row["configuration"]) if tpl_row else {"schemaVersion": "2.0.0", "widgets": build_declarative_hvac_pq_widgets()}

        site_name = str(payload.get("siteName") or payload.get("site_name") or (display_name_of(site_row["label"], site_row["name"], site_id) if site_row else site_id))
        root_row = conn.execute("SELECT * FROM asset WHERE id = ?", (root_id,)).fetchone()
        root_name = str(payload.get("regionLabel") or payload.get("region") or (display_name_of(root_row["label"], root_row["name"], root_id) if root_row else site_name))

        seed_cfg = copy.deepcopy(base_cfg)
        seed_cfg["meta"] = {
            **(seed_cfg.get("meta") or {}),
            "id": new_id,
            "name": name,
            "kind": "instance",
            "readonly": False,
            "revision": 1,
            "sourceTemplateId": tpl_id,
        }
        bound_cfg, bind_report = auto_bind_instance_to_topology(
            conn=conn,
            cfg=seed_cfg,
            tenant_id=auth.tenant_id,
            customer_id=cid,
            site_id=site_id,
            root_asset_id=root_id,
            region_label=root_name,
            active_scene_id=active_scene_id,
        )
        style_pack = str(payload.get("stylePack") or "hvac-hud-v1@1.0.0")
        chosen_sc = ((bound_cfg.get("scene3d") or {}).get("scenes") or [{}])[0]
        resolved_murl = str(chosen_sc.get("modelUrl") or ("/models/shanxi_5th_hospital.glb" if active_scene_id == "scene-sx5h-campus" else "/models/tianjiao.glb"))
        resolved_fname = Path(resolved_murl).name or "tianjiao.glb"
        bound_cfg["ngxTopologyMeta"] = {
            "siteId": site_id,
            "siteName": site_name,
            "viewType": payload.get("viewType") or "area",
            "roots": [root_id],
            "rootNames": [root_name],
            "stylePack": style_pack,
            "packId": payload.get("packId") or style_pack.split("@")[0],
            "packVersion": payload.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0"),
            "publishState": payload.get("publishState") or "published",
            "templateVersion": payload.get("templateVersion") or "1.0.0",
            "glb": payload.get("glb") or {
                "objectKey": f"topology/{auth.tenant_id}/{new_id}/{resolved_fname}",
                "fileName": resolved_fname,
                "url": resolved_murl,
            },
        }
        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, 'instance', 0, ?, 1, ?, ?)
            """,
            (new_id, auth.tenant_id, cid, name, tpl_id, json.dumps(bound_cfg, ensure_ascii=False), ts),
        )
        created_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (new_id,)).fetchone()
        card = _topology_card_from_dashboard_row(conn, created_row)
        card["title"] = name
        card["auto_bind_report"] = bind_report
        return card


@router.get("/energy/topologies/{topology_id}")
def get_energy_topology_graph(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        card = _topology_card_from_dashboard_row(conn, row)
        fallback_devs = (
            conn.execute("SELECT id, name, label FROM device WHERE customer_id = ? ORDER BY id", (row["customer_id"],)).fetchall()
            if row["customer_id"]
            else []
        )
    ctx = build_dashboard_runtime_context(topology_id, auth)
    nodes: List[Dict[str, Any]] = []
    for dev_id, dmeta in ctx.get("devices", {}).items():
        nodes.append(
            {
                "id": dev_id,
                "name": dmeta.get("displayName") or dmeta.get("name") or dev_id,
                "label": dmeta.get("displayName") or dev_id,
                "entityType": "DEVICE",
                "entityId": dev_id,
            }
        )
    if not nodes:
        for dr in fallback_devs:
            nodes.append(
                {
                    "id": dr["id"],
                    "name": display_name_of(dr["label"], dr["name"], dr["id"]),
                    "label": display_name_of(dr["label"], dr["name"], dr["id"]),
                    "entityType": "DEVICE",
                    "entityId": dr["id"],
                }
            )
    return {**card, "nodes": nodes}


@router.post("/energy/topologies/{topology_id}")
def update_energy_topology(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        extra = cfg.setdefault("ngxTopologyMeta", {})
        new_title = str(payload["name"]).strip() if "name" in payload and payload["name"] is not None else row["title"]
        cfg.setdefault("meta", {})["name"] = new_title
        for k in ("viewType", "roots", "packId", "packVersion", "stylePack", "publishState", "glb", "styleFiles"):
            if k in payload and payload[k] is not None:
                extra[k] = payload[k]
        if "roots" in payload and isinstance(payload["roots"], list) and payload["roots"]:
            rid = str(payload["roots"][0])
            r_asset = conn.execute("SELECT name, label FROM asset WHERE id = ?", (rid,)).fetchone()
            if r_asset:
                extra["rootNames"] = [display_name_of(r_asset["label"], r_asset["name"], rid)]
        conn.execute(
            "UPDATE dashboard SET title = ?, revision = revision + 1, configuration = ?, updated_time = ? WHERE id = ?",
            (new_title, json.dumps(cfg, ensure_ascii=False), ts, topology_id),
        )
        updated = conn.execute("SELECT * FROM dashboard WHERE id = ?", (topology_id,)).fetchone()
        return _topology_card_from_dashboard_row(conn, updated)


@router.delete("/energy/topologies/{topology_id}")
def delete_energy_topology(topology_id: str, auth: AuthContext = Depends(require_tenant_admin)) -> Dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'instance'", (topology_id, auth.tenant_id))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
    return {"ok": True, "deleted": topology_id}


@router.post("/energy/topology-assets")
async def upload_topology_asset(
    request: Request,
    kind: str = Query(default="glb"),
    siteId: Optional[str] = Query(default=None),
    topologyId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    raw, fname = await _extract_uploaded_bytes(request, "model.glb" if kind == "glb" else "pack.zip")
    scope_seg = topologyId or siteId or "inbox"
    obj_key = f"topology/{auth.tenant_id}/{scope_seg}/{fname}"
    dest = _safe_obj_file(obj_key)
    dest.write_bytes(raw)
    return {
        "ok": True,
        "kind": kind,
        "objectKey": obj_key,
        "fileName": fname,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


@router.get("/energy/topology-assets")
def download_topology_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Response:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        return FileResponse(custom, media_type="model/gltf-binary")
    fallback_p = _resolve_builtin_glb_path(f"{locals().get('template_id', '')} {locals().get('objectKey', '')}")
    if fallback_p.exists():
        return FileResponse(fallback_p, media_type="model/gltf-binary")
    raise HTTPException(status_code=404, detail=f"Topology asset '{objectKey}' not found")


@router.delete("/energy/topology-assets")
def delete_topology_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        custom.unlink()
    return {"ok": True, "deleted": objectKey}


# =============================================================================
# 3. Site Comprehensive Energy Rollup (`/api/energy/comprehensive`) & AI Chat (`/api/ngx/ai/chat`)
# =============================================================================


@router.get("/energy/comprehensive")
def get_site_comprehensive_energy(
    siteId: str = Query(...),
    gran: str = Query(default="day"),
    from_ts: Optional[int] = Query(default=None, alias="from"),
    to_ts: Optional[int] = Query(default=None, alias="to"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """
    `guard-energy` `GET /api/energy/comprehensive`:
    Provides cold/hot plant electricity usage (kWh), standard coal equivalent (tce),
    tariff cost, and per-device breakdown for `useSiteEnergyStats` & `useEnergyRollup`.
    """
    now = now_ms()
    t_end = to_ts or now
    t_start = from_ts or (t_end - 29 * 86_400_000)
    if (t_end - t_start) > 367 * 86_400_000:
        raise HTTPException(status_code=400, detail="查询时间跨度不能超过 366 天")

    with get_conn() as conn:
        site_row = conn.execute("SELECT * FROM asset WHERE id = ?", (siteId,)).fetchone()
        cid = site_row["customer_id"] if site_row else auth.customer_id
        if auth.role == UserRole.CUSTOMER_USER and cid and cid != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        dev_rows = conn.execute(
            "SELECT id, name, type, label FROM device WHERE customer_id = ? ORDER BY id",
            (cid or "customer-001",),
        ).fetchall()

    is_park2 = siteId == "asset-park-002" or cid == "customer-002"
    base_hourly_kwh = 245.0 if is_park2 else 158.0
    unit_price = 0.86 if is_park2 else 0.79

    step_ms = (
        3_600_000
        if gran == "hour"
        else 86_400_000
        if gran == "day"
        else 30 * 86_400_000
        if gran == "month"
        else 365 * 86_400_000
    )
    hours_per_bucket = step_ms / 3_600_000
    bucket_count = max(1, min(60, int((t_end - t_start) // step_ms) + 1))

    series: List[Dict[str, Any]] = []
    total_kwh = 0.0
    for idx in range(bucket_count):
        bts = t_start + idx * step_ms
        d_obj = dt.datetime.fromtimestamp(bts / 1000.0)
        b_label = (
            d_obj.strftime("%m-%d %H:00")
            if gran == "hour"
            else d_obj.strftime("%Y-%m-%d")
            if gran == "day"
            else d_obj.strftime("%Y-%m")
            if gran == "month"
            else d_obj.strftime("%Y")
        )
        wave = 1.0 + 0.22 * math.sin(idx * 0.65) + 0.08 * math.cos(idx * 1.3)
        elec_kwh = round(base_hourly_kwh * hours_per_bucket * wave, 1)
        tce = round(elec_kwh * 0.1229 / 1000.0, 4)
        total_kwh += elec_kwh
        series.append({"bucket": b_label, "tce": tce, "byKind": {"elec": elec_kwh}})

    total_kwh = round(total_kwh, 1)
    total_tce = round(total_kwh * 0.1229 / 1000.0, 3)
    total_cost = round(total_kwh * unit_price, 2)
    total_co2 = round(total_kwh * 0.5703 / 1000.0, 3)

    hp_devs = [d for d in dev_rows if d["type"] == "HVAC_HEAT_PUMP"]
    aux_devs = [d for d in dev_rows if d["type"] in ("HVAC_PUMP", "HVAC_FAN")]
    counted_devs = hp_devs + aux_devs
    weights = [3.0 if d["type"] == "HVAC_HEAT_PUMP" else 0.7 for d in counted_devs] or [1.0]
    w_sum = sum(weights)

    device_stats: List[Dict[str, Any]] = []
    for d, w in zip(counted_devs, weights):
        d_kwh = round(total_kwh * (w / w_sum), 1)
        device_stats.append(
            {
                "id": d["id"],
                "name": d["name"],
                "label": display_name_of(d["label"], d["name"], d["id"]),
                "kind": "elec",
                "kindName": "电力",
                "unit": "kW·h",
                "usage": d_kwh,
                "tce": round(d_kwh * 0.1229 / 1000.0, 4),
                "cost": round(d_kwh * unit_price, 2),
                "virtual": False,
                "counted": True,
            }
        )

    return {
        "siteId": siteId,
        "from": t_start,
        "to": t_end,
        "granularity": gran,
        "kpi": {
            "tce": total_tce,
            "cost": total_cost,
            "co2": total_co2,
            "deviceCount": len(device_stats),
        },
        "byKind": [
            {
                "code": "elec",
                "name": "电力",
                "unit": "kW·h",
                "usage": total_kwh,
                "tce": total_tce,
                "co2": total_co2,
                "cost": total_cost,
                "pct": 100.0,
            }
        ],
        "series": series,
        "devices": device_stats,
        "warnings": ["平台年度窗口上限为 366 天"] if gran == "year" else [],
    }


@router.post("/ngx/ai/chat")
def ngx_ai_chat_bridge(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """
    `3d-ngx` Studio Editor AI Bridge (`POST /api/ngx/ai/chat`):
    Authenticates `TENANT_ADMIN` via `X-Authorization` and returns grounded Heat Pump
    layout planning actions or diagnostic answers.
    """
    messages = payload.get("messages") or []
    last_user = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = str(m.get("content") or "").strip()
            break

    actions: List[Dict[str, Any]] = []
    if any(k in last_user for k in ("标题", "改名", "重命名")):
        actions.append({"op": "set-title", "title": "风冷热泵冷热站运行诊断总览"})
        reply = "已为你规划整屏标题更新方案，确认后即可应用到当前场景布局。"
    elif any(k in last_user for k in ("温差", "压降", "防冻", "排气", "新增", "加")):
        actions.append(
            {
                "op": "add-widget",
                "widget": {
                    "id": f"ai-hp-{uuid.uuid4().hex[:5]}",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 57,
                    "w": 20.4,
                    "h": 14,
                    "title": "水侧板换压降 (40~85kPa)",
                    "slots": [{"key": "main", "label": "板换水侧压降", "telemetryKey": "water_pressure_drop_kpa", "unit": "kPa"}],
                },
            }
        )
        reply = "已依据风冷热泵手册 §9 水侧压降包络（40~85 kPa，上限 100 kPa）规划新增「水侧板换压降」监测卡片，请确认预览方案。"
    else:
        reply = (
            "已连接风冷热泵标准点位与手册 §18 故障码字典。你可以直接让我：\n"
            "• 新增水侧进出水温差 ΔT、板换压降或冬季防冻裕度卡片\n"
            "• 调整整屏标题或优化主机群负荷对比布局"
        )
    return {"content": reply, "actions": actions}


@router.get("/energy/site-devices")
def list_energy_site_devices(
    siteId: str = Query(...),
    pageSize: int = Query(default=200, ge=1, le=500),
    page: int = Query(default=0, ge=0),
    nameFilter: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """`guard-energy` `GET /api/energy/site-devices` (`packages/data-adapter/src/list-realtime.ts`)."""
    with get_conn() as conn:
        site_row = conn.execute("SELECT id, customer_id FROM asset WHERE id = ? AND tenant_id = ?", (siteId, auth.tenant_id)).fetchone()
        if site_row and site_row["customer_id"]:
            rows = conn.execute(
                "SELECT id, name, label FROM device WHERE tenant_id = ? AND customer_id = ? ORDER BY id",
                (auth.tenant_id, site_row["customer_id"]),
            ).fetchall()
        else:
            rows = conn.execute("SELECT id, name, label FROM device WHERE tenant_id = ? ORDER BY id", (auth.tenant_id,)).fetchall()
    if nameFilter:
        kw = nameFilter.strip().lower()
        rows = [r for r in rows if kw in f"{r['label'] or ''} {r['name'] or ''}".lower()]
    sliced = rows[page * pageSize : (page + 1) * pageSize]
    has_next = (page + 1) * pageSize < len(rows)
    return {
        "data": [{"id": r["id"], "name": display_name_of(r["label"], r["name"], r["id"])} for r in sliced],
        "hasNext": has_next,
        "truncated": False,
    }


@router.get("/energy/scene-catalog")
def get_energy_scene_catalog(auth: AuthContext = Depends(get_auth_context)) -> List[Dict[str, Any]]:
    from app.services.topology_service import get_scene_catalog
    _ = auth
    return get_scene_catalog()


@router.post("/energy/scene-catalog/upload")
async def upload_scene_catalog_glb(
    request: Request,
    label: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.topology_service import get_scene_catalog, register_custom_scene_model

    raw, orig_fname = await _extract_uploaded_bytes(request, "custom_scene.glb")
    clean_orig = Path(orig_fname or "custom_scene.glb").name
    lower_name = clean_orig.lower()
    if lower_name.endswith((".splat", ".ply", ".sog", ".ksplat")):
        raise HTTPException(status_code=400, detail="已禁用高斯泼溅 (.splat/.ply) 格式，平台仅支持标准二进制 .glb 三维模型")
    if not lower_name.endswith(".glb"):
        raise HTTPException(status_code=400, detail="请上传 .glb 格式的标准二进制三维模型文件")
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise HTTPException(status_code=400, detail="无效的 .glb 二进制文件头（缺少 glTF 2.0 魔数标识）")
    max_bytes = int(STYLE_PACKS_CATALOG.get("maxBytes") or (48 * 1024 * 1024))
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"模型体积超出上限 ({max_bytes // (1024 * 1024)} MB)")

    sha = hashlib.sha256(raw).hexdigest()[:10]
    disk_name = f"custom-{sha}.glb"
    disk_path = _object_store_dir() / disk_name
    disk_path.write_bytes(raw)

    stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", Path(clean_orig).stem).strip("_") or "custom_model"
    safe_fname = f"{stem}.glb"
    size_mb = len(raw) / (1024 * 1024)
    size_str = f"{size_mb:.2f} MB" if size_mb >= 1.0 else f"{max(1, len(raw) // 1024)} KB"
    disp_title = (label or "").strip() or stem
    entry: Dict[str, Any] = {
        "id": f"scene-custom-{sha}",
        "name": f"{disp_title} (上传 GLB · {size_str})",
        "fileName": safe_fname,
        "diskFile": disk_name,
        "size": len(raw),
        "builtin": False,
        "modelType": "glb",
        "splatUrl": "",
        "modelUrl": f"/api/energy/custom-models/{sha}/{safe_fname}",
        "camera": {"position": [0.0, 18.0, 36.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
        "uploadedTime": now_ms(),
    }
    register_custom_scene_model(entry)
    return {"ok": True, "scene": entry, "catalog": get_scene_catalog()}


@router.get("/energy/custom-models/{model_hash}/{filename}")
def serve_custom_catalog_glb(model_hash: str, filename: str) -> Response:
    _ = filename
    if not re.fullmatch(r"[0-9a-f]{8,24}", model_hash):
        raise HTTPException(status_code=400, detail="Invalid model hash")
    fp = _object_store_dir() / f"custom-{model_hash}.glb"
    if not fp.is_file():
        raise HTTPException(status_code=404, detail="Custom GLB model not found")
    return FileResponse(fp, media_type="model/gltf-binary")


@router.delete("/energy/scene-catalog/{scene_id}")
def delete_custom_catalog_glb(
    scene_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.topology_service import get_scene_catalog, remove_custom_scene_model
    _ = auth
    if scene_id in {"scene-sx5h-campus", "scene-chiller-unit"}:
        raise HTTPException(status_code=400, detail="平台内置基线模型不可删除")
    removed = remove_custom_scene_model(scene_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"未找到自定义模型 '{scene_id}'")
    disk_name = removed.get("diskFile")
    if disk_name:
        fp = _object_store_dir() / str(disk_name)
        if fp.is_file():
            fp.unlink()
    return {"ok": True, "deleted": scene_id, "catalog": get_scene_catalog()}


@router.get("/energy/topologies/{topology_id}/config")
def get_energy_topology_config(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
    if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return {
        "id": row["id"],
        "tenant_id": row["tenant_id"],
        "customer_id": row["customer_id"],
        "title": row["title"],
        "kind": row["kind"],
        "readonly": bool(row["readonly"]),
        "source_template_id": row["source_template_id"],
        "revision": row["revision"],
        "updated_time": row["updated_time"],
        "configuration": json.loads(row["configuration"] or "{}"),
    }


@router.get("/energy/topologies/{topology_id}/runtime-context")
def get_energy_topology_runtime_context(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    return build_dashboard_runtime_context(topology_id, auth)


@router.get("/energy/topologies/{topology_id}/snapshot")
def get_energy_topology_snapshot(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard_snapshot WHERE dashboard_id = ? ORDER BY created_time DESC LIMIT 1", (topology_id,)).fetchone()
    if row:
        return {"id": row["id"], "dashboard_id": topology_id, "snapshot_type": row["snapshot_type"], "payload": json.loads(row["payload"] or "{}"), "created_time": row["created_time"]}
    return {"id": f"snap-{topology_id}", "dashboard_id": topology_id, "snapshot_type": "demo", "payload": {"capturedAt": ts, "mode": "demo", "entities": {}}, "created_time": ts}


@router.post("/energy/topologies/{topology_id}/data-mode")
def post_energy_topology_data_mode(
    topology_id: str,
    dataMode: str = Query(default="real"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT configuration FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        cfg.setdefault("runtime", {})["dataMode"] = dataMode
        conn.execute("UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?", (json.dumps(cfg, ensure_ascii=False), now_ms(), topology_id))
    return {"id": topology_id, "dataMode": dataMode}


@router.post("/energy/scene-templates/{template_id}/clone")
def clone_energy_scene_template(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    created = create_energy_topology(
        payload={
            "name": payload.get("title") or payload.get("name") or "新建冷热源三维场景",
            "customerId": payload.get("customer_id") or payload.get("customerId") or "customer-001",
            "siteId": payload.get("site_id") or payload.get("siteId") or "asset-park-001",
            "roots": [payload.get("root_asset_id") or "asset-park-001"],
            "templateId": template_id,
            "sceneInstance": True,
        },
        auth=auth,
    )
    return get_energy_topology_config(created["id"], auth)
