from __future__ import annotations

import asyncio
import os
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


def test_health_and_asset_tree(client: TestClient):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    tree_resp = client.get("/api/assets/tree")
    assert tree_resp.status_code == 200
    roots = tree_resp.json()
    assert len(roots) >= 2
    park = next(n for n in roots if n["id"] == "asset-park-001")
    assert park["attributes"]["scene3d_id"] == "scene-park-001"
    assert len(park["children"]) == 5


def test_customer_isolation(client: TestClient):
    c1_headers = {"X-TB-Role": "CUSTOMER_USER", "X-TB-Customer-Id": "customer-001"}
    c2_headers = {"X-TB-Role": "CUSTOMER_USER", "X-TB-Customer-Id": "customer-002"}

    r1 = client.get("/api/assets", headers=c1_headers)
    assert r1.status_code == 200
    ids1 = {a["id"] for a in r1.json()["data"]}
    assert "asset-park-001" in ids1
    assert "asset-park-002" not in ids1

    r2 = client.get("/api/asset/asset-park-001", headers=c2_headers)
    assert r2.status_code == 403

    # Customer is view-only: sees only own instances, CANNOT design/clone/patch/propose/publish
    c1_dash = client.get("/api/dashboards", headers=c1_headers)
    assert c1_dash.status_code == 200
    assert all(d["kind"] == "instance" and d["customer_id"] == "customer-001" for d in c1_dash.json())

    assert client.post(
        "/api/dashboard/dash-tpl-energy-001/clone",
        json={"title": "illegal", "customer_id": "customer-001"},
        headers=c1_headers,
    ).status_code == 403
    assert client.post(
        "/api/ai-studio/dashboards/dash-inst-001/propose",
        json={"prompt": "新增告警卡片"},
        headers=c1_headers,
    ).status_code == 403
    assert client.post(
        "/api/ai-studio/dashboards/dash-inst-001/publish-mirror",
        json={"perturbation_ratio": 0.1},
        headers=c1_headers,
    ).status_code == 403

    # Tenant sets default dashboard for customer-001 -> customer1 login lands directly on it
    set_def = client.put(
        "/api/customer/customer-001/default-dashboard",
        json={"dashboard_id": "dash-inst-sub-001"},
    )
    assert set_def.status_code == 200
    assert set_def.json()["default_dashboard_id"] == "dash-inst-sub-001"

    # Customer cannot change their own default dashboard
    assert client.put(
        "/api/customer/customer-001/default-dashboard",
        json={"dashboard_id": "dash-inst-001"},
        headers=c1_headers,
    ).status_code == 403

    # Customer login resolves the tenant-configured default dashboard
    login_c1 = client.post("/api/auth/login", json={"username": "customer1", "password": "123456"})
    assert login_c1.status_code == 200
    assert login_c1.json()["role"] == "CUSTOMER_USER"
    assert login_c1.json()["default_dashboard_id"] == "dash-inst-sub-001"

    login_tenant = client.post("/api/auth/login", json={"username": "tenant", "password": "123456"})
    assert login_tenant.status_code == 200
    assert login_tenant.json()["role"] == "TENANT_ADMIN"


def test_attributes_and_telemetry_history(client: TestClient):
    save_r = client.post(
        "/api/plugins/telemetry/DEVICE/dev-inv-001/attributes/SERVER_SCOPE",
        json={"spatial_proxy_transform": {"position": [1, 2, 3], "scale": [2, 2, 2]}},
    )
    assert save_r.status_code == 200

    attr_r = client.get("/api/plugins/telemetry/DEVICE/dev-inv-001/values/attributes/SERVER_SCOPE?keys=spatial_proxy_transform")
    assert attr_r.status_code == 200
    assert attr_r.json()[0]["value"]["position"] == [1, 2, 3]

    latest_r = client.get("/api/plugins/telemetry/DEVICE/dev-inv-001/values/timeseries?keys=pv_power_kw")
    assert latest_r.status_code == 200
    assert "pv_power_kw" in latest_r.json()

    hist_r = client.get(
        "/api/plugins/telemetry/DEVICE/dev-inv-001/values/timeseries/history",
        params={"keys": "pv_power_kw", "startTs": 0, "endTs": 9999999999999, "interval": 1800000, "agg": "AVG"},
    )
    assert hist_r.status_code == 200
    assert len(hist_r.json()["pv_power_kw"]) > 0


