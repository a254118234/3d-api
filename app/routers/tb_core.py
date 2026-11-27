from __future__ import annotations

import copy
import json
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query

from app.db import extract_typed_value, get_conn, now_ms, split_typed_value
from app.models.dashboard import DashboardConfig, JsonPatchOp
from app.models.tb_models import (
    AssetOut,
    AssetTreeNode,
    AttributeKVOut,
    AttributeScope,
    AuthContext,
    CloneDashboardRequest,
    CustomerOut,
    DashboardDetailOut,
    DashboardKind,
    DashboardSummaryOut,
    DeviceOut,
    EntityType,
    RelationOut,
    SnapshotOut,
    TenantOut,
    UserRole,
)
from app.services.patch_service import apply_patch
from app.services.simulator_service import energy_simulator
from app.services.topology_service import (
    auto_bind_instance_to_topology,
    build_dashboard_runtime_context,
    display_name_of,
    get_customer_sites_with_regions,
    get_scene_catalog,
)

router = APIRouter(prefix="/api", tags=["IoT Core"])


def get_auth_context(
    x_tb_role: str = Header(default="TENANT_ADMIN", alias="X-TB-Role"),
    x_tb_tenant_id: str = Header(default="tenant-001", alias="X-TB-Tenant-Id"),
    x_tb_customer_id: Optional[str] = Header(default=None, alias="X-TB-Customer-Id"),
    x_tb_actor: str = Header(default="tenant-admin@tianjiao.local", alias="X-TB-Actor"),
) -> AuthContext:
    try:
        role = UserRole(x_tb_role.upper())
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid X-TB-Role '{x_tb_role}'")
    if role == UserRole.CUSTOMER_USER and not x_tb_customer_id:
        raise HTTPException(status_code=400, detail="CUSTOMER_USER role requires X-TB-Customer-Id header")
    return AuthContext(
        role=role,
        tenant_id=x_tb_tenant_id,
        customer_id=x_tb_customer_id,
        actor=x_tb_actor,
    )


def require_tenant_admin(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
    """Enforce role boundary: only TENANT_ADMIN can design/modify dashboards; CUSTOMER_USER is view-only."""
    if auth.role != UserRole.TENANT_ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Forbidden: CUSTOMER_USER is view-only and cannot design, clone, or modify dashboards.",
        )
    return auth


def _assert_customer_access(auth: AuthContext, entity_customer_id: Optional[str], allow_unassigned: bool = False) -> None:
    if auth.role == UserRole.CUSTOMER_USER:
        if entity_customer_id is None and allow_unassigned:
            return
        if entity_customer_id != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden: entity does not belong to current customer")


@router.get("/auth/context", response_model=AuthContext)
def read_auth_context(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
    return auth


DEMO_ACCOUNTS: Dict[str, Dict[str, Any]] = {
    "zh": {
        "password": "123456",
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "zh@tianjiao.local",
        "display_name": "空调与用电租户管理员 (zh)",
    },
    "kh": {
        "password": "123456",
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-001",
        "actor": "kh@client.local",
        "display_name": "智慧医院后勤客户 (kh)",
    },
    "kh2": {
        "password": "123456",
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-002",
        "actor": "kh2@client.local",
        "display_name": "科技园物业客户 (kh2)",
    },
    "tenant": {
        "password": "123456",
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "tenant-admin@tianjiao.local",
        "display_name": "智慧能源运营租户管理员",
    },
    "admin": {
        "password": "admin",
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "tenant-admin@tianjiao.local",
        "display_name": "智慧能源运营租户管理员",
    },
    "customer1": {
        "password": "123456",
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-001",
        "actor": "customer-001@client.local",
        "display_name": "智慧医院后勤客户",
    },
    "customer2": {
        "password": "123456",
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-002",
        "actor": "customer-002@client.local",
        "display_name": "科技园物业客户",
    },
}


@router.post("/auth/login")
def login(payload: Dict[str, str] = Body(...)) -> Dict[str, Any]:
    """Authenticate Tenant Admin or Customer User and resolve the customer's assigned default dashboard."""
    username = (payload.get("username") or "").strip().lower()
    password = payload.get("password") or ""
    acct = DEMO_ACCOUNTS.get(username)
    if not acct or acct["password"] != password:
        raise HTTPException(status_code=401, detail="用户名或密码错误（演示账号：tenant / customer1 / customer2，密码均为 123456）")

    default_dashboard_id: Optional[str] = None
    with get_conn() as conn:
        if acct["role"] == UserRole.CUSTOMER_USER and acct["customer_id"]:
            c_row = conn.execute(
                "SELECT additional_info FROM customer WHERE id = ?",
                (acct["customer_id"],),
            ).fetchone()
            if c_row:
                info = json.loads(c_row["additional_info"] or "{}")
                default_dashboard_id = info.get("defaultDashboardId")
            # Fallback to first assigned instance if configured default is missing
            if default_dashboard_id:
                exists = conn.execute(
                    "SELECT id FROM dashboard WHERE id = ? AND customer_id = ? AND kind = 'instance'",
                    (default_dashboard_id, acct["customer_id"]),
                ).fetchone()
                if not exists:
                    default_dashboard_id = None
            if not default_dashboard_id:
                first_inst = conn.execute(
                    "SELECT id FROM dashboard WHERE customer_id = ? AND kind = 'instance' ORDER BY updated_time DESC LIMIT 1",
                    (acct["customer_id"],),
                ).fetchone()
                default_dashboard_id = first_inst["id"] if first_inst else None
        else:
            # Tenant admin lands on latest editable dashboard
            first_dash = conn.execute(
                "SELECT id FROM dashboard WHERE tenant_id = ? ORDER BY updated_time DESC LIMIT 1",
                (acct["tenant_id"],),
            ).fetchone()
            default_dashboard_id = first_dash["id"] if first_dash else None

    return {
        "username": username,
        "role": acct["role"].value,
        "tenant_id": acct["tenant_id"],
        "customer_id": acct["customer_id"],
        "actor": acct["actor"],
        "display_name": acct["display_name"],
        "default_dashboard_id": default_dashboard_id,
    }


@router.put("/customer/{customer_id}/default-dashboard")
def set_customer_default_dashboard(
    customer_id: str,
    payload: Dict[str, str] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """Tenant Admin sets the default landing dashboard for a specific customer."""
    dashboard_id = (payload.get("dashboard_id") or "").strip()
    if not dashboard_id:
        raise HTTPException(status_code=400, detail="dashboard_id is required")

    with get_conn() as conn:
        cust = conn.execute(
            "SELECT * FROM customer WHERE id = ? AND tenant_id = ?",
            (customer_id, auth.tenant_id),
        ).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")

        dash = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, auth.tenant_id),
        ).fetchone()
        if not dash:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        if dash["kind"] != "instance" or dash["customer_id"] != customer_id:
            raise HTTPException(
                status_code=400,
                detail="Only an instance dashboard assigned to this customer can be set as their default display dashboard.",
            )

        info = json.loads(cust["additional_info"] or "{}")
        info["defaultDashboardId"] = dashboard_id
        conn.execute(
            "UPDATE customer SET additional_info = ? WHERE id = ?",
            (json.dumps(info, ensure_ascii=False), customer_id),
        )

    return {
        "customer_id": customer_id,
        "default_dashboard_id": dashboard_id,
        "dashboard_title": dash["title"],
    }


