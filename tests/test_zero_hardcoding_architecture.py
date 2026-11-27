from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_v2_arch.db"
    monkeypatch.setenv("TB_MOCK_DB_PATH", str(db_file))
    monkeypatch.setenv("DISABLE_SIMULATOR", "1")

    from app.main import app

    with TestClient(app) as c:
        yield c


def test_zero_hardcoding_and_zero_vendor_or_pq_leakage_audit():
    """
    Verify that UI renderers, dictionaries, AI prompts, and React widgets contain:
    1. ZERO hardcoded concrete device IDs (`dev-*`)
    2. ZERO vendor or concrete model identifiers (`PRODUCT-CHARTER.md` §2.2)
    3. ZERO Power Quality harmonic/flicker bloat in UI or widget synthesis
    """
    api_root = Path(__file__).resolve().parent.parent
    ngx_src = Path("/Volumes/Data/workspace/3d-ngx/apps/web/src")

    ui_and_ai_targets = [
        api_root / "app" / "static" / "index.html",
        api_root / "app" / "routers" / "tb_energy_ngx.py",
        api_root / "app" / "services" / "webcoding_service.py",
        api_root / "app" / "services" / "ai_service.py",
        ngx_src / "widgets" / "WidgetRegistry.tsx",
        ngx_src / "widgets" / "SandboxedWidgetFrame.tsx",
        ngx_src / "widgets" / "CapabilityControlDrawer.tsx",
        ngx_src / "modules" / "TenantConsolePanel.tsx",
        ngx_src / "modules" / "ClosedLoopStudioPage.tsx",
    ]
    forbidden_device_ids = [
        "dev-chiller-001",
        "dev-chiller-002",
        "dev-chiller-201",
        "dev-meter-001",
        "dev-meter-002",
        "dev-inv-001",
        "dev-bms-001",
    ]
    for fpath in ui_and_ai_targets:
        assert fpath.exists(), f"Missing expected architecture file: {fpath}"
        content = fpath.read_text(encoding="utf-8")
        for did in forbidden_device_ids:
            assert did not in content, f"Hardcoded device ID '{did}' found in {fpath}"

    # Charter §2.2: Zero vendor or concrete model names across dictionaries, seed DB, services & UI
    vendor_audit_targets = ui_and_ai_targets + [
        api_root / "app" / "services" / "heat_pump_dictionary.py",
        api_root / "app" / "services" / "topology_service.py",
        api_root / "app" / "services" / "simulator_service.py",
        api_root / "app" / "db.py",
    ]
    forbidden_vendor_terms = [
        "开利",
        "Carrier",
        "雅达",
        "Yada",
        "30RB",
        "30RQ",
        "750VHS",
        "YDPQ200",
        "DTSD3366D",
    ]
    for fpath in vendor_audit_targets:
        content = fpath.read_text(encoding="utf-8")
        for term in forbidden_vendor_terms:
            assert term not in content, f"Forbidden vendor/model string '{term}' leaked in {fpath}"

    index_html = (api_root / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert "门诊与办公区" not in index_html
    assert "THDu" not in index_html
    assert 'sandbox="allow-scripts"' in index_html
    assert "allow-same-origin" not in index_html


def test_dynamic_topology_auto_bind_and_multi_customer_adaptation(client: TestClient):
    # 1. Dynamic scene catalog & dynamic customer site/region tree (internal dict/model assets excluded)
    scenes = client.get("/api/tenant/scene-catalog").json()
    assert len(scenes) >= 4
    assert any(s["modelType"] == "glb" for s in scenes)

    custs = client.get("/api/tenant/customers").json()
    c2 = next(c for c in custs if c["id"] == "customer-002")
    assert len(c2["sites"]) == 1
    site2 = c2["sites"][0]
    assert site2["deviceCount"] == 6
    region_labels = {r["regionLabel"] for r in site2["regions"]}
    assert {"全区总览", "科技园集中冷热源机房", "科技园中心高压变电所", "研发A座水泵与风柜区"}.issubset(region_labels)

    # 2. Instantiate baseline HVAC template for customer-002 full site (3 chillers = 700kW, tariff peak=1.24)
    created = client.post(
        "/api/tenant/dashboards/create",
        json={
            "customer_id": "customer-002",
            "template_id": "dash-tpl-energy-001",
            "title": "科技园冷热源与用电总览",
            "site_id": "asset-park-002",
            "root_asset_id": "asset-park-002",
            "region": "全区总览",
        },
    ).json()
    c2_dash_id = created["id"]
    assert created["auto_bind_report"]["boundDeviceCount"] == 6
    assert created["auto_bind_report"]["roleSummary"]["heat_pump_units"] == 3

    ctx2 = client.get(f"/api/dashboard/{c2_dash_id}/runtime-context").json()
    assert len(ctx2["roles"]["heat_pump_units"]) == 3
    assert ctx2["siteAttrs"]["ratedCoolingKw"] == 700.0
    assert ctx2["siteAttrs"]["tariff"]["peak"] == 1.24
    assert all(not did.endswith("-001") for did in ctx2["devices"].keys())

    # Check capability-driven metadata + TB standardKeys & faultCodes injection
    assert "mode_switch" in ctx2["devices"]["dev-chiller-201"]["capabilities"]
    assert "mode_switch" not in ctx2["devices"]["dev-meter-002"]["capabilities"]
    assert len(ctx2["standardKeys"]) >= 25
    assert any(f["code"] == "SW754" for f in ctx2["faultCodes"])
    assert "SW754" in ctx2["alarmCatalog"]
    assert "VF115" in ctx2["alarmCatalog"]

    # 3. Instantiate Substation template scoped ONLY to `asset-sub-002` (1 meter, 0 chillers)
    sub_created = client.post(
        "/api/tenant/dashboards/create",
        json={
            "customer_id": "customer-002",
            "template_id": "dash-tpl-substation-001",
            "title": "科技园中心高压变电所专屏",
            "site_id": "asset-park-002",
            "root_asset_id": "asset-sub-002",
            "region": "科技园中心高压变电所",
        },
    ).json()
    sub_detail = client.get(f"/api/dashboard/{sub_created['id']}").json()
    widget_types = [w["type"] for w in sub_detail["configuration"]["widgets"]]
    assert "hvac-cluster-overview" not in widget_types
    assert "three-phase-balance-card" in widget_types
    assert sub_created["auto_bind_report"]["boundDeviceCount"] == 1


def test_heat_pump_templates_and_micro_widgets_across_customers(client: TestClient):
    # Verify seeded templates include the two new Air-Cooled Heat Pump templates and NO PQ harmonic templates
    dashboards = client.get("/api/dashboards").json()
    tpl_ids = {d["id"] for d in dashboards if d["kind"] == "template"}
    assert {
        "dash-tpl-energy-001",
        "dash-tpl-hydronic-001",
        "dash-tpl-compressor-diag-001",
        "dash-tpl-substation-001",
    }.issubset(tpl_ids)
    for d in dashboards:
        assert "谐波" not in d["title"]
        assert "闪变" not in d["title"]

    # Instantiate Hydronic ΔT & Antifreeze template on customer-001 (2 chillers)
    hyd_c1 = client.post(
        "/api/tenant/dashboards/create",
        json={
            "customer_id": "customer-001",
            "template_id": "dash-tpl-hydronic-001",
            "title": "院区冷热源水力温差与防冻专屏",
            "site_id": "asset-park-001",
            "root_asset_id": "asset-hvac-001",
            "region": "冷热源机房区",
        },
    ).json()
    hyd_cfg = client.get(f"/api/dashboard/{hyd_c1['id']}").json()["configuration"]
    hyd_wtypes = {w["type"] for w in hyd_cfg["widgets"]}
    assert "hvac-hydronic-envelope-card" in hyd_wtypes
    assert "hvac-antifreeze-guard-card" in hyd_wtypes

    # Instantiate Scroll Compressor & Inverter Drive template on customer-002 (3 chillers)
    comp_c2 = client.post(
        "/api/tenant/dashboards/create",
        json={
            "customer_id": "customer-002",
            "template_id": "dash-tpl-compressor-diag-001",
            "title": "科技园压缩机冷媒与驱动诊断屏",
            "site_id": "asset-park-002",
            "root_asset_id": "asset-hvac-002",
            "region": "科技园集中冷热源机房",
        },
    ).json()
    comp_cfg = client.get(f"/api/dashboard/{comp_c2['id']}").json()["configuration"]
    comp_wtypes = {w["type"] for w in comp_cfg["widgets"]}
    assert "compressor-refrigerant-card" in comp_wtypes
    assert "manual-fault-diagnostic-card" in comp_wtypes
    assert comp_c2["auto_bind_report"]["roleSummary"]["heat_pump_units"] == 3

    # Verify Tenant Reusable Widget Library contains the 5 Heat Pump & Tariff micro-widgets (zero PQ widgets)
    wlib = client.get("/api/ai-studio/widget-library").json()
    plugin_ids = {w["plugin_id"] for w in wlib}
    expected_plugins = {
        "HydronicDeltaTEnvelopeWidget",
        "AntifreezeGlycolGuardWidget",
        "CompressorDriveThermalWidget",
        "HeatPumpFaultCodeAdvisorWidget",
        "PeakValleyTariffPlugin",
    }
    assert expected_plugins.issubset(plugin_ids)
    for w in wlib:
        assert "谐波" not in w["title"]
        assert "dev-chiller" not in w["source_code"]
        inst = client.post(
            f"/api/ai-studio/dashboards/{comp_c2['id']}/widget-library/install",
            json={"plugin_id": w["plugin_id"]},
        )
        assert inst.status_code == 200


def test_thingsboard_native_api_and_ws_alignment(client: TestClient):
    """
    Validate 100% contract alignment with ThingsBoard (`guard-server` + `guard-energy`)
    and `3d-ngx/packages/data-adapter`.
    """
    # 1. Native JWT Auth (`/api/auth/login`, `/api/auth/user`, `/api/auth/token`)
    login_res = client.post("/api/auth/login", json={"username": "zh", "password": "123456"})
    assert login_res.status_code == 200
    tokens = login_res.json()
    assert tokens["token"] and tokens["refreshToken"]
    jwt_headers = {"X-Authorization": f"Bearer {tokens['token']}"}

    me = client.get("/api/auth/user", headers=jwt_headers).json()
    assert me["id"]["entityType"] == "USER"
    assert me["authority"] == "TENANT_ADMIN"
    assert me["tenantId"]["entityType"] == "TENANT"

    refreshed = client.post("/api/auth/token", json={"refreshToken": tokens["refreshToken"]}).json()
    assert refreshed["token"]

    # Customer JWT isolation check via Bearer token alone (without X-TB-* headers!)
    kh_login = client.post("/api/auth/login", json={"username": "kh2", "password": "123456"}).json()
    kh2_headers = {"X-Authorization": f"Bearer {kh_login['token']}"}
    kh2_me = client.get("/api/auth/user", headers=kh2_headers).json()
    assert kh2_me["authority"] == "CUSTOMER_USER"
    assert kh2_me["customerId"]["id"] == "customer-002"
    # Customer-002 cannot read customer-001 devices via Bearer JWT
    denied = client.get("/api/customer/customer-001/devices?pageSize=10&page=0", headers=kh2_headers)
    assert denied.status_code == 403

    # 2. TB Entity PageData (`/api/tenant/devices`, `/api/customer/{id}/devices`, `/api/tenant/assets`)
    t_devs = client.get("/api/tenant/devices?pageSize=50&page=0", headers=jwt_headers).json()
    assert "data" in t_devs and "totalElements" in t_devs and "hasNext" in t_devs
    assert t_devs["totalElements"] >= 11
    assert t_devs["data"][0]["id"]["entityType"] == "DEVICE"
    assert t_devs["data"][0]["label"]  # Chinese displayName

    c2_devs = client.get("/api/customer/customer-002/devices?pageSize=20&page=0", headers=kh2_headers).json()
    assert c2_devs["totalElements"] == 6

    t_assets = client.get("/api/tenant/assets?pageSize=20&page=0&type=device_model", headers=jwt_headers).json()
    assert any(a["id"]["id"] == "asset-model-vhs-hp" for a in t_assets["data"])

    # 3. TB Telemetry/Attribute Key Discovery & Unified `/values/timeseries`
    ts_keys = client.get("/api/plugins/telemetry/DEVICE/dev-chiller-001/keys/timeseries", headers=jwt_headers).json()
    for required_key in [
        "sys_run_state",
        "sys_switch",
        "sys_mode",
        "power_total",
        "water_in_temp",
        "water_out_temp",
        "water_delta_t_c",
        "antifreeze_margin_c",
        "discharge_temp_c",
        "ipm_temp_c",
    ]:
        assert required_key in ts_keys
    assert "voltage_thd_pct" not in ts_keys

    attr_keys = client.get(
        "/api/plugins/telemetry/ASSET/asset-park-001/keys/attributes/SERVER_SCOPE",
        headers=jwt_headers,
    ).json()
    assert "ratedCoolingKw" in attr_keys
    assert "glycolConcentrationPct" in attr_keys

    latest_ts = client.get(
        "/api/plugins/telemetry/DEVICE/dev-chiller-001/values/timeseries?keys=water_in_temp,water_out_temp,power_total",
        headers=jwt_headers,
    ).json()
    assert "water_out_temp" in latest_ts and isinstance(latest_ts["water_out_temp"][0]["ts"], int)

    now_ms = int(time.time() * 1000)
    hist_ts = client.get(
        f"/api/plugins/telemetry/DEVICE/dev-chiller-001/values/timeseries"
        f"?keys=water_out_temp,power_total&startTs={now_ms - 3600_000}&endTs={now_ms}&interval=300000&agg=AVG",
        headers=jwt_headers,
    ).json()
    assert len(hist_ts["water_out_temp"]) >= 5

    # 4. TB Native RPC (`/api/rpc/oneway|twoway/{deviceId}`) + Manual §17 Interlock & Range Validation
    # Strict interlock: cannot switch cooling/heating mode while unit is actively running (`30001 == 2`)
    interlock_409 = client.post(
        "/api/rpc/twoway/dev-chiller-001",
        headers=jwt_headers,
        json={"method": "setMode", "params": {"mode": 1, "strictInterlock": True}},
    )
    assert interlock_409.status_code == 409

    # Out-of-bounds cooling setpoint (`40062` allows 5.0~25.0°C) -> HTTP 400
    bad_sp = client.post(
        "/api/rpc/twoway/dev-chiller-001",
        headers=jwt_headers,
        json={"method": "setCoolingSetpoint", "params": {"setpoint_c": 32.0}},
    )
    assert bad_sp.status_code == 400

    # Stop unit -> switch to heating (`40052=1`) -> set heating setpoint `45.0°C` (`40063`) -> start
    assert client.post("/api/rpc/oneway/dev-chiller-001", headers=jwt_headers, json={"method": "stop", "params": {}}).status_code == 200
    assert (
        client.post(
            "/api/rpc/twoway/dev-chiller-001",
            headers=jwt_headers,
            json={"method": "setMode", "params": {"mode": 1, "strictInterlock": True}},
        ).status_code
        == 200
    )
    sp_ok = client.post(
        "/api/rpc/twoway/dev-chiller-001",
        headers=jwt_headers,
        json={"method": "setHeatingSetpoint", "params": {"setpoint_c": 45.0}},
    )
    assert sp_ok.status_code == 200
    assert sp_ok.json()["latest"]["sys_setpoint"] == 45.0
    assert client.post("/api/rpc/oneway/dev-chiller-001", headers=jwt_headers, json={"method": "start", "params": {}}).status_code == 200

    # 5. `guard-energy` Core Dictionaries, Model Fault Codes & Scene Storage Endpoints
    dicts = client.get("/api/energy/core-dictionaries", headers=jwt_headers).json()
    w_out_entry = next(k for k in dicts["standardKeys"] if k["code"] == "water_out_temp")
    ranges = w_out_entry["diagnosis"]["normalRange"]
    assert isinstance(ranges, list) and len(ranges) == 2
    assert {r["when"] for r in ranges} == {"制冷工况运行中", "制热工况运行中"}

    fc = client.get("/api/energy/fault-codes?code=SW754&deviceId=dev-chiller-001", headers=jwt_headers).json()
    assert fc["total"] >= 1
    assert fc["items"][0]["code"] == "SW754"
    assert "4200" in (fc["items"][0].get("analysis", "") + fc["items"][0].get("desc", ""))

    def_scene = client.get("/api/energy/customers/customer-001/default-scene", headers=jwt_headers).json()
    assert def_scene["topologyId"] == "dash-inst-001"

    sw_put = client.put(
        "/api/energy/topologies/asset-park-001/scene-widgets",
        headers=jwt_headers,
        json={"version": 1, "widgets": [{"id": "w1", "type": "kpi"}]},
    )
    assert sw_put.status_code == 200
    sw_get = client.get("/api/energy/topologies/asset-park-001/scene-widgets", headers=jwt_headers).json()
    assert sw_get["widgets"][0]["id"] == "w1"

    # 6. TB Alarms PageData, Assignment & Manual Fault Simulation
    sim_alarm = client.post("/api/alarm/simulate?code=VF115&device_id=dev-chiller-001", headers=jwt_headers).json()
    assert sim_alarm["code"] == "VF115"
    paged_alarms = client.get("/api/alarms?pageSize=10&page=0", headers=jwt_headers).json()
    assert paged_alarms["totalElements"] >= 1
    aid = paged_alarms["data"][0]["id"]["id"]
    assign_res = client.post(f"/api/alarm/{aid}/assign/user-001", headers=jwt_headers)
    assert assign_res.status_code == 200
    assert assign_res.json()["assigneeId"]["id"] == "user-001"

    # 7. TB Reusable Widget Bundles (`/api/widgetsBundles`, `/api/widgetTypes`)
    bundles = client.get("/api/widgetsBundles", headers=jwt_headers).json()
    assert any(b["alias"] == "heat_pump_diagnostics" for b in bundles)
    wtypes = client.get("/api/widgetTypes?bundleAlias=heat_pump_diagnostics", headers=jwt_headers).json()
    assert len(wtypes) >= 5
    fqns = {w["fqn"] for w in wtypes}
    assert any("hydronic_delta_t" in f.lower() for f in fqns)

    # 8. TB Native WebSocket `/api/ws` v2 `ENTITY_DATA` protocol
    with client.websocket_connect(f"/api/ws?token={tokens['token']}") as ws:
        ws.send_json(
            {
                "cmds": [
                    {
                        "type": "ENTITY_DATA",
                        "cmdId": 7,
                        "query": {
                            "entityFilter": {
                                "type": "singleEntity",
                                "singleEntity": {"entityType": "DEVICE", "id": "dev-chiller-001"},
                            },
                            "pageLink": {"pageSize": 1, "page": 0},
                            "latestValues": [
                                {"type": "TIME_SERIES", "key": "water_out_temp"},
                                {"type": "TIME_SERIES", "key": "power_total"},
                            ],
                        },
                        "latestCmd": {
                            "keys": [
                                {"type": "TIME_SERIES", "key": "water_out_temp"},
                                {"type": "TIME_SERIES", "key": "power_total"},
                            ]
                        },
                    }
                ]
            }
        )
        frame = ws.receive_json()
        assert frame["cmdId"] == 7
        ts_series = frame["data"]["data"][0]["latest"]["TIME_SERIES"]
        assert "water_out_temp" in ts_series
        assert "power_total" in ts_series


def test_dual_track_ai_and_reverse_template_promotion_flywheel(client: TestClient):
    created = client.post(
        "/api/tenant/dashboards/create",
        json={
            "customer_id": "customer-002",
            "template_id": "dash-tpl-energy-001",
            "title": "科技园定制样板屏",
            "site_id": "asset-park-002",
            "root_asset_id": "asset-park-002",
            "region": "全区总览",
        },
    ).json()
    dash_id = created["id"]

    # Track 1 (L1 Declarative Patch): add Heat Pump hydronic & antifreeze cards
    l1_res = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/build",
        json={"prompt": "新增风冷热泵水力温差 ΔT 与防冻保护卡片", "track": "auto"},
    ).json()
    assert l1_res["track"] == "l1_patch"
    assert l1_res["valid"] is True
    preview_types = [w["type"] for w in l1_res["preview_config"]["widgets"]]
    assert "hvac-hydronic-envelope-card" in preview_types
    assert "hvac-antifreeze-guard-card" in preview_types

    applied_l1 = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/patch/apply",
        json={"patch": l1_res["patch"], "summary": l1_res["summary"], "confirmed": True},
    )
    assert applied_l1.status_code == 200

    # Track 2 (L2 Sandboxed Semantic Micro-Widget): generate compressor & inverter drive widget -> zero hardcoded device IDs!
    l2_res = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/build",
        json={"prompt": "写一个风冷热泵压缩机排气过热度与变频驱动 IPM 母线健康微件", "track": "auto"},
    ).json()
    assert l2_res["track"] == "l2_widget"
    assert l2_res["valid"] is True
    assert "heat_pump_units" in l2_res["source_code"]
    assert "dev-chiller" not in l2_res["source_code"]

    applied_l2 = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/code/apply",
        json={
            "slot": l2_res["slot"],
            "file_path": l2_res["file_path"],
            "title": l2_res["title"],
            "source_code": l2_res["source_code"],
            "summary": l2_res["summary"],
            "manifest": l2_res["manifest"],
        },
    )
    assert applied_l2.status_code == 200

    # Publish L2 widget to Tenant Library (also syncs into TB `widget_type`!)
    pub_lib = client.post(
        "/api/ai-studio/widget-library/publish",
        json={"dashboard_id": dash_id, "file_path": l2_res["file_path"]},
    ).json()
    assert pub_lib["plugin_id"] == "CompressorDriveThermalWidget"

    inst_lib = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/widget-library/install",
        json={"plugin_id": "CompressorDriveThermalWidget"},
    )
    assert inst_lib.status_code == 200

    # Promote customized customer-002 instance into a brand-new Readonly Baseline Template!
    promoted = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/promote-template",
        json={"title": "多主机冷热站水力与驱动精选模板 v2", "description": "含水力防冻卡片与压缩机驱动诊断沙箱微件"},
    ).json()
    new_tpl_id = promoted["template_id"]
    assert promoted["readonly"] is True
    assert promoted["copied_l2_plugin_count"] == 1

    tpl_detail = client.get(f"/api/dashboard/{new_tpl_id}").json()
    assert tpl_detail["kind"] == "template"
    assert tpl_detail["readonly"] is True
    assert tpl_detail["configuration"]["dataSources"]["realBindings"] == []
    assert tpl_detail["configuration"]["dataSources"]["roleBindings"] == {}
    assert "dev-chiller-201" not in str(tpl_detail["configuration"])

    # Derive a brand-new instance for customer-001 from the promoted template
    reused = client.post(
        "/api/tenant/dashboards/create",
        json={
            "customer_id": "customer-001",
            "template_id": new_tpl_id,
            "title": "医院复用园区精选模板实例",
            "site_id": "asset-park-001",
            "root_asset_id": "asset-park-001",
        },
    ).json()
    reused_ctx = client.get(f"/api/dashboard/{reused['id']}/runtime-context").json()
    assert len(reused_ctx["roles"]["heat_pump_units"]) == 2
    assert reused_ctx["siteAttrs"]["ratedCoolingKw"] == 430.0
    reused_overrides = client.get(f"/api/ai-studio/dashboards/{reused['id']}/code/overrides").json()
    assert len(reused_overrides) == 1
    assert reused_overrides[0]["file_path"] == l2_res["file_path"]


