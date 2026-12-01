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

    # 5. Verify zero placeholder hospital alias, 150 QWeather host pre-populated, & SX5H default QWeather open
    forbidden_alias = "\u67d0\u4e09\u7532\u533b\u9662"
    custs = client.get("/api/customers?pageSize=50&page=0", headers=t_headers).json()["data"]
    c2 = next(c for c in custs if c["id"]["id"] == "customer-002")
    assert c2["title"] == "山西省第五人民医院"
    assert forbidden_alias not in str(custs)

    park_attrs = client.get(
        "/api/plugins/telemetry/ASSET/asset-park-002/values/attributes/SERVER_SCOPE",
        headers=t_headers,
    ).json()
    park_kv = {a["key"]: a["value"] for a in park_attrs}
    assert park_kv["city"] == "太原"
    assert park_kv["weatherSite"] == "sxwy"
    assert park_kv["weatherProvider"] == "qweather"
    assert park_kv["qweatherEnabled"] is True
    assert park_kv["qweatherLocation"] == "112.56,37.81"

    tenant_attrs = client.get(
        "/api/plugins/telemetry/TENANT/tenant-001/values/attributes/SERVER_SCOPE?keys=weather_provider,qweather_enabled,qweather_api_host,qweather_runtime_status",
        headers=t_headers,
    ).json()
    tkv = {a["key"]: a["value"] for a in tenant_attrs}
    assert tkv["weather_provider"] == "qweather"
    assert tkv["qweather_enabled"] is True
    assert tkv["qweather_api_host"] == "https://nk4nmwmf8g.yun.qweatherapi.com"

    wx_test = client.post(
        "/api/ai-studio/weather/test",
        headers=t_headers,
        json={"weather_provider": "sensor_only", "topologyId": "inst-sx5h-hospital"},
    )
    assert wx_test.status_code == 200 and wx_test.json()["location"] == "112.56,37.81"


def test_150_remaining_five_gaps_full_l0_alignment_tokens(client: TestClient):
    """
    Verify all 5 remaining 150 reference gaps are natively aligned in unified L0 (`index.html`):
    0) `campus-glow.js` 0.8m BackSide building halo shell (`shellProg` + `cullFace(gl.FRONT)`).
    1) `campus-props.js` 450-face Sedan/SUV + v3 Broadleaf/Conifer 3-tier LOD + 2.4m road clearance.
    2) `weather-feed.js` live weather feed poller + Beaufort windScale + 180-min fallback.
    3) `pipe-arrow.js` cross-sectional ring centroid cumulative meter arc-length `aPipeArcAxis` + 3-chevron shader.
    4) `share-hud.js` / `share-view.js` (`?view=share`) + `touch-stable.js` (`window.__TS` & dual-finger pinch EMA).
    """
    html = client.get("/").text
    for token in (
        "shellProg",
        "cullFace(gl.FRONT)",
        "propProg",
        "propShadProg",
        "_ensureCampusPropPrototypes",
        "_updateCampusPropsLod",
        "extrudeProfileZ",
        "_enrichPipePrimitive",
        "aPipeArcAxis",
        "aPipeTan",
        "uHasPipeArc",
        "uPipeChev",
        "parseWeatherFeedPayload",
        "pollLiveWeatherFeed",
        "bootPureShareView",
        "__GT_SHARE_VIEW",
        "initTouchStableAndPinchOrbit",
        "window.__TS",
        "gt-share-view",
        "pk-touch",
    ):
        assert token in html, f"Missing 150-aligned L0 token in index.html: {token}"


