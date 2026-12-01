from __future__ import annotations

import struct
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_v3_arch.db"
    monkeypatch.setenv("TB_MOCK_DB_PATH", str(db_file))
    monkeypatch.setenv("DISABLE_SIMULATOR", "1")

    from app.main import app

    with TestClient(app) as c:
        yield c


def _tenant_headers(client: TestClient) -> dict[str, str]:
    tok = client.post("/api/auth/login", json={"username": "zh", "password": "123456"}).json()["token"]
    return {"X-Authorization": f"Bearer {tok}"}


def test_zero_hardcoding_zero_audio_and_sandbox_isolation_audit():
    """
    Verify that active UI & AI services contain:
    1. ZERO hardcoded concrete device IDs (`dev-chiller-001`, `dev-inv-001`, etc.)
    2. ZERO transition audio synthesis (`AudioContext` / `startPortalSciFiAudio`)
    3. Strict `<iframe sandbox="allow-scripts">` without `allow-same-origin`
    """
    api_root = Path(__file__).resolve().parent.parent
    ui_and_ai_targets = [
        api_root / "app" / "static" / "index.html",
        api_root / "app" / "routers" / "tb_energy_ngx.py",
        api_root / "app" / "services" / "webcoding_service.py",
        api_root / "app" / "services" / "ai_service.py",
    ]
    forbidden_device_ids = [
        "dev-chiller-001",
        "dev-chiller-002",
        "dev-chiller-201",
        "dev-meter-001",
        "dev-inv-001",
        "dev-plc-001",
    ]
    for fpath in ui_and_ai_targets:
        content = fpath.read_text(encoding="utf-8")
        for did in forbidden_device_ids:
            assert did not in content, f"Hardcoded device ID '{did}' found in {fpath}"

    index_html = (api_root / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'sandbox="allow-scripts"' in index_html
    assert "allow-same-origin" not in index_html
    assert "AudioContext" not in index_html
    assert "city-cyan-rift" in index_html
    assert "subBoxes" in index_html


def test_template_prompt_governance_suite_and_custom_glb_upload(client: TestClient):
    h = _tenant_headers(client)

    # 1. Both baseline templates expose full prompt, governance & SKILL suites
    tpls = client.get("/api/energy/scene-templates", headers=h).json()
    assert {t["id"] for t in tpls} == {"tpl-sx5h-campus", "tpl-chiller-unit"}

    for tpl_id in ("tpl-sx5h-campus", "tpl-chiller-unit"):
        files = client.get(f"/api/energy/scene-templates/{tpl_id}/files", headers=h).json()["files"]
        fnames = {f["name"] for f in files}
        assert {
            "PROMPT-模板提示词.md",
            "GOVERNANCE-权限与开发边界.md",
            "SKILL.md",
            "README-母本.md",
            "object-binding.json",
            "style-pack.json",
        }.issubset(fnames)

        prompt_doc = client.get(
            f"/api/energy/scene-templates/{tpl_id}/files/content",
            params={"name": "PROMPT-模板提示词.md"},
            headers=h,
        ).json()["content"]
        assert "spatialProxies: []" in prompt_doc
        assert "city-cyan-rift" in prompt_doc
        assert "Zero Audio" in prompt_doc

    # 2. Catalog rejects `.splat` and accepts valid `.glb` binary header
    bad_splat = client.post(
        "/api/energy/scene-catalog/upload?label=BadSplat",
        headers={**h, "Content-Type": "application/octet-stream"},
        content=b"splat-binary",
    )
    assert bad_splat.status_code == 400

    # Minimal valid glTF 2.0 binary header (`glTF` + version 2 + length 20 + JSON chunk)
    minimal_json = b'{"asset":{"version":"2.0"}} '
    total_len = 12 + 8 + len(minimal_json)
    glb_bytes = struct.pack("<4sII", b"glTF", 2, total_len) + struct.pack("<I4s", len(minimal_json), b"JSON") + minimal_json
    up_ok = client.post(
        "/api/energy/scene-catalog/upload",
        params={"label": "测试新院区楼群"},
        headers={**h, "Content-Type": "multipart/form-data; boundary=----WebKitFormBoundary7MA4YWxkTrZu0gW"},
        content=(
            b"------WebKitFormBoundary7MA4YWxkTrZu0gW\r\n"
            b'Content-Disposition: form-data; name="file"; filename="new_campus.glb"\r\n'
            b"Content-Type: model/gltf-binary\r\n\r\n"
            + glb_bytes
            + b"\r\n------WebKitFormBoundary7MA4YWxkTrZu0gW--\r\n"
        ),
    )
    assert up_ok.status_code == 200, up_ok.text
    sc_entry = up_ok.json()["scene"]
    assert sc_entry["modelType"] == "glb"
    dl = client.get(sc_entry["modelUrl"])
    assert dl.status_code == 200

    # 3. Automated binary GLB inspection & instance-level visual mesh-to-role binding
    insp_custom = client.get(f"/api/energy/scene-catalog/{sc_entry['id']}/inspect", headers=h)
    assert insp_custom.status_code == 200
    assert insp_custom.json()["pureGlbVerified"] is True
    assert insp_custom.json()["originHealth"]["status"] == "ok"

    insp_campus = client.get("/api/energy/scene-catalog/scene-sx5h-campus/inspect", headers=h).json()
    assert insp_campus["stats"]["interactiveCount"] == 8
    assert insp_campus["stats"]["pipeCount"] >= 1

    bind_put = client.put(
        "/api/energy/topologies/inst-sx5h-campus/object-bindings",
        headers=h,
        json={
            "bindings": [
                {
                    "nodeName": "Bldg_MidW_综合业务楼",
                    "label": "综合业务与能源监管楼",
                    "action": "role_drawer",
                    "hmiRole": "inlet_meter",
                    "hmiIndex": 0,
                }
            ]
        },
    )
    assert bind_put.status_code == 200
    assert bind_put.json()["bindings"][0]["label"] == "综合业务与能源监管楼"

    bind_get = client.get("/api/energy/topologies/inst-sx5h-campus/object-bindings", headers=h).json()
    assert len(bind_get["bindings"]) == 1
    assert bind_get["inspection"]["stats"]["interactiveCount"] == 8

    # Reset inst-sx5h-campus custom bindings back to clean empty default
    assert client.put("/api/energy/topologies/inst-sx5h-campus/object-bindings", headers=h, json={"bindings": []}).status_code == 200

    # Clean up uploaded test catalog entry
    assert client.delete(f"/api/energy/scene-catalog/{sc_entry['id']}", headers=h).status_code == 200


def test_template_instantiation_semantic_auto_bind_and_reverse_promotion(client: TestClient):
    h = _tenant_headers(client)

    # 1. Instantiate campus template for customer-001
    created = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": "tpl-chiller-unit",
            "name": "五院新建冷热站二号机房实例",
            "siteId": "asset-park-001",
            "roots": ["asset-park-001"],
            "sceneInstance": True,
        },
    ).json()
    inst_id = created["id"]
    assert created["auto_bind_report"]["boundDeviceCount"] >= 2
    assert created["auto_bind_report"]["roleSummary"]["heat_pump_units"] >= 2

    ctx = client.get(f"/api/energy/topologies/{inst_id}/runtime-context", headers=h).json()
    assert len(ctx["roles"]["heat_pump_units"]) >= 2
    assert len(ctx["standardKeys"]) >= 20
    assert any(f["code"] == "SW754" for f in ctx["faultCodes"])

    # 2. Dual-track build (L1 + L2) & reverse promotion to new readonly template
    l1_res = client.post(
        f"/api/ai-studio/topologies/{inst_id}/build",
        headers=h,
        json={"prompt": "新增风冷热泵水力温差 ΔT 与防冻保护卡片", "track": "l1_patch"},
    ).json()
    assert l1_res["track"] == "l1_patch" and l1_res["valid"] is True
    assert (
        client.post(
            f"/api/ai-studio/topologies/{inst_id}/patch/apply",
            headers=h,
            json={"patch": l1_res["patch"], "summary": l1_res["summary"], "confirmed": True},
        ).status_code
        == 200
    )

    l2_res = client.post(
        f"/api/ai-studio/topologies/{inst_id}/build",
        headers=h,
        json={"prompt": "写一个风冷热泵压缩机排气过热度与变频驱动 IPM 母线健康微件", "track": "l2_widget"},
    ).json()
    assert l2_res["track"] == "l2_widget" and l2_res["valid"] is True
    assert "dev-chiller" not in l2_res["source_code"]
    assert (
        client.post(
            f"/api/ai-studio/topologies/{inst_id}/code/apply",
            headers=h,
            json={
                "slot": l2_res["slot"],
                "file_path": l2_res["file_path"],
                "title": l2_res["title"],
                "source_code": l2_res["source_code"],
                "summary": l2_res["summary"],
                "manifest": l2_res["manifest"],
            },
        ).status_code
        == 200
    )

    promoted = client.post(
        f"/api/ai-studio/topologies/{inst_id}/promote-template",
        headers=h,
        json={"title": "医院冷热站驱动强化标准母本 v3.1", "description": "从客户实例脱敏升版"},
    ).json()
    assert promoted["readonly"] is True
    assert promoted["copied_l2_plugin_count"] == 1