@router.get("/customer/{customer_id}/default-dashboard")
def get_customer_default_dashboard(
    customer_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    if auth.role == UserRole.CUSTOMER_USER and auth.customer_id != customer_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    with get_conn() as conn:
        cust = conn.execute(
            "SELECT additional_info FROM customer WHERE id = ? AND tenant_id = ?",
            (customer_id, auth.tenant_id),
        ).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")
        info = json.loads(cust["additional_info"] or "{}")
    return {
        "customer_id": customer_id,
        "default_dashboard_id": info.get("defaultDashboardId"),
    }


@router.get("/tenants", response_model=List[TenantOut])
def list_tenants(auth: AuthContext = Depends(get_auth_context)) -> List[TenantOut]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM tenant WHERE id = ?", (auth.tenant_id,)).fetchall()
    return [
        TenantOut(
            id=r["id"],
            title=r["title"],
            created_time=r["created_time"],
            additional_info=json.loads(r["additional_info"] or "{}"),
        )
        for r in rows
    ]


@router.get("/customers", response_model=List[CustomerOut])
def list_customers(auth: AuthContext = Depends(get_auth_context)) -> List[CustomerOut]:
    with get_conn() as conn:
        if auth.role == UserRole.CUSTOMER_USER:
            rows = conn.execute(
                "SELECT * FROM customer WHERE tenant_id = ? AND id = ?",
                (auth.tenant_id, auth.customer_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM customer WHERE tenant_id = ? ORDER BY id",
                (auth.tenant_id,),
            ).fetchall()
    return [
        CustomerOut(
            id=r["id"],
            tenant_id=r["tenant_id"],
            title=r["title"],
            additional_info=json.loads(r["additional_info"] or "{}"),
        )
        for r in rows
    ]


@router.get("/assets")
def list_assets(
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=50, ge=1, le=200),
    type: Optional[str] = Query(default=None),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    clauses = ["tenant_id = ?"]
    params: List[Any] = [auth.tenant_id]
    if auth.role == UserRole.CUSTOMER_USER:
        clauses.append("customer_id = ?")
        params.append(auth.customer_id)
    if type:
        clauses.append("type = ?")
        params.append(type)
    if textSearch:
        clauses.append("(name LIKE ? OR label LIKE ?)")
        like = f"%{textSearch}%"
        params.extend([like, like])

    where = " AND ".join(clauses)
    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS cnt FROM asset WHERE {where}", params).fetchone()["cnt"]
        rows = conn.execute(
            f"SELECT * FROM asset WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
            [*params, pageSize, page * pageSize],
        ).fetchall()

    data = [AssetOut(**dict(r)).model_dump() for r in rows]
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": data,
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
    }


@router.get("/asset/{asset_id}", response_model=AssetOut)
def get_asset(asset_id: str, auth: AuthContext = Depends(get_auth_context)) -> AssetOut:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM asset WHERE id = ? AND tenant_id = ?",
            (asset_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found")
    _assert_customer_access(auth, row["customer_id"])
    return AssetOut(**dict(row))


@router.get("/devices")
def list_devices(
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=50, ge=1, le=200),
    type: Optional[str] = Query(default=None),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    clauses = ["tenant_id = ?"]
    params: List[Any] = [auth.tenant_id]
    if auth.role == UserRole.CUSTOMER_USER:
        clauses.append("customer_id = ?")
        params.append(auth.customer_id)
    if type:
        clauses.append("type = ?")
        params.append(type)
    if textSearch:
        clauses.append("(name LIKE ? OR label LIKE ?)")
        like = f"%{textSearch}%"
        params.extend([like, like])

    where = " AND ".join(clauses)
    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS cnt FROM device WHERE {where}", params).fetchone()["cnt"]
        rows = conn.execute(
            f"SELECT * FROM device WHERE {where} ORDER BY id LIMIT ? OFFSET ?",
            [*params, pageSize, page * pageSize],
        ).fetchall()

    data = [DeviceOut(**dict(r)).model_dump() for r in rows]
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": data,
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
    }


@router.get("/device/{device_id}", response_model=DeviceOut)
def get_device(device_id: str, auth: AuthContext = Depends(get_auth_context)) -> DeviceOut:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM device WHERE id = ? AND tenant_id = ?",
            (device_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")
    _assert_customer_access(auth, row["customer_id"])
    return DeviceOut(**dict(row))


@router.get("/relations", response_model=List[RelationOut])
def list_relations(
    fromId: Optional[str] = Query(default=None),
    fromType: Optional[EntityType] = Query(default=None),
    toId: Optional[str] = Query(default=None),
    toType: Optional[EntityType] = Query(default=None),
    relationType: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> List[RelationOut]:
    clauses: List[str] = ["1=1"]
    params: List[Any] = []
    if fromId:
        clauses.append("from_id = ?")
        params.append(fromId)
    if fromType:
        clauses.append("from_type = ?")
        params.append(fromType.value)
    if toId:
        clauses.append("to_id = ?")
        params.append(toId)
    if toType:
        clauses.append("to_type = ?")
        params.append(toType.value)
    if relationType:
        clauses.append("relation_type = ?")
        params.append(relationType)

    with get_conn() as conn:
        rows = conn.execute(f"SELECT * FROM relation WHERE {' AND '.join(clauses)}", params).fetchall()
    return [
        RelationOut(
            from_id=r["from_id"],
            from_type=EntityType(r["from_type"]),
            to_id=r["to_id"],
            to_type=EntityType(r["to_type"]),
            relation_type_group=r["relation_type_group"],
            relation_type=r["relation_type"],
            additional_info=json.loads(r["additional_info"] or "{}"),
        )
        for r in rows
    ]


@router.get("/assets/tree", response_model=List[AssetTreeNode])
def get_asset_tree(
    rootAssetId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> List[AssetTreeNode]:
    """Recursively assemble the IoT asset & device hierarchy with 3DGS attributes."""
    with get_conn() as conn:
        if auth.role == UserRole.CUSTOMER_USER:
            assets = conn.execute(
                "SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ?",
                (auth.tenant_id, auth.customer_id),
            ).fetchall()
            devices = conn.execute(
                "SELECT * FROM device WHERE tenant_id = ? AND customer_id = ?",
                (auth.tenant_id, auth.customer_id),
            ).fetchall()
        else:
            assets = conn.execute("SELECT * FROM asset WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()
            devices = conn.execute("SELECT * FROM device WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()
        relations = conn.execute(
            "SELECT * FROM relation WHERE relation_type = 'Contains'"
        ).fetchall()
        attr_rows = conn.execute("SELECT * FROM attribute_kv").fetchall()

    attrs_by_entity: Dict[tuple[str, str], Dict[str, Any]] = {}
    for ar in attr_rows:
        attrs_by_entity.setdefault((ar["entity_type"], ar["entity_id"]), {})[
            ar["attribute_key"]
        ] = extract_typed_value(ar)

    asset_map = {r["id"]: dict(r) for r in assets}
    device_map = {r["id"]: dict(r) for r in devices}
    children_map: Dict[str, List[tuple[str, str]]] = {}
    child_asset_ids = set()

    for rel in relations:
        if rel["from_type"] == "ASSET" and rel["from_id"] in asset_map:
            if rel["to_type"] == "ASSET" and rel["to_id"] in asset_map:
                children_map.setdefault(rel["from_id"], []).append(("ASSET", rel["to_id"]))
                child_asset_ids.add(rel["to_id"])
            elif rel["to_type"] == "DEVICE" and rel["to_id"] in device_map:
                children_map.setdefault(rel["from_id"], []).append(("DEVICE", rel["to_id"]))

    def build_node(etype: str, eid: str, visited: set) -> AssetTreeNode:
        visited.add((etype, eid))
        if etype == "ASSET":
            item = asset_map[eid]
            node_children: List[AssetTreeNode] = []
            for ctype, cid in children_map.get(eid, []):
                if (ctype, cid) not in visited:
                    node_children.append(build_node(ctype, cid, visited))
            return AssetTreeNode(
                id=eid,
                entity_type=EntityType.ASSET,
                name=item["name"],
                type=item["type"],
                label=item["label"],
                customer_id=item["customer_id"],
                attributes=attrs_by_entity.get(("ASSET", eid), {}),
                children=node_children,
            )
        item = device_map[eid]
        return AssetTreeNode(
            id=eid,
            entity_type=EntityType.DEVICE,
            name=item["name"],
            type=item["type"],
            label=item["label"],
            customer_id=item["customer_id"],
            attributes=attrs_by_entity.get(("DEVICE", eid), {}),
            children=[],
        )

    if rootAssetId:
        if rootAssetId not in asset_map:
            raise HTTPException(status_code=404, detail=f"Root asset '{rootAssetId}' not found")
        return [build_node("ASSET", rootAssetId, set())]

    roots = [aid for aid in sorted(asset_map.keys()) if aid not in child_asset_ids]
    return [build_node("ASSET", aid, set()) for aid in roots]


# --- Attributes & Telemetry (IoT Native REST Style) ---


@router.get(
    "/plugins/telemetry/{entity_type}/{entity_id}/values/attributes/{scope}",
    response_model=List[AttributeKVOut],
)
def get_attributes(
    entity_type: EntityType,
    entity_id: str,
    scope: AttributeScope,
    keys: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> List[AttributeKVOut]:
    key_filter = [k.strip() for k in keys.split(",") if k.strip()] if keys else None
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM attribute_kv
            WHERE entity_type = ? AND entity_id = ? AND attribute_type = ?
            ORDER BY attribute_key
            """,
            (entity_type.value, entity_id, scope.value),
        ).fetchall()
    result: List[AttributeKVOut] = []
    for r in rows:
        if key_filter and r["attribute_key"] not in key_filter:
            continue
        result.append(
            AttributeKVOut(
                key=r["attribute_key"],
                value=extract_typed_value(r),
                lastUpdateTs=r["last_update_ts"],
            )
        )
    return result


@router.post("/plugins/telemetry/{entity_type}/{entity_id}/attributes/{scope}")
def save_attributes(
    entity_type: EntityType,
    entity_id: str,
    scope: AttributeScope,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        for key, val in payload.items():
            typed = split_typed_value(val)
            conn.execute(
                """
                INSERT OR REPLACE INTO attribute_kv
                (entity_type, entity_id, attribute_type, attribute_key, str_v, long_v, dbl_v, bool_v, json_v, last_update_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entity_type.value,
                    entity_id,
                    scope.value,
                    key,
                    typed["str_v"],
                    typed["long_v"],
                    typed["dbl_v"],
                    typed["bool_v"],
                    typed["json_v"],
                    ts,
                ),
            )
    return {"status": "ok", "entityType": entity_type.value, "entityId": entity_id, "updatedKeys": list(payload.keys()), "ts": ts}


@router.get("/plugins/telemetry/{entity_type}/{entity_id}/values/timeseries")
def get_latest_timeseries(
    entity_type: EntityType,
    entity_id: str,
    keys: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, List[Dict[str, Any]]]:
    key_filter = [k.strip() for k in keys.split(",") if k.strip()] if keys else None
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM ts_kv_latest WHERE entity_id = ? ORDER BY key",
            (entity_id,),
        ).fetchall()
    out: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        if key_filter and r["key"] not in key_filter:
            continue
        out[r["key"]] = [{"ts": r["ts"], "value": extract_typed_value(r)}]
    return out


@router.get("/plugins/telemetry/{entity_type}/{entity_id}/values/timeseries/history")
def get_history_timeseries(
    entity_type: EntityType,
    entity_id: str,
    keys: str = Query(..., description="Comma-separated telemetry keys"),
    startTs: int = Query(...),
    endTs: int = Query(...),
    interval: int = Query(default=0, ge=0),
    agg: str = Query(default="NONE"),
    limit: int = Query(default=500, ge=1, le=5000),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, List[Dict[str, Any]]]:
    key_list = [k.strip() for k in keys.split(",") if k.strip()]
    if not key_list:
        raise HTTPException(status_code=400, detail="keys parameter must not be empty")

    placeholders = ",".join("?" for _ in key_list)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT * FROM ts_kv
            WHERE entity_id = ? AND key IN ({placeholders}) AND ts BETWEEN ? AND ?
            ORDER BY ts ASC
            LIMIT ?
            """,
            [entity_id, *key_list, startTs, endTs, limit * len(key_list)],
        ).fetchall()

    grouped: Dict[str, List[Dict[str, Any]]] = {k: [] for k in key_list}
    for r in rows:
        grouped[r["key"]].append({"ts": r["ts"], "value": extract_typed_value(r)})

    agg_upper = agg.upper()
    if interval > 0 and agg_upper in ("AVG", "MIN", "MAX", "SUM"):
        aggregated: Dict[str, List[Dict[str, Any]]] = {}
        for k, points in grouped.items():
            buckets: Dict[int, List[float]] = {}
            for p in points:
                if isinstance(p["value"], (int, float)) and not isinstance(p["value"], bool):
                    b_ts = startTs + ((p["ts"] - startTs) // interval) * interval
                    buckets.setdefault(b_ts, []).append(float(p["value"]))
            agg_pts: List[Dict[str, Any]] = []
            for b_ts in sorted(buckets.keys()):
                vals = buckets[b_ts]
                if agg_upper == "AVG":
                    val = round(sum(vals) / len(vals), 3)
                elif agg_upper == "MIN":
                    val = min(vals)
                elif agg_upper == "MAX":
                    val = max(vals)
                else:
                    val = round(sum(vals), 3)
                agg_pts.append({"ts": b_ts, "value": val})
            aggregated[k] = agg_pts
        return aggregated

    return grouped


# --- Dashboards, Template Instantiation & Dual-Mode Snapshots ---


@router.get("/dashboards", response_model=List[DashboardSummaryOut])
def list_dashboards(
    kind: Optional[DashboardKind] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> List[DashboardSummaryOut]:
    clauses = ["tenant_id = ?"]
    params: List[Any] = [auth.tenant_id]
    if kind:
        clauses.append("kind = ?")
        params.append(kind.value)
    if auth.role == UserRole.CUSTOMER_USER:
        # Customer only views their own assigned dashboard instances (never design templates/mirrors)
        clauses.append("customer_id = ? AND kind = 'instance'")
        params.append(auth.customer_id)

    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM dashboard WHERE {' AND '.join(clauses)} ORDER BY updated_time DESC",
            params,
        ).fetchall()

    return [
        DashboardSummaryOut(
            id=r["id"],
            tenant_id=r["tenant_id"],
            customer_id=r["customer_id"],
            title=r["title"],
            kind=DashboardKind(r["kind"]),
            readonly=bool(r["readonly"]),
            source_template_id=r["source_template_id"],
            revision=r["revision"],
            updated_time=r["updated_time"],
        )
        for r in rows
    ]


@router.get("/dashboard/{dashboard_id}", response_model=DashboardDetailOut)
def get_dashboard(
    dashboard_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> DashboardDetailOut:
    with get_conn() as conn:
        r = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, auth.tenant_id),
        ).fetchone()
    if not r:
        raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
    _assert_customer_access(auth, r["customer_id"], allow_unassigned=False)
    return DashboardDetailOut(
        id=r["id"],
        tenant_id=r["tenant_id"],
        customer_id=r["customer_id"],
        title=r["title"],
        kind=DashboardKind(r["kind"]),
        readonly=bool(r["readonly"]),
        source_template_id=r["source_template_id"],
        revision=r["revision"],
        updated_time=r["updated_time"],
        configuration=json.loads(r["configuration"]),
    )


@router.post("/dashboard/{template_id}/clone", response_model=DashboardDetailOut)
def clone_dashboard_instance(
    template_id: str,
    req: CloneDashboardRequest,
    auth: AuthContext = Depends(require_tenant_admin),
) -> DashboardDetailOut:
    """Derive an isolated mutable customer instance from a readonly baseline template or mirror (Tenant Admin only)."""

    ts = now_ms()
    with get_conn() as conn:
        tpl = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not tpl:
            raise HTTPException(status_code=404, detail=f"Source template '{template_id}' not found")

        cust = conn.execute(
            "SELECT id FROM customer WHERE id = ? AND tenant_id = ?",
            (req.customer_id, auth.tenant_id),
        ).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail=f"Customer '{req.customer_id}' not found")

        new_id = f"dash-inst-{uuid.uuid4().hex[:8]}"
        cfg = copy.deepcopy(json.loads(tpl["configuration"]))
        cfg["meta"]["id"] = new_id
        cfg["meta"]["name"] = req.title
        cfg["meta"]["kind"] = "instance"
        cfg["meta"]["readonly"] = False
        cfg["meta"]["revision"] = 1
        cfg["meta"]["sourceTemplateId"] = template_id
        cfg, _ = auto_bind_instance_to_topology(
            conn,
            cfg,
            tenant_id=auth.tenant_id,
            customer_id=req.customer_id,
            active_scene_id=req.active_scene_id,
        )

        validated = DashboardConfig.model_validate(cfg)
        final_cfg = validated.model_dump()

        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, 'instance', 0, ?, 1, ?, ?)
            """,
            (new_id, auth.tenant_id, req.customer_id, req.title, template_id, json.dumps(final_cfg, ensure_ascii=False), ts),
        )

        tpl_overrides = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
            (template_id, auth.tenant_id),
        ).fetchall()
        for ov in tpl_overrides:
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_code_override
                (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (f"ovr-{uuid.uuid4().hex[:10]}", new_id, auth.tenant_id, ov["slot"], ov["file_path"], ov["title"], ov["manifest_json"] if "manifest_json" in ov.keys() else "{}", ov["source_code"], auth.actor, ts),
            )

        # Carry over demo snapshot so dual-mode switching works immediately
        tpl_snap = conn.execute(
            "SELECT payload, desensitized FROM dashboard_snapshot WHERE dashboard_id = ? ORDER BY created_time DESC LIMIT 1",
            (template_id,),
        ).fetchone()
        if tpl_snap:
            conn.execute(
                """
                INSERT INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
                VALUES (?, ?, ?, 'demo', ?, ?, ?)
                """,
                (f"snap-demo-{new_id}", new_id, auth.tenant_id, tpl_snap["payload"], tpl_snap["desensitized"], ts),
            )

    return DashboardDetailOut(
        id=new_id,
        tenant_id=auth.tenant_id,
        customer_id=req.customer_id,
        title=req.title,
        kind=DashboardKind.INSTANCE,
        readonly=False,
        source_template_id=template_id,
        revision=1,
        updated_time=ts,
        configuration=final_cfg,
    )


@router.get("/dashboard/{dashboard_id}/snapshot", response_model=SnapshotOut)
def get_dashboard_snapshot(
    dashboard_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> SnapshotOut:
    with get_conn() as conn:
        dash = conn.execute(
            "SELECT id, customer_id, kind FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, auth.tenant_id),
        ).fetchone()
        if not dash:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        _assert_customer_access(auth, dash["customer_id"], allow_unassigned=dash["kind"] in ("template", "mirror"))

        snap = conn.execute(
            "SELECT * FROM dashboard_snapshot WHERE dashboard_id = ? ORDER BY created_time DESC LIMIT 1",
            (dashboard_id,),
        ).fetchone()
        if not snap:
            raise HTTPException(status_code=404, detail=f"No snapshot found for dashboard '{dashboard_id}'")

    return SnapshotOut(
        id=snap["id"],
        dashboard_id=snap["dashboard_id"],
        tenant_id=snap["tenant_id"],
        snapshot_type=snap["snapshot_type"],
        payload=json.loads(snap["payload"]),
        desensitized=bool(snap["desensitized"]),
        created_time=snap["created_time"],
    )


@router.post("/dashboard/{dashboard_id}/data-mode")
def switch_data_mode(
    dashboard_id: str,
    dataMode: str = Query(..., pattern="^(demo|real)$"),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """One-click dual data source switch (demo <-> real) persisted via RFC 6902 patch."""
    res = apply_patch(
        dashboard_id=dashboard_id,
        patch_ops=[JsonPatchOp(op="replace", path="/runtime/dataMode", value=dataMode)],
        summary=f"Switch runtime.dataMode to '{dataMode}'",
        actor=auth.actor,
        confirmed=True,
    )
    return {
        "dashboard_id": res.dashboard_id,
        "dataMode": dataMode,
        "revision": res.revision,
    }


@router.post("/plugins/rpc/twoway/{device_id}")
async def send_device_rpc(
    device_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """IoT-Platform two-way RPC endpoint for 风冷热泵 & 电能质量分析仪 control."""
    with get_conn() as conn:
        dev = conn.execute(
            "SELECT * FROM device WHERE id = ? AND tenant_id = ?",
            (device_id, auth.tenant_id),
        ).fetchone()
    if not dev:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")
    _assert_customer_access(auth, dev["customer_id"])

    method = str(payload.get("method", "setPowerState"))
    params = payload.get("params") or {}
    if method == "start":
        energy_simulator.set_device_running(device_id, True)
    elif method == "stop":
        energy_simulator.set_device_running(device_id, False)
    elif method == "setMode":
        # 风冷热泵 Modbus 40052: 0=制冷, 1=制热
        energy_simulator.set_chiller_mode(device_id, int(params.get("mode", 0)))
    elif method == "setSetpoint":
        # 风冷热泵 Modbus 40062/40063: 出水设定温度
        energy_simulator.set_chiller_setpoint(device_id, float(params.get("setpoint_c", 7.0)))
    elif method == "resetAlarm":
        # 风冷热泵 Modbus 40057: 外机报警复位
        energy_simulator.set_forced_alarm(device_id, False)
        ts = now_ms()
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE alarm SET status = 'CLEARED_ACK', clear_ts = ?, ack_ts = CASE WHEN ack_ts = 0 THEN ? ELSE ack_ts END
                WHERE originator_id = ? AND status IN ('ACTIVE_UNACK', 'ACTIVE_ACK')
                """,
                (ts, ts, device_id),
            )
    else:
        energy_simulator.set_device_running(device_id, bool(params.get("running", True)))

    batch = await energy_simulator.step_once()
    return {
        "status": "ok",
        "deviceId": device_id,
        "deviceName": dev["name"],
        "method": method,
        "running": energy_simulator.is_device_running(device_id),
        "latest": batch.get(device_id, {}),
    }


@router.get("/alarms")
def list_alarms(
    status: Optional[str] = Query(default=None, description="Filter by status, e.g. ACTIVE_UNACK, ACTIVE_ACK, CLEARED_ACK"),
    limit: int = Query(default=30, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
) -> List[Dict[str, Any]]:
    """IoT-Platform alarm listing scoped by tenant / customer."""
    sql = "SELECT * FROM alarm WHERE tenant_id = ?"
    params: List[Any] = [auth.tenant_id]
    if auth.role == "CUSTOMER_USER" and auth.customer_id:
        sql += " AND (customer_id = ? OR customer_id IS NULL)"
        params.append(auth.customer_id)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY CASE WHEN status LIKE 'ACTIVE%' THEN 0 ELSE 1 END, start_ts DESC LIMIT ?"
    params.append(limit)

    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        dev_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM device WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()}
        asset_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM asset WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()}

    result: List[Dict[str, Any]] = []
    for r in rows:
        orig_name = dev_names.get(r["originator_id"]) or asset_names.get(r["originator_id"]) or r["originator_id"]
        try:
            details_obj = json.loads(r["details"]) if r["details"] else {}
        except Exception:
            details_obj = {"raw": r["details"]}
        result.append({
            "id": r["id"],
            "tenantId": r["tenant_id"],
            "customerId": r["customer_id"],
            "originator": {"id": r["originator_id"], "entityType": r["originator_type"]},
            "originatorName": orig_name,
            "type": r["type"],
            "severity": r["severity"],
            "status": r["status"],
            "startTs": r["start_ts"],
            "endTs": r["end_ts"],
            "ackTs": r["ack_ts"],
            "clearTs": r["clear_ts"],
            "details": details_obj,
        })
    return result


@router.post("/alarm/{alarm_id}/ack")
def ack_alarm(
    alarm_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """IoT-Platform alarm acknowledgment."""
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM alarm WHERE id = ? AND tenant_id = ?", (alarm_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Alarm '{alarm_id}' not found")
        next_status = "ACTIVE_ACK" if row["status"].startswith("ACTIVE") else "CLEARED_ACK"
        conn.execute("UPDATE alarm SET status = ?, ack_ts = ? WHERE id = ?", (next_status, ts, alarm_id))
    return {"id": alarm_id, "status": next_status, "ackTs": ts}


@router.post("/alarm/{alarm_id}/clear")
async def clear_alarm(
    alarm_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """IoT-Platform alarm clear + Modbus 40057 fault reset on originator."""
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM alarm WHERE id = ? AND tenant_id = ?", (alarm_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Alarm '{alarm_id}' not found")
        orig_id = row["originator_id"]
        conn.execute(
            "UPDATE alarm SET status = 'CLEARED_ACK', clear_ts = ?, ack_ts = CASE WHEN ack_ts = 0 THEN ? ELSE ack_ts END WHERE id = ?",
            (ts, ts, alarm_id),
        )
    energy_simulator.set_forced_alarm(orig_id, False)
    await energy_simulator.step_once()
    return {"id": alarm_id, "status": "CLEARED_ACK", "clearTs": ts, "originatorId": orig_id}


@router.post("/alarm/simulate")
async def simulate_real_alarm(
    code: str = Query(default="SW754", description="SW754 | RT823 | VF115 | PQ_UNBALANCE_HIGH | PQ_THDU_HIGH"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """Trigger a real 风冷热泵 or 电能质量分析仪 fault alarm in IoT alarm table."""
    catalog = {
        "SW754": ("dev-chiller-001", "CRITICAL", "1# 风冷热泵机组：SW754 A回路高压开关故障（检查翅片冷凝器散热与风机）"),
        "RT823": ("dev-chiller-001", "CRITICAL", "1# 风冷热泵机组：RT823 A1压缩机排气温度过高（>96℃，请检查冷媒与膨胀阀）"),
        "VF115": ("dev-chiller-002", "CRITICAL", "2# 风冷热泵机组：VF115 变频器IPM模块温度过高（>98℃停机保护）"),
        "PQ_UNBALANCE_HIGH": ("dev-meter-001", "MAJOR", "总进线电能质量分析仪：三相电压不平衡度超限（>2.0%，将联动触发风冷热泵机组报警）"),
        "PQ_THDU_HIGH": ("dev-meter-001", "WARNING", "总进线电能质量分析仪：电压总谐波畸变率 THDu 越限（>5.0%，Class A 监测）"),
    }
    dev_id, severity, msg = catalog.get(code, catalog["SW754"])
    energy_simulator.set_forced_alarm(dev_id, True)
    alarm_id = energy_simulator.create_tb_alarm(
        dev_id,
        "DEVICE",
        code,
        severity,
        {"message": msg, "code": code, "modbusResetReg": "40057" if dev_id.startswith("dev-chiller") else "N/A"},
    )
    await energy_simulator.step_once()
    return {"alarmId": alarm_id, "code": code, "originatorId": dev_id, "severity": severity, "message": msg}


@router.post("/simulator/alarm/{entity_id}")
async def control_simulator_alarm(
    entity_id: str,
    active: Optional[bool] = Query(default=True, description="true=force alarm, false=clear, null=auto"),
) -> Dict[str, Any]:
    """Helper endpoint to trigger/clear controllable alarms for 3DGS overlay & 2D linkage testing."""
    energy_simulator.set_forced_alarm(entity_id, active)
    batch = await energy_simulator.step_once()
    return {
        "entityId": entity_id,
        "forcedAlarm": active,
        "latest": batch.get(entity_id, {}),
    }


# --- Tenant Console: Customers, Settings, Create & Delete Customer Dashboards ---


@router.get("/dashboard/{dashboard_id}/runtime-context")
def get_dashboard_runtime_context(
    dashboard_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """Return dynamic scope, siteAttrs (tariff/rated capacity), semantic roles, device capabilities & dictionary."""
    return build_dashboard_runtime_context(dashboard_id, auth)


@router.get("/tenant/scene-catalog")
def list_tenant_scene_catalog(
    auth: AuthContext = Depends(get_auth_context),
) -> List[Dict[str, Any]]:
    """Return dynamically discovered 3DGS (.splat) and GLB (.glb) model catalog."""
    return get_scene_catalog()


@router.get("/tenant/customers")
def list_tenant_customers(
    auth: AuthContext = Depends(require_tenant_admin),
) -> List[Dict[str, Any]]:
    """Return all customers with dashboard counts, default landing dashboard, and dynamic Site -> Sub-Region topology."""
    with get_conn() as conn:
        custs = conn.execute(
            "SELECT * FROM customer WHERE tenant_id = ? ORDER BY id ASC",
            (auth.tenant_id,),
        ).fetchall()
        dash_rows = conn.execute(
            "SELECT id, customer_id, title, kind, readonly, updated_time FROM dashboard WHERE tenant_id = ? AND kind = 'instance'",
            (auth.tenant_id,),
        ).fetchall()
        dash_by_id = {d["id"]: dict(d) for d in dash_rows}
        result: List[Dict[str, Any]] = []
        for c in custs:
            info = json.loads(c["additional_info"] or "{}")
            cid = c["id"]
            c_dashes = [dict(d) for d in dash_rows if d["customer_id"] == cid]
            sites_tree = get_customer_sites_with_regions(conn, auth.tenant_id, cid)
            def_id = info.get("defaultDashboardId")
            def_title = dash_by_id.get(def_id, {}).get("title") if def_id else None
            result.append({
                "id": cid,
                "title": c["title"],
                "industry": info.get("industry", "综合能源与暖通"),
                "default_dashboard_id": def_id,
                "default_dashboard_title": def_title,
                "dashboard_count": len(c_dashes),
                "sites": sites_tree,
            })
    return result


@router.get("/tenant/settings")
def get_tenant_settings(
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT additional_info FROM tenant WHERE id = ?", (auth.tenant_id,)).fetchone()
    info = json.loads(row["additional_info"] or "{}") if row else {}
    settings = info.get("settings") or {}
    return {
        "llm_base_url": settings.get("llm_base_url", "https://api.deepseek.com/v1"),
        "llm_api_key": settings.get("llm_api_key", ""),
        "llm_model": settings.get("llm_model", "deepseek-chat"),
    }


@router.put("/tenant/settings")
def update_tenant_settings(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT additional_info FROM tenant WHERE id = ?", (auth.tenant_id,)).fetchone()
        info = json.loads(row["additional_info"] or "{}") if row else {}
        settings = info.get("settings") or {}
        for k in ("llm_base_url", "llm_api_key", "llm_model"):
            if k in payload and payload[k] is not None:
                settings[k] = str(payload[k]).strip()
        info["settings"] = settings
        conn.execute(
            "UPDATE tenant SET additional_info = ? WHERE id = ?",
            (json.dumps(info, ensure_ascii=False), auth.tenant_id),
        )
    return {"status": "ok", "settings": settings}


@router.post("/tenant/dashboards/create")
def create_customer_dashboard(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """Create a new customer dashboard from a template and run L1 Topology Auto-Bind for selected site & region."""
    customer_id = str(payload.get("customer_id") or "customer-001")
    template_id = str(payload.get("template_id") or "dash-tpl-energy-001")
    title = str(payload.get("title") or "").strip()
    site_id = str(payload.get("site_id") or "").strip()
    site_name = str(payload.get("site_name") or "").strip()
    root_asset_id = str(payload.get("root_asset_id") or site_id or "").strip()
    region = str(payload.get("region") or "全区总览").strip()
    active_scene_id = payload.get("active_scene_id") or None
    if not title:
        raise HTTPException(status_code=400, detail="大屏名称不能为空")

    ts = now_ms()
    with get_conn() as conn:
        tpl = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (template_id, auth.tenant_id)).fetchone()
        if not tpl:
            raise HTTPException(status_code=404, detail=f"Template '{template_id}' not found")
        cust = conn.execute("SELECT id, additional_info FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")

        new_id = f"dash-inst-{uuid.uuid4().hex[:8]}"
        cfg = copy.deepcopy(json.loads(tpl["configuration"]))
        cfg["meta"]["id"] = new_id
        cfg["meta"]["name"] = title
        cfg["meta"]["kind"] = "instance"
        cfg["meta"]["readonly"] = False
        cfg["meta"]["revision"] = 1
        cfg["meta"]["sourceTemplateId"] = template_id

        cfg, bind_report = auto_bind_instance_to_topology(
            conn,
            cfg,
            tenant_id=auth.tenant_id,
            customer_id=customer_id,
            site_id=site_id or None,
            root_asset_id=root_asset_id or None,
            region_label=region or None,
            active_scene_id=active_scene_id,
        )
        cfg["meta"]["tags"] = [
            f"site:{bind_report['siteName']}",
            f"region:{bind_report['regionLabel']}",
        ]

        validated = DashboardConfig.model_validate(cfg)
        final_cfg = validated.model_dump()

        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, 'instance', 0, ?, 1, ?, ?)
            """,
            (new_id, auth.tenant_id, customer_id, title, template_id, json.dumps(final_cfg, ensure_ascii=False), ts),
        )

        # Inherit any template-attached L2 sandbox micro-widgets
        tpl_overrides = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
            (template_id, auth.tenant_id),
        ).fetchall()
        for ov in tpl_overrides:
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_code_override
                (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (f"ovr-{uuid.uuid4().hex[:10]}", new_id, auth.tenant_id, ov["slot"], ov["file_path"], ov["title"], ov["manifest_json"] if "manifest_json" in ov.keys() else "{}", ov["source_code"], auth.actor, ts),
            )

        tpl_snap = conn.execute(
            "SELECT payload, desensitized FROM dashboard_snapshot WHERE dashboard_id = ? ORDER BY created_time DESC LIMIT 1",
            (template_id,),
        ).fetchone()
        if tpl_snap:
            conn.execute(
                """
                INSERT INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
                VALUES (?, ?, ?, 'demo', ?, ?, ?)
                """,
                (f"snap-demo-{new_id}", new_id, auth.tenant_id, tpl_snap["payload"], tpl_snap["desensitized"], ts),
            )

        # Auto-assign as customer default dashboard if customer had none
        c_info = json.loads(cust["additional_info"] or "{}")
        if not c_info.get("defaultDashboardId"):
            c_info["defaultDashboardId"] = new_id
            conn.execute(
                "UPDATE customer SET additional_info = ? WHERE id = ?",
                (json.dumps(c_info, ensure_ascii=False), customer_id),
            )

    return {
        "id": new_id,
        "customer_id": customer_id,
        "title": title,
        "template_id": template_id,
        "site_id": bind_report["siteId"],
        "site_name": bind_report["siteName"],
        "root_asset_id": bind_report["rootAssetId"],
        "region": bind_report["regionLabel"],
        "active_scene_id": final_cfg["runtime"]["activeSceneId"],
        "auto_bind_report": bind_report,
    }


@router.delete("/dashboard/{dashboard_id}")
def delete_customer_dashboard(
    dashboard_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT id, readonly, kind FROM dashboard WHERE id = ? AND tenant_id = ?", (dashboard_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        if bool(row["readonly"]) or row["kind"] == "template":
            raise HTTPException(status_code=403, detail="只读基线模板不允许删除")
        conn.execute("DELETE FROM dashboard WHERE id = ?", (dashboard_id,))
        conn.execute("DELETE FROM dashboard_code_override WHERE dashboard_id = ?", (dashboard_id,))
    return {"deleted": True, "id": dashboard_id}
