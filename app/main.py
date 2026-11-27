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
NGX_PUBLIC_MODELS_DIR = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/models")
NGX_PUBLIC_DOCS_DIR = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/docs")
NGX_PUBLIC_PACKS_DIR = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/template-packs")


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    seed_db()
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
    return FileResponse(STATIC_INDEX, headers={"Cache-Control": "no-cache"})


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
    if normalized == "api" or normalized.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    if normalized.startswith("splats/") or normalized.lower().endswith((".splat", ".ply", ".sog", ".ksplat")):
        raise HTTPException(status_code=404, detail="Gaussian splatting assets are disabled; pure GLB mode active")

    candidate = (STATIC_DIR / normalized).resolve()
    if candidate.is_file() and str(candidate).startswith(str(STATIC_DIR)):
        return FileResponse(candidate, headers={"Cache-Control": "no-cache"})

    return FileResponse(STATIC_INDEX, headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), reload=True)