def test_thingsboard_native_telemetry_rpc_and_spa_routes(client: TestClient):
    login_res = client.post("/api/auth/login", json={"username": "zh", "password": "123456"}).json()
    h = {"X-Authorization": f"Bearer {login_res['token']}"}

    for spa_path in ["/customers", "/templates", "/customers/customer-001/scenes", "/settings"]:
        r = client.get(spa_path)
        assert r.status_code == 200

    now_ms = int(time.time() * 1000)
    hist_ts = client.get(
        f"/api/plugins/telemetry/DEVICE/dev-chiller-001/values/timeseries"
        f"?keys=water_out_temp,power_total&startTs={now_ms - 3600_000}&endTs={now_ms}&interval=300000&agg=AVG",
        headers=h,
    ).json()
    assert len(hist_ts["water_out_temp"]) >= 5

    # Stop -> switch mode -> set heating setpoint -> start interlock sequence
    assert client.post("/api/rpc/oneway/dev-chiller-001", headers=h, json={"method": "stop", "params": {}}).status_code == 200
    assert (
        client.post(
            "/api/rpc/twoway/dev-chiller-001",
            headers=h,
            json={"method": "setMode", "params": {"mode": 1, "strictInterlock": True}},
        ).status_code
        == 200
    )
    sp_ok = client.post(
        "/api/rpc/twoway/dev-chiller-001",
        headers=h,
        json={"method": "setHeatingSetpoint", "params": {"setpoint_c": 45.0}},
    )
    assert sp_ok.status_code == 200
    assert client.post("/api/rpc/oneway/dev-chiller-001", headers=h, json={"method": "start", "params": {}}).status_code == 200