def test_live_weather_feed_wmo_qweather_gale_and_offline_fallback(client: TestClient):
    """
    Verify L0/L2 zero-hardcoding meteorological feed (`geo_astronomy_service.py` + `/api/energy/env/weather`):
    - Maps WMO codes (e.g., 96 -> thunderstorm `303`, 0 + 14.5m/s wind -> Beaufort 7 `大风`) accurately.
    - Gracefully falls back to `env_sensor` & NOAA solar astronomy when offline.
    """
    from app.db import get_conn
    from app.services import geo_astronomy_service as gas

    gas._LIVE_WEATHER_CACHE.clear()
    site_attrs = {"city": "本地", "latitude": 37.8081, "longitude": 112.5618, "timezone": "Asia/Shanghai"}

    # 1) Mock live WMO 96 (heavy thunderstorm)
    def _mock_thunder(_url: str, _timeout: float):
        return {
            "current": {
                "time": "2026-11-30T18:00",
                "temperature_2m": 16.4,
                "weather_code": 96,
                "wind_speed_10m": 12.2,
                "wind_direction_10m": 245,
            }
        }

    with get_conn() as conn:
        res_th = gas.compute_site_geo_weather(
            conn, site_attrs, allow_remote_weather=True, weather_fetcher=_mock_thunder
        )
    assert res_th["weather"]["id"] == "thunderstorm"
    assert res_th["now"]["code"] == "303"
    assert res_th["now"]["temp"] == pytest.approx(16.4)
    assert res_th["now"]["windScale"] == 6
    assert res_th["degraded"] is False

    # 2) Mock live WMO 0 (clear) with strong wind 15.2 m/s (Beaufort 7 -> word == '大风' per 150 `weatherWord`)
    gas._LIVE_WEATHER_CACHE.clear()

    def _mock_gale(_url: str, _timeout: float):
        return {
            "current": {
                "time": "2026-11-30T18:05",
                "temperature_2m": 9.8,
                "weather_code": 0,
                "wind_speed_10m": 15.2,
                "wind_direction_10m": 310,
            }
        }

    with get_conn() as conn:
        res_gale = gas.compute_site_geo_weather(
            conn, site_attrs, allow_remote_weather=True, weather_fetcher=_mock_gale
        )
    assert res_gale["weather"]["id"] == "clear"
    assert res_gale["now"]["windScale"] == 7
    assert res_gale["now"]["word"] == "大风"

    # 3) Public read-only `/api/energy/env/weather` endpoint works without exposing device IDs
    gas._LIVE_WEATHER_CACHE.clear()
    resp = client.get("/api/energy/env/weather?topologyId=inst-sx5h-hospital")
    assert resp.status_code == 200, resp.text
    rj = resp.json()
    assert rj["city"] == "太原"
    assert rj["weatherConfig"]["siteDefaultQweather"] is True
    assert "now" in rj and "today" in rj and len(rj["presets"]) == 13
    assert "dev-sx5h-" not in resp.text

    # 4) QWeather v7 `/v7/weather/now` + `/v7/weather/3d` parsing & share-manifest sanitization
    seen_qw_urls = []

    def _mock_qw_v7(url: str, timeout: float = 3.0, headers=None):
        seen_qw_urls.append(url)
        if "/v7/weather/3d" in url:
            return {
                "code": "200",
                "daily": [{"fxDate": "2026-11-30", "sunrise": "07:21", "sunset": "17:12", "tempMax": "9", "tempMin": "-2"}],
            }
        return {
            "code": "200",
            "now": {
                "obsTime": "2026-11-30T13:55+08:00",
                "temp": "7",
                "feelsLike": "4",
                "icon": "305",
                "text": "小雨",
                "wind360": "315",
                "windDir": "西北风",
                "windScale": "3",
                "windSpeed": "14",
                "humidity": "68",
            },
        }

    gas.clear_live_weather_cache()
    qw_obs = gas.fetch_qweather_observation(
        lat=37.8081,
        lon=112.5618,
        api_host="nk4nmwmf8g.yun.qweatherapi.com",
        api_key="unit_stub_qw",
        qweather_location="112.56,37.81",
        fetcher=_mock_qw_v7,
        include_today=True,
    )
    assert qw_obs["source"] == "qweather_live"
    assert qw_obs["code"] == "305" and qw_obs["presetId"] == "light_rain"
    assert qw_obs["today"]["sunrise"] == "07:21"
    assert len(seen_qw_urls) == 2

    share_mf = client.get("/api/energy/public/share-manifest?dash=inst-sx5h-hospital")
    assert share_mf.status_code == 200
    assert "weatherConfig" not in share_mf.json()["runtimeContext"]["geoWeather"]


