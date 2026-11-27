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


def _synthesize_patch_from_prompt(
    prompt: str,
    cfg: Dict[str, Any],
    vfs_focus_path: Optional[str] = None,
) -> Tuple[List[JsonPatchOp], str, str]:
    """
    Deterministic natural-language-to-RFC6902-Patch planner for local closed-loop dev.
    Never mutates the DB directly; returns (patch_ops, summary, rationale).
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

    # 2. Active 3D scene switch (Carrier 30RQ / Yada YDPQ200 / GLB / Hospital 3DGS)
    scenes = cfg.get("scene3d", {}).get("scenes", [])
    if any(k in lower for k in ("冷机", "热泵", "开利", "机房", "空调", "30rq", "chiller")):
        target = next((s["id"] for s in scenes if "chiller" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（开利 30RQ 风冷热泵机房）")
    elif any(k in lower for k in ("配电室", "电房", "雅达", "ydpq", "substation")):
        target = next((s["id"] for s in scenes if "substation" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（1号高压配电室 · YDPQ200）")
    elif any(k in lower for k in ("glb", "科技园", "天骄", "冷热站")):
        target = next((s["id"] for s in scenes if "glb" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 场景为 {target}（天骄科技园 GLB 实景冷热站）")
    elif any(k in lower for k in ("医院", "全景", "园区", "park", "hospital")):
        target = next((s["id"] for s in scenes if "hospital" in s["id"] or "park" in s["id"]), None)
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

    # 4. Remove last AI-added widget
    if any(k in lower for k in ("删除", "移除", "去掉", "remove widget")):
        widgets = cfg.get("widgets", [])
        ai_indices = [i for i, w in enumerate(widgets) if str(w.get("id", "")).startswith("w-ai-")]
        if ai_indices:
            idx = ai_indices[-1]
            title = widgets[idx].get("title", widgets[idx].get("id"))
            ops.append(JsonPatchOp(op="remove", path=f"/widgets/{idx}"))
            reasons.append(f"移除自定义卡片「{title}」")

    # 5. Add a new declarative HVAC / Power Quality widget (rendered live in glass columns!)
    if any(k in lower for k in ("新增", "添加", "增加", "加一个", "add widget", "add kpi", "告警卡片", "谐波", "不平衡", "需量", "排气", "cop", "水温")):
        wid = f"w-ai-{uuid.uuid4().hex[:6]}"
        if any(k in lower for k in ("谐波", "thd", "thdu")):
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "雅达 YDPQ200 电压谐波 THDu",
                "layout": {"x": 0, "y": 22, "w": 5, "h": 5, "zIndex": 3},
                "dataSourceIds": ["ds-meter-001"],
                "props": {"slot": "left", "entityId": "dev-meter-001", "metricKey": "voltage_thd_pct", "unit": "%", "precision": 2, "accentColor": "#f59e0b"},
            }
            reasons.append(f"在左侧新增「雅达 YDPQ200 电压谐波 THDu」透明数字卡片（{wid}）")
        elif any(k in lower for k in ("不平衡", "unbalance")):
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "三相电压不平衡度（限值<2%）",
                "layout": {"x": 0, "y": 22, "w": 5, "h": 5, "zIndex": 3},
                "dataSourceIds": ["ds-meter-001"],
                "props": {"slot": "left", "entityId": "dev-meter-001", "metricKey": "voltage_unbalance_pct", "unit": "%", "precision": 2, "accentColor": "#ef4444"},
            }
            reasons.append(f"在左侧新增「三相电压不平衡度」监测卡片（{wid}）")
        elif any(k in lower for k in ("需量", "demand")):
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "雅达 YDPQ200 实时用电需量",
                "layout": {"x": 0, "y": 22, "w": 5, "h": 5, "zIndex": 3},
                "dataSourceIds": ["ds-meter-001"],
                "props": {"slot": "left", "entityId": "dev-meter-001", "metricKey": "realtime_demand_kw", "unit": "kW", "precision": 1, "accentColor": "#38bdf8"},
            }
            reasons.append(f"在左侧新增「实时用电需量」透明数字卡片（{wid}）")
        elif any(k in lower for k in ("排气", "discharge")):
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "1# 开利 30RQ 排气温度",
                "layout": {"x": 19, "y": 22, "w": 5, "h": 5, "zIndex": 3},
                "dataSourceIds": ["ds-chiller-001"],
                "props": {"slot": "right", "entityId": "dev-chiller-001", "metricKey": "discharge_temp_c", "unit": "°C", "precision": 1, "accentColor": "#fb923c"},
            }
            reasons.append(f"在右侧新增「1# 开利 30RQ 排气温度」监控卡片（{wid}）")
        elif any(k in lower for k in ("cop", "能效", "水温", "出水")):
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "2# 开利 30RQ130VHS 实时 COP",
                "layout": {"x": 19, "y": 22, "w": 5, "h": 5, "zIndex": 3},
                "dataSourceIds": ["ds-chiller-002"],
                "props": {"slot": "right", "entityId": "dev-chiller-002", "metricKey": "cop", "unit": "", "precision": 2, "accentColor": "#4ade80"},
            }
            reasons.append(f"在右侧新增「2# 开利 30RQ130VHS 实时 COP」卡片（{wid}）")
        elif any(k in lower for k in ("告警", "alarm")):
            widget = {
                "id": wid,
                "type": "alarm-list-panel",
                "title": "开利 30RQ 故障码联动监控",
                "layout": {"x": 19, "y": 22, "w": 5, "h": 6, "zIndex": 3},
                "dataSourceIds": ["ds-chiller-001", "ds-meter-001"],
                "props": {"slot": "right", "entityId": "dev-chiller-001", "metricKey": "alarm_code", "unit": "", "accentColor": "#ef4444"},
            }
            reasons.append(f"在右侧新增「开利 30RQ 故障码联动监控」卡片（{wid}）")
        else:
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "雅达 YDPQ200 无功功率",
                "layout": {"x": 0, "y": 22, "w": 5, "h": 5, "zIndex": 3},
                "dataSourceIds": ["ds-meter-001"],
                "props": {"slot": "left", "entityId": "dev-meter-001", "metricKey": "reactive_power_kvar", "unit": "kvar", "precision": 1, "accentColor": "#a855f7"},
            }
            reasons.append(f"在左侧新增「雅达 YDPQ200 无功功率」卡片（{wid}）")
        ops.append(JsonPatchOp(op="add", path="/widgets/-", value=widget))

    # 6. Update LRU cache size
    lru_match = re.search(r"lru[^\d]*(\d+)", lower)
    if lru_match:
        lru_val = max(1, min(16, int(lru_match.group(1))))
        ops.append(JsonPatchOp(op="replace", path="/scene3d/lruMaxScenes", value=lru_val))
        reasons.append(f"调整 3D 显存 LRU 最大缓存场景数为 {lru_val}")

    # 7. Fallback helpful declarative refinement
    if not ops:
        widgets = cfg.get("widgets", [])
        if widgets:
            first_kpi_idx = next((i for i, w in enumerate(widgets) if w.get("type") == "kpi-card"), 0)
            ops.append(
                JsonPatchOp(
                    op="replace",
                    path=f"/widgets/{first_kpi_idx}/props/accentColor",
                    value="#06b6d4",
                )
            )
            reasons.append(f"根据指令「{text[:40]}」优化指标卡片主题强调色为 #06b6d4")
        else:
            ops.append(JsonPatchOp(op="replace", path="/runtime/dataMode", value="demo"))
            reasons.append("默认切换至演示模式以便预览")

    summary = "；".join(reasons)
    rationale = (
        f"基于当前大屏 VFS 上下文（焦点：{vfs_focus_path or 'dashboard.json'}），"
        f"已生成 {len(ops)} 条标准 RFC 6902 Patch 提案。该变更尚未落库，需经 Schema 校验与人工确认后生效。"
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
    """SSE stream yielding thinking -> patch -> preview_diff -> done events."""
    yield f"event: status\ndata: {json.dumps({'stage': 'analyzing', 'message': '正在解析 VFS 上下文与自然语言指令...'}, ensure_ascii=False)}\n\n"
    await asyncio.sleep(0.05)

    proposal = generate_ai_proposal(dashboard_id, prompt, vfs_focus_path)

    yield f"event: patch\ndata: {json.dumps({'summary': proposal.summary, 'patch': [op.model_dump(by_alias=True, exclude_none=True) for op in proposal.patch]}, ensure_ascii=False)}\n\n"
    await asyncio.sleep(0.05)

    yield f"event: preview\ndata: {json.dumps(proposal.model_dump(by_alias=True), ensure_ascii=False)}\n\n"
    yield f"event: done\ndata: {json.dumps({'requiresConfirmation': True}, ensure_ascii=False)}\n\n"
