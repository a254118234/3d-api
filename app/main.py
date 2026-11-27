from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Dict, Optional

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.db import get_db_path, init_db, seed_db
from app.routers import ai_studio, tb_core, tb_energy_ngx, ws_telemetry
from app.services.simulator_service import energy_simulator

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_INDEX = STATIC_DIR / "index.html"
SPLATS_DIR = STATIC_DIR / "splats"
SPLATS_DIR.mkdir(parents=True, exist_ok=True)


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
app.mount("/assets/splats", StaticFiles(directory=str(SPLATS_DIR)), name="splats")

TIANJIAO_GLB_PATH = Path("/Volumes/Data/workspace/3d-ngx/天骄科技园.glb")


@app.get("/assets/models/tianjiao_park.glb", include_in_schema=False)
def serve_tianjiao_glb() -> FileResponse:
    return FileResponse(TIANJIAO_GLB_PATH, media_type="model/gltf-binary")


@app.get("/api/health", tags=["System"])
def health_check() -> Dict[str, str]:
    return {
        "status": "ok",
        "service": "3d-api",
        "dbPath": str(get_db_path()),
    }


@app.get("/", include_in_schema=False)
@app.get("/login", include_in_schema=False)
@app.get("/customers", include_in_schema=False)
@app.get("/customers/{customer_id}/scenes", include_in_schema=False)
@app.get("/templates", include_in_schema=False)
@app.get("/settings", include_in_schema=False)
@app.get("/closed-loop", include_in_schema=False)
@app.get("/runtime", include_in_schema=False)
@app.get("/studio/editor/{scene_id}", include_in_schema=False)
@app.get("/digital-twin/runtime/{scene_id}", include_in_schema=False)
def studio_spa_index(customer_id: Optional[str] = None, scene_id: Optional[str] = None) -> FileResponse:
    """Serve Studio SPA shell on all frontend history routes so refresh/direct open never returns 404."""
    _ = (customer_id, scene_id)
    return FileResponse(STATIC_INDEX)


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), reload=True)
