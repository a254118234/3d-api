#!/usr/bin/env python3
"""
Automated Architecture, Permission & Multi-Model Handover Boundary Verifier
Run before every commit:
    ./.venv/bin/python scripts/verify_boundaries.py
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = ROOT_DIR.parent
sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.db import get_conn, init_db, seed_db  # noqa: E402
from app.main import app  # noqa: E402


def _fail(msg: str) -> None:
    print(f"[BOUNDARY FAIL] {msg}", file=sys.stderr)
    sys.exit(1)


def verify_handover_docs() -> None:
    required_docs = [
        WORKSPACE_DIR / "AGENTS.md",
        ROOT_DIR / "AGENTS.md",
        ROOT_DIR / "docs" / "ARCHITECTURE-AND-BOUNDARIES.md",
        ROOT_DIR / "docs" / "TEMPLATE-INSTANTIATION-PLAYBOOK.md",
        ROOT_DIR / ".agents" / "skills" / "twin-template-governance" / "SKILL.md",
    ]
    for p in required_docs:
        if not p.is_file() or p.stat().st_size < 500:
            _fail(f"Missing or incomplete cross-model handover file: {p}")
    print("  [OK] Cross-model handover docs & .agents skill verified")


def verify_frontend_js_and_redlines() -> None:
    html_path = ROOT_DIR / "app" / "static" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    # 1. Zero Audio in transitions
    if "AudioContext" in html or "webkitAudioContext" in html or "startPortalSciFiAudio" in html:
        _fail("index.html must not contain AudioContext / transition sound synthesis (Zero Audio rule)")

    # 2. Required v3.0 3D engine capabilities
    for token in (
        "city-cyan-rift",
        "city-crimson-arc",
        "city-emerald-vortex",
        "skyProg",
        "stageProg",
        "subBoxes",
        "raycastSceneBuilding",
        "openCampusBuildingDrawer",
    ):
        if token not in html:
            _fail(f"index.html missing core 3D feature token: {token}")

    # 3. Validate inline <script> syntax with macOS JavaScriptCore (jsc) if present
    jsc_bin = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html, flags=re.IGNORECASE)
    if not scripts:
        _fail("No inline <script> found in index.html")
    if jsc_bin.is_file():
        combined = "\n;\n".join(scripts)
        wrapped = f"function __syntax_check__() {{\n{combined}\n}}\nprint('JSC_SYNTAX_OK');\n"
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(wrapped)
            tmp_js = Path(tf.name)
        try:
            proc = subprocess.run([str(jsc_bin), str(tmp_js)], capture_output=True, text=True, timeout=15)
            if proc.returncode != 0 or "JSC_SYNTAX_OK" not in proc.stdout:
                _fail(f"index.html JavaScript syntax error:\n{proc.stdout}\n{proc.stderr}")
        finally:
            tmp_js.unlink(missing_ok=True)
    print("  [OK] index.html WebGL2 engine tokens, Zero-Audio rule & JSC syntax verified")


def verify_db_and_api_boundaries() -> None:
    init_db()
    seed_db()

    with get_conn() as conn:
        custs = conn.execute("SELECT id FROM customer").fetchall()
        if [r["id"] for r in custs] != ["customer-001"]:
            _fail(f"Expected baseline customer ['customer-001'], got {[r['id'] for r in custs]}")

        dash_rows = conn.execute("SELECT id, kind, readonly, configuration FROM dashboard ORDER BY id").fetchall()
        by_id = {r["id"]: r for r in dash_rows}
        for req_id in ("tpl-sx5h-campus", "tpl-chiller-unit", "inst-sx5h-campus", "inst-sx5h-chiller"):
            if req_id not in by_id:
                _fail(f"Missing baseline dashboard/template record: {req_id}")
            cfg = json.loads(by_id[req_id]["configuration"] or "{}")
            for sc in (cfg.get("scene3d") or {}).get("scenes") or []:
                if sc.get("modelType") != "glb":
                    _fail(f"{req_id} must use pure 'glb' modelType")
                if sc.get("spatialProxies"):
                    _fail(f"{req_id} must have zero 3D spatialProxies pins, found {len(sc['spatialProxies'])}")

    client = TestClient(app)
    t_login = client.post("/api/auth/login", json={"username": "tenant@126.com", "password": "12345678"})
    assert t_login.status_code == 200, t_login.text
    t_headers = {"X-Authorization": f"Bearer {t_login.json()['token']}"}

    c_login = client.post("/api/auth/login", json={"username": "customer@126.com", "password": "12345678"})
    assert c_login.status_code == 200, c_login.text
    c_headers = {"X-Authorization": f"Bearer {c_login.json()['token']}"}

    # 1. Verify template prompt & governance files exist on BOTH templates
    for tpl_id in ("tpl-sx5h-campus", "tpl-chiller-unit"):
        flist = client.get(f"/api/energy/scene-templates/{tpl_id}/files", headers=t_headers)
        assert flist.status_code == 200, flist.text
        names = [f["name"] for f in flist.json()["files"]]
        for must_have in ("PROMPT-模板提示词.md", "GOVERNANCE-权限与开发边界.md", "SKILL.md"):
            if must_have not in names:
                _fail(f"{tpl_id} missing '{must_have}' in /files response")
            fcontent = client.get(
                f"/api/energy/scene-templates/{tpl_id}/files/content",
                params={"name": must_have},
                headers=t_headers,
            )
            if fcontent.status_code != 200 or len(fcontent.json().get("content", "")) < 400:
                _fail(f"{tpl_id} file '{must_have}' unreadable or empty")

    # 2. Verify VFS exposes skills/PROMPT-模板提示词.md & skills/GOVERNANCE-权限与开发边界.md
    for inst_id in ("inst-sx5h-campus", "inst-sx5h-chiller"):
        vtree = client.get(f"/api/ai-studio/topologies/{inst_id}/vfs/tree", headers=t_headers)
        assert vtree.status_code == 200, vtree.text
        skills_dir = next((c for c in vtree.json()["children"] if c["name"] == "skills"), None)
        if not skills_dir:
            _fail(f"{inst_id} VFS tree missing skills/ directory")
        skill_names = {c["name"] for c in skills_dir.get("children") or []}
        for must_have in ("PROMPT-模板提示词.md", "GOVERNANCE-权限与开发边界.md", "SKILL.md"):
            if must_have not in skill_names:
                _fail(f"{inst_id} VFS skills/ missing {must_have}")

    # 3. Verify RBAC: CUSTOMER_USER blocked from template admin, AI Studio & asset upload
    assert client.get("/api/energy/scene-templates", headers=c_headers).status_code == 403
    assert client.get("/api/ai-studio/topologies/inst-sx5h-campus/vfs/tree", headers=c_headers).status_code == 403
    assert client.post("/api/energy/topology-assets", content=b"glTF...", headers=c_headers).status_code == 403

    # 4. Verify L1 Template Readonly Protection & Architectural Boundary Guardrails
    ro_preview = client.post(
        "/api/ai-studio/topologies/tpl-sx5h-campus/patch/preview",
        json={"patch": [{"op": "replace", "path": "/meta/name", "value": "非法篡改母本"}]},
        headers=t_headers,
    )
    assert ro_preview.status_code == 200 and ro_preview.json()["valid"] is False

    splat_preview = client.post(
        "/api/ai-studio/topologies/inst-sx5h-campus/patch/preview",
        json={"patch": [{"op": "replace", "path": "/scene3d/scenes/0/modelUrl", "value": "/models/bad.splat"}]},
        headers=t_headers,
    )
    assert splat_preview.status_code == 200 and splat_preview.json()["valid"] is False

    pin_preview = client.post(
        "/api/ai-studio/topologies/inst-sx5h-campus/patch/preview",
        json={
            "patch": [
                {
                    "op": "replace",
                    "path": "/scene3d/scenes/0/spatialProxies",
                    "value": [{"id": "pin-1", "label": "违规扎点", "bbox": {"min": [0, 0, 0], "max": [1, 1, 1]}}],
                }
            ]
        },
        headers=t_headers,
    )
    assert pin_preview.status_code == 200 and pin_preview.json()["valid"] is False

    # 5. Verify L2 Sandbox Security Guardrails block window/fetch access
    bad_l2 = client.post(
        "/api/ai-studio/topologies/inst-sx5h-chiller/code/apply",
        json={
            "slot": "right",
            "file_path": "overrides/EvilCard.js",
            "title": "越权测试",
            "source_code": "export function render(ctx) { fetch('/api/steal'); return window.location.href; }",
            "summary": "test",
        },
        headers=t_headers,
    )
    assert bad_l2.status_code == 400

    print("  [OK] SQLite baseline, Zero-Pin pure GLB, Template Prompts/Governance, VFS & RBAC/L1/L2 guardrails verified")


if __name__ == "__main__":
    print("=== Running 3D Digital Twin Architecture & Boundary Audit ===")
    verify_handover_docs()
    verify_frontend_js_and_redlines()
    verify_db_and_api_boundaries()
    print("=== ALL ARCHITECTURAL & PERMISSION BOUNDARIES VERIFIED ===")