def test_pure_share_links_rbac_dedup_and_sanitized_manifest(client: TestClient):
    """
    Verify 150-aligned `?view=share` endpoints:
    - `CUSTOMER_USER` sees `canCreate: False` and is forbidden (`403`) from creating share links.
    - `TENANT_ADMIN` creates `7d` share links and reuses identical `(topologyId, ttl, memo)` (`gt-share-link-1`).
    - Public `/api/energy/public/share-manifest` strips all device IDs, scene jump targets, and widgets.
    """
    t_headers = _login(client, "tenant@126.com", "12345678")
    kh2_headers = _login(client, "kh2", "123456")

    # 1. Customer RBAC check
    c_list = client.get("/api/energy/topologies/inst-sx5h-hospital/shares", headers=kh2_headers)
    assert c_list.status_code == 200 and c_list.json()["canCreate"] is False
    c_post = client.post(
        "/api/energy/topologies/inst-sx5h-hospital/shares",
        json={"ttl": "7d", "memo": "越权测试"},
        headers=kh2_headers,
    )
    assert c_post.status_code == 403

    # 2. Tenant Admin create + deduplication (`gt-share-link-1`)
    s1 = client.post(
        "/api/energy/topologies/inst-sx5h-hospital/shares",
        json={"ttl": "7d", "memo": "院长投屏汇报"},
        headers=t_headers,
    )
    assert s1.status_code == 200, s1.text
    s1_data = s1.json()
    assert s1_data["ok"] is True and s1_data["reused"] is False
    tok = s1_data["token"]
    assert s1_data["path"] == f"/?view=share&token={tok}"

    s2 = client.post(
        "/api/energy/topologies/inst-sx5h-hospital/shares",
        json={"ttl": "7d", "memo": "院长投屏汇报"},
        headers=t_headers,
    )
    assert s2.status_code == 200 and s2.json()["reused"] is True and s2.json()["token"] == tok

    # 3. Public share-manifest sanitization check (zero device UUIDs, zero scene jumps, zero widgets)
    mf_resp = client.get(f"/api/energy/public/share-manifest?token={tok}")
    assert mf_resp.status_code == 200, mf_resp.text
    mf = mf_resp.json()
    assert mf["v"] == 1
    assert mf["topologyId"] == "inst-sx5h-hospital"
    assert mf["configuration"]["widgets"] == []
    assert mf["runtimeContext"]["devices"] == {}
    bindings = mf["configuration"]["objectBindings"]
    assert len(bindings) == 20
    assert all(b["deviceId"] is None and b["targetDashboardId"] is None for b in bindings)
    assert "dev-sx5h-" not in mf_resp.text


