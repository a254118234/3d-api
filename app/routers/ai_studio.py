from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.db import get_conn
from app.models.dashboard import (
    AiProposalRequest,
    AiProposalResponse,
    DesensitizePublishRequest,
    DesensitizePublishResponse,
    PatchApplyRequest,
    PatchApplyResponse,
    PatchPreviewRequest,
    PatchPreviewResponse,
    RollbackRequest,
    VfsFileResponse,
    VfsTreeNode,
    VfsWriteRequest,
)
from app.models.tb_models import AuthContext, RevisionOut
from app.routers.tb_core import require_tenant_admin
from app.services.ai_service import generate_ai_proposal, stream_ai_proposal
from app.services.desensitize_service import publish_desensitized_mirror
from app.services.patch_service import apply_patch, preview_patch, rollback_dashboard
from app.services.vfs_service import get_vfs_tree, read_vfs_file, write_vfs_file

router = APIRouter(prefix="/api/ai-studio", tags=["AI Studio & VFS"])


# --- VFS Projection Endpoints (Tenant Admin Design Only) ---


@router.get("/dashboards/{dashboard_id}/vfs/tree", response_model=VfsTreeNode)
def vfs_tree(
    dashboard_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> VfsTreeNode:
    return get_vfs_tree(dashboard_id)


@router.get("/dashboards/{dashboard_id}/vfs/file", response_model=VfsFileResponse)
def vfs_read_file(
    dashboard_id: str,
    path: str = Query(..., description="Relative VFS path, e.g. dashboard.json, scene3d.json, widgets/w-kpi-pv.json"),
    auth: AuthContext = Depends(require_tenant_admin),
) -> VfsFileResponse:
    return read_vfs_file(dashboard_id, path)


@router.put("/dashboards/{dashboard_id}/vfs/file")
def vfs_write_file(
    dashboard_id: str,
    req: VfsWriteRequest,
    path: str = Query(..., description="Relative VFS path to update"),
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


# --- AI Proposal Endpoints (Never mutates DB directly; Tenant Admin Design Only) ---


@router.post("/dashboards/{dashboard_id}/propose", response_model=AiProposalResponse)
def ai_propose(
    dashboard_id: str,
    req: AiProposalRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> AiProposalResponse:
    return generate_ai_proposal(dashboard_id, req.prompt, req.vfs_focus_path)


@router.post("/dashboards/{dashboard_id}/propose/stream")
async def ai_propose_stream(
    dashboard_id: str,
    req: AiProposalRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> StreamingResponse:
    return StreamingResponse(
        stream_ai_proposal(dashboard_id, req.prompt, req.vfs_focus_path),
        media_type="text/event-stream",
    )


# --- RFC 6902 Patch Confirmation Gate & Revision Rollback Stack (Tenant Admin Design Only) ---


@router.post("/dashboards/{dashboard_id}/patch/preview", response_model=PatchPreviewResponse)
def patch_preview(
    dashboard_id: str,
    req: PatchPreviewRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> PatchPreviewResponse:
    return preview_patch(dashboard_id, req.patch)


@router.post("/dashboards/{dashboard_id}/patch/apply", response_model=PatchApplyResponse)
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


@router.get("/dashboards/{dashboard_id}/revisions", response_model=List[RevisionOut])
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


@router.post("/dashboards/{dashboard_id}/rollback", response_model=PatchApplyResponse)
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


# --- Desensitized Mirror Release Pipeline (Tenant Admin Only) ---


@router.post("/dashboards/{dashboard_id}/publish-mirror", response_model=DesensitizePublishResponse)
def publish_mirror(
    dashboard_id: str,
    req: DesensitizePublishRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> DesensitizePublishResponse:
    return publish_desensitized_mirror(dashboard_id, req, auth.tenant_id)
