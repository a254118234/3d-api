from __future__ import annotations

import copy
import json
import uuid
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pydantic import ValidationError

from app.db import get_conn, now_ms
from app.models.dashboard import (
    DashboardConfig,
    JsonPatchOp,
    PatchApplyResponse,
    PatchPreviewResponse,
)


def _decode_pointer(path: str) -> List[str]:
    if not path.startswith("/"):
        raise ValueError(f"Invalid JSON Pointer '{path}': must start with '/'")
    if path == "/":
        return [""]
    return [seg.replace("~1", "/").replace("~0", "~") for seg in path.lstrip("/").split("/")]


def _resolve_parent(doc: Any, tokens: List[str]) -> Tuple[Any, str]:
    curr = doc
    for seg in tokens[:-1]:
        if isinstance(curr, list):
            idx = int(seg)
            curr = curr[idx]
        elif isinstance(curr, dict):
            if seg not in curr:
                raise KeyError(f"Path segment '{seg}' not found")
            curr = curr[seg]
        else:
            raise TypeError(f"Cannot traverse into scalar at segment '{seg}'")
    return curr, tokens[-1]


def _get_value(doc: Any, path: str) -> Any:
    tokens = _decode_pointer(path)
    curr = doc
    for seg in tokens:
        if isinstance(curr, list):
            curr = curr[int(seg)]
        elif isinstance(curr, dict):
            curr = curr[seg]
        else:
            raise KeyError(f"Cannot traverse path '{path}'")
    return curr


def apply_rfc6902_patch(document: Dict[str, Any], ops: List[JsonPatchOp]) -> Dict[str, Any]:
    """Pure RFC 6902 JSON Patch execution on a deep copy of `document`."""
    doc = copy.deepcopy(document)
    for idx, op_item in enumerate(ops):
        op = op_item.op
        tokens = _decode_pointer(op_item.path)
        try:
            if op == "add":
                parent, key = _resolve_parent(doc, tokens)
                if isinstance(parent, list):
                    if key == "-":
                        parent.append(copy.deepcopy(op_item.value))
                    else:
                        parent.insert(int(key), copy.deepcopy(op_item.value))
                elif isinstance(parent, dict):
                    parent[key] = copy.deepcopy(op_item.value)
                else:
                    raise TypeError("Target parent is not a container")

            elif op == "remove":
                parent, key = _resolve_parent(doc, tokens)
                if isinstance(parent, list):
                    parent.pop(int(key))
                elif isinstance(parent, dict):
                    if key not in parent:
                        raise KeyError(f"Key '{key}' does not exist")
                    del parent[key]
                else:
                    raise TypeError("Target parent is not a container")

            elif op == "replace":
                parent, key = _resolve_parent(doc, tokens)
                if isinstance(parent, list):
                    parent[int(key)] = copy.deepcopy(op_item.value)
                elif isinstance(parent, dict):
                    if key not in parent:
                        raise KeyError(f"Key '{key}' does not exist for replace")
                    parent[key] = copy.deepcopy(op_item.value)
                else:
                    raise TypeError("Target parent is not a container")

            elif op == "move":
                if not op_item.from_path:
                    raise ValueError("move op requires 'from'")
                val = _get_value(doc, op_item.from_path)
                from_parent, from_key = _resolve_parent(doc, _decode_pointer(op_item.from_path))
                if isinstance(from_parent, list):
                    from_parent.pop(int(from_key))
                else:
                    del from_parent[from_key]
                parent, key = _resolve_parent(doc, tokens)
                if isinstance(parent, list):
                    if key == "-":
                        parent.append(val)
                    else:
                        parent.insert(int(key), val)
                else:
                    parent[key] = val

            elif op == "copy":
                if not op_item.from_path:
                    raise ValueError("copy op requires 'from'")
                val = copy.deepcopy(_get_value(doc, op_item.from_path))
                parent, key = _resolve_parent(doc, tokens)
                if isinstance(parent, list):
                    if key == "-":
                        parent.append(val)
                    else:
                        parent.insert(int(key), val)
                else:
                    parent[key] = val

            elif op == "test":
                actual = _get_value(doc, op_item.path)
                if actual != op_item.value:
                    raise ValueError(f"test failed at {op_item.path}: expected {op_item.value!r}, got {actual!r}")

        except Exception as exc:
            raise ValueError(f"Patch op #{idx} ({op} {op_item.path}) failed: {exc}") from exc

    return doc