def test_3d_ngx_tenant_console_endpoints_alignment(client: TestClient):
    """
    Verify that every endpoint consumed by `3d-ngx` after Tenant (`zh`) login
    (`/customers`, `/templates`, `/customers/:id/scenes`, `/studio/editor/:id`, `/digital-twin/runtime/:id`)
    returns populated ThingsBoard / `guard-energy` data.
    """
    tok = client.post("/api/auth/login", json={"username": "zh", "password": "123456"}).json()["token"]
    h = {"X-Authorization": f"Bearer {tok}"}

    # 1. `/customers` -> `GET /api/customers?pageSize=100&page=0`
    cust_page = client.get("/api/customers?pageSize=100&page=0", headers=h).json()
    assert cust_page["totalElements"] == 2
    assert len(cust_page["data"]) == 2
    assert cust_page["data"][0]["id"]["entityType"] == "CUSTOMER"
    assert cust_page["data"][0]["title"]

    # 2. `/templates` -> `GET /api/energy/scene-templates` + `/files` + `/files/content`
    tpls = client.get("/api/energy/scene-templates", headers=h).json()
    assert len(tpls) >= 4
    hyd_tpl = next(t for t in tpls if t["id"] == "dash-tpl-hydronic-001")
    assert hyd_tpl["hasModel"] is True
    assert hyd_tpl["stylePack"] == "hvac-hud-v1@1.0.0"
    files = client.get("/api/energy/scene-templates/dash-tpl-hydronic-001/files", headers=h).json()["files"]
    assert any(f["name"] == "requirements.md" and f["editable"] is True for f in files)
    req_md = client.get("/api/energy/scene-templates/dash-tpl-hydronic-001/files/content?name=requirements.md", headers=h).json()
    assert "water_delta_t_c" in req_md["content"]

    # 3. `/customers/:id/scenes` & runtime -> `GET /api/energy/topologies`, `/{id}`, `/{id}/scene-widgets`
    topos = client.get("/api/energy/topologies?page=0&pageSize=100", headers=h).json()
    assert len(topos["sites"]) >= 2
    assert len(topos["items"]) >= 1
    first_topo_id = topos["items"][0]["id"]
    assert topos["items"][0]["sceneInstance"] is True

    graph = client.get(f"/api/energy/topologies/{first_topo_id}", headers=h).json()
    assert len(graph["nodes"]) >= 1
    sw = client.get(f"/api/energy/topologies/{first_topo_id}/scene-widgets", headers=h).json()
    assert len(sw["widgets"]) >= 3

    # 4. `/api/energy/comprehensive` & `/api/ngx/ai/chat`
    comp = client.get("/api/energy/comprehensive?siteId=asset-park-001&gran=day", headers=h).json()
    assert comp["kpi"]["tce"] > 0
    assert len(comp["series"]) >= 10
    assert len(comp["devices"]) >= 2

    chat = client.post(
        "/api/ngx/ai/chat",
        headers=h,
        json={"messages": [{"role": "user", "content": "新增板换压降监控卡片"}]},
    ).json()
    assert chat["content"]
    assert len(chat["actions"]) == 1