def test_readonly_baseline_and_clone_and_dual_mode(client: TestClient):
    # Readonly baseline template MUST reject direct patch
    prev = client.post(
        "/api/ai-studio/dashboards/dash-tpl-energy-001/patch/preview",
        json={"patch": [{"op": "replace", "path": "/runtime/dataMode", "value": "demo"}]},
    )
    assert prev.status_code == 200
    assert prev.json()["valid"] is False

    apply_blocked = client.post(
        "/api/ai-studio/dashboards/dash-tpl-energy-001/patch/apply",
        json={
            "patch": [{"op": "replace", "path": "/runtime/dataMode", "value": "demo"}],
            "summary": "Attempt illegal edit on baseline",
            "confirmed": True,
        },
    )
    assert apply_blocked.status_code == 403

    # Clone into isolated customer instance
    clone_r = client.post(
        "/api/dashboard/dash-tpl-energy-001/clone",
        json={"title": "客户独立联调大屏", "customer_id": "customer-001"},
    )
    assert clone_r.status_code == 200
    inst = clone_r.json()
    assert inst["kind"] == "instance"
    assert inst["readonly"] is False
    inst_id = inst["id"]

    # Switch dataMode demo <-> real + verify snapshot exists
    sw = client.post(f"/api/dashboard/{inst_id}/data-mode?dataMode=demo")
    assert sw.status_code == 200
    assert sw.json()["dataMode"] == "demo"

    snap = client.get(f"/api/dashboard/{inst_id}/snapshot")
    assert snap.status_code == 200
    assert "entities" in snap.json()["payload"]


def test_vfs_ai_patch_gate_script_guard_and_rollback(client: TestClient):
    inst_id = "dash-inst-001"

    # VFS tree & fragment read
    tree = client.get(f"/api/ai-studio/dashboards/{inst_id}/vfs/tree")
    assert tree.status_code == 200
    scene_file = client.get(f"/api/ai-studio/dashboards/{inst_id}/vfs/file?path=scene3d.json")
    assert scene_file.status_code == 200
    assert scene_file.json()["content"]["lruMaxScenes"] == 3

    # Pure declarative guard: reject embedded script
    bad_script = client.post(
        f"/api/ai-studio/dashboards/{inst_id}/patch/preview",
        json={"patch": [{"op": "add", "path": "/widgets/0/props/script", "value": "alert(1)"}]},
    )
    assert bad_script.status_code == 200
    assert bad_script.json()["valid"] is False

    # AI proposal (does NOT mutate DB!)
    prop_r = client.post(
        f"/api/ai-studio/dashboards/{inst_id}/propose",
        json={"prompt": "切换到配电室场景，并新增一个告警卡片"},
    )
    assert prop_r.status_code == 200
    prop = prop_r.json()
    assert prop["valid"] is True
    assert len(prop["patch"]) >= 2

    # Verify DB revision is still 1 before confirmation
    assert client.get(f"/api/dashboard/{inst_id}").json()["revision"] == 1

    # Gate rejects unconfirmed apply
    unconfirmed = client.post(
        f"/api/ai-studio/dashboards/{inst_id}/patch/apply",
        json={"patch": prop["patch"], "summary": prop["summary"], "confirmed": False},
    )
    assert unconfirmed.status_code == 400

    # Confirmed apply increments revision to 2
    applied = client.post(
        f"/api/ai-studio/dashboards/{inst_id}/patch/apply",
        json={"patch": prop["patch"], "summary": prop["summary"], "confirmed": True, "expected_revision": 1},
    )
    assert applied.status_code == 200
    assert applied.json()["revision"] == 2
    assert applied.json()["configuration"]["runtime"]["activeSceneId"] == "scene-substation-001"

    # Rollback to revision 1
    rb = client.post(
        f"/api/ai-studio/dashboards/{inst_id}/rollback",
        json={"target_revision": 1, "reason": "Test rollback"},
    )
    assert rb.status_code == 200
    assert rb.json()["revision"] == 3
    assert rb.json()["configuration"]["runtime"]["activeSceneId"] == "scene-park-001"

    revs = client.get(f"/api/ai-studio/dashboards/{inst_id}/revisions")
    assert revs.status_code == 200
    assert len(revs.json()) == 2


def test_desensitize_publish_mirror(client: TestClient):
    pub = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/publish-mirror",
        json={"perturbation_ratio": 0.1, "site_alias_prefix": "零碳样板园区"},
    )
    assert pub.status_code == 200
    data = pub.json()
    assert data["readonly"] is True
    assert data["kind"] == "mirror"

    mirror = client.get(f"/api/dashboard/{data['mirror_dashboard_id']}").json()
    assert mirror["readonly"] is True
    assert mirror["configuration"]["runtime"]["dataMode"] == "demo"
    assert "天骄科技能源园区" not in str(mirror["configuration"])