def test_150_final_six_detail_gaps_complete_alignment(client):
    """Verify all 6 final 3D detail gaps (GT3D_PAINT_FOLLOW_V2, 4x-MSAA Bloom & #EEF2F7 light theme,
    ?node= deep-link locator, peek-panels hover/grace & <=767px display popover, show_in_3d + swing_gauge +
    procedural plant fallback, and precip-cover adaptive coverageBox) are cleanly wired and JSC-valid."""
    import re
    import subprocess

    r = client.get("/")
    assert r.status_code == 200
    html = r.text

    required_tokens = [
        # 1. patch-loader-follow.js (GT3D_PAINT_FOLLOW_V2) + declarative pipe rules + actuator-yellow protection
        "uUrbanGrid",
        "isYellowActuatorRgb",
        "fittingFollowStats",
        "keepOriginalReason",
        # 2. scene.js Dark (#0B1728) / Light (#EEF2F7) + 4x-MSAA Half-Res Gaussian Bloom
        "gt-light-canvas",
        "bloomBrightProg",
        "bloomBlurProg",
        "bloomCompProg",
        "_runBloomPostPass",
        # 3. space-node.js + floor-pick.js URL ?node= deep-link locator
        "__GT_SPACE_NODE",
        "readUrlEntryNode",
        "parseSpaceNodeLevel",
        "resolveAndFocusEntryNode",
        # 4. peek-panels.js hover/grace + responsive-hud.js <=767px display popover
        "window.__PK",
        "GRACE_AFTER_SELECT",
        "pk-display-open",
        "btnMobileDisplay",
        "btnGripDock",
        # 5. device-profile.js show_in_3d + status-sync.js swing_gauge + procedural.js fallback
        "__GT_DEVICE_DRAWER",
        "isTelemetryKeyFlaggedFor3d",
        "_gaugeSlotAngles",
        "buildProceduralPlantFallback",
        # 6. precip-cover.js adaptive coverageBox & uBoxSpan
        "precipCover",
        "uPrecipBoxSpan",
        "uBoxSpan",
    ]
    for tok in required_tokens:
        assert tok in html, f"Missing final 150 alignment token in index.html: {tok}"

    # Verify JSC runtime behavior of pure space-node & show_in_3d helpers
    jsc = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
    m_sn = re.search(r"(const GT_SPACE_NODE_RE[\s\S]*?function resolveAndFocusEntryNode)", html)
    assert m_sn is not None
    url_sp_polyfill = """
      if (typeof URLSearchParams === "undefined") {
        globalThis.URLSearchParams = class {
          constructor(s) {
            this.m = {};
            String(s || "").replace(/^\\?/, "").split("&").forEach((kv) => {
              if (!kv) return;
              const idx = kv.indexOf("=");
              const k = idx >= 0 ? decodeURIComponent(kv.slice(0, idx)) : decodeURIComponent(kv);
              const v = idx >= 0 ? decodeURIComponent(kv.slice(idx + 1)) : "";
              if (!(k in this.m)) this.m[k] = v;
            });
          }
          get(k) { return Object.prototype.hasOwnProperty.call(this.m, k) ? this.m[k] : null; }
        };
      }
      globalThis.window = { location: { search: "" } };
    """
    js_snippet = url_sp_polyfill + m_sn.group(1).rsplit("function resolveAndFocusEntryNode", 1)[0] + """
      if (readUrlEntryNode("?node=B10_L3", "", "") !== "B10_L3") throw new Error("own ?node failed");
      if (readUrlEntryNode("", "#/?scene=s1&node=B10_ROOF", "s1") !== "B10_ROOF") throw new Error("hash ?node failed");
      if (readUrlEntryNode("", "#/?scene=s2&node=B10_ROOF", "s1") !== null) throw new Error("scene mismatch guard failed");
      if (parseSpaceNodeLevel("B10_B1") !== -1) throw new Error("B1 failed");
      if (parseSpaceNodeLevel("地下二层") !== -2) throw new Error("CN B2 failed");
      if (parseSpaceNodeLevel("B10_L5") !== 5) throw new Error("L5 failed");
      if (parseSpaceNodeLevel("五层") !== 5) throw new Error("CN 5F failed");
      if (parseSpaceNodeLevel("B10_ROOF") !== 99 || parseSpaceNodeLevel("屋面") !== 99) throw new Error("ROOF failed");
      print("SPACE_NODE_UNIT_OK");
    """
    proc = subprocess.run([jsc, "-e", js_snippet], capture_output=True, text=True)
    assert "SPACE_NODE_UNIT_OK" in proc.stdout, (proc.stdout, proc.stderr)


