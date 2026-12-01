from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.db import get_conn
from app.models.dashboard import (
    AiBuildRequest,
    AiProposalRequest,
    AiProposalResponse,
    DesensitizePublishRequest,
    DesensitizePublishResponse,
    PatchApplyRequest,
    PatchApplyResponse,
    PatchPreviewRequest,
    PatchPreviewResponse,
    PromoteTemplateRequest,
    RollbackRequest,
    VfsFileResponse,
    VfsTreeNode,
    VfsWriteRequest,
)
from app.models.tb_models import AuthContext, RevisionOut
from app.routers.tb_core import get_auth_context, require_tenant_admin
from app.services.ai_service import generate_ai_proposal, stream_ai_proposal
from app.services.desensitize_service import publish_desensitized_mirror
from app.services.patch_service import apply_patch, preview_patch, rollback_dashboard
from app.services.topology_service import promote_instance_to_template
from app.services.vfs_service import get_vfs_tree, read_vfs_file, write_vfs_file

router = APIRouter(prefix="/api/ai-studio", tags=["AI Studio & VFS"])


# --- VFS Projection Endpoints (Tenant Admin Design Only) ---


@router.get("/topologies/{dashboard_id}/vfs/tree", response_model=VfsTreeNode)
def vfs_tree(
    dashboard_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> VfsTreeNode:
    return get_vfs_tree(dashboard_id)


@router.get("/topologies/{dashboard_id}/vfs/file", response_model=VfsFileResponse)
def vfs_read_file(
    dashboard_id: str,
    path: str = Query(..., description="Virtual path inside VFS, e.g. scene3d.json or widgets/w-pq-overview.json"),
    auth: AuthContext = Depends(require_tenant_admin),
) -> VfsFileResponse:
    return read_vfs_file(dashboard_id, path)


@router.put("/topologies/{dashboard_id}/vfs/file")
def vfs_write_file_endpoint(
    dashboard_id: str,
    req: VfsWriteRequest,
    path: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    return write_vfs_file(
        dashboard_id=dashboard_id,
        rel_path=path,
        content=req.content,
        actor=auth.actor,
        summary=req.summary,
        confirmed=req.confirmed,
    )


# --- Unified Dual-Track AI Build Endpoint (L1 JSON Patch + L2 Sandboxed Widget) ---


@router.post("/topologies/{dashboard_id}/build")
async def ai_dual_track_build(
    dashboard_id: str,
    req: AiBuildRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import dual_track_ai_build
    return await dual_track_ai_build(
        dashboard_id=dashboard_id,
        prompt=req.prompt,
        track=req.track,
        slot=req.slot,
    )


# --- L1 AI Proposal Endpoints (Never mutates DB directly; Tenant Admin Design Only) ---


@router.post("/topologies/{dashboard_id}/propose", response_model=AiProposalResponse)
def ai_propose(
    dashboard_id: str,
    req: AiProposalRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> AiProposalResponse:
    return generate_ai_proposal(dashboard_id, req.prompt, req.vfs_focus_path)


@router.post("/topologies/{dashboard_id}/propose/stream")
async def ai_propose_stream(
    dashboard_id: str,
    req: AiProposalRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> StreamingResponse:
    return StreamingResponse(
        stream_ai_proposal(dashboard_id, req.prompt, req.vfs_focus_path),
        media_type="text/event-stream",
    )


# --- RFC 6902 Patch Confirmation Gate & Revision Rollback Stack ---


@router.post("/topologies/{dashboard_id}/patch/preview", response_model=PatchPreviewResponse)
def patch_preview(
    dashboard_id: str,
    req: PatchPreviewRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> PatchPreviewResponse:
    return preview_patch(dashboard_id, req.patch)


@router.post("/topologies/{dashboard_id}/patch/apply", response_model=PatchApplyResponse)
def patch_apply(
    dashboard_id: str,
    req: PatchApplyRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> PatchApplyResponse:
    return apply_patch(
        dashboard_id=dashboard_id,
        patch_ops=req.patch,
        summary=req.summary,
        actor=auth.actor,
        confirmed=req.confirmed,
        expected_revision=req.expected_revision,
    )


@router.get("/topologies/{dashboard_id}/revisions", response_model=List[RevisionOut])
def list_revisions(
    dashboard_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> List[RevisionOut]:
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        rows = conn.execute(
            "SELECT * FROM dashboard_revision WHERE dashboard_id = ? ORDER BY revision DESC",
            (dashboard_id,),
        ).fetchall()

    return [
        RevisionOut(
            id=r["id"],
            dashboard_id=r["dashboard_id"],
            revision=r["revision"],
            patch_json=json.loads(r["patch_json"]),
            snapshot_before=json.loads(r["snapshot_before"]),
            actor=r["actor"],
            summary=r["summary"],
            created_time=r["created_time"],
        )
        for r in rows
    ]


@router.post("/topologies/{dashboard_id}/rollback", response_model=PatchApplyResponse)
def patch_rollback(
    dashboard_id: str,
    req: RollbackRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> PatchApplyResponse:
    return rollback_dashboard(
        dashboard_id=dashboard_id,
        target_revision=req.target_revision,
        actor=auth.actor,
        reason=req.reason,
    )


# --- Reverse Promotion Flywheel: Promote Instance -> Baseline Template & Mirror ---


@router.post("/topologies/{dashboard_id}/promote-template")
def promote_to_template_endpoint(
    dashboard_id: str,
    req: PromoteTemplateRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    return promote_instance_to_template(
        dashboard_id=dashboard_id,
        title=req.title,
        description=req.description,
        tenant_id=auth.tenant_id,
        actor=auth.actor,
    )


@router.post("/topologies/{dashboard_id}/publish-mirror", response_model=DesensitizePublishResponse)
def publish_mirror(
    dashboard_id: str,
    req: DesensitizePublishRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> DesensitizePublishResponse:
    return publish_desensitized_mirror(dashboard_id, req, auth.tenant_id)


# --- L2 Sandboxed Micro-Widget Layer + Tenant Reusable Widget Library ---


@router.get("/widget-library")
def get_tenant_widget_library(
    auth: AuthContext = Depends(require_tenant_admin),
) -> List[Dict[str, Any]]:
    from app.services.webcoding_service import list_widget_library
    return list_widget_library(auth.tenant_id)


@router.post("/widget-library/publish")
def publish_widget_to_library(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import publish_override_to_library
    return publish_override_to_library(
        dashboard_id=str(payload.get("dashboard_id") or ""),
        file_path=str(payload.get("file_path") or ""),
        tenant_id=auth.tenant_id,
        actor=auth.actor,
        description=str(payload.get("description") or ""),
    )


@router.post("/topologies/{dashboard_id}/widget-library/install")
def install_widget_from_library(
    dashboard_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import install_library_widget_to_dashboard
    return install_library_widget_to_dashboard(
        dashboard_id=dashboard_id,
        plugin_id=str(payload.get("plugin_id") or ""),
        tenant_id=auth.tenant_id,
        actor=auth.actor,
        slot_override=payload.get("slot"),
    )


@router.get("/topologies/{dashboard_id}/code/overrides")
def get_code_overrides(
    dashboard_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> List[Dict[str, Any]]:
    from app.services.webcoding_service import list_code_overrides
    return list_code_overrides(dashboard_id)


@router.get("/topologies/{dashboard_id}/code/revisions")
def get_code_revisions(
    dashboard_id: str,
    file_path: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> List[Dict[str, Any]]:
    from app.services.webcoding_service import list_code_revisions
    return list_code_revisions(dashboard_id, file_path)


@router.post("/topologies/{dashboard_id}/code/propose")
async def propose_code(
    dashboard_id: str,
    req: Dict[str, Any],
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import propose_code_override
    return await propose_code_override(
        dashboard_id=dashboard_id,
        prompt=str(req.get("prompt") or ""),
        slot=str(req.get("slot") or "left"),
        file_path=req.get("file_path") or None,
        llm_provider=req.get("llm_provider") or req.get("provider") or None,
        llm_api_key=req.get("llm_api_key") or req.get("api_key") or None,
        llm_base_url=req.get("llm_base_url") or None,
        llm_model=req.get("default_text_model") or req.get("llm_model") or None,
    )


@router.post("/topologies/{dashboard_id}/code/apply")
def apply_code(
    dashboard_id: str,
    req: Dict[str, Any],
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import apply_code_override
    return apply_code_override(
        dashboard_id=dashboard_id,
        tenant_id=auth.tenant_id,
        slot=str(req.get("slot") or "left"),
        file_path=str(req.get("file_path") or "overrides/CustomCard.js"),
        title=str(req.get("title") or "自定义业务组件"),
        source_code=str(req.get("source_code") or ""),
        summary=str(req.get("summary") or "提交实例代码覆写"),
        actor=auth.actor,
        manifest=req.get("manifest") if isinstance(req.get("manifest"), dict) else None,
    )


@router.post("/topologies/{dashboard_id}/code/rollback")
def rollback_code(
    dashboard_id: str,
    req: Dict[str, Any],
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import rollback_code_override
    return rollback_code_override(
        dashboard_id=dashboard_id,
        file_path=str(req.get("file_path") or ""),
        target_revision=int(req.get("target_revision") or 1),
        actor=auth.actor,
    )


@router.delete("/topologies/{dashboard_id}/code/overrides")
def remove_code_override(
    dashboard_id: str,
    file_path: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import delete_code_override
    return delete_code_override(dashboard_id, file_path)


# --- Unified Skill-Driven Scene Chat & Continuous Skill Evolution Endpoints ---


@router.get("/topologies/{dashboard_id}/chat/context")
def get_scene_chat_context_endpoint(
    dashboard_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.scene_skill_chat_service import get_scene_skill_chat_context
    return get_scene_skill_chat_context(dashboard_id, auth.tenant_id)


@router.post("/llm/test")
async def test_llm_connection_endpoint(
    req: Dict[str, Any] = Body(default={}),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.webcoding_service import test_llm_connection
    return await test_llm_connection(
        tenant_id=auth.tenant_id,
        llm_provider=req.get("llm_provider") or req.get("provider") or None,
        llm_api_key=req.get("llm_api_key") or req.get("api_key") or None,
        llm_base_url=req.get("llm_base_url") or None,
        llm_model=req.get("default_text_model") or req.get("llm_model") or None,
    )


@router.post("/weather/test")
def test_weather_connection_endpoint(
    req: Dict[str, Any] = Body(default={}),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.db import extract_typed_value, get_conn
    from app.services.geo_astronomy_service import test_qweather_connection

    loc = req.get("location") or req.get("qweather_location") or None
    city = str(req.get("city") or "").strip() or None
    topo_id = str(req.get("topologyId") or req.get("topology_id") or "").strip()
    if topo_id and not loc:
        with get_conn() as conn:
            drow = conn.execute("SELECT configuration FROM dashboard WHERE id = ?", (topo_id,)).fetchone()
            if drow:
                import json as _json

                dcfg = _json.loads(drow["configuration"] or "{}")
                site_id = ((dcfg.get("scope") or {}).get("siteId")) or ((dcfg.get("ngxTopologyMeta") or {}).get("siteId"))
                if site_id:
                    arows = conn.execute(
                        "SELECT attribute_key, bool_v, str_v, long_v, dbl_v, json_v FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'",
                        (site_id,),
                    ).fetchall()
                    amap = {r["attribute_key"]: extract_typed_value(r) for r in arows}
                    if amap.get("qweatherLocation"):
                        loc = str(amap["qweatherLocation"])
                    elif amap.get("longitude") is not None and amap.get("latitude") is not None:
                        loc = f"{round(float(amap['longitude']), 2):.2f},{round(float(amap['latitude']), 2):.2f}"
                    if not city and amap.get("city"):
                        city = str(amap["city"])
    return test_qweather_connection(
        tenant_id=auth.tenant_id,
        weather_provider=req.get("weather_provider") or req.get("provider") or None,
        qweather_api_host=req.get("qweather_api_host") or req.get("qweather_base_url") or None,
        qweather_api_key=req.get("qweather_api_key") or req.get("qweather_appkey") or None,
        location=loc,
        city=city or "山西省第五人民医院（太原）",
    )



@router.post("/topologies/{dashboard_id}/chat/turn")
async def run_scene_chat_turn_endpoint(
    dashboard_id: str,
    req: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.scene_skill_chat_service import run_scene_skill_chat_turn
    kb_payload = req.get("instance_knowledge_files") or req.get("instanceKnowledgeFiles")
    return await run_scene_skill_chat_turn(
        dashboard_id=dashboard_id,
        tenant_id=auth.tenant_id,
        actor=auth.actor,
        message=str(req.get("message") or req.get("prompt") or ""),
        auto_apply=bool(req.get("auto_apply", True)),
        llm_provider=req.get("llm_provider") or req.get("provider") or None,
        llm_api_key=req.get("llm_api_key") or req.get("api_key") or None,
        llm_base_url=req.get("llm_base_url") or None,
        llm_model=req.get("default_text_model") or req.get("llm_model") or None,
        instance_knowledge_files=kb_payload if isinstance(kb_payload, dict) else None,
    )


@router.delete("/topologies/{dashboard_id}/chat/history")
def clear_scene_chat_history_endpoint(
    dashboard_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.scene_skill_chat_service import clear_scene_chat_history
    return clear_scene_chat_history(dashboard_id, auth.tenant_id)


@router.delete("/topologies/{dashboard_id}/skills/{skill_id}")
def delete_learned_scene_skill_endpoint(
    dashboard_id: str,
    skill_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.scene_skill_chat_service import remove_learned_scene_skill
    return remove_learned_scene_skill(dashboard_id, auth.tenant_id, skill_id)

