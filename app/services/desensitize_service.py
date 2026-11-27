from __future__ import annotations

import copy
import json
import random
import uuid
from typing import Any, Dict

from fastapi import HTTPException

from app.db import extract_typed_value, get_conn, now_ms
from app.models.dashboard import (
    DashboardConfig,
    DesensitizePublishRequest,
    DesensitizePublishResponse,
)


def _perturb_numeric(key: str, value: Any, ratio: float) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    factor = 1.0 + random.uniform(-ratio, ratio)
    perturbed = float(value) * factor
    if "power_factor" in key:
        perturbed = max(0.85, min(0.99, perturbed))
        return round(perturbed, 3)
    if "soc" in key:
        perturbed = max(10.0, min(98.0, perturbed))
        return round(perturbed, 2)
    if "power" in key or "irradiance" in key or "energy" in key:
        if float(value) >= 0:
            perturbed = max(0.0, perturbed)
        return round(perturbed, 2)
    return round(perturbed, 2)


def _replace_sensitive_strings(obj: Any, replacements: Dict[str, str]) -> Any:
    if isinstance(obj, str):
        out = obj
        for src, dst in replacements.items():
            if src and src in out:
                out = out.replace(src, dst)
        return out
    if isinstance(obj, list):
        return [_replace_sensitive_strings(item, replacements) for item in obj]
    if isinstance(obj, dict):
        return {k: _replace_sensitive_strings(v, replacements) for k, v in obj.items()}
    return obj


def publish_desensitized_mirror(
    dashboard_id: str,
    req: DesensitizePublishRequest,
    tenant_id: str,
) -> DesensitizePublishResponse:
    """
    Desensitized Release Pipeline (Section 6.2 & 7.4):
    1. Load mature customer dashboard instance
    2. Capture latest real telemetry for all bound entities
    3. Mask customer/site/asset/device names & perturb numeric telemetry
    4. Persist desensitized release_mirror snapshot & readonly mirror template
    """
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")

        source_cfg = json.loads(row["configuration"])

        # Build sensitive name replacement map from tenant/customer/assets/devices
        replacements: Dict[str, str] = {}
        entity_map: Dict[str, str] = {}

        if row["customer_id"]:
            cust = conn.execute("SELECT title FROM customer WHERE id = ?", (row["customer_id"],)).fetchone()
            if cust:
                replacements[cust["title"]] = f"{req.site_alias_prefix}示范客户"

        assets = conn.execute("SELECT id, name FROM asset WHERE tenant_id = ?", (tenant_id,)).fetchall()
        for idx, a in enumerate(assets, start=1):
            masked = f"{req.site_alias_prefix}-资产{idx:02d}"
            replacements[a["name"]] = masked
            entity_map[a["id"]] = masked

        devices = conn.execute("SELECT id, name FROM device WHERE tenant_id = ?", (tenant_id,)).fetchall()
        for idx, d in enumerate(devices, start=1):
            masked = f"标准能源设备-{idx:02d}"
            replacements[d["name"]] = masked
            entity_map[d["id"]] = masked

        # Capture latest telemetry & perturb
        bound_ids = {
            b["entityId"]
            for b in source_cfg.get("dataSources", {}).get("realBindings", [])
            if b.get("entityId")
        }
        snapshot_entities: Dict[str, Any] = {}
        for eid in sorted(bound_ids):
            ts_rows = conn.execute(
                "SELECT key, ts, bool_v, str_v, long_v, dbl_v, json_v FROM ts_kv_latest WHERE entity_id = ?",
                (eid,),
            ).fetchall()
            latest_map: Dict[str, Any] = {}
            for r in ts_rows:
                raw_val = extract_typed_value(r)
                perturbed = _perturb_numeric(r["key"], raw_val, req.perturbation_ratio)
                latest_map[r["key"]] = [{"ts": ts, "value": perturbed}]
            snapshot_entities[eid] = {
                "name": entity_map.get(eid, f"脱敏设备-{eid}"),
                "latest": latest_map,
            }

        mirror_id = f"dash-mirror-{uuid.uuid4().hex[:8]}"
        mirror_title = req.mirror_title or f"{req.site_alias_prefix}镜像模板（脱敏）"

        mirror_cfg = copy.deepcopy(source_cfg)
        mirror_cfg = _replace_sensitive_strings(mirror_cfg, replacements)
        mirror_cfg["meta"]["id"] = mirror_id
        mirror_cfg["meta"]["name"] = mirror_title
        mirror_cfg["meta"]["kind"] = "mirror"
        mirror_cfg["meta"]["readonly"] = True
        mirror_cfg["meta"]["revision"] = 1
        mirror_cfg["meta"]["sourceTemplateId"] = dashboard_id
        mirror_cfg["runtime"]["dataMode"] = "demo"

        validated = DashboardConfig.model_validate(mirror_cfg)
        final_cfg = validated.model_dump()

        snap_id = f"snap-mirror-{uuid.uuid4().hex[:10]}"
        snap_payload = {
            "capturedAt": ts,
            "mode": "demo",
            "desensitized": True,
            "perturbationRatio": req.perturbation_ratio,
            "entities": snapshot_entities,
        }

        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, NULL, ?, 'mirror', 1, ?, 1, ?, ?)
            """,
            (mirror_id, tenant_id, mirror_title, dashboard_id, json.dumps(final_cfg, ensure_ascii=False), ts),
        )
        conn.execute(
            """
            INSERT INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
            VALUES (?, ?, ?, 'release_mirror', ?, 1, ?)
            """,
            (snap_id, mirror_id, tenant_id, json.dumps(snap_payload, ensure_ascii=False), ts),
        )

    return DesensitizePublishResponse(
        source_dashboard_id=dashboard_id,
        mirror_dashboard_id=mirror_id,
        mirror_title=mirror_title,
        snapshot_id=snap_id,
        desensitized_entity_map=entity_map,
        readonly=True,
        kind="mirror",
    )
