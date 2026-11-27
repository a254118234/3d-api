from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.db import get_conn
from app.models.dashboard import AiProposalResponse, JsonPatchOp
from app.services.patch_service import preview_patch


def _infer_target_slot(text: str, default_slot: str) -> str:
    if any(k in text for k in ("放右", "右侧", "右栏", "右边", "移到右", "调到右")):
        return "right"
    if any(k in text for k in ("放左", "左侧", "左栏", "左边", "移到左", "调到左")):
        return "left"
    return default_slot


def _synthesize_patch_from_prompt(
    prompt: str,
    cfg: Dict[str, Any],
    vfs_focus_path: Optional[str] = None,
) -> Tuple[List[JsonPatchOp], str, str]:
    """
    L1 Declarative Orchestration Planner (Zero Hardcoded Device IDs, Pure Heat Pump & Plant Focus):
    Generates RFC 6902 JSON Patch operations over `DashboardConfig`.
    """
    text = prompt.strip()
    lower = text.lower()
    ops: List[JsonPatchOp] = []
    reasons: List[str] = []

    # 1. Data mode switch (demo / real)
    if any(k in lower for k in ("demo", "演示模式", "演示态", "离线快照", "静态快照")):
        ops.append(JsonPatchOp(op="replace", path="/runtime/dataMode", value="demo"))
        reasons.append("将 runtime.dataMode 切换为 demo（静态快照演示态）")
    elif any(k in lower for k in ("real", "业务模式", "业务态", "实时遥测", "实时模式")):
        ops.append(JsonPatchOp(op="replace", path="/runtime/dataMode", value="real"))
        reasons.append("将 runtime.dataMode 切换为 real（实时遥测业务态）")

    # 2. Active 3D scene switch
    scenes = cfg.get("scene3d", {}).get("scenes", [])
    if any(k in lower for k in ("冷机", "热泵机房", "风冷热泵机房", "机房场景", "chiller")):
        target = next((s["id"] for s in scenes if "chiller" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（冷热源热泵机房）")
    elif any(k in lower for k in ("配电室", "电房", "变电所", "substation")):
        target = next((s["id"] for s in scenes if "substation" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（冷热站配电间）")
    elif any(k in lower for k in ("glb", "三维模型", "冷热站模型")):
        target = next((s["id"] for s in scenes if "glb" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（GLB 实景三维模型）")
    elif any(k in lower for k in ("全景", "鸟瞰", "园区场景", "park", "hospital")):
        target = next((s["id"] for s in scenes if "park" in s["id"] or "hospital" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（园区全景）")

    # 3. Rename dashboard title
    rename_match = re.search(r"(?:改名为|重命名为|标题改为|rename\s+to)\s*[「\"'“]?([^」\"'”\n]+)[」\"'”]?", text, re.IGNORECASE)
    if rename_match:
        new_name = rename_match.group(1).strip()
        ops.append(JsonPatchOp(op="replace", path="/meta/name", value=new_name))
        reasons.append(f"将大屏名称更新为「{new_name}」")

    # 4. Move an existing widget to left / right column
    widgets = cfg.get("widgets", [])
    if any(k in text for k in ("移到左", "放到左", "调到左", "移到右", "放到右", "调到右")):
        dest_slot = "left" if any(k in text for k in ("移到左", "放到左", "调到左")) else "right"
        matched_idx = None
        for i, w in enumerate(widgets):
            w_title = str(w.get("title", ""))
            w_type = str(w.get("type", ""))
            if (
                ("告警" in text and ("告警" in w_title or "alarm" in w_type))
                or ("趋势" in text and ("趋势" in w_title or "trend" in w_type))
                or (("分项" in text or "柱" in text) and ("分项" in w_title or "bars" in w_type))
                or ("负载" in text and ("负载" in w_title or "gauge" in w_type))
                or ("群控" in text and "群控" in w_title)
                or ("受控" in text and "受控" in w_title)
            ):
                matched_idx = i
                break
        if matched_idx is not None:
            ops.append(JsonPatchOp(op="replace", path=f"/widgets/{matched_idx}/slot", value=dest_slot))
            reasons.append(f"将卡片「{widgets[matched_idx].get('title')}」移动至{'左' if dest_slot == 'left' else '右'}侧栏")

    # 5. Remove any base or custom widget
    if any(k in lower for k in ("删除", "移除", "去掉", "隐藏", "remove widget")):
        rem_idx = None
        for i in range(len(widgets) - 1, -1, -1):
            w = widgets[i]
            wt = str(w.get("title", ""))
            wtype = str(w.get("type", ""))
            if ("分项" in text or "柱" in text) and ("分项" in wt or "bars" in wtype):
                rem_idx = i
                break
            if "趋势" in text and ("趋势" in wt or "trend" in wtype):
                rem_idx = i
                break
            if "告警" in text and ("告警" in wt or "alarm" in wtype):
                rem_idx = i
                break
            if ("热泵" in text or "空调" in text or "群控" in text) and ("冷热源" in wt or "热泵" in wt or "hvac" in wtype):
                rem_idx = i
                break
            if "负载" in text and ("负载" in wt or "gauge" in wtype):
                rem_idx = i
                break
        if rem_idx is None:
            ai_indices = [i for i, w in enumerate(widgets) if str(w.get("id", "")).startswith("w-ai-")]
            if ai_indices:
                rem_idx = ai_indices[-1]
        if rem_idx is not None:
            title = widgets[rem_idx].get("title", widgets[rem_idx].get("id"))
            ops.append(JsonPatchOp(op="remove", path=f"/widgets/{rem_idx}"))
            reasons.append(f"从声明式布局中移除卡片「{title}」")

    # 6. Add declarative semantic-role bound widgets (Heat Pump Hydronic / Antifreeze / Refrigerant / Faults + Plant)
    if any(
        k in lower
        for k in (
            "新增", "添加", "增加", "加一个", "恢复", "add widget", "add kpi", "告警卡片",
            "水力", "温差", "压降", "防冻", "乙二醇", "冷媒", "ipm", "故障码", "三相", "不平衡", "需量", "排气", "cop", "水温", "水泵",
        )
    ):
        added_widgets: List[Dict[str, Any]] = []
        if any(k in lower for k in ("温差", "压降", "水力")):
            slot = _infer_target_slot(text, "left")
            added_widgets.append(
                {
                    "id": f"w-ai-{uuid.uuid4().hex[:6]}",
                    "type": "hvac-hydronic-envelope-card",
                    "title": "水侧换热温差 ΔT 与板换压降包络",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 7, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units"],
                    "props": {"slot": slot, "deltaTMin": 2.8, "deltaTMax": 8.0, "dpRange": [40.0, 85.0]},
                }
            )
            reasons.append("新增声明式「水侧换热温差 ΔT 与板换压降包络」卡片（绑定角色 heat_pump_units）")
        if any(k in lower for k in ("防冻", "乙二醇")):
            slot = _infer_target_slot(text, "left")
            added_widgets.append(
                {
                    "id": f"w-ai-{uuid.uuid4().hex[:6]}",
                    "type": "hvac-antifreeze-guard-card",
                    "title": "板换冬季防冻裕度与乙二醇校核",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 6, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units", "env_sensor"],
                    "props": {"slot": slot, "minMarginK": 5.0},
                }
            )
            reasons.append("新增声明式「板换冬季防冻裕度与乙二醇校核」卡片")
        if any(k in lower for k in ("冷媒", "吸排气", "ipm", "驱动")):
            slot = _infer_target_slot(text, "right")
            added_widgets.append(
                {
                    "id": f"w-ai-{uuid.uuid4().hex[:6]}",
                    "type": "compressor-refrigerant-card",
                    "title": "冷媒吸排气压力与变频 IPM 诊断",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 7, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units"],
                    "props": {"slot": slot, "hpLimitKpa": 4200.0, "ipmLimitC": 98.0},
                }
            )
            reasons.append("新增声明式「冷媒吸排气压力与变频 IPM 诊断」卡片")
        if any(k in lower for k in ("故障码", "手册诊断", "手册故障")):
            slot = _infer_target_slot(text, "right")
            added_widgets.append(
                {
                    "id": f"w-ai-{uuid.uuid4().hex[:6]}",
                    "type": "manual-fault-diagnostic-card",
                    "title": "风冷热泵手册故障码诊断指引",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 7, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units"],
                    "props": {"slot": slot, "defaultPreviewCode": "SW754"},
                }
            )
            reasons.append("新增声明式「风冷热泵手册故障码诊断指引」卡片")
        if added_widgets:
            for w_item in added_widgets:
                ops.append(JsonPatchOp(op="add", path="/widgets/-", value=w_item))
        else:
            wid = f"w-ai-{uuid.uuid4().hex[:6]}"
            if any(k in lower for k in ("三相", "相电压", "对称")):
                slot = _infer_target_slot(text, "left")
                widget = {
                    "id": wid,
                    "type": "three-phase-balance-card",
                    "title": "三相电压与电流对称监测",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 6, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["inlet_meter"],
                    "props": {"slot": slot, "role": "inlet_meter"},
                }
                reasons.append(f"在{'左' if slot == 'left' else '右'}侧新增声明式「三相电压与电流对称监测」卡片（绑定角色 inlet_meter）")
            elif any(k in lower for k in ("不平衡", "unbalance")):
                slot = _infer_target_slot(text, "left")
                widget = {
                    "id": wid,
                    "type": "kpi-card",
                    "title": "供电三相电压不平衡度",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 5, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["inlet_meter"],
                    "props": {"slot": slot, "role": "inlet_meter", "metricKey": "voltage_unbalance_pct", "unit": "%", "precision": 2, "accentColor": "#ef4444"},
                }
                reasons.append("新增声明式「供电三相电压不平衡度」监测卡片（手册限值 < 2.0%）")
            elif any(k in lower for k in ("需量", "demand")):
                slot = _infer_target_slot(text, "left")
                widget = {
                    "id": wid,
                    "type": "kpi-card",
                    "title": "冷热站实时用电需量",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 5, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["inlet_meter"],
                    "props": {"slot": slot, "role": "inlet_meter", "metricKey": "realtime_demand_kw", "unit": "kW", "precision": 1, "accentColor": "#38bdf8"},
                }
                reasons.append("新增声明式「冷热站实时用电需量」卡片")
            elif any(k in lower for k in ("水泵", "循环泵", "pump")):
                slot = _infer_target_slot(text, "right")
                widget = {
                    "id": wid,
                    "type": "kpi-card",
                    "title": "循环水泵群总功率",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 5, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["circulation_pumps"],
                    "props": {"slot": slot, "role": "circulation_pumps", "metricKey": "pv_power_kw", "aggregation": "sum", "unit": "kW", "precision": 1, "accentColor": "#38bdf8"},
                }
                reasons.append("新增声明式「循环水泵群总功率」聚合卡片（绑定角色 circulation_pumps）")
            elif any(k in lower for k in ("排气", "discharge")):
                slot = _infer_target_slot(text, "right")
                widget = {
                    "id": wid,
                    "type": "kpi-card",
                    "title": "主机群最高排气温度",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 5, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units"],
                    "props": {"slot": slot, "role": "heat_pump_units", "metricKey": "discharge_temp_c", "aggregation": "max", "unit": "°C", "precision": 1, "accentColor": "#fb923c"},
                }
                reasons.append("新增声明式「主机群最高排气温度」卡片（绑定角色 heat_pump_units）")
            elif any(k in lower for k in ("cop", "水温", "出水")):
                slot = _infer_target_slot(text, "right")
                widget = {
                    "id": wid,
                    "type": "kpi-card",
                    "title": "冷热源平均 COP",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 5, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units"],
                    "props": {"slot": slot, "role": "heat_pump_units", "metricKey": "cop", "aggregation": "avg", "unit": "", "precision": 2, "accentColor": "#4ade80"},
                }
                reasons.append("新增声明式「冷热源平均 COP」卡片（绑定角色 heat_pump_units）")
            elif any(k in lower for k in ("告警", "alarm")):
                slot = _infer_target_slot(text, "right")
                widget = {
                    "id": wid,
                    "type": "alarm-ticker-card",
                    "title": "关键设备故障联动监控",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 6, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units", "inlet_meter"],
                    "props": {"slot": slot, "maxItems": 6},
                }
                reasons.append("新增声明式「关键设备故障联动监控」卡片")
            else:
                slot = _infer_target_slot(text, "right")
                widget = {
                    "id": wid,
                    "type": "kpi-card",
                    "title": "主机群平均换热温差 ΔT",
                    "slot": slot,
                    "layout": {"x": 0 if slot == "left" else 18, "y": 22, "w": 6, "h": 5, "zIndex": 3},
                    "dataSourceIds": [],
                    "roleBindings": ["heat_pump_units"],
                    "props": {"slot": slot, "role": "heat_pump_units", "metricKey": "water_delta_t_c", "aggregation": "avg", "unit": "°C", "precision": 2, "accentColor": "#38bdf8"},
                }
                reasons.append("新增声明式「主机群平均换热温差 ΔT」卡片（绑定角色 heat_pump_units）")
            ops.append(JsonPatchOp(op="add", path="/widgets/-", value=widget))

    # 7. Update LRU cache size
    lru_match = re.search(r"lru[^\d]*(\d+)", lower)
    if lru_match:
        lru_val = max(1, min(16, int(lru_match.group(1))))
        ops.append(JsonPatchOp(op="replace", path="/scene3d/lruMaxScenes", value=lru_val))
        reasons.append(f"调整 3D 显存 LRU 最大缓存场景数为 {lru_val}")

    if not ops:
        if widgets:
            ops.append(JsonPatchOp(op="replace", path="/widgets/0/props/accentColor", value="#06b6d4"))
            reasons.append(f"根据指令「{text[:40]}」优化首张声明式卡片主题色配置")
        else:
            ops.append(JsonPatchOp(op="replace", path="/runtime/dataMode", value="demo"))
            reasons.append("默认切换至演示模式以便预览")

    summary = "；".join(reasons)
    rationale = (
        f"[L1 声明式编排] 基于模板槽位与语义角色契约（焦点：{vfs_focus_path or 'dashboard.json'}），"
        f"已生成 {len(ops)} 条零脚本 RFC 6902 JSON Patch 提案，跨客户可完全复用。"
    )
    return ops, summary, rationale


def generate_ai_proposal(
    dashboard_id: str,
    prompt: str,
    vfs_focus_path: Optional[str] = None,
) -> AiProposalResponse:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")

    cfg = json.loads(row["configuration"])
    patch_ops, summary, rationale = _synthesize_patch_from_prompt(prompt, cfg, vfs_focus_path)
    preview = preview_patch(dashboard_id, patch_ops)

    return AiProposalResponse(
        dashboard_id=dashboard_id,
        summary=summary,
        rationale=rationale,
        patch=patch_ops,
        valid=preview.valid,
        validation_errors=preview.errors,
        diff=preview.diff,
        preview_config=preview.preview_config,
    )


async def stream_ai_proposal(
    dashboard_id: str,
    prompt: str,
    vfs_focus_path: Optional[str] = None,
) -> AsyncIterator[str]:
    yield f"event: status\ndata: {json.dumps({'stage': 'analyzing', 'message': '正在解析模板槽位契约与自然语言指令...'}, ensure_ascii=False)}\n\n"
    await asyncio.sleep(0.05)

    proposal = generate_ai_proposal(dashboard_id, prompt, vfs_focus_path)

    yield f"event: patch\ndata: {json.dumps({'summary': proposal.summary, 'patch': [op.model_dump(by_alias=True, exclude_none=True) for op in proposal.patch]}, ensure_ascii=False)}\n\n"
    await asyncio.sleep(0.05)

    yield f"event: preview\ndata: {json.dumps(proposal.model_dump(by_alias=True), ensure_ascii=False)}\n\n"
    yield f"event: done\ndata: {json.dumps({'requiresConfirmation': True}, ensure_ascii=False)}\n\n"
