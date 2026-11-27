from __future__ import annotations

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


def test_zero_hardcoding_static_audit():
    """
    Verify that UI renderers, AI prompts, and React widgets contain ZERO hardcoded concrete device IDs
    and ZERO hardcoded region option strings.
    """
    api_root = Path(__file__).resolve().parent.parent
    ngx_src = Path("/Volumes/Data/workspace/3d-ngx/apps/web/src")

    targets = [
        api_root / "app" / "static" / "index.html",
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
        "dev-meter-001",
        "dev-inv-001",
        "dev-bms-001",
    ]

    for fpath in targets:
        assert fpath.exists(), f"Missing expected architecture file: {fpath}"
        content = fpath.read_text(encoding="utf-8")
        for did in forbidden_device_ids:
            assert did not in content, f"Hardcoded device ID '{did}' found in {fpath}"

    index_html = (api_root / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert "门诊与办公区" not in index_html
    assert 'sandbox="allow-scripts"' in index_html
    assert "allow-same-origin" not in index_html


def test_dynamic_topology_auto_bind_and_multi_customer_adaptation(client: TestClient):
    # 1. Dynamic scene catalog & dynamic customer site/region tree
    scenes = client.get("/api/tenant/scene-catalog").json()
    assert len(scenes) >= 4
    assert any(s["modelType"] == "glb" for s in scenes)

    custs = client.get("/api/tenant/customers").json()
    c2 = next(c for c in custs if c["id"] == "customer-002")
    assert len(c2["sites"]) >= 1
    site2 = c2["sites"][0]
    assert site2["deviceCount"] == 6
    region_labels = {r["regionLabel"] for r in site2["regions"]}
    assert {"全区总览", "科技园集中冷热源机房", "科技园中心高压变电所", "研发A座水泵与风柜区"}.issubset(region_labels)

    # 2. Instantiate baseline HVAC+PQ template for customer-002 full site (3 chillers = 700kW, tariff peak=1.24)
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
    # Ensure ZERO customer-001 devices leaked into customer-002's dashboard
    assert all(not did.endswith("-001") for did in ctx2["devices"].keys())

    # Check capability-driven metadata
    assert "mode_switch" in ctx2["devices"]["dev-chiller-201"]["capabilities"]
    assert "mode_switch" not in ctx2["devices"]["dev-meter-002"]["capabilities"]

    # 3. Instantiate pure Substation template scoped ONLY to `asset-sub-002` (1 meter, 0 chillers)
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


def test_dual_track_ai_and_reverse_template_promotion_flywheel(client: TestClient):
    # Create an instance for customer-002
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

    # Track 1 (L1 Declarative Patch): delete base breakdown bar card & add three-phase card
    l1_res = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/build",
        json={"prompt": "删除分项用电动态分布卡片，并在左侧新增一个三相电压与电流对称监测卡片", "track": "auto"},
    ).json()
    assert l1_res["track"] == "l1_patch"
    assert l1_res["valid"] is True
    preview_types = [w["type"] for w in l1_res["preview_config"]["widgets"]]
    assert "energy-breakdown-bars" not in preview_types
    assert "three-phase-balance-card" in preview_types

    applied_l1 = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/patch/apply",
        json={"patch": l1_res["patch"], "summary": l1_res["summary"], "confirmed": True},
    )
    assert applied_l1.status_code == 200

    # Track 2 (L2 Sandboxed Semantic Micro-Widget): generate efficiency widget -> zero hardcoded device IDs!
    l2_res = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/build",
        json={"prompt": "写一个冷热源群控能效诊断微件，对比场站基准 COP 算节电功率", "track": "auto"},
    ).json()
    assert l2_res["track"] == "l2_widget"
    assert l2_res["valid"] is True
    assert 'ctx.roleAvg("heat_pump_units"' in l2_res["source_code"]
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

    # Publish L2 widget to Tenant Reusable Widget Library & install onto dash-inst-001
    pub_lib = client.post(
        "/api/ai-studio/widget-library/publish",
        json={"dashboard_id": dash_id, "file_path": l2_res["file_path"]},
    ).json()
    assert pub_lib["plugin_id"] == "HvacEfficiencyCard"

    inst_lib = client.post(
        "/api/ai-studio/dashboards/dash-inst-001/widget-library/install",
        json={"plugin_id": "HvacEfficiencyCard"},
    )
    assert inst_lib.status_code == 200

    # Promote customized customer-002 instance into a brand-new Readonly Baseline Template!
    promoted = client.post(
        f"/api/ai-studio/dashboards/{dash_id}/promote-template",
        json={"title": "多主机冷热站精选标准模板 v2", "description": "含三相监测与群控节能沙箱微件"},
    ).json()
    new_tpl_id = promoted["template_id"]
    assert promoted["readonly"] is True
    assert promoted["copied_l2_plugin_count"] == 1

    tpl_detail = client.get(f"/api/dashboard/{new_tpl_id}").json()
    assert tpl_detail["kind"] == "template"
    assert tpl_detail["readonly"] is True
    # Verify all concrete customer/device bindings were stripped cleanly!
    assert tpl_detail["configuration"]["dataSources"]["realBindings"] == []
    assert tpl_detail["configuration"]["dataSources"]["roleBindings"] == {}
    assert "dev-chiller-201" not in str(tpl_detail["configuration"])

    # Derive a brand-new instance for customer-001 from the promoted template -> auto-binds to customer-001's 2 chillers AND inherits the L2 widget!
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