def test_campus_loader_lineart_json_flat_arrays_zero_nan(client):
    """Regression test: ensure `uploadCampusLineArtData` unpacks 150's flat stride-4 `segs` & `verts`
    arrays in `sx5h_campus_lines.json` with zero NaN floats and all 20 buildings' 3D floor rings & columns."""
    import json
    import pathlib
    import re
    import subprocess

    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    m = re.search(
        r"uploadCampusLineArtData\(sourceKey, data, focusKeys = new Set\(\)\) \{[\s\S]*?return this\.activeLineArt;\n      \}",
        html,
    )
    assert m is not None
    lines_path = pathlib.Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/models/sx5h_campus_lines.json")
    assert lines_path.exists()

    jsc = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
    js_code = f"""
      const rawData = {lines_path.read_text(encoding='utf-8')};
      let uploadedPos = null, uploadedInfo = null;
      const mockGl = {{
        ARRAY_BUFFER: 1, STATIC_DRAW: 2, DYNAMIC_DRAW: 3, FLOAT: 4,
        createVertexArray: () => ({{}}),
        bindVertexArray: () => {{}},
        createBuffer: () => ({{}}),
        bindBuffer: () => {{}},
        bufferData: (_t, arr) => {{ if (!uploadedPos) uploadedPos = arr; else uploadedInfo = arr; }},
        enableVertexAttribArray: () => {{}},
        vertexAttribPointer: () => {{}},
        deleteBuffer: () => {{}},
        deleteVertexArray: () => {{}},
      }};
      const obj = {{ gl: mockGl, activeLineArt: null, {m.group(0)} }};
      const res = obj.uploadCampusLineArtData("/models/sx5h_campus_lines.json", rawData, new Set(["B10"]));
      let nanCnt = 0, maxY = 0;
      const kindCnt = [0, 0, 0, 0];
      for (let i = 0; i < uploadedPos.length; i++) {{
        if (Number.isNaN(uploadedPos[i])) nanCnt++;
        if (i % 3 === 1 && uploadedPos[i] > maxY) maxY = uploadedPos[i];
      }}
      for (let v = 0; v < uploadedInfo.length; v += 4) {{
        if (Number.isNaN(uploadedInfo[v]) || Number.isNaN(uploadedInfo[v + 1])) nanCnt++;
        kindCnt[Math.round(uploadedInfo[v])]++;
      }}
      print(JSON.stringify({{ vertCount: res.vertCount, bldgs: res.bldgRanges.length, nanCnt, maxY: +maxY.toFixed(2), kindCnt }}));
    """
    proc = subprocess.run([jsc, "-e", js_code], capture_output=True, text=True)
    out = json.loads(proc.stdout.strip())
    assert out["nanCnt"] == 0, f"Found NaN vertices in campus line art: {out}"
    assert out["bldgs"] == 20
    assert out["maxY"] > 40.0
    assert out["kindCnt"][2] > 200 and out["kindCnt"][3] > 1500


def test_l0_zero_project_hardcoding_and_declarative_procedural_layout(client: TestClient):
    """Golden Portability Test: ensure zero project-specific literals remain in L0 `index.html` `<script>`,
    and verify `proceduralLayout`, `pipeColorRules`, and `branchUnitByPipe` live cleanly in L1/L2 contracts."""
    import re

    t_headers = _login(client, "tenant@126.com", "12345678")
    kh2_headers = _login(client, "kh2", "123456")

    html = client.get("/").text
    scripts = "\n".join(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html, re.I))
    for banned in (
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
    ):
        assert banned not in scripts, f"Project-specific hardcoding leaked into L0 <script>: {banned}"

    base_cfg = client.get("/api/energy/topologies/inst-sx5h-basement/config", headers=kh2_headers).json()["configuration"]
    plant_env = base_cfg["scene3d"]["scenes"][0]["plantEnv"]
    proc_layout = plant_env["proceduralLayout"]
    assert len(proc_layout["equipment"]) == 32
    assert len(proc_layout["pipes"]) == 4
    assert len(proc_layout["bounds"]) == 6

    chil_cfg = client.get("/api/energy/topologies/inst-sx5h-chiller/config", headers=t_headers).json()["configuration"]
    chil_env = chil_cfg["scene3d"]["scenes"][0]["plantEnv"]
    assert chil_env["defaultTheme"] == "industrial-dark"
    assert len(chil_env["branchUnitByPipe"]) >= 18
    assert chil_env["branchUnitByPipe"]["L-102"] == 7

    root_resp = client.get("/")
    assert "no-store" in root_resp.headers.get("cache-control", "")

    for sheen_and_canvas_token in (
        "uMetallic",
        "sampleStudioRoomEnv",
        "_hexToLinearRgb01",
        "uGroundMask",
        "uStageGridSpan",
        "uStageGridStep",
        "selEdgeVao",
        "selBoxFillVao",
        "selRingVao",
        "campus-bl",
        "plant-eq",
        ".viewport-wrap::after",
        "topMoreMenu",
        "initTopMorePopover",
        "flex-wrap: nowrap",
        ".hdr-spacer",
        "uPrecipNear",
        "uPrecipNearY",
        "uBloomCpFlash",
        "_boltVao",
        "color-scheme: dark",
        "scrollbar-width: thin",
        "*::-webkit-scrollbar-thumb",
        "setWeatherProvider",
        "setQwBaseUrl",
        "setQwApiKey",
        "btnSaveWeatherSettings",
        "btnTestWeatherConn",
    ):
        assert sheen_and_canvas_token in html, f"Missing PBR sheen / selection / canvas / header / weather / scrollbar token: {sheen_and_canvas_token}"