def test_asset_group_reverse_scene_index_and_peer_navigation(client: TestClient):
    """
    Validate PRODUCT-CHARTER §2.3:
    - Reverse index (`assetId -> boundScenes[]`) across `area` (用能区域), `space` (空间位置), `item` (冷热与配电分项)
    - Explicit `未建场景` status on unbound sibling groups (never hidden)
    - `displayNameOf` Chinese `label` discipline (zero technical `name` fragments like `用能分项-` or `·五院`)
    - Creating a sibling scene dynamically flips `未建场景` -> `已建场景` and auto-binds `Contains` devices
    - Strict customer isolation (`403` for other customers)
    """
    h = _tenant_headers(client)
    other_c_headers = {"X-TB-Role": "CUSTOMER_USER", "X-TB-Customer-Id": "customer-999"}

    # 1. Customer isolation on site index & direct asset reverse lookup
    assert client.get("/api/energy/sites/asset-park-001/asset-scene-index", headers=other_c_headers).status_code == 403
    assert client.get("/api/energy/assets/asset-hvac-001/scenes", headers=other_c_headers).status_code == 403

    # 2. Direct single-asset reverse lookup: bound vs unbound (`未建场景`)
    hvac_rev = client.get("/api/energy/assets/asset-hvac-001/scenes", headers=h).json()
    assert hvac_rev["hasScene"] is True
    assert hvac_rev["statusLabel"] == "已建场景"
    assert any(s["id"] == "inst-sx5h-chiller" for s in hvac_rev["boundScenes"])

    ess_rev = client.get("/api/energy/assets/asset-ess-001/scenes", headers=h).json()
    assert ess_rev["hasScene"] is False
    assert ess_rev["statusLabel"] == "未建场景"
    assert ess_rev["label"] == "板式换热与水力输配站"

    # 3. Peer-navigation on `inst-sx5h-chiller` defaults to `groupKind == 'space'`
    peer_space = client.get("/api/energy/topologies/inst-sx5h-chiller/peer-navigation", headers=h).json()
    assert peer_space["platform"]["groupKind"] == "space"
    assert peer_space["activeGroupKind"] == "space"
    space_groups = {g["assetId"]: g for g in peer_space["activeBucket"]["groups"]}
    assert space_groups["asset-hvac-001"]["isCurrent"] is True
    assert space_groups["asset-ess-001"]["hasScene"] is False
    assert space_groups["asset-ess-001"]["statusLabel"] == "未建场景"

    # 4. Scope-options dynamically switches options by `viewType` (`area` / `space` / `item`)
    item_opts = client.get("/api/energy/topologies/scope-options?siteId=asset-park-001&viewType=item", headers=h).json()
    item_map = {o["id"]: o for o in item_opts["options"]}
    assert {"asset-item-heatpump", "asset-item-hydronic", "asset-item-inlet"}.issubset(item_map.keys())
    assert item_map["asset-item-heatpump"]["label"] == "冷热源主机动力分项"
    assert item_map["asset-item-heatpump"]["deviceCount"] == 9
    assert item_map["asset-item-heatpump"]["statusLabel"] == "未建场景"

    # 5. Create a sibling scene on `asset-ess-001` (`space`) and on `asset-item-heatpump` (`item`)
    created_ess = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": "tpl-chiller-unit",
            "name": "山西省第五人民医院 · 板换与二次水力泵站",
            "siteId": "asset-park-001",
            "groupKind": "space",
            "viewType": "space",
            "roots": ["asset-ess-001"],
            "sceneInstance": True,
        },
    ).json()
    assert created_ess["groupKind"] == "space"
    assert created_ess["platform"]["groupKind"] == "space"
    assert created_ess["auto_bind_report"]["roleSummary"]["circulation_pumps"] == 2

    created_item = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": "tpl-chiller-unit",
            "name": "山西省第五人民医院 · 主机动力分项监控",
            "siteId": "asset-park-001",
            "groupKind": "item",
            "viewType": "item",
            "roots": ["asset-item-heatpump"],
            "sceneInstance": True,
        },
    ).json()
    assert created_item["groupKind"] == "item"
    assert created_item["auto_bind_report"]["roleSummary"]["heat_pump_units"] == 9

    # 6. Re-query peer navigation: `asset-ess-001` & `asset-item-heatpump` now resolve as `已建场景`!
    peer_after = client.get("/api/energy/topologies/inst-sx5h-chiller/peer-navigation", headers=h).json()
    space_after = {g["assetId"]: g for g in peer_after["groupsByKind"]["space"]["groups"]}
    assert space_after["asset-ess-001"]["hasScene"] is True
    assert space_after["asset-ess-001"]["primarySceneId"] == created_ess["id"]

    item_after = {g["assetId"]: g for g in peer_after["groupsByKind"]["item"]["groups"]}
    assert item_after["asset-item-heatpump"]["hasScene"] is True
    assert item_after["asset-item-heatpump"]["primarySceneId"] == created_item["id"]
    assert item_after["asset-item-hydronic"]["hasScene"] is False
    assert item_after["asset-item-hydronic"]["statusLabel"] == "未建场景"