def compute_diff(before: Any, after: Any, prefix: str = "") -> List[Dict[str, Any]]:
    """Compute a human- and UI-friendly diff list between two JSON documents."""
    diffs: List[Dict[str, Any]] = []
    if type(before) is not type(after):
        diffs.append({"path": prefix or "/", "change": "replaced", "before": before, "after": after})
        return diffs

    if isinstance(before, dict):
        keys = sorted(set(before.keys()) | set(after.keys()))
        for k in keys:
            esc = k.replace("~", "~0").replace("/", "~1")
            p = f"{prefix}/{esc}"
            if k not in before:
                diffs.append({"path": p, "change": "added", "before": None, "after": after[k]})
            elif k not in after:
                diffs.append({"path": p, "change": "removed", "before": before[k], "after": None})
            elif before[k] != after[k]:
                diffs.extend(compute_diff(before[k], after[k], p))
    elif isinstance(before, list):
        max_len = max(len(before), len(after))
        for i in range(max_len):
            p = f"{prefix}/{i}"
            if i >= len(before):
                diffs.append({"path": p, "change": "added", "before": None, "after": after[i]})
            elif i >= len(after):
                diffs.append({"path": p, "change": "removed", "before": before[i], "after": None})
            elif before[i] != after[i]:
                diffs.extend(compute_diff(before[i], after[i], p))
    elif before != after:
        diffs.append({"path": prefix or "/", "change": "replaced", "before": before, "after": after})
    return diffs


def _load_dashboard_row(conn, dashboard_id: str):
    row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
    return row


def _validate_architectural_boundaries(candidate: Dict[str, Any], baseline: Dict[str, Any]) -> List[str]:
    """Enforce L0/L1/L2 architectural redlines & template-governed `assetPolicy` on JSON patches & VFS writes."""
    errs: List[str] = []
    base_meta = baseline.get("meta") or {}
    cand_meta = candidate.get("meta") or {}
    if base_meta.get("sourceTemplateId") and cand_meta.get("sourceTemplateId") != base_meta.get("sourceTemplateId"):
        errs.append("架构边界拦截：实例补丁禁止篡改来源母本标识 meta.sourceTemplateId")

    base_scope = baseline.get("scope") or {}
    cand_scope = candidate.get("scope") or {}
    if base_scope.get("siteId") and cand_scope.get("siteId") != base_scope.get("siteId"):
        errs.append("权限边界拦截：实例补丁禁止跨场站篡改 scope.siteId，场站归属须通过拓扑管理接口调整")

    eff_policy = str(
        (candidate.get("ngxTopologyMeta") or {}).get("assetPolicy")
        or (candidate.get("ngxTemplateMeta") or {}).get("assetPolicy")
        or cand_meta.get("assetPolicy")
        or (baseline.get("ngxTopologyMeta") or {}).get("assetPolicy")
        or (baseline.get("ngxTemplateMeta") or {}).get("assetPolicy")
        or base_meta.get("assetPolicy")
        or "pure-glb"
    )

    scene3d = candidate.get("scene3d") or {}
    for idx, sc in enumerate(scene3d.get("scenes") or []):
        if not isinstance(sc, dict):
            continue
        mtype = str(sc.get("modelType") or "glb").lower()
        murl = str(sc.get("modelUrl") or sc.get("splatUrl") or "").lower()
        if eff_policy == "pure-glb":
            if mtype != "glb" or murl.endswith((".splat", ".ply", ".sog", ".ksplat")):
                errs.append(
                    f"资产策略拦截（assetPolicy='pure-glb'）：scene3d.scenes[{idx}] 当前模板策略仅允许纯 .glb 模型；如需加载高斯泼溅实景请切换至 hybrid-3dgs-glb 策略模板"
                )
        else:
            if mtype not in {"glb", "splat"} or murl.endswith(".ply"):
                errs.append(
                    f"资产策略拦截（assetPolicy='hybrid-3dgs-glb'）：原始 .ply 点云须先通过 scripts/twin_asset_cli.py process-splat 预处理为紧凑 .splat 后挂载"
                )
        if sc.get("spatialProxies"):
            errs.append(
                f"视觉交互红线拦截：scene3d.scenes[{idx}].spatialProxies 须保持为空数组 []（禁止遮挡画面的悬浮气泡扎点；纯 GLB 采用网格直点，3DGS 实景采用透明空间碰撞盒 hitVolumes）"
            )
    return errs


