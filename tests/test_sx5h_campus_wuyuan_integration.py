from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_sx5h_unified_l0_l1_l2.db"
    monkeypatch.setenv("TB_MOCK_DB_PATH", str(db_file))
    monkeypatch.setenv("DISABLE_SIMULATOR", "1")
    monkeypatch.setenv("DISABLE_TEMPLATE_DISK_SYNC", "1")

    from app.main import app

    with TestClient(app) as c:
        yield c


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"X-Authorization": f"Bearer {resp.json()['token']}"}


def test_zero_foreign_silos_and_unified_l0_engine_purity(client: TestClient):
    """
    Supreme Architectural Guardrail:
    - Zero foreign `/gtems-api/*` routes or standalone `/campus-wuyuan/*` / `/plant-10hao/*` iframe silos.
    - Single unified L0 WebGL2 viewport (`app/static/index.html`) with zero project-specific hardcoding.
    """
    repo_root = Path(__file__).resolve().parent.parent
    for removed_rel in (
        "app/static/campus-wuyuan",
        "app/static/plant-10hao",
        "app/routers/gtems_compat.py",
        "app/services/sx5h_campus_spaces_service.py",
    ):
        assert not (repo_root / removed_rel).exists(), f"Foreign silo path must be removed: {removed_rel}"

    for forbidden_route in (
        "/gtems-api/spaces/tree",
        "/gtems-api/spaces/scene-links?sceneKey=sc3dmwm7j7kf74qgn8",
        "/gtems-api/env/weather?site=sxwy",
        "/static/campus-wuyuan/index.html",
        "/static/plant-10hao/index.html",
    ):
        r = client.get(forbidden_route)
        assert r.status_code == 404, f"Foreign silo route must not exist: {forbidden_route}"

    html = client.get("/").text
    for banned_token in (
        "campusWuyuan",
        "sc3dmwm7j7kf74qgn8",
        "gtems-api",
        "AudioContext",
        "webkitAudioContext",
    ):
        assert banned_token not in html, f"L0 index.html leaked project/foreign token: {banned_token}"

    # Ensure zero hardcoded project building bindings inside `<script>`
    script_part = html.split("<script>", 1)[1]
    assert "dev-sx5h-" not in script_part
    assert "inst-sx5h-basement" not in script_part

    for required_l0_token in (
        "applyDeclarativeSceneSpec",
        "computeActiveGeoAtmosphere",
        "_kelvinToLinearRgb",
        "_computeSolarAnglesAtMinutes",
        "shadowFbo",
        "shadowProg",
        "sampleShadowPCF",
        "fbm5",
        "acesFilm",
        "puddleField",
        "addSlopedSlabX",
        "addCrownCluster",
        "addTaggedBox",
        "renderGeoWeatherControl",
        "geoSolarSlider",
        "syncPeekGlassColumns",
        "computeHorizontalViewOffset",
        "openFloorSlicePanel",
        "buildBuildingFloorRows",
        "renderViewPresetsBar",
        "renderPlantBottomDock",
        "plantBottomDock",
        "labelLayer3d",
        "update3dOverlayLabels",
        "collectSceneDirectoryItems",
        "renderLeftDirectorySection",
        "sceneLegendPopover",
        "sceneGuidePopover",
        "drawerTechSpecWrap",
        "initViewportUtilityControls",
        "btnQuickDarkLight",
        "btnAutoRotate",
        "btnFullscreenVp",
        "fpsDcBadge",
        "liveClockBadge",
        "monitorAutoTier",
        "industrial-dark",
        "industrial-light",
        "vViewNormZ",
        "precipProg",
        "veilProg",
        "lineArtProg",
        "gtCampusLoader",
        "gtPlantLoader",
        "_fetchBufferWithProgress",
        "uploadCampusLineArtData",
        "playCampusBuildingHandoff",
        "stepGt150LoaderChoreography",
    ):
        assert required_l0_token in html, f"Missing unified L0 capability in index.html: {required_l0_token}"


