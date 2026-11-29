from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import HTTPException

from app.db import get_conn, now_ms
from app.models.dashboard import JsonPatchOp, VfsFileResponse, VfsTreeNode
from app.services.patch_service import apply_patch


def _get_dashboard_and_snapshot(dashboard_id: str) -> tuple[Dict[str, Any], Dict[str, Any], bool, int]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        snap_row = conn.execute(
            """
            SELECT payload FROM dashboard_snapshot
            WHERE dashboard_id = ?
            ORDER BY created_time DESC LIMIT 1
            """,
            (dashboard_id,),
        ).fetchone()
    cfg = json.loads(row["configuration"])
    snapshot = json.loads(snap_row["payload"]) if snap_row else {"capturedAt": now_ms(), "mode": "demo", "entities": {}}
    return cfg, snapshot, bool(row["readonly"]), int(row["revision"])


import os
from pathlib import Path

_WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR") or Path(__file__).resolve().parents[3])
_NGX_REPO_DIR = Path(os.environ.get("NGX_REPO_DIR") or (_WORKSPACE_DIR / "3d-ngx"))
CHILLER_VFS_PACK_DIR = _NGX_REPO_DIR / "apps" / "web" / "public" / "template-packs" / "tpl-chiller-unit"


def _chiller_skill_files_for_dashboard(dashboard_id: str, cfg: Dict[str, Any]) -> Dict[str, str]:
    from app.services.scene_skill_chat_service import get_scene_skill_chat_context
    from app.services.template_spec_service import default_template_markdown_files

    title = str((cfg.get("meta") or {}).get("name") or dashboard_id)
    desc = str((cfg.get("meta") or {}).get("description") or "")
    is_chiller = "chiller" in dashboard_id or any(
        "tianjiao" in str(s.get("modelUrl") or "") for s in cfg.get("scene3d", {}).get("scenes", [])
    )
    tpl_hint = "tpl-chiller-unit" if is_chiller else "tpl-sx5h-campus"
    files = dict(default_template_markdown_files(title, desc, tpl_hint))
    saved_texts = dict((cfg.get("ngxTemplateMeta") or {}).get("textFiles") or {})
    files.update(saved_texts)
    try:
        ctx = get_scene_skill_chat_context(dashboard_id, "tenant-001")
        if ctx.get("effectiveSkillMarkdown"):
            files["SKILL.md"] = ctx["effectiveSkillMarkdown"]
        if ctx.get("learnedSkills") or ctx.get("inheritedSkills"):
            files["SCENE-EVOLVED-SKILLS.json"] = json.dumps(
                {"inheritedSkills": ctx.get("inheritedSkills", []), "learnedSkills": ctx.get("learnedSkills", [])},
                ensure_ascii=False,
                indent=2,
            )
    except Exception:
        pass
    return files


def get_vfs_tree(dashboard_id: str) -> VfsTreeNode:
    """Project a dashboard record into the standard vfs://dashboards/{id}/ directory tree."""
    cfg, _, _, _ = _get_dashboard_and_snapshot(dashboard_id)
    base = f"vfs://dashboards/{dashboard_id}"

    widget_nodes = [
        VfsTreeNode(path=f"{base}/widgets/{w['id']}.json", name=f"{w['id']}.json", kind="file")
        for w in cfg.get("widgets", [])
    ]
    asset_nodes = [
        VfsTreeNode(path=f"{base}/assets/manifest.json", name="manifest.json", kind="file")
    ]
    for scene in cfg.get("scene3d", {}).get("scenes", []):
        model_ref = scene.get("modelUrl") or scene.get("splatUrl", "")
        fname = model_ref.rsplit("/", 1)[-1] if model_ref else f"{scene['id']}.glb"
        asset_nodes.append(
            VfsTreeNode(path=f"{base}/assets/{fname}", name=fname, kind="file")
        )

    skill_map = _chiller_skill_files_for_dashboard(dashboard_id, cfg)
    children = [
        VfsTreeNode(path=f"{base}/dashboard.json", name="dashboard.json", kind="file"),
        VfsTreeNode(path=f"{base}/scene3d.json", name="scene3d.json", kind="file"),
        VfsTreeNode(path=f"{base}/widgets", name="widgets", kind="dir", children=widget_nodes),
        VfsTreeNode(
            path=f"{base}/data",
            name="data",
            kind="dir",
            children=[
                VfsTreeNode(path=f"{base}/data/demo_snapshot.json", name="demo_snapshot.json", kind="file"),
                VfsTreeNode(path=f"{base}/data/bindings.real.json", name="bindings.real.json", kind="file"),
            ],
        ),
        VfsTreeNode(path=f"{base}/assets", name="assets", kind="dir", children=asset_nodes),
    ]
    if skill_map:
        skill_nodes = [
            VfsTreeNode(path=f"{base}/skills/{rel}", name=rel, kind="file")
            for rel in skill_map.keys()
        ]
        children.insert(0, VfsTreeNode(path=f"{base}/skills", name="skills", kind="dir", children=skill_nodes))

    return VfsTreeNode(
        path=base,
        name=dashboard_id,
        kind="dir",
        children=children,
    )