def test_twin_asset_cli_and_policy_governed_hybrid_3dgs_engine(client: TestClient, tmp_path: Path):
    """
    Validate Milestone 1-3 end-to-end:
    1. `scripts/twin_asset_cli.py`:
       - `process-splat` converts raw ASCII 3DGS `.ply` -> 32-byte `.splat` + `<5KB` `.asset-manifest.json`
         with `--center`, `--max-radius`, `--min-alpha`, `--max-splats` filtering.
       - `process-glb` zeroes CAD horizontal drift (`--center`) and writes `.asset-manifest.json`.
    2. Policy-governed upload & HTTP Range (`206 Partial Content`) byte streaming:
       - `pure-glb` blocks `.splat` uploads and `.splat` L1 patches.
       - `hybrid-3dgs-glb` blocks raw `.ply`, accepts preprocessed 32B `.splat`, serves `206 Partial Content`,
         exposes `.asset-manifest.json` via `/inspect`, and binds invisible `hitVolumes[]` (`spatialProxies == []`).
    """
    from scripts.twin_asset_cli import process_glb_center, process_splat

    h = _tenant_headers(client)

    raw_ply = tmp_path / "raw_scan.ply"
    raw_ply.write_text(
        "\n".join(
            [
                "ply",
                "format ascii 1.0",
                "element vertex 6",
                "property float x",
                "property float y",
                "property float z",
                "property float f_dc_0",
                "property float f_dc_1",
                "property float f_dc_2",
                "property float opacity",
                "property float scale_0",
                "property float scale_1",
                "property float scale_2",
                "property float rot_0",
                "property float rot_1",
                "property float rot_2",
                "property float rot_3",
                "end_header",
                "100.0 1.0 200.0  0.5  0.2 -0.1  2.5 -2.3 -2.3 -2.3 1 0 0 0",
                "104.0 2.0 202.0 -0.2  0.6  0.3  2.8 -2.1 -2.1 -2.1 1 0 0 0",
                "102.0 3.0 198.0  0.1 -0.3  0.7  3.0 -2.0 -2.0 -2.0 1 0 0 0",
                "98.0  1.5 201.0  0.4  0.4  0.1  2.2 -2.2 -2.2 -2.2 1 0 0 0",
                "999.0 1.0 999.0  0.0  0.0  0.0  3.0 -2.0 -2.0 -2.0 1 0 0 0",
                "101.0 1.0 200.0  0.0  0.0  0.0 -6.0 -2.0 -2.0 -2.0 1 0 0 0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    out_splat = tmp_path / "clean_station.splat"
    out_manifest = tmp_path / "clean_station.asset-manifest.json"
    manifest = process_splat(
        in_fp=raw_ply,
        out_fp=out_splat,
        center_origin=True,
        max_radius=25.0,
        min_alpha=0.05,
        max_splats=10,
    )
    splat_bytes = out_splat.read_bytes()
    assert len(splat_bytes) == 4 * 32
    assert manifest["stats"]["splatCount"] == 4
    assert manifest["originHealth"]["status"] == "ok"
    assert out_manifest.stat().st_size < 5000

    drifted_json = (
        b'{"asset":{"version":"2.0"},"scenes":[{"nodes":[0]}],"nodes":[{"name":"Bldg_Test","translation":[520.0,0.0,-380.0],"mesh":0}],'
        b'"meshes":[{"primitives":[{"attributes":{"POSITION":0}}]}],"accessors":[{"componentType":5126,"count":2,"type":"VEC3","min":[-2,0,-2],"max":[2,4,2]}]}'
    )
    pad_len = (4 - (len(drifted_json) % 4)) % 4
    drifted_json_padded = drifted_json + (b" " * pad_len)
    drifted_glb = tmp_path / "drifted_cad.glb"
    drifted_glb.write_bytes(
        struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(drifted_json_padded))
        + struct.pack("<I4s", len(drifted_json_padded), b"JSON")
        + drifted_json_padded
    )
    centered_glb = tmp_path / "centered_cad.glb"
    glb_manifest = process_glb_center(drifted_glb, centered_glb, center_origin=True)
    assert glb_manifest["originHealth"]["offsetMeters"] < 1.0

    boundary = "----WebKitFormBoundary3DGSTest"
    mp_splat = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="clean_station.splat"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + splat_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    rej_pure = client.post(
        "/api/energy/scene-catalog/upload?policy=pure-glb&label=ShouldReject",
        headers={**h, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=mp_splat,
    )
    assert rej_pure.status_code == 400

    mp_ply = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="raw_scan.ply"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + raw_ply.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    rej_ply = client.post(
        "/api/energy/scene-catalog/upload?policy=hybrid-3dgs-glb&label=RawPly",
        headers={**h, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=mp_ply,
    )
    assert rej_ply.status_code == 400

    up_splat = client.post(
        "/api/energy/scene-catalog/upload?policy=hybrid-3dgs-glb&label=东区热泵实景扫描",
        headers={**h, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=mp_splat,
    )
    assert up_splat.status_code == 200, up_splat.text
    splat_scene = up_splat.json()["scene"]
    assert splat_scene["modelType"] == "splat"
    assert splat_scene["assetPolicy"] == "hybrid-3dgs-glb"

    range_res = client.get(splat_scene["modelUrl"], headers={"Range": "bytes=0-63"})
    assert range_res.status_code == 206
    assert range_res.headers["Accept-Ranges"] == "bytes"
    assert range_res.headers["Content-Range"] == f"bytes 0-63/{len(splat_bytes)}"
    assert len(range_res.content) == 64

    insp_splat = client.get(f"/api/energy/scene-catalog/{splat_scene['id']}/inspect", headers=h).json()
    assert insp_splat["modelType"] == "splat"
    assert insp_splat["stats"]["splatCount"] == 4

    hybrid_inst = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": "tpl-chiller-unit",
            "assetPolicy": "hybrid-3dgs-glb",
            "name": "东区 3DGS 实景热泵冷站",
            "siteId": "asset-park-001",
            "groupKind": "space",
            "roots": ["asset-hvac-001"],
            "activeSceneId": splat_scene["id"],
            "sceneInstance": True,
        },
    ).json()
    assert hybrid_inst["assetPolicy"] == "hybrid-3dgs-glb"

    hv_put = client.put(
        f"/api/energy/topologies/{hybrid_inst['id']}/hit-volumes",
        headers=h,
        json={
            "hitVolumes": [
                {
                    "id": "hv-hp-1",
                    "label": "1# 风冷热泵实景碰撞盒",
                    "min": [-1.2, -0.8, -1.0],
                    "max": [0.2, 0.9, 0.4],
                    "action": "role_drawer",
                    "hmiRole": "heat_pump_units",
                    "hmiIndex": 0,
                }
            ]
        },
    )
    assert hv_put.status_code == 200
    assert len(hv_put.json()["hitVolumes"]) == 1

    pin_try = client.post(
        f"/api/ai-studio/topologies/{hybrid_inst['id']}/patch/preview",
        headers=h,
        json={
            "patch": [
                {
                    "op": "replace",
                    "path": "/scene3d/scenes/0/spatialProxies",
                    "value": [{"id": "p1", "label": "ForbiddenPin", "bbox": {"min": [0, 0, 0], "max": [1, 1, 1]}}],
                }
            ]
        },
    ).json()
    assert pin_try["valid"] is False

    assert client.delete(f"/api/energy/scene-catalog/{splat_scene['id']}", headers=h).status_code == 200


def test_template_package_zip_sha256_lock_and_lossless_instance_upgrade(client: TestClient):
    """
    Validate Direction 1 end-to-end:
    1. Export `tpl-chiller-unit` as a standard `.zip` package (`manifest.json` + per-file `sha256`).
    2. Tampering 1 byte inside `template.json` in the ZIP is strictly blocked by `sha256` hash lock (`HTTP 400`).
    3. Clean `.zip` imports as a `readonly=1` template (`mode=create`).
    4. Instantiating a customer scene from the imported template, customizing `objectBindings`, `hitVolumes`,
       an instance-only L1 widget, and an instance-only L2 sandbox widget.
    5. Evolving the source template (adding a new template card + updating a card title + adding a template L2 widget)
       flips `templateUpgradeAvailable` to `True` on the derived instance.
    6. Executing `POST /api/energy/topologies/{id}/sync-template` merges the template's new/updated widgets & L2 plugin
       while 100% preserving `roleBindings`, `objectBindings`, `hitVolumes`, instance-only L1 widget & instance-only L2 widget,
       and supports 1-click rollback via `/api/ai-studio/topologies/{id}/rollback`!
    """
    import io
    import json
    import zipfile

    h = _tenant_headers(client)

    # 1. Export `tpl-chiller-unit` ZIP package
    exp_res = client.get("/api/energy/scene-templates/tpl-chiller-unit/export-zip", headers=h)
    assert exp_res.status_code == 200
    assert exp_res.headers["content-type"] == "application/zip"
    orig_zip_bytes = exp_res.content

    with zipfile.ZipFile(io.BytesIO(orig_zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert {
            "manifest.json",
            "template.json",
            "binding-plan.json",
            "scene-form.json",
            "object-binding.json",
            "gaps.json",
            "PROMPT-模板提示词.md",
            "GOVERNANCE-权限与开发边界.md",
            "SKILL.md",
            "skills/SKILL.md",
        }.issubset(names)
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["packageFormat"] == "idt-twin-template-package/v3"
        assert len(manifest["files"]) >= 10

        # 2. Build a tampered ZIP where `template.json` has 1 altered character without updating `manifest.json`
        tampered_buf = io.BytesIO()
        with zipfile.ZipFile(tampered_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zf.infolist():
                raw = zf.read(item.filename)
                if item.filename == "template.json":
                    raw = raw + b"\n"
                zout.writestr(item.filename, raw)

    boundary = "----WebKitFormBoundaryTplZipTest"

    def _wrap_mp_zip(raw_b: bytes, fname: str = "pkg.zip") -> bytes:
        return (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n'
            f"Content-Type: application/zip\r\n\r\n"
        ).encode("utf-8") + raw_b + f"\r\n--{boundary}--\r\n".encode("utf-8")

    bad_imp = client.post(
        "/api/energy/scene-templates/import-zip",
        headers={**h, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=_wrap_mp_zip(tampered_buf.getvalue(), "tampered.zip"),
    )
    assert bad_imp.status_code == 400
    assert "sha256" in bad_imp.json()["detail"] or "字节长度" in bad_imp.json()["detail"]

    # 3. Clean import creates a new reusable readonly template (leaving baseline `tpl-chiller-unit` untouched)
    ok_imp = client.post(
        "/api/energy/scene-templates/import-zip?mode=create&title=跨租户导入热泵标准母本",
        headers={**h, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=_wrap_mp_zip(orig_zip_bytes, "tpl-chiller-unit.zip"),
    )
    assert ok_imp.status_code == 200, ok_imp.text
    imp_data = ok_imp.json()
    imp_tpl_id = imp_data["templateId"]
    assert imp_tpl_id != "tpl-chiller-unit"
    assert imp_data["verifiedFileCount"] == len(manifest["files"])

    # 4. Instantiate a customer scene from `imp_tpl_id` and customize bindings + custom L1/L2 widgets
    inst = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": imp_tpl_id,
            "name": "五院分院 · 导入母本派生机房",
            "siteId": "asset-park-001",
            "groupKind": "space",
            "roots": ["asset-hvac-001"],
            "sceneInstance": True,
        },
    ).json()
    inst_id = inst["id"]
    assert inst["templateUpgradeAvailable"] is False
    assert inst["sourceTemplateRevision"] == 1

    # Add custom 3D node binding, hitVolume, custom L1 widget, and custom L2 widget on the instance
    assert (
        client.put(
            f"/api/energy/topologies/{inst_id}/object-bindings",
            headers=h,
            json={"bindings": [{"nodeName": "立式管道离心泵_1", "label": "一次冷冻主力泵", "action": "role_drawer", "hmiRole": "circulation_pumps", "hmiIndex": 0}]},
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/api/energy/topologies/{inst_id}/hit-volumes",
            headers=h,
            json={"hitVolumes": [{"id": "hv-pump-1", "label": "水泵巡检热区", "min": [-0.5, -0.5, -0.5], "max": [0.5, 0.5, 0.5], "action": "role_drawer", "hmiRole": "circulation_pumps", "hmiIndex": 0}]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/ai-studio/topologies/{inst_id}/patch/apply",
            headers=h,
            json={
                "confirmed": True,
                "summary": "实例专属定制卡片",
                "patch": [
                    {
                        "op": "add",
                        "path": "/widgets/-",
                        "value": {
                            "id": "inst-only-custom-card",
                            "type": "kpi",
                            "title": "五院分院专属考核指标",
                            "layout": {"slot": "right", "x": 18, "y": 18, "w": 6, "h": 4},
                            "dataSourceIds": [],
                            "props": {"role": "inlet_meter", "telemetryKey": "power_total", "unit": "kW"},
                        },
                    }
                ],
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/ai-studio/topologies/{inst_id}/code/apply",
            headers=h,
            json={
                "slot": "right",
                "file_path": "overrides/HospitalCustomCard.js",
                "title": "分院专属沙箱微件",
                "source_code": "export function render(ctx) { return `<div>专属功率: ${ctx.roleSum('heat_pump_units', 'power_total')}</div>`; }",
                "summary": "custom l2",
                "manifest": {"requiredRoles": ["heat_pump_units"]},
            },
        ).status_code
        == 200
    )

    # 5. Upgrade the source template `imp_tpl_id`: modify first widget title + add a brand-new template widget!
    tpl_cfg_before = client.get(f"/api/energy/topologies/{imp_tpl_id}/config", headers=h).json()["configuration"]
    evolved_widgets = list(tpl_cfg_before["widgets"])
    evolved_widgets[0] = {**evolved_widgets[0], "title": f"{evolved_widgets[0]['title']}（v2 升级口径）"}
    evolved_widgets.append(
        {
            "id": "tpl-v2-plate-dp-card",
            "type": "kpi",
            "title": "母本新增：板换水侧压降诊断",
            "layout": {"slot": "left", "x": 0, "y": 20, "w": 6, "h": 4},
            "dataSourceIds": [],
            "props": {"role": "heat_pump_units", "telemetryKey": "water_pressure_drop_kpa", "unit": "kPa"},
        }
    )
    upd_tpl = client.post(
        f"/api/energy/scene-templates/{imp_tpl_id}",
        headers=h,
        json={"name": "跨租户导入热泵标准母本", "widgets": evolved_widgets},
    )
    assert upd_tpl.status_code == 200
    assert upd_tpl.json()["revision"] == 2

    # 6. Check instance upgrade detection (`GET /template-upgrade-check` & topology list card)
    upg_check = client.get(f"/api/energy/topologies/{inst_id}/template-upgrade-check", headers=h).json()
    assert upg_check["updateAvailable"] is True
    assert upg_check["syncedTemplateRevision"] == 1
    assert upg_check["latestTemplateRevision"] == 2
    assert any(w["id"] == "tpl-v2-plate-dp-card" for w in upg_check["diff"]["addedWidgets"])
    assert len(upg_check["diff"]["updatedWidgets"]) == 1
    assert any(w["id"] == "inst-only-custom-card" for w in upg_check["diff"]["preservedCustomWidgets"])
    assert upg_check["preservedBindings"]["objectBindingCount"] == 1
    assert upg_check["preservedBindings"]["hitVolumeCount"] == 1
    assert upg_check["preservedBindings"]["instanceOnlyL2Count"] == 1

    # 7. Execute lossless sync (`POST /sync-template`) and verify zero binding/customization loss + 1-click rollback!
    pre_sync_rev = client.get(f"/api/energy/topologies/{inst_id}/config", headers=h).json()["revision"]
    sync_res = client.post(f"/api/energy/topologies/{inst_id}/sync-template", headers=h, json={"dryRun": False})
    assert sync_res.status_code == 200, sync_res.text
    sync_body = sync_res.json()
    assert sync_body["syncedTemplateRevision"] == 2
    assert sync_body["upgradeStatus"]["updateAvailable"] is False

    after_cfg = client.get(f"/api/energy/topologies/{inst_id}/config", headers=h).json()["configuration"]
    after_w_ids = {w["id"]: w for w in after_cfg["widgets"]}
    assert "tpl-v2-plate-dp-card" in after_w_ids
    assert "（v2 升级口径）" in after_w_ids[evolved_widgets[0]["id"]]["title"]
    assert "inst-only-custom-card" in after_w_ids  # Instance-only L1 widget preserved!
    assert len(after_cfg["objectBindings"]) == 1  # Object binding preserved!
    assert len(after_cfg["scene3d"]["scenes"][0]["hitVolumes"]) == 1  # HitVolume preserved!
    assert len(after_cfg["dataSources"]["roleBindings"]["heat_pump_units"]) == 9  # Device bindings preserved!

    # Verify instance-only L2 sandbox widget is also preserved!
    ov_items = client.get(f"/api/ai-studio/topologies/{inst_id}/code/overrides", headers=h).json()
    assert any(o["file_path"] == "overrides/HospitalCustomCard.js" for o in ov_items)

    # Verify 1-click rollback cleanly restores pre-sync state!
    rb_res = client.post(
        f"/api/ai-studio/topologies/{inst_id}/rollback",
        headers=h,
        json={"target_revision": pre_sync_rev, "reason": "验证母本同步回滚"},
    )
    assert rb_res.status_code == 200
    rb_w_ids = {w["id"] for w in rb_res.json()["configuration"]["widgets"]}
    assert "tpl-v2-plate-dp-card" not in rb_w_ids
    assert "inst-only-custom-card" in rb_w_ids


def test_template_skill_chat_co_creation_evolution_and_downward_inheritance(client: TestClient):
    """
    Validate the full 4-stage Skill-Driven Chat Co-Creation Flywheel:
    1. Derive Gen-1 instance from `tpl-chiller-unit` -> `GET /chat/context` initializes from template `SKILL.md`
       and bound semantic roles (`heat_pump_units: 9`).
    2. Conversational business iteration in a single Chat box (`POST /chat/turn`):
       - Turn A: Teach a domain threshold rule ("记住：本院冬季板换防冻裕度底线按 8.5K 考核，水侧压降超过 88kPa 预警")
         -> automatically distills `learnedSkills` with `antifreezeMarginMinK=8.5`.
       - Turn B: Request a widget ("按本场景防冻经验，帮我在右侧做一个冬季板换防冻裕度核查卡片")
         -> generated sandbox micro-widget automatically honors `8.5` (`minMargin < 8.5`) without manual L1/L2 track selection,
            mounts on `right`, and distills the widget recipe into `learnedSkills`.
    3. Save Gen-1 instance as a new template (`POST /promote-template`) -> `inherited_skill_count >= 2`,
       and the new template's `SKILL.md` & `PROMPT-模板提示词.md` embed the evolved `8.5K` domain skill (zero concrete device IDs).
    4. Derive Gen-2 instance from the promoted template -> `GET /chat/context` immediately inherits `inheritedSkills`
       (`mergedRuleParams["antifreezeMarginMinK"] == 8.5`), proving downward skill inheritance across generations!
    """
    h = _tenant_headers(client)

    # 1. Create Gen-1 instance from `tpl-chiller-unit` and inspect initialized Chat context
    inst1 = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": "tpl-chiller-unit",
            "name": "五院一期的冷热站共创实例",
            "siteId": "asset-park-001",
            "groupKind": "space",
            "roots": ["asset-hvac-001"],
            "sceneInstance": True,
        },
    ).json()
    inst1_id = inst1["id"]

    ctx0 = client.get(f"/api/ai-studio/topologies/{inst1_id}/chat/context", headers=h).json()
    assert ctx0["sourceTemplate"]["id"] == "tpl-chiller-unit"
    assert len(ctx0["sourceTemplate"]["highlights"]) >= 2
    assert ctx0["roleSummary"]["heat_pump_units"] == 9
    assert len(ctx0["learnedSkills"]) == 0

    # 2A. Teach site domain knowledge via natural chat
    t1 = client.post(
        f"/api/ai-studio/topologies/{inst1_id}/chat/turn",
        headers=h,
        json={"message": "记住：本院冬季板换防冻裕度底线按 8.5K 考核，水侧压降超过 88kPa 提示清洗滤网"},
    )
    assert t1.status_code == 200, t1.text
    t1_data = t1.json()
    assert t1_data["assistantMessage"]["action"]["intent"] == "teach_skill"
    assert t1_data["context"]["mergedRuleParams"]["antifreezeMarginMinK"] == 8.5
    assert t1_data["context"]["mergedRuleParams"]["platePressureDropWarnKpa"] == 88.0
    assert len(t1_data["context"]["learnedSkills"]) == 1

    # 2B. Build antifreeze diagnostic widget via chat -> automatically applies learned `8.5K` threshold!
    t2 = client.post(
        f"/api/ai-studio/topologies/{inst1_id}/chat/turn",
        headers=h,
        json={"message": "按本场景的防冻经验，帮我在右侧做一个冬季板换防冻裕度核查卡片"},
    )
    assert t2.status_code == 200, t2.text
    t2_data = t2.json()
    assert t2_data["assistantMessage"]["action"]["applied"] is True
    assert t2_data["assistantMessage"]["action"]["slot"] == "right"
    assert len(t2_data["context"]["learnedSkills"]) >= 2

    ov_list = client.get(f"/api/ai-studio/topologies/{inst1_id}/code/overrides", headers=h).json()
    af_ov = next((o for o in ov_list if "Antifreeze" in o["file_path"]), None)
    assert af_ov is not None
    assert "minMargin < 8.5" in af_ov["source_code"]

    # 3. Promote Gen-1 instance to a new reusable template -> solidifies evolved skills into `SKILL.md`
    prom = client.post(
        f"/api/ai-studio/topologies/{inst1_id}/promote-template",
        headers=h,
        json={"title": "高寒地区医院热泵冷站标准母本 v2", "description": "固化 8.5K 防冻底线与压降判据"},
    )
    assert prom.status_code == 200, prom.text
    prom_data = prom.json()
    new_tpl_id = prom_data["template_id"]
    assert prom_data["inherited_skill_count"] >= 2

    tpl_skill_md = client.get(
        f"/api/energy/scene-templates/{new_tpl_id}/files/content",
        params={"name": "SKILL.md"},
        headers=h,
    ).json()["content"]
    assert "antifreezeMarginMinK=8.5" in tpl_skill_md
    assert "dev-chiller-001" not in tpl_skill_md

    # 4. Derive Gen-2 instance from `new_tpl_id` -> automatically inherits all evolved skills into initial Chat context!
    inst2 = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": new_tpl_id,
            "name": "五院二期新院区继承母本实例",
            "siteId": "asset-park-001",
            "groupKind": "space",
            "roots": ["asset-hvac-001"],
            "sceneInstance": True,
        },
    ).json()
    inst2_id = inst2["id"]

    ctx_gen2 = client.get(f"/api/ai-studio/topologies/{inst2_id}/chat/context", headers=h).json()
    assert ctx_gen2["sourceTemplate"]["id"] == new_tpl_id
    assert len(ctx_gen2["inheritedSkills"]) >= 2
    assert ctx_gen2["mergedRuleParams"]["antifreezeMarginMinK"] == 8.5
    assert "8.5" in ctx_gen2["effectiveSkillMarkdown"]




