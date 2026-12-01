from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_tb_mock.db"
    monkeypatch.setenv("TB_MOCK_DB_PATH", str(db_file))
    monkeypatch.setenv("DISABLE_SIMULATOR", "1")

    from app.main import app

    with TestClient(app) as c:
        yield c


def _login_headers(client: TestClient, username: str = "tenant@126.com", password: str = "12345678") -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"X-Authorization": f"Bearer {r.json()['token']}"}


def test_health_and_asset_tree_pure_baseline(client: TestClient):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    t_headers = _login_headers(client)
    tree_resp = client.get("/api/assets/tree", headers=t_headers)
    assert tree_resp.status_code == 200
    roots = tree_resp.json()
    assert [r["id"] for r in roots] == ["asset-park-001", "asset-park-002"]
    park1, park2 = roots[0], roots[1]
    assert park1["customer_id"] == "customer-001" and park1["name"] == "天骄科技园"
    assert park2["customer_id"] == "customer-002" and park2["name"] == "山西省第五人民医院"
    assert len(park1["children"]) >= 2 and len(park2["children"]) >= 2


def test_rbac_customer_vs_tenant_boundaries(client: TestClient):
    t_headers = _login_headers(client, "tenant@126.com", "12345678")
    c_headers = _login_headers(client, "customer@126.com", "12345678")
    other_c_headers = {"X-TB-Role": "CUSTOMER_USER", "X-TB-Customer-Id": "customer-999"}

    # Customer-001 can read own site assets & scene instances
    r1 = client.get("/api/assets", headers=c_headers)
    assert r1.status_code == 200
    ids1 = {a["id"] for a in r1.json()["data"]}
    assert "asset-park-001" in ids1

    # Cross-customer read is strictly 403
    assert client.get("/api/asset/asset-park-001", headers=other_c_headers).status_code == 403

    topos = client.get("/api/energy/topologies?page=0&pageSize=50", headers=c_headers)
    assert topos.status_code == 200
    items = topos.json()["items"]
    assert len(items) == 2
    assert all(i["customerId"] == "customer-001" and i["sceneInstance"] is True for i in items)

    # Customer CANNOT access scene template admin, AI Studio, VFS, or model upload
    assert client.get("/api/energy/scene-templates", headers=c_headers).status_code == 403
    assert client.post(
        "/api/energy/scene-templates/tpl-sx5h-campus/clone",
        json={"title": "越权克隆", "customer_id": "customer-001"},
        headers=c_headers,
    ).status_code == 403
    assert client.post(
        "/api/ai-studio/topologies/inst-sx5h-campus/propose",
        json={"prompt": "新增告警卡片"},
        headers=c_headers,
    ).status_code == 403
    assert client.post(
        "/api/ai-studio/topologies/inst-sx5h-campus/publish-mirror",
        json={"perturbation_ratio": 0.1},
        headers=c_headers,
    ).status_code == 403
    assert client.post("/api/energy/topology-assets", content=b"glTF-mock", headers=c_headers).status_code == 403
    assert client.post("/api/energy/scene-catalog/upload", content=b"glTF-mock", headers=c_headers).status_code == 403

    # Tenant Admin has full access to templates
    tpl_resp = client.get("/api/energy/scene-templates", headers=t_headers)
    assert tpl_resp.status_code == 200
    assert {t["id"] for t in tpl_resp.json()} == {"tpl-sx5h-campus", "tpl-chiller-unit"}