def preview_patch(dashboard_id: str, patch_ops: List[JsonPatchOp]) -> PatchPreviewResponse:
    with get_conn() as conn:
        row = _load_dashboard_row(conn, dashboard_id)

    current_rev = int(row["revision"])
    readonly = bool(row["readonly"])
    current_cfg = json.loads(row["configuration"])

    if readonly:
        return PatchPreviewResponse(
            dashboard_id=dashboard_id,
            valid=False,
            errors=[
                f"Dashboard '{dashboard_id}' is readonly (kind='{row['kind']}'). "
                "Baseline templates and mirrors cannot be modified directly; clone a customer instance first."
            ],
            current_revision=current_rev,
            proposed_revision=current_rev,
            diff=[],
            preview_config=None,
        )

    errors: List[str] = []
    try:
        candidate = apply_rfc6902_patch(current_cfg, patch_ops)
    except ValueError as exc:
        return PatchPreviewResponse(
            dashboard_id=dashboard_id,
            valid=False,
            errors=[str(exc)],
            current_revision=current_rev,
            proposed_revision=current_rev,
            diff=[],
            preview_config=None,
        )

    # Keep meta.id / meta.kind / meta.readonly integrity and bump proposed revision for preview
    candidate.setdefault("meta", {})
    candidate["meta"]["id"] = dashboard_id
    candidate["meta"]["kind"] = row["kind"]
    candidate["meta"]["readonly"] = False
    candidate["meta"]["revision"] = current_rev + 1

    boundary_errs = _validate_architectural_boundaries(candidate, current_cfg)
    if boundary_errs:
        return PatchPreviewResponse(
            dashboard_id=dashboard_id,
            valid=False,
            errors=boundary_errs,
            current_revision=current_rev,
            proposed_revision=current_rev,
            diff=[],
            preview_config=None,
        )

    try:
        validated = DashboardConfig.model_validate(candidate)
        preview_dict = validated.model_dump()
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(x) for x in err.get("loc", []))
            errors.append(f"Schema error at '{loc}': {err.get('msg')}")
        return PatchPreviewResponse(
            dashboard_id=dashboard_id,
            valid=False,
            errors=errors,
            current_revision=current_rev,
            proposed_revision=current_rev,
            diff=[],
            preview_config=None,
        )

    diff = compute_diff(current_cfg, preview_dict)
    return PatchPreviewResponse(
        dashboard_id=dashboard_id,
        valid=True,
        errors=[],
        current_revision=current_rev,
        proposed_revision=current_rev + 1,
        diff=diff,
        preview_config=preview_dict,
    )