def test_declarative_l2_hospital_campus_and_basement_contracts(client: TestClient):
    """
    Verify both `inst-sx5h-hospital` and `inst-sx5h-basement` express 100% of 150's campus & basement
    features purely through L2 declarative `Scene3DItem`, `plantEnv`/`campusEnv`, & semantic `objectBindings`.
    """
    kh2_headers = _login(client, "kh2", "123456")

    # 1. Campus (`inst-sx5h-hospital`) declarative L2 config
    hosp_resp = client.get("/api/energy/topologies/inst-sx5h-hospital/config", headers=kh2_headers)
    assert hosp_resp.status_code == 200, hosp_resp.text
    hosp_cfg = hosp_resp.json()["configuration"]
    hosp_scene = hosp_cfg["scene3d"]["scenes"][0]

    assert hosp_scene["modelUrl"] == "/models/sx5h_real_campus.glb"
    assert hosp_scene["spatialProxies"] == []
    assert hosp_scene["floorSliceEnabled"] is True
    assert len(hosp_scene["viewPresets"]) == 4

    campus_env = hosp_scene["campusEnv"]
    assert campus_env["geoSkyEnabled"] is True
    loader_spec = campus_env["loaderSpec"]
    assert loader_spec["style"] == "campus-lineart"
    assert loader_spec["linesUrl"] == "/models/sx5h_campus_lines.json"
    assert len(loader_spec["bounds3d"]) == 6
    lines_resp = client.get(loader_spec["linesUrl"])
    assert lines_resp.status_code == 200
    lines_json = lines_resp.json()
    assert len(lines_json["buildings"]) == 20
    assert len(lines_json["site"]["roads"]) >= 3000

    roof = campus_env["roofPlant"]
    assert roof["building"] == "B10"
    assert len(roof["modules"]) == 7
    assert len(roof["towers"]) == 1

    plan = campus_env["surroundingPlan"]
    assert plan["version"] == "site-plan-2"
    assert plan["groundExtentM"] == pytest.approx(16000.0)
    assert plan["mountains"]["enabled"] is True
    assert plan["mountains"]["segments"] == 256
    assert plan["mountains"]["radiusM"] == pytest.approx(9500.0)
    assert plan["outer"]["maxPlots"] >= 70
    assert len(plan["outer"]["bands"]) == 3
    assert plan["outer"]["farCityPlots"] >= 180
    road_names = {rd["name"] for rd in plan["roads"]}
    assert {"学府街", "体育路北段", "体育路南段", "北侧支路"}.issubset(road_names)
    xuefu_rd = next(rd for rd in plan["roads"] if rd["name"] == "学府街")
    assert xuefu_rd["from"] <= -1500.0 and xuefu_rd["to"] >= 1500.0
    assert len(xuefu_rd["gaps"]) >= 1
    assert plan["viaduct"]["deckY"] == 8.5
    assert plan["viaduct"]["ramp"] == pytest.approx(120.0)
    assert plan["wall"]["x"] == pytest.approx(-85.96)
    assert len(plan["residential"]) == 30
    assert plan["park"]["name"] == "学府公园"
    assert len(plan["park"]["lakes"]) == 2
    assert sum(len(lk) for lk in plan["park"]["lakes"]) >= 80
    assert campus_env["propsSpec"]["treesEnabled"] is True
    assert campus_env["propsSpec"]["carsEnabled"] is True
    assert campus_env["propsSpec"]["streetLampsEnabled"] is True

    hosp_bindings = {b["nodeName"]: b for b in hosp_cfg["objectBindings"]}
    assert len(hosp_bindings) == 20
    b10_bind = hosp_bindings["10号住院楼"]
    assert b10_bind["action"] == "scene_jump"
    assert b10_bind["entryFloor"] == "B1"
    assert b10_bind["targetDashboardId"] == "inst-sx5h-basement"
    assert b10_bind["bldgKey"] == "B10"
    assert b10_bind["isFocus"] is True

    # 2. Basement (`inst-sx5h-basement`) declarative L2 config (32 equipment + 1 riser portal = 33 bindings)
    base_resp = client.get("/api/energy/topologies/inst-sx5h-basement/config", headers=kh2_headers)
    assert base_resp.status_code == 200, base_resp.text
    base_cfg = base_resp.json()["configuration"]
    base_scene = base_cfg["scene3d"]["scenes"][0]

    assert base_scene["modelUrl"] == "/models/sx5h_basement_plant.glb"
    assert base_scene["spatialProxies"] == []
    assert len(base_scene["viewPresets"]) == 6

    plant_env = base_scene["plantEnv"]
    assert plant_env["defaultTheme"] == "industrial-dark"
    assert len(plant_env["mezzanineDecks"]) == 2
    assert len([c for c in plant_env["equipmentCategories"] if c["id"] != "all"]) == 7
    assert len(plant_env["pipeColorRules"]) == 6
    assert all("label" in r and "spec" in r and "hex" in r for r in plant_env["pipeColorRules"])
    assert len(plant_env["flowLoops"]) == 4

    assert len(base_cfg["objectBindings"]) == 33
    equip_bindings = [b for b in base_cfg["objectBindings"] if b["nodeName"] != "住院楼"]
    assert len(equip_bindings) == 32
    assert all(b.get("deviceId") for b in equip_bindings)
    riser_bind = next(b for b in base_cfg["objectBindings"] if b["nodeName"] == "住院楼")
    assert riser_bind["action"] == "scene_jump"
    assert riser_bind["targetDashboardId"] == "inst-sx5h-hospital"