def test_readonly_baseline_clone_and_zero_pins_boundary(client: TestClient):
    t_headers = _login_headers(client)

    # Readonly baseline template MUST reject direct L1 patch
    prev = client.post(
        "/api/ai-studio/topologies/tpl-sx5h-campus/patch/preview",
        json={"patch": [{"op": "replace", "path": "/runtime/dataMode", "value": "demo"}]},
        headers=t_headers,
    )
    assert prev.status_code == 200
    assert prev.json()["valid"] is False

    apply_blocked = client.post(
        "/api/ai-studio/topologies/tpl-sx5h-campus/patch/apply",
        json={
            "patch": [{"op": "replace", "path": "/runtime/dataMode", "value": "demo"}],
            "summary": "Attempt illegal edit on baseline",
            "confirmed": True,
        },
        headers=t_headers,
    )
    assert apply_blocked.status_code == 403

    # Clone into isolated customer instance -> must inherit zero 3D pins (`spatialProxies == []`)
    clone_r = client.post(
        "/api/energy/scene-templates/tpl-sx5h-campus/clone",
        json={"title": "五院二期联调实例", "customer_id": "customer-001", "site_id": "asset-park-001"},
        headers=t_headers,
    )
    assert clone_r.status_code == 200
    inst = clone_r.json()
    assert inst["kind"] == "instance"
    assert inst["readonly"] is False
    for sc in inst["configuration"]["scene3d"]["scenes"]:
        assert sc["modelType"] == "glb"
        assert sc["spatialProxies"] == []

    inst_id = inst["id"]
    sw = client.post(f"/api/energy/topologies/{inst_id}/data-mode?dataMode=demo", headers=t_headers)
    assert sw.status_code == 200
    assert sw.json()["dataMode"] == "demo"

    snap = client.get(f"/api/energy/topologies/{inst_id}/snapshot", headers=t_headers)
    assert snap.status_code == 200
    assert "entities" in snap.json()["payload"]


def test_vfs_patch_boundary_gates_and_rollback(client: TestClient):
    t_headers = _login_headers(client)
    inst_id = "inst-sx5h-campus"

    # VFS tree exposes skills/PROMPT-模板提示词.md & GOVERNANCE-权限与开发边界.md
    tree = client.get(f"/api/ai-studio/topologies/{inst_id}/vfs/tree", headers=t_headers)
    assert tree.status_code == 200
    skills_node = next(c for c in tree.json()["children"] if c["name"] == "skills")
    skill_names = {f["name"] for f in skills_node["children"]}
    assert {"PROMPT-模板提示词.md", "GOVERNANCE-权限与开发边界.md", "SKILL.md"}.issubset(skill_names)

    # Boundary Guard 1: reject Gaussian Splatting (.splat/.ply)
    bad_splat = client.post(
        f"/api/ai-studio/topologies/{inst_id}/patch/preview",
        json={"patch": [{"op": "replace", "path": "/scene3d/scenes/0/modelUrl", "value": "/models/illegal.splat"}]},
        headers=t_headers,
    )
    assert bad_splat.status_code == 200 and bad_splat.json()["valid"] is False

    # Boundary Guard 2: reject floating 3D pins (`spatialProxies`)
    bad_pin = client.post(
        f"/api/ai-studio/topologies/{inst_id}/patch/preview",
        json={
            "patch": [
                {
                    "op": "replace",
                    "path": "/scene3d/scenes/0/spatialProxies",
                    "value": [{"id": "p1", "label": "pin", "bbox": {"min": [0, 0, 0], "max": [1, 1, 1]}}],
                }
            ]
        },
        headers=t_headers,
    )
    assert bad_pin.status_code == 200 and bad_pin.json()["valid"] is False

    # Boundary Guard 3: reject embedded script in L1 declarative widget props
    bad_script = client.post(
        f"/api/ai-studio/topologies/{inst_id}/patch/preview",
        json={"patch": [{"op": "add", "path": "/widgets/0/props/script", "value": "alert(1)"}]},
        headers=t_headers,
    )
    assert bad_script.status_code == 200 and bad_script.json()["valid"] is False

    # Valid L1 title update with confirmation gate + rollback stack
    patch_ops = [{"op": "replace", "path": "/meta/name", "value": "山西省第五人民医院·冬季供暖总览"}]
    unconfirmed = client.post(
        f"/api/ai-studio/topologies/{inst_id}/patch/apply",
        json={"patch": patch_ops, "summary": "更新标题", "confirmed": False},
        headers=t_headers,
    )
    assert unconfirmed.status_code == 400

    applied = client.post(
        f"/api/ai-studio/topologies/{inst_id}/patch/apply",
        json={"patch": patch_ops, "summary": "更新标题", "confirmed": True, "expected_revision": 1},
        headers=t_headers,
    )
    assert applied.status_code == 200
    assert applied.json()["revision"] == 2

    rb = client.post(
        f"/api/ai-studio/topologies/{inst_id}/rollback",
        json={"target_revision": 1, "reason": "回退标题变更"},
        headers=t_headers,
    )
    assert rb.status_code == 200
    assert rb.json()["revision"] == 3