def test_websocket_telemetry_protocol(client: TestClient):
    from app.services.simulator_service import energy_simulator

    with client.websocket_connect("/api/ws/plugins/telemetry") as ws:
        ws.send_json(
            {
                "tsSubCmds": [
                    {
                        "entityType": "DEVICE",
                        "entityId": "dev-inv-001",
                        "scope": "LATEST_TELEMETRY",
                        "cmdId": 101,
                        "keys": "pv_power_kw,alarm_active",
                    }
                ]
            }
        )
        initial = ws.receive_json()
        assert initial["subscriptionId"] == 101
        assert initial["errorCode"] == 0
        assert "pv_power_kw" in initial["data"]

        # Trigger one simulation tick and confirm live WS frame arrives
        asyncio.run(energy_simulator.step_once())
        live = ws.receive_json()
        assert live["subscriptionId"] == 101
        assert "pv_power_kw" in live["data"]


def test_hvac_pq_alarms_and_modbus_rpc(client: TestClient):
    # 1. Seeded TB alarms should be returned
    alarms = client.get("/api/alarms").json()
    assert len(alarms) >= 2
    types = {a["type"] for a in alarms}
    assert "PQ_UNBALANCE_HIGH" in types

    # 2. Simulate real 风冷热泵 SW754 alarm, ACK, then CLEAR
    sim = client.post("/api/alarm/simulate?code=SW754").json()
    assert sim["code"] == "SW754"
    assert sim["originatorId"] == "dev-chiller-001"

    ack = client.post(f"/api/alarm/{sim['alarmId']}/ack").json()
    assert ack["status"] == "ACTIVE_ACK"

    clr = client.post(f"/api/alarm/{sim['alarmId']}/clear").json()
    assert clr["status"] == "CLEARED_ACK"

    # 3. 风冷热泵 Modbus RPC: switch to heating (40052=1) & update setpoint (40063)
    mode_res = client.post(
        "/api/plugins/rpc/twoway/dev-chiller-001",
        json={"method": "setMode", "params": {"mode": 1}},
    ).json()
    assert mode_res["status"] == "ok"
    assert mode_res["latest"]["system_mode"] == 1
    assert mode_res["latest"]["cool_setpoint_c"] == 45.0

    sp_res = client.post(
        "/api/plugins/rpc/twoway/dev-chiller-001",
        json={"method": "setSetpoint", "params": {"setpoint_c": 46.5}},
    ).json()
    assert sp_res["latest"]["cool_setpoint_c"] == 46.5



def test_webcoding_override_security_apply_and_rollback(client: TestClient):
    ro_prop = client.post(
        "/api/ai-studio/dashboards/dash-tpl-energy-001/code/propose",
        json={"prompt": "写一个峰谷电价与实时电费折算卡片", "slot": "left"},
    ).json()
    assert ro_prop["valid"] is False
    assert any("只读" in e for e in ro_prop["errors"])

    prop = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/code/propose",
        json={"prompt": "写一个峰谷电价与实时电费折算卡片", "slot": "left"},
    ).json()
    assert prop["valid"] is True
    assert prop["file_path"] == "overrides/PeakValleyCostCard.js"
    assert "export function render(ctx)" in prop["source_code"]
    assert "+++" in prop["diff"]

    bad_resp = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/code/apply",
        json={
            "slot": "left",
            "file_path": "overrides/Bad.js",
            "title": "Bad",
            "source_code": "export function render(ctx){ return fetch('http://evil'); }",
            "summary": "bad",
        },
    )
    assert bad_resp.status_code == 400

    v1 = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/code/apply",
        json={
            "slot": prop["slot"],
            "file_path": prop["file_path"],
            "title": prop["title"],
            "source_code": prop["source_code"],
            "summary": "v1 峰谷电价卡",
        },
    ).json()
    assert v1["revision"] == 1

    v2 = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/code/apply",
        json={
            "slot": prop["slot"],
            "file_path": prop["file_path"],
            "title": prop["title"],
            "source_code": prop["source_code"].replace("1.15", "1.28"),
            "summary": "v2 上调峰段电价至 1.28",
        },
    ).json()
    assert v2["revision"] == 2

    rb = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/code/rollback",
        json={"file_path": prop["file_path"], "target_revision": 1},
    ).json()
    assert rb["revision"] == 3
    assert rb["rolled_back_to"] == 1

    overrides = client.get("/api/ai-studio/dashboards/dash-inst-001/code/overrides").json()
    assert any(o["file_path"] == prop["file_path"] and "1.15" in o["source_code"] for o in overrides)