def read_vfs_file(dashboard_id: str, rel_path: str) -> VfsFileResponse:
    cfg, snapshot, readonly, revision = _get_dashboard_and_snapshot(dashboard_id)
    clean_path = rel_path.strip("/")
    vfs_uri = f"vfs://dashboards/{dashboard_id}/{clean_path}"

    if clean_path.startswith("skills/"):
        sub_key = clean_path[len("skills/") :]
        skill_map = _chiller_skill_files_for_dashboard(dashboard_id, cfg)
        if sub_key in skill_map:
            raw_txt = skill_map[sub_key]
            content = json.loads(raw_txt) if sub_key.endswith(".json") else raw_txt
            return VfsFileResponse(
                dashboard_id=dashboard_id,
                vfs_path=vfs_uri,
                readonly=readonly,
                revision=revision,
                content=content,
            )

    if clean_path == "dashboard.json":
        content = {
            "schemaVersion": cfg.get("schemaVersion", "1.0.0"),
            "meta": cfg.get("meta"),
            "runtime": cfg.get("runtime"),
            "dataSources": cfg.get("dataSources"),
            "scene3dRef": "scene3d.json",
            "widgetRefs": [f"widgets/{w['id']}.json" for w in cfg.get("widgets", [])],
        }
    elif clean_path == "scene3d.json":
        content = cfg.get("scene3d", {})
    elif clean_path.startswith("widgets/") and clean_path.endswith(".json"):
        widget_id = clean_path[len("widgets/") : -len(".json")]
        matched = next((w for w in cfg.get("widgets", []) if w.get("id") == widget_id), None)
        if matched is None:
            raise HTTPException(status_code=404, detail=f"Widget file '{clean_path}' not found in VFS")
        content = matched
    elif clean_path == "data/demo_snapshot.json":
        content = snapshot
    elif clean_path == "data/bindings.real.json":
        content = cfg.get("dataSources", {}).get("realBindings", [])
    elif clean_path == "assets/manifest.json":
        content = [
            {
                "sceneId": s.get("id"),
                "assetId": s.get("assetId"),
                "name": s.get("name"),
                "modelType": s.get("modelType", "glb"),
                "modelUrl": s.get("modelUrl") or s.get("splatUrl"),
            }
            for s in cfg.get("scene3d", {}).get("scenes", [])
        ]
    else:
        raise HTTPException(status_code=404, detail=f"VFS path '{clean_path}' not found")

    return VfsFileResponse(
        dashboard_id=dashboard_id,
        vfs_path=vfs_uri,
        readonly=readonly,
        revision=revision,
        content=content,
    )


def write_vfs_file(
    dashboard_id: str,
    rel_path: str,
    content: Any,
    actor: str,
    summary: str,
    confirmed: bool,
) -> Dict[str, Any]:
    """Translate VFS fragment updates into RFC 6902 patches so all gates & revisions apply."""
    cfg, _, readonly, _ = _get_dashboard_and_snapshot(dashboard_id)
    if readonly:
        raise HTTPException(
            status_code=403,
            detail=f"Dashboard '{dashboard_id}' is readonly; VFS writes are prohibited.",
        )

    clean_path = rel_path.strip("/")
    ops: List[JsonPatchOp] = []

    if clean_path == "dashboard.json":
        if not isinstance(content, dict):
            raise HTTPException(status_code=422, detail="dashboard.json content must be an object")
        for key in ("schemaVersion", "meta", "runtime", "dataSources"):
            if key in content:
                ops.append(JsonPatchOp(op="replace", path=f"/{key}", value=content[key]))
    elif clean_path == "scene3d.json":
        ops.append(JsonPatchOp(op="replace", path="/scene3d", value=content))
    elif clean_path.startswith("widgets/") and clean_path.endswith(".json"):
        widget_id = clean_path[len("widgets/") : -len(".json")]
        if not isinstance(content, dict):
            raise HTTPException(status_code=422, detail="Widget file content must be an object")
        content = {**content, "id": widget_id}
        widgets = cfg.get("widgets", [])
        idx = next((i for i, w in enumerate(widgets) if w.get("id") == widget_id), None)
        if idx is None:
            ops.append(JsonPatchOp(op="add", path="/widgets/-", value=content))
        else:
            ops.append(JsonPatchOp(op="replace", path=f"/widgets/{idx}", value=content))
    elif clean_path == "data/bindings.real.json":
        ops.append(JsonPatchOp(op="replace", path="/dataSources/realBindings", value=content))
    elif clean_path == "data/demo_snapshot.json":
        ts = now_ms()
        with get_conn() as conn:
            row = conn.execute("SELECT tenant_id FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
            snap_id = f"snap-demo-{dashboard_id}-{ts}"
            conn.execute(
                """
                INSERT INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
                VALUES (?, ?, ?, 'demo', ?, 0, ?)
                """,
                (snap_id, dashboard_id, row["tenant_id"], json.dumps(content, ensure_ascii=False), ts),
            )
        return {"dashboard_id": dashboard_id, "vfs_path": f"vfs://dashboards/{dashboard_id}/{clean_path}", "snapshot_id": snap_id}
    else:
        raise HTTPException(status_code=400, detail=f"VFS path '{clean_path}' is not writable")

    res = apply_patch(
        dashboard_id=dashboard_id,
        patch_ops=ops,
        summary=summary or f"Update VFS {clean_path}",
        actor=actor,
        confirmed=confirmed,
    )
    return {
        "dashboard_id": dashboard_id,
        "vfs_path": f"vfs://dashboards/{dashboard_id}/{clean_path}",
        "revision": res.revision,
        "revision_id": res.revision_id,
    }
