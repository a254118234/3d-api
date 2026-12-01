#!/usr/bin/env python3
"""
Automated Architecture, Permission & Multi-Model Handover Boundary Verifier
Run before every commit (automatically invoked by .git/hooks/pre-commit):
    ./.venv/bin/python scripts/verify_boundaries.py
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = ROOT_DIR.parent
sys.path.insert(0, str(ROOT_DIR))

# Run boundary audit against an isolated temporary SQLite DB so it never collides with live 8090 uvicorn
_AUDIT_TMP_DIR = Path(tempfile.mkdtemp(prefix="twin_boundary_audit_"))
atexit.register(lambda: shutil.rmtree(_AUDIT_TMP_DIR, ignore_errors=True))
os.environ.setdefault("TB_MOCK_DB_PATH", str(_AUDIT_TMP_DIR / "boundary_audit.db"))
os.environ.setdefault("DISABLE_SIMULATOR", "1")
os.environ.setdefault("DISABLE_TEMPLATE_DISK_SYNC", "1")

from fastapi.testclient import TestClient  # noqa: E402
from app.db import get_conn, init_db, seed_db  # noqa: E402
from app.main import app  # noqa: E402


def _fail(msg: str) -> None:
    print(f"[BOUNDARY FAIL] {msg}", file=sys.stderr)
    sys.exit(1)


def verify_handover_docs_and_hygiene() -> None:
    required_docs = [
        ROOT_DIR / "AGENTS.md",
        ROOT_DIR / "docs" / "ARCHITECTURE-AND-BOUNDARIES.md",
        ROOT_DIR / "docs" / "TEMPLATE-INSTANTIATION-PLAYBOOK.md",
        ROOT_DIR / ".agents" / "skills" / "twin-template-governance" / "SKILL.md",
        ROOT_DIR / "scripts" / "install_git_hooks.sh",
        ROOT_DIR / "scripts" / "twin_asset_cli.py",
        ROOT_DIR / "app" / "services" / "template_package_service.py",
        ROOT_DIR / "app" / "services" / "scene_skill_chat_service.py",
    ]
    ws_agents = WORKSPACE_DIR / "AGENTS.md"
    try:
        if ws_agents.is_file():
            required_docs.insert(0, ws_agents)
    except PermissionError:
        pass
    for p in required_docs:
        if not p.is_file() or p.stat().st_size < 300:
            _fail(f"Missing or incomplete cross-model handover file: {p}")

    # Ensure zero legacy Gaussian Splatting scripts remain in scripts/
    bad_scripts = [
        p.name
        for p in (ROOT_DIR / "scripts").iterdir()
        if p.is_file() and any(k in p.name.lower() for k in ("splat", "ply"))
    ]
    if bad_scripts:
        _fail(f"Forbidden legacy splat/ply scripts found in scripts/: {bad_scripts}")

    hook_file = ROOT_DIR / ".git" / "hooks" / "pre-commit"
    if not hook_file.is_file() or not os.access(hook_file, os.X_OK):
        _fail("Git pre-commit hook (.git/hooks/pre-commit) is missing or not executable")

    print("  [OK] Cross-model handover docs, zero-splat repo hygiene & Git pre-commit hook verified")


def verify_frontend_js_and_redlines() -> None:
    html_path = ROOT_DIR / "app" / "static" / "index.html"
    html = html_path.read_text(encoding="utf-8")

    # 1. Zero Audio in transitions
    if "AudioContext" in html or "webkitAudioContext" in html or "startPortalSciFiAudio" in html:
        _fail("index.html must not contain AudioContext / transition sound synthesis (Zero Audio rule)")

    # 2. Required v3.0+ 3D engine, visual mesh binder & peer-group navigation capabilities
    for token in (
        "city-cyan-rift",
        "city-crimson-arc",
        "city-emerald-vortex",
        "skyProg",
        "stageProg",
        "subBoxes",
        "raycastSceneBuilding",
        "resolveEffectiveBuildingMeta",
        "inspectCatalogSceneModel",
        "refreshStudioObjectBinder",
        "refreshPeerGroupNavigation",
        "peerGroupNavWrap",
        "splatProg",
        "loadSplat",
        "getActiveSceneHitVolumes",
        "draw3dWireframeBox",
        "refreshStudioHitVolumeCalibrator",
        "newDashAssetPolicy",
        "downloadTemplatePackageZip",
        "handleImportTemplateZipFile",
        "openTemplateSyncModal",
        "refreshInstanceTemplateSyncBadge",
        "sendSceneChatMessage",
        "renderSceneChatContextAndMessages",
    ):
        if token not in html:
            _fail(f"index.html missing core 3D feature token: {token}")

    # 3. Validate inline <script> syntax & Zero-Project-Hardcoding purity with macOS JavaScriptCore (jsc)
    jsc_bin = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html, flags=re.IGNORECASE)
    if not scripts:
        _fail("No inline <script> found in index.html")
    combined = "\n;\n".join(scripts)
    for forbidden_l0_literal in (
        "shanxi_5th_hospital",
        "tianjiao.glb",
        "sx5h_real_campus",
        "sx5h_basement_plant",
        "sx5h_campus_lines",
        "GT150_PIPE_HEX_BY_BASE",
        "900冷吨",
        "低氮真空锅炉",
        "300KW",
        "vec2(109.06",
        "37.8081",
        "112.5618",
        "dev-sx5h-",
        "inst-sx5h-",
        "nk4nmwmf8g",
        "isSx5hCampusWuyuanActive",
        "山西省第五人民医院",
        "学府公园",
        "10号住院楼",
    ):
        if forbidden_l0_literal in combined:
            _fail(f"L0 index.html <script> leaked project-specific hardcoding: '{forbidden_l0_literal}'")
    if jsc_bin.is_file():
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
    print("  [OK] index.html WebGL2 engine tokens, L0 Zero-Hardcoding purity, Zero-Audio rule & JSC syntax verified")


def verify_db_and_api_boundaries() -> None:
    init_db()
    seed_db()

    with get_conn() as conn:
        custs = conn.execute("SELECT id, title FROM customer ORDER BY id").fetchall()
        if [(r["id"], r["title"]) for r in custs] != [("customer-001", "天骄科技园"), ("customer-002", "山西省第五人民医院")]:
            _fail(f"Expected dual baseline customers 天骄科技园 & 山西省第五人民医院, got {[(r['id'], r['title']) for r in custs]}")

        dash_rows = conn.execute("SELECT id, kind, readonly, configuration FROM dashboard ORDER BY id").fetchall()
        by_id = {r["id"]: r for r in dash_rows}
        for req_id in ("tpl-sx5h-campus", "tpl-chiller-unit", "inst-sx5h-campus", "inst-sx5h-chiller", "inst-sx5h-hospital", "inst-sx5h-basement"):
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

    c2_login = client.post("/api/auth/login", json={"username": "kh2", "password": "123456"})
    assert c2_login.status_code == 200 and c2_login.json()["customer_id"] == "customer-002", c2_login.text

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

    # 2. Verify GLB Binary Automated Inspector on all 4 built-in pure-GLB models
    insp_campus = client.get("/api/energy/scene-catalog/scene-sx5h-campus/inspect", headers=t_headers)
    assert insp_campus.status_code == 200, insp_campus.text
    c_rep = insp_campus.json()
    if not c_rep.get("pureGlbVerified") or c_rep["stats"]["interactiveCount"] < 8:
        _fail(f"Campus GLB inspection expected >=8 interactive building nodes, got {c_rep['stats']}")

    insp_chiller = client.get("/api/energy/scene-catalog/scene-chiller-unit/inspect", headers=t_headers)
    assert insp_chiller.status_code == 200, insp_chiller.text
    ch_rep = insp_chiller.json()
    if ch_rep["stats"]["fanCount"] < 1 or ch_rep["stats"]["pipeCount"] < 1:
        _fail(f"Chiller GLB inspection expected fan & pipe nodes, got {ch_rep['stats']}")

    insp_real_hosp = client.get("/api/energy/scene-catalog/scene-sx5h-real-campus/inspect", headers=t_headers)
    assert insp_real_hosp.status_code == 200, insp_real_hosp.text
    rh_rep = insp_real_hosp.json()
    if not rh_rep.get("pureGlbVerified") or rh_rep["stats"]["interactiveCount"] < 15 or rh_rep["bounds"]["size"][0] < 100:
        _fail(f"Real SX5H Hospital GLB inspection expected >=15 buildings & normalized meter bounds, got {rh_rep}")

    insp_basement = client.get("/api/energy/scene-catalog/scene-sx5h-basement/inspect", headers=t_headers)
    assert insp_basement.status_code == 200, insp_basement.text
    bs_rep = insp_basement.json()
    if not bs_rep.get("pureGlbVerified") or bs_rep["stats"]["interactiveCount"] < 20 or bs_rep["stats"]["pipeCount"] < 50:
        _fail(f"SX5H Basement Plant GLB inspection expected >=20 equipment & >=50 pipes, got {bs_rep['stats']}")

    # 3. Verify Object-Bindings RBAC & Readonly Template Protection
    assert (
        client.put(
            "/api/energy/topologies/inst-sx5h-campus/object-bindings",
            json={"bindings": []},
            headers=c_headers,
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/energy/topologies/tpl-sx5h-campus/object-bindings",
            json={"bindings": []},
            headers=t_headers,
        ).status_code
        == 403
    )

    # 3b. Verify PRODUCT-CHARTER §2.3 Asset-Group Reverse Scene Index & Peer Navigation
    rev_idx = client.get("/api/energy/sites/asset-park-001/asset-scene-index", headers=t_headers)
    assert rev_idx.status_code == 200, rev_idx.text
    g_by_kind = rev_idx.json().get("groupsByKind") or {}
    for gk in ("area", "space", "item"):
        if gk not in g_by_kind or not g_by_kind[gk].get("groups"):
            _fail(f"asset-scene-index missing groupKind '{gk}'")
        for g_item in g_by_kind[gk]["groups"]:
            if "·" in g_item["label"] or "用能分项-" in g_item["label"]:
                _fail(f"Technical asset name leaked into display label: {g_item['label']}")
            if not g_item["hasScene"] and g_item["statusLabel"] != "未建场景":
                _fail(f"Unbound group '{g_item['assetId']}' must explicitly show '未建场景'")

    peer_nav = client.get("/api/energy/topologies/inst-sx5h-chiller/peer-navigation", headers=c_headers)
    assert peer_nav.status_code == 200 and peer_nav.json()["platform"]["groupKind"] == "space"

    # 4. Verify VFS exposes skills/PROMPT-模板提示词.md & skills/GOVERNANCE-权限与开发边界.md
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

    # 5. Verify RBAC: CUSTOMER_USER blocked from template admin, AI Studio & asset upload
    assert client.get("/api/energy/scene-templates", headers=c_headers).status_code == 403
    assert client.get("/api/ai-studio/topologies/inst-sx5h-campus/vfs/tree", headers=c_headers).status_code == 403
    assert client.post("/api/energy/topology-assets", content=b"glTF...", headers=c_headers).status_code == 403

    # 6. Verify L1 Template Readonly Protection & Architectural Boundary Guardrails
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

    # 7. Verify L2 Sandbox Security Guardrails block window/fetch access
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

    print("  [OK] SQLite baseline, GLB Inspector, Visual Object-Bindings, Zero-Pin & RBAC/L1/L2 guardrails verified")


def verify_layered_imports_and_seed_hygiene() -> None:
    import sqlite3

    # 1. Enforce strict one-way layered architecture & zero project-specific pollution in generic services/routers
    services_dir = ROOT_DIR / "app" / "services"
    for py_file in sorted(services_dir.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        if re.search(r"^\s*(?:from|import)\s+app\.routers\b", src, flags=re.M):
            _fail(f"Reverse layered dependency forbidden: {py_file.name} imports app.routers")

    pure_backend_modules = [
        ROOT_DIR / "app" / "services" / "geo_astronomy_service.py",
        ROOT_DIR / "app" / "services" / "simulator_service.py",
        ROOT_DIR / "app" / "services" / "ai_service.py",
        ROOT_DIR / "app" / "services" / "patch_service.py",
        ROOT_DIR / "app" / "services" / "webcoding_service.py",
        ROOT_DIR / "app" / "routers" / "ai_studio.py",
        ROOT_DIR / "app" / "routers" / "ws_telemetry.py",
    ]
    for mod_path in pure_backend_modules:
        mod_src = mod_path.read_text(encoding="utf-8")
        for banned_tok in ("dev-sx5h-", "asset-park-002", "customer-002", "nk4nmwmf8g", "gtems-150", "山西省第五人民医院"):
            if banned_tok in mod_src:
                _fail(f"Generic backend module {mod_path.name} leaked project-specific literal: '{banned_tok}'")

    ngx_router_src = (ROOT_DIR / "app" / "routers" / "tb_energy_ngx.py").read_text(encoding="utf-8")
    if "is_park2" in ngx_router_src or "asset-park-002" in ngx_router_src:
        _fail("tb_energy_ngx.py must resolve site tariffs & load dynamically from ASSET attributes without asset-park-002 branches")

    # 2. Enforce zero plaintext API keys, up-to-date schema, and zero orphan overrides in tracked `tb_mock.seed.db`
    seed_db_path = ROOT_DIR / "data" / "tb_mock.seed.db"
    if seed_db_path.is_file():
        sconn = sqlite3.connect(str(seed_db_path))
        sconn.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in sconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "scene_chat_message" not in tables:
                _fail("tb_mock.seed.db is missing required table 'scene_chat_message'")
            for trow in sconn.execute("SELECT id, additional_info FROM tenant").fetchall():
                raw_info = trow["additional_info"] or ""
                if "sk-" in raw_info:
                    _fail(f"Secret leak in tb_mock.seed.db tenant '{trow['id']}' additional_info")
                parsed_info = json.loads(raw_info or "{}")
                if (parsed_info.get("settings") or {}).get("llm_api_key"):
                    _fail(f"Non-empty llm_api_key in tb_mock.seed.db tenant '{trow['id']}'")
            secret_attrs = sconn.execute(
                """
                SELECT entity_id, attribute_key, str_v, json_v
                FROM attribute_kv
                WHERE attribute_key IN ('llm_api_key', 'api_key', 'qweather_api_key', 'qweather_appkey')
                   OR coalesce(str_v, '') LIKE '%sk-%'
                """
            ).fetchall()
            for srow in secret_attrs:
                if (srow["str_v"] or "").strip() or "sk-" in (srow["json_v"] or ""):
                    _fail(f"Secret leak in tb_mock.seed.db attribute_kv: {dict(srow)}")
            legacy_alias = "\u67d0\u4e09\u7532\u533b\u9662"
            bad_titles = sconn.execute(
                "SELECT id, title FROM dashboard WHERE title LIKE ? OR configuration LIKE ?",
                (f"%{legacy_alias}%", f"%{legacy_alias}%"),
            ).fetchall()
            if bad_titles:
                _fail(f"Forbidden placeholder hospital alias found in tb_mock.seed.db: {[dict(r) for r in bad_titles]}")
            orphan_ovs = sconn.execute(
                "SELECT id, dashboard_id FROM dashboard_code_override WHERE dashboard_id NOT IN (SELECT id FROM dashboard)"
            ).fetchall()
            if orphan_ovs:
                _fail(f"Orphan dashboard_code_override rows in tb_mock.seed.db: {[dict(r) for r in orphan_ovs]}")
        finally:
            sconn.close()

    print("  [OK] One-way Service layer imports & zero-secret clean seed DB verified")


def verify_three_way_bidirectional_sync() -> None:
    import time as _time
    from app.services.template_disk_sync_service import (
        export_template_to_disk,
        sync_all_instances,
        sync_all_templates,
    )
    from app.services.template_package_service import compute_template_upgrade_status

    packs_dir = _AUDIT_TMP_DIR / "test_template_packs"
    inst_dir = _AUDIT_TMP_DIR / "test_instance_packs"
    backups_dir = _AUDIT_TMP_DIR / "test_sync_backups"
    os.environ["SYNC_BACKUPS_DIR"] = str(backups_dir)

    # 1. Materialize DB -> Disk baseline (`manifest.json` 3-way lock)
    exp = export_template_to_disk("tpl-chiller-unit", packs_root=packs_dir)
    assert exp["writtenCount"] > 0 and (packs_dir / "tpl-chiller-unit" / "manifest.json").is_file()

    # 2. Disk-only edit (`SKILL.md` + `overrides/DevSyncProbeCard.js`) -> fast-forward Disk -> DB, bumps revision & triggers instance upgrade notice
    skill_fp = packs_dir / "tpl-chiller-unit" / "SKILL.md"
    orig_skill = skill_fp.read_text(encoding="utf-8")
    skill_fp.write_text(orig_skill + "\n<!-- dev-local-sync-marker -->\n", encoding="utf-8")
    ov_fp = packs_dir / "tpl-chiller-unit" / "overrides" / "DevSyncProbeCard.js"
    ov_fp.parent.mkdir(parents=True, exist_ok=True)
    ov_fp.write_text("export function render(ctx) { return '<div>sync-probe-v1</div>'; }\n", encoding="utf-8")

    with get_conn() as conn:
        rev_before = int(conn.execute("SELECT revision FROM dashboard WHERE id = 'tpl-chiller-unit'").fetchone()["revision"])

    r_pull = sync_all_templates(mode="bidirectional", template_id="tpl-chiller-unit", prefer="safe", packs_root=packs_dir)
    item_pull = r_pull["results"][0]
    assert item_pull["action"] == "synced" and "SKILL.md" in item_pull["pulledToDbFiles"], item_pull
    assert "overrides/DevSyncProbeCard.js" in item_pull["pulledToDbFiles"], item_pull
    assert item_pull["revision"] == rev_before + 1, item_pull

    with get_conn() as conn:
        inst_row = conn.execute("SELECT * FROM dashboard WHERE id = 'inst-sx5h-chiller'").fetchone()
        upg = compute_template_upgrade_status(conn, inst_row, "tenant-001")
        assert upg["updateAvailable"] is True, upg

    # 3. Simulate `git checkout` resetting disk `mtime` to future while ONLY DB changed -> DB must NOT be overwritten!
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = 'tpl-chiller-unit'").fetchone()
        cfg = json.loads(row["configuration"])
        cfg["ngxTemplateMeta"]["textFiles"]["requirements.md"] = cfg["ngxTemplateMeta"]["textFiles"].get("requirements.md", "") + "\n<!-- db-ahead-marker -->\n"
        conn.execute(
            "UPDATE dashboard SET revision = revision + 1, configuration = ?, updated_time = ? WHERE id = 'tpl-chiller-unit'",
            (json.dumps(cfg, ensure_ascii=False), int(_time.time() * 1000)),
        )
    req_fp = packs_dir / "tpl-chiller-unit" / "requirements.md"
    future_ts = _time.time() + 3600
    os.utime(req_fp, (future_ts, future_ts))

    r_push = sync_all_templates(mode="bidirectional", template_id="tpl-chiller-unit", prefer="safe", packs_root=packs_dir)
    item_push = r_push["results"][0]
    assert "requirements.md" in item_push["writtenToDiskFiles"] and item_push["pulledToDbCount"] == 0, item_push
    assert "<!-- db-ahead-marker -->" in req_fp.read_text(encoding="utf-8")

    # 4. True 2-sided concurrent edit -> `prefer='safe'` holds conflict without overwriting either side AND creates dual `.db.bak` + `.disk.bak`
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = 'tpl-chiller-unit'").fetchone()
        cfg = json.loads(row["configuration"])
        cfg["ngxTemplateMeta"]["textFiles"]["SKILL.md"] = orig_skill + "\n<!-- db-concurrent-edit -->\n"
        conn.execute(
            "UPDATE dashboard SET revision = revision + 1, configuration = ? WHERE id = 'tpl-chiller-unit'",
            (json.dumps(cfg, ensure_ascii=False),),
        )
    skill_fp.write_text(orig_skill + "\n<!-- disk-concurrent-edit -->\n", encoding="utf-8")

    r_conf = sync_all_templates(mode="bidirectional", template_id="tpl-chiller-unit", prefer="safe", packs_root=packs_dir)
    item_conf = r_conf["results"][0]
    assert item_conf["action"] == "conflict_held" and item_conf["conflictCount"] == 1, item_conf
    assert "<!-- disk-concurrent-edit -->" in skill_fp.read_text(encoding="utf-8")
    b_dir = Path(item_conf["backupDir"])
    assert (b_dir / "SKILL.md.db.bak").is_file() and (b_dir / "SKILL.md.disk.bak").is_file()

    # Resolve conflict explicitly with `prefer='db'` and restore clean state
    with get_conn() as conn:
        conn.execute("DELETE FROM dashboard_code_override WHERE dashboard_id = 'tpl-chiller-unit' AND file_path = 'overrides/DevSyncProbeCard.js'")
        row = conn.execute("SELECT * FROM dashboard WHERE id = 'tpl-chiller-unit'").fetchone()
        cfg = json.loads(row["configuration"])
        cfg["ngxTemplateMeta"]["textFiles"]["SKILL.md"] = orig_skill
        conn.execute("UPDATE dashboard SET revision = 1, configuration = ? WHERE id = 'tpl-chiller-unit'", (json.dumps(cfg, ensure_ascii=False),))
    ov_fp.unlink(missing_ok=True)
    sync_all_templates(mode="bidirectional", template_id="tpl-chiller-unit", prefer="db", packs_root=packs_dir)

    # 5. Verify L2 Instance Pack round-trip (`instance.json` + `overrides/*.js` + `knowledge/*`)
    r_inst = sync_all_instances(mode="bidirectional", instance_id="inst-sx5h-chiller", prefer="safe", packs_root=inst_dir)
    assert r_inst["syncedCount"] == 1 and (inst_dir / "inst-sx5h-chiller" / "instance.json").is_file()

    print("  [OK] 3-Way SHA-256 lossless bidirectional sync (L1 templates + L2 instances + conflict backup) verified")


if __name__ == "__main__":
    print("=== Running 3D Digital Twin Architecture & Boundary Audit ===")
    verify_handover_docs_and_hygiene()
    verify_layered_imports_and_seed_hygiene()
    verify_frontend_js_and_redlines()
    verify_db_and_api_boundaries()
    verify_three_way_bidirectional_sync()
    print("=== ALL ARCHITECTURAL & PERMISSION BOUNDARIES VERIFIED ===")
