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
