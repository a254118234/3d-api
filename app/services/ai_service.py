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

    # 2. Active 3D scene switch
    scenes = cfg.get("scene3d", {}).get("scenes", [])
    if any(k in lower for k in ("配电室", "substation", "scene-substation")):
        target = next((s["id"] for s in scenes if "substation" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 激活场景为 {target}（1号高压配电室）")
    elif any(k in lower for k in ("全景", "园区", "park", "scene-park")):
        target = next((s["id"] for s in scenes if "park" in s["id"]), None)
        if target:
            ops.append(JsonPatchOp(op="replace", path="/runtime/activeSceneId", value=target))
            ops.append(JsonPatchOp(op="replace", path="/scene3d/activeSceneId", value=target))
            reasons.append(f"切换当前 3D 激活场景为 {target}（园区全景）")

    # 3. Rename dashboard title
    rename_match = re.search(r"(?:改名为|重命名为|标题改为|rename\s+to)\s*[「\"'“]?([^」\"'”\n]+)[」\"'”]?", text, re.IGNORECASE)
    if rename_match:
        new_name = rename_match.group(1).strip()
        ops.append(JsonPatchOp(op="replace", path="/meta/name", value=new_name))
        reasons.append(f"将大屏名称更新为「{new_name}」")

    # 4. Add a new declarative widget (KPI / Alarm / Irradiance)
    if any(k in lower for k in ("新增", "添加", "增加", "add widget", "add kpi", "告警卡片", "辐照度")):
        wid = f"w-ai-{uuid.uuid4().hex[:6]}"
        if any(k in lower for k in ("告警", "alarm")):
            widget = {
                "id": wid,
                "type": "alarm-list-panel",
                "title": "实时设备告警列表",
                "layout": {"x": 5, "y": 22, "w": 14, "h": 6, "zIndex": 3},
                "dataSourceIds": ["ds-inv-001", "ds-bms-001"],
                "props": {"alarmKey": "alarm_active", "maxItems": 10, "flyToOnClick": True},
            }
            reasons.append(f"新增实时设备告警列表组件（{wid}），支持点击告警反向聚焦 3D 镜头")
        elif any(k in lower for k in ("辐照度", "气象", "环境", "irradiance")):
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "园区太阳辐照度",
                "layout": {"x": 19, "y": 22, "w": 5, "h": 6, "zIndex": 3},
                "dataSourceIds": ["ds-env-001"],
                "props": {"metricKey": "irradiance_wm2", "unit": "W/m²", "precision": 1, "accentColor": "#f59e0b"},
            }
            reasons.append(f"新增园区太阳辐照度 KPI 卡片（{wid}）")
        else:
            widget = {
                "id": wid,
                "type": "kpi-card",
                "title": "累计上网电量",
                "layout": {"x": 0, "y": 22, "w": 5, "h": 6, "zIndex": 3},
                "dataSourceIds": ["ds-meter-001"],
                "props": {"metricKey": "total_energy_kwh", "unit": "kWh", "precision": 1, "accentColor": "#a855f7"},
            }
            reasons.append(f"新增累计电量 KPI 卡片（{wid}）")
        ops.append(JsonPatchOp(op="add", path="/widgets/-", value=widget))

    # 5. Update LRU cache size
    lru_match = re.search(r"lru[^\d]*(\d+)", lower)
    if lru_match:
        lru_val = max(1, min(16, int(lru_match.group(1))))
        ops.append(JsonPatchOp(op="replace", path="/scene3d/lruMaxScenes", value=lru_val))
        reasons.append(f"调整 3DGS 显存 LRU 最大缓存场景数为 {lru_val}")

    # 6. Fallback helpful declarative refinement if no specific keyword matched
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
            reasons.append(f"根据指令「{text[:40]}」优化首个指标卡片主题强调色为 #06b6d4")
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