def test_tb_native_customer_template_and_spa_routes_never_404(client: TestClient):
    """
    Verify Customer Management & Template Management use 100% ThingsBoard / `guard-energy` native routes,
    SPA direct routes (`/customers`, `/templates`, `/closed-loop`) return 200 HTML instead of 404,
    and neither `index.html` nor `3d-ngx` `vfsClient.ts` relies on bespoke Python-only console routes.
    """
    login_res = client.post("/api/auth/login", json={"username": "zh", "password": "123456"}).json()
    tok = login_res["token"]
    tid = login_res["tenant_id"]
    h = {"X-Authorization": f"Bearer {tok}"}

    # 1. SPA history routes never 404
    for spa_path in ["/customers", "/templates", "/customers/customer-001/scenes", "/settings", "/closed-loop"]:
        r = client.get(spa_path)
        assert r.status_code == 200, f"SPA path {spa_path} returned {r.status_code}"
        assert "<!DOCTYPE html>" in r.text or "<html" in r.text.lower()

    # 2. ThingsBoard native Customer & Dashboard PageData routes
    c1 = client.get("/api/customer/customer-001", headers=h)
    assert c1.status_code == 200
    assert c1.json()["id"]["entityType"] == "CUSTOMER"
    c1_title = c1.json()["title"]
    by_title = client.get(f"/api/tenant/customers?customerTitle={c1_title}", headers=h)
    assert by_title.status_code == 200
    assert by_title.json()["id"]["id"] == "customer-001"

    tb_dashes = client.get("/api/tenant/dashboards?pageSize=100&page=0", headers=h)
    assert tb_dashes.status_code == 200
    assert tb_dashes.json()["totalElements"] >= 4
    c1_dashes = client.get("/api/customer/customer-001/dashboards?pageSize=100&page=0", headers=h)
    assert c1_dashes.status_code == 200
    assert c1_dashes.json()["totalElements"] >= 1

    # 3. `GET /api/energy/scene-templates?page=0&pageSize=100` & `POST /api/energy/topologies` RBAC + auto-bind
    paged_tpls = client.get("/api/energy/scene-templates?page=0&pageSize=100", headers=h)
    assert paged_tpls.status_code == 200
    assert len(paged_tpls.json()["items"]) >= 4

    kh_tok = client.post("/api/auth/login", json={"username": "kh", "password": "123456"}).json()["token"]
    kh_create = client.post(
        "/api/energy/topologies",
        headers={"X-Authorization": f"Bearer {kh_tok}"},
        json={"name": "客户越权建场景", "siteId": "asset-hospital-001"},
    )
    assert kh_create.status_code == 403

    created_topo = client.post(
        "/api/energy/topologies",
        headers=h,
        json={
            "customerId": "customer-001",
            "templateId": "dash-tpl-hydronic-001",
            "name": "院区热泵水力防冻运行大屏",
            "siteId": "asset-hospital-001",
            "roots": ["asset-hospital-001"],
            "sceneInstance": True,
        },
    )
    assert created_topo.status_code == 200
    assert created_topo.json()["auto_bind_report"]["boundDeviceCount"] >= 2

    # 4. ThingsBoard native TENANT SERVER_SCOPE settings read/write
    save_attr = client.post(
        f"/api/plugins/telemetry/TENANT/{tid}/SERVER_SCOPE",
        headers=h,
        json={"llm_model": "deepseek-reasoner"},
    )
    assert save_attr.status_code == 200
    read_attr = client.get(
        f"/api/plugins/telemetry/TENANT/{tid}/values/attributes/SERVER_SCOPE?keys=llm_base_url,llm_model",
        headers=h,
    ).json()
    kv = {item["key"]: item["value"] for item in read_attr}
    assert kv["llm_model"] == "deepseek-reasoner"

    # 5. Static audit: zero bespoke Python-only console route calls in index.html & vfsClient.ts
    forbidden_bespoke_paths = [
        "/api/tenant/scene-catalog",
        "/api/tenant/settings",
        "/api/tenant/dashboards/create",
        "/default-dashboard",
    ]
    for fpath in [
        "/Volumes/Data/workspace/3d-api/app/static/index.html",
        "/Volumes/Data/workspace/3d-ngx/apps/web/src/core/vfsClient.ts",
    ]:
        content = open(fpath, encoding="utf-8").read()
        for bad in forbidden_bespoke_paths:
            assert bad not in content, f"Found non-ThingsBoard route '{bad}' in {fpath}"

