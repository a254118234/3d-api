from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Dict, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.db import get_db_path, init_db, seed_db
from app.routers import ai_studio, tb_core, tb_energy_ngx, ws_telemetry
from app.services.simulator_service import energy_simulator

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR") or Path(__file__).resolve().parent.parent.parent)
NGX_REPO_DIR = Path(os.environ.get("NGX_REPO_DIR") or (WORKSPACE_DIR / "3d-ngx"))
NGX_PUBLIC_MODELS_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "models"
NGX_PUBLIC_DOCS_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "docs"
NGX_PUBLIC_PACKS_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "template-packs"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    seed_db()
    if os.environ.get("DISABLE_TEMPLATE_DISK_SYNC") != "1":
        from app.services.template_disk_sync_service import sync_all_templates

        try:
            sync_all_templates(mode="bidirectional", prefer="safe")
        except Exception:
            pass
    if os.environ.get("DISABLE_SIMULATOR") != "1":
        energy_simulator.start()
    try:
        yield
    finally:
        await energy_simulator.stop()


app = FastAPI(
    title="3d-api (ThingsBoard & Guard-Energy Aligned Simulation Backend)",
    version="2.0.0",
    description="Local FastAPI + SQLite stand-in backend strictly aligned with ThingsBoard (`guard-server` + `guard-energy`) and `3d-ngx`.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(tb_core.router)
app.include_router(tb_energy_ngx.router)
app.include_router(ai_studio.router)
app.include_router(ws_telemetry.router)
CAMPUS_CAD_PDF = WORKSPACE_DIR / "平面图" / "提取自空调机房改造图纸.pdf"
YDPQ200_MANUAL_PDF = WORKSPACE_DIR / "设备文档" / "YDPQ200电能质量分析仪-雅达技术说明书.pdf"


@app.get("/docs/campus-cad-plan.pdf", include_in_schema=False)
def serve_campus_cad_pdf() -> FileResponse:
    try:
        exists = CAMPUS_CAD_PDF.is_file()
    except OSError:
        exists = False
    if not exists:
        raise HTTPException(status_code=404, detail="Campus CAD PDF not found")
    return FileResponse(CAMPUS_CAD_PDF, media_type="application/pdf")


@app.get("/docs/YDPQ200-manual.pdf", include_in_schema=False)
def serve_ydpq200_manual_pdf() -> FileResponse:
    try:
        exists = YDPQ200_MANUAL_PDF.is_file()
    except OSError:
        exists = False
    if not exists:
        raise HTTPException(status_code=404, detail="YDPQ200 manual PDF not found")
    return FileResponse(YDPQ200_MANUAL_PDF, media_type="application/pdf")


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="app-static")
if NGX_PUBLIC_MODELS_DIR.exists():
    app.mount("/models", StaticFiles(directory=str(NGX_PUBLIC_MODELS_DIR)), name="public-models")
if NGX_PUBLIC_DOCS_DIR.exists():
    app.mount("/docs", StaticFiles(directory=str(NGX_PUBLIC_DOCS_DIR)), name="public-docs")
if NGX_PUBLIC_PACKS_DIR.exists():
    app.mount("/template-packs", StaticFiles(directory=str(NGX_PUBLIC_PACKS_DIR)), name="public-template-packs")


@app.get("/api/health", tags=["System"])
def health_check() -> Dict[str, str]:
    return {
        "status": "ok",
        "service": "3d-api",
        "dbPath": str(get_db_path()),
    }


@app.get("/", include_in_schema=False)
def studio_root() -> FileResponse:
    return FileResponse(STATIC_INDEX, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


@app.get("/{full_path:path}", include_in_schema=False)
def studio_spa_fallback(full_path: str, customer_id: Optional[str] = None) -> FileResponse:
    """
    Universal SPA history fallback:
    - Any unmatched `/api/...` route returns a proper HTTP 404 JSON error.
    - Static files under `app/static/` are served directly if present.
    - Every frontend browser route (`/customers`, `/customers/.../scenes`, `/templates`, `/studio/editor/...`, etc.)
      serves `index.html` so browser refresh NEVER shows `{"detail":"Not Found"}`.
    """
    _ = customer_id
    normalized = full_path.lstrip("/")
    if normalized in {"api", "gtems-api"} or normalized.startswith(("api/", "gtems-api/")):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    if normalized.startswith("splats/") or normalized.lower().endswith((".splat", ".ply", ".sog", ".ksplat")):
        raise HTTPException(status_code=404, detail="Gaussian splatting assets are disabled; pure GLB mode active")

    candidate = (STATIC_DIR / normalized).resolve()
    if candidate.is_file() and str(candidate).startswith(str(STATIC_DIR)):
        return FileResponse(candidate, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    return FileResponse(STATIC_INDEX, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), reload=True)