def test_websocket_alarms_and_modbus_rpc(client: TestClient):
    from app.services.simulator_service import energy_simulator

    t_headers = _login_headers(client)

    with client.websocket_connect("/api/ws/plugins/telemetry") as ws:
        ws.send_json(
            {
                "tsSubCmds": [
                    {
                        "entityType": "DEVICE",
                        "entityId": "dev-chiller-001",
                        "scope": "LATEST_TELEMETRY",
                        "cmdId": 101,
                        "keys": "water_out_temp,power_total",
                    }
                ]
            }
        )
        initial = ws.receive_json()
        assert initial["subscriptionId"] == 101
        assert "water_out_temp" in initial["data"]

        asyncio.run(energy_simulator.step_once())
        live = ws.receive_json()
        assert live["subscriptionId"] == 101
        assert "water_out_temp" in live["data"]

    sim = client.post("/api/alarm/simulate?code=SW754", headers=t_headers).json()
    assert sim["code"] == "SW754"
    ack = client.post(f"/api/alarm/{sim['alarmId']}/ack", headers=t_headers).json()
    assert ack["status"] == "ACTIVE_ACK"
    clr = client.post(f"/api/alarm/{sim['alarmId']}/clear", headers=t_headers).json()
    assert clr["status"] == "CLEARED_ACK"


def test_l2_sandbox_override_security_apply_and_rollback(client: TestClient):
    t_headers = _login_headers(client)

    ro_prop = client.post(
        "/api/ai-studio/topologies/tpl-chiller-unit/code/propose",
        json={"prompt": "写一个峰谷电价与实时电费折算卡片", "slot": "left"},
        headers=t_headers,
    ).json()
    assert ro_prop["valid"] is False
    assert any("只读" in e for e in ro_prop["errors"])

    prop = client.post(
        "/api/ai-studio/topologies/inst-sx5h-chiller/code/propose",
        json={"prompt": "写一个峰谷电价与实时电费折算卡片", "slot": "left"},
        headers=t_headers,
    ).json()
    assert prop["valid"] is True
    assert prop["file_path"] == "overrides/PeakValleyCostCard.js"
    assert "export function render(ctx)" in prop["source_code"]

    bad_resp = client.post(
        "/api/ai-studio/topologies/inst-sx5h-chiller/code/apply",
        json={
            "slot": "left",
            "file_path": "overrides/Bad.js",
            "title": "Bad",
            "source_code": "export function render(ctx){ return fetch('http://evil'); }",
            "summary": "bad",
        },
        headers=t_headers,
    )
    assert bad_resp.status_code == 400

    v1 = client.post(
        "/api/ai-studio/topologies/inst-sx5h-chiller/code/apply",
        json={
            "slot": prop["slot"],
            "file_path": prop["file_path"],
            "title": prop["title"],
            "source_code": prop["source_code"],
            "summary": "v1 峰谷电价卡",
        },
        headers=t_headers,
    ).json()
    assert v1["revision"] == 1

    v2 = client.post(
        "/api/ai-studio/topologies/inst-sx5h-chiller/code/apply",
        json={
            "slot": prop["slot"],
            "file_path": prop["file_path"],
            "title": prop["title"],
            "source_code": prop["source_code"].replace("1.15", "1.28"),
            "summary": "v2 上调峰段电价至 1.28",
        },
        headers=t_headers,
    ).json()
    assert v2["revision"] == 2

    rb = client.post(
        "/api/ai-studio/topologies/inst-sx5h-chiller/code/rollback",
        json={"file_path": prop["file_path"], "target_revision": 1},
        headers=t_headers,
    ).json()
    assert rb["revision"] == 3
    assert rb["rolled_back_to"] == 1