def apply_patch(
    dashboard_id: str,
    patch_ops: List[JsonPatchOp],
    summary: str,
    actor: str,
    confirmed: bool,
    expected_revision: Optional[int] = None,
) -> PatchApplyResponse:
    if not confirmed:
        raise HTTPException(
            status_code=400,
            detail="AI/Patch Confirmation Gate blocked: 'confirmed' must be explicitly true after user Diff preview.",
        )

    with get_conn() as conn:
        row = _load_dashboard_row(conn, dashboard_id)
        if bool(row["readonly"]):
            raise HTTPException(
                status_code=403,
                detail=f"Dashboard '{dashboard_id}' is readonly (kind='{row['kind']}'). Modification is forbidden.",
            )

        current_rev = int(row["revision"])
        if expected_revision is not None and expected_revision != current_rev:
            raise HTTPException(
                status_code=409,
                detail=f"Revision conflict: expected {expected_revision}, current is {current_rev}",
            )

        current_cfg = json.loads(row["configuration"])
        try:
            candidate = apply_rfc6902_patch(current_cfg, patch_ops)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        new_rev = current_rev + 1
        candidate.setdefault("meta", {})
        candidate["meta"]["id"] = dashboard_id
        candidate["meta"]["kind"] = row["kind"]
        candidate["meta"]["readonly"] = False
        candidate["meta"]["revision"] = new_rev

        boundary_errs = _validate_architectural_boundaries(candidate, current_cfg)
        if boundary_errs:
            raise HTTPException(status_code=422, detail="; ".join(boundary_errs))

        try:
            validated = DashboardConfig.model_validate(candidate)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

        new_cfg = validated.model_dump()
        new_title = new_cfg["meta"]["name"]
        ts = now_ms()
        rev_id = f"rev-{uuid.uuid4().hex[:12]}"
        patch_serialized = [op.model_dump(by_alias=True, exclude_none=True) for op in patch_ops]

        conn.execute(
            """
            INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rev_id,
                dashboard_id,
                new_rev,
                json.dumps(patch_serialized, ensure_ascii=False),
                json.dumps(current_cfg, ensure_ascii=False),
                actor,
                summary,
                ts,
            ),
        )
        conn.execute(
            """
            UPDATE dashboard
            SET title = ?, revision = ?, configuration = ?, updated_time = ?
            WHERE id = ?
            """,
            (new_title, new_rev, json.dumps(new_cfg, ensure_ascii=False), ts, dashboard_id),
        )

    return PatchApplyResponse(
        dashboard_id=dashboard_id,
        revision=new_rev,
        revision_id=rev_id,
        summary=summary,
        configuration=new_cfg,
    )


def rollback_dashboard(
    dashboard_id: str,
    target_revision: int,
    actor: str,
    reason: str = "User requested rollback",
) -> PatchApplyResponse:
    with get_conn() as conn:
        row = _load_dashboard_row(conn, dashboard_id)
        if bool(row["readonly"]):
            raise HTTPException(
                status_code=403,
                detail=f"Dashboard '{dashboard_id}' is readonly and cannot be rolled back.",
            )

        current_rev = int(row["revision"])
        if target_revision >= current_rev:
            raise HTTPException(
                status_code=400,
                detail=f"target_revision ({target_revision}) must be less than current revision ({current_rev}).",
            )

        # The state AT target_revision is stored as `snapshot_before` of revision `target_revision + 1`
        rev_row = conn.execute(
            """
            SELECT * FROM dashboard_revision
            WHERE dashboard_id = ? AND revision = ?
            ORDER BY created_time DESC LIMIT 1
            """,
            (dashboard_id, target_revision + 1),
        ).fetchone()
        if not rev_row:
            raise HTTPException(
                status_code=404,
                detail=f"Revision snapshot for revision {target_revision} not found in rollback stack.",
            )

        current_cfg = json.loads(row["configuration"])
        restored_cfg = json.loads(rev_row["snapshot_before"])
        new_rev = current_rev + 1
        restored_cfg["meta"]["revision"] = new_rev
        validated = DashboardConfig.model_validate(restored_cfg)
        final_cfg = validated.model_dump()

        ts = now_ms()
        rev_id = f"rev-{uuid.uuid4().hex[:12]}"
        rollback_patch = [
            {
                "op": "replace",
                "path": "/meta/revision",
                "value": new_rev,
                "rollbackTo": target_revision,
            }
        ]
        summary = f"Rollback to revision {target_revision}: {reason}"

        conn.execute(
            """
            INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rev_id,
                dashboard_id,
                new_rev,
                json.dumps(rollback_patch, ensure_ascii=False),
                json.dumps(current_cfg, ensure_ascii=False),
                actor,
                summary,
                ts,
            ),
        )
        conn.execute(
            """
            UPDATE dashboard
            SET title = ?, revision = ?, configuration = ?, updated_time = ?
            WHERE id = ?
            """,
            (final_cfg["meta"]["name"], new_rev, json.dumps(final_cfg, ensure_ascii=False), ts, dashboard_id),
        )

    return PatchApplyResponse(
        dashboard_id=dashboard_id,
        revision=new_rev,
        revision_id=rev_id,
        summary=summary,
        configuration=final_cfg,
    )