def test_tb_aligned_geo_astronomy_full_32_techspecs_and_6_state_rpc(client: TestClient):
    """
    Verify:
    - Geographic astronomy & 13-weather catalog resolve dynamically for ANY site via `/runtime-context`.
    - All 36 site devices (including all 32 basement & roof equipment across 7 categories with nameplate
      `techSpec`) are exposed in `runtime-context`.
    - 6-state runtime RPC (`running/standby/idle/fault/alarm/maint`) & setpoint RPC work end-to-end.
    """
    t_headers = _login(client, "tenant@126.com", "12345678")
    kh2_headers = _login(client, "kh2", "123456")

    # 1. Customer-002 runtime-context (`geoWeather` + 36 site devices + 32 `techSpec` equipment)
    rc_hosp = client.get("/api/energy/topologies/inst-sx5h-basement/runtime-context", headers=kh2_headers)
    assert rc_hosp.status_code == 200, rc_hosp.text
    rc_data = rc_hosp.json()
    gw = rc_data["geoWeather"]
    assert gw["city"] == "太原"
    assert gw["latitude"] == pytest.approx(37.8081, abs=0.01)
    assert gw["longitude"] == pytest.approx(112.5618, abs=0.01)
    assert ":" in gw["sunrise"] and ":" in gw["sunset"]
    assert gw["periods"] == ["黎明", "白天", "黄昏", "夜晚", "深夜"]
    assert len(gw["presets"]) == 13

    devices = rc_data["devices"]
    assert len(devices) == 36
    tech_specs = [d["attributes"]["techSpec"] for d in devices.values() if d.get("attributes", {}).get("techSpec")]
    assert len(tech_specs) >= 32
    spec_cats = {ts["category"] for ts in tech_specs}
    assert {"chiller", "module", "boiler", "pump", "cooling", "water", "header"}.issubset(spec_cats)
    for ts in tech_specs:
        assert ts.get("modelSpec")
        assert len(ts.get("params", [])) >= 3

    # 2. Golden Portability Check: Customer-001 (`inst-sx5h-chiller`) also gets site geoWeather & device techSpec
    rc_tj = client.get("/api/energy/topologies/inst-sx5h-chiller/runtime-context", headers=t_headers)
    assert rc_tj.status_code == 200, rc_tj.text
    rc_tj_data = rc_tj.json()
    assert rc_tj_data["geoWeather"]["city"] == "太原综改区"
    tj_specs = [d["attributes"]["techSpec"] for d in rc_tj_data["devices"].values() if d.get("attributes", {}).get("techSpec")]
    assert len(tj_specs) >= 11

    # 3. Two-way Modbus setpoint RPC + 6-state `setRuntimeState` RPC on basement equipment
    rpc_sp = client.post(
        "/api/plugins/rpc/twoway/dev-sx5h-mag-001",
        json={"method": "setCoolSetpoint", "params": {"setpoint": 6.5}},
        headers=t_headers,
    )
    assert rpc_sp.status_code == 200, rpc_sp.text
    assert rpc_sp.json()["latest"]["cool_setpoint_c"] == pytest.approx(6.5, abs=0.05)

    for target_state, expected_code in (("maint", 6), ("standby", 4), ("alarm", 7), ("fault", 8), ("idle", 1), ("running", 5)):
        rpc_st = client.post(
            "/api/plugins/rpc/twoway/dev-sx5h-wt-softener",
            json={"method": "setRuntimeState", "params": {"state": target_state}},
            headers=t_headers,
        )
        assert rpc_st.status_code == 200, rpc_st.text
        latest = rpc_st.json()["latest"]
        assert latest["runtime_status"] == target_state
        assert latest["sys_run_state"] == expected_code

    # 4. Verify v4.0 engineering principles codified in BOTH L1 readonly master templates & inherited by AI Studio
    for tpl_id in ("tpl-sx5h-campus", "tpl-chiller-unit"):
        sk_resp = client.get(
            f"/api/energy/scene-templates/{tpl_id}/files/content",
            params={"name": "SKILL.md"},
            headers=t_headers,
        )
        assert sk_resp.status_code == 200, sk_resp.text
        sk_md = sk_resp.json()["content"]
        assert "v4.0 · 150 十大核心思想平台化吸收与全面超越" in sk_md
        assert "黄金可移植性测试" in sk_md

    chat_ctx = client.get("/api/ai-studio/topologies/inst-sx5h-hospital/chat/context", headers=t_headers)
    assert chat_ctx.status_code == 200, chat_ctx.text
    assert chat_ctx.json()["sourceTemplate"]["id"] == "tpl-sx5h-campus"
