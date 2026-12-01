from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import time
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
from app.services.simulator_service import energy_simulator, telemetry_broker
from app.services.topology_service import (
    INTERNAL_SYSTEM_ASSET_TYPES,
    auto_bind_instance_to_topology,
    build_dashboard_runtime_context,
    get_customer_sites_with_regions,
    get_scene_catalog,
    load_tb_core_dictionaries,
    query_tb_fault_codes,
)

router = APIRouter(prefix="/api", tags=["ThingsBoard & Guard-Energy Aligned Core"])

TB_NULL_UUID = "00000000-0000-0000-0000-000000000000"
_JWT_SECRET = b"3d-ngx-tb-aligned-dev-secret-key"


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(seg: str) -> bytes:
    pad = "=" * ((4 - len(seg) % 4) % 4)
    return base64.urlsafe_b64decode(seg + pad)


def issue_tb_jwt(claims: Dict[str, Any], ttl_sec: int = 9000) -> str:
    header = _b64u_encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    now_s = int(time.time())
    body_obj = {**claims, "iat": now_s, "exp": now_s + ttl_sec}
    payload = _b64u_encode(json.dumps(body_obj, ensure_ascii=False).encode("utf-8"))
    sig = hmac.new(_JWT_SECRET, f"{header}.{payload}".encode("ascii"), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64u_encode(sig)}"


def decode_tb_jwt(token: str) -> Dict[str, Any]:
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Invalid token format")
    header_b64, payload_b64, sig_b64 = parts
    expected_sig = _b64u_encode(
        hmac.new(_JWT_SECRET, f"{header_b64}.{payload_b64}".encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(expected_sig, sig_b64):
        raise HTTPException(status_code=401, detail="Invalid token signature")
    claims = json.loads(_b64u_decode(payload_b64).decode("utf-8"))
    if int(claims.get("exp", 0)) < int(time.time()):
        raise HTTPException(status_code=401, detail="Token has expired")
    return claims


DEMO_ACCOUNTS: Dict[str, Dict[str, Any]] = {
    "tenant@126.com": {
        "user_id": "user-tenant-126",
        "password": "12345678",
        "alt_passwords": ["123456"],
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "tenant@126.com",
        "display_name": "智慧能源租户管理员 (tenant@126.com)",
    },
    "customer@126.com": {
        "user_id": "user-cust-126",
        "password": "12345678",
        "alt_passwords": ["123456"],
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-001",
        "actor": "customer@126.com",
        "display_name": "天骄科技园客户 (customer@126.com)",
    },
    "customer2@126.com": {
        "user_id": "user-cust-sx5h",
        "password": "12345678",
        "alt_passwords": ["123456"],
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-002",
        "actor": "customer2@126.com",
        "display_name": "山西省第五人民医院客户 (customer2@126.com)",
    },
    "zh": {
        "user_id": "user-tenant-zh",
        "password": "123456",
        "alt_passwords": ["12345678"],
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "zh@tianjiao.local",
        "display_name": "冷热源租户管理员 (zh)",
    },
    "kh": {
        "user_id": "user-cust-kh1",
        "password": "123456",
        "alt_passwords": ["12345678"],
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-001",
        "actor": "kh@client.local",
        "display_name": "天骄科技园运维客户 (kh)",
    },
    "kh2": {
        "user_id": "user-cust-kh2",
        "password": "123456",
        "alt_passwords": ["12345678"],
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-002",
        "actor": "kh2@sx5h.local",
        "display_name": "山西省第五人民医院后勤客户 (kh2)",
    },
    "tenant": {
        "user_id": "user-tenant-admin",
        "password": "123456",
        "alt_passwords": ["12345678"],
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "tenant-admin@tianjiao.local",
        "display_name": "智慧能源运营租户管理员",
    },
    "admin": {
        "user_id": "user-tenant-root",
        "password": "admin",
        "alt_passwords": ["123456", "12345678"],
        "role": UserRole.TENANT_ADMIN,
        "tenant_id": "tenant-001",
        "customer_id": None,
        "actor": "tenant-admin@tianjiao.local",
        "display_name": "智慧能源运营租户管理员",
    },
    "customer1": {
        "user_id": "user-cust-001",
        "password": "123456",
        "alt_passwords": ["12345678"],
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-001",
        "actor": "customer-001@client.local",
        "display_name": "天骄科技园运维客户",
    },
    "customer2": {
        "user_id": "user-cust-002",
        "password": "123456",
        "alt_passwords": ["12345678"],
        "role": UserRole.CUSTOMER_USER,
        "tenant_id": "tenant-001",
        "customer_id": "customer-002",
        "actor": "customer-002@sx5h.local",
        "display_name": "山西省第五人民医院后勤客户",
    },
}


def get_auth_context(
    x_authorization: Optional[str] = Header(default=None, alias="X-Authorization"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    x_tb_role: str = Header(default="TENANT_ADMIN", alias="X-TB-Role"),
    x_tb_tenant_id: str = Header(default="tenant-001", alias="X-TB-Tenant-Id"),
    x_tb_customer_id: Optional[str] = Header(default=None, alias="X-TB-Customer-Id"),
    x_tb_actor: str = Header(default="tenant-admin@tianjiao.local", alias="X-TB-Actor"),
) -> AuthContext:
    """
    Dual Auth Resolver:
    1. Native ThingsBoard `X-Authorization: Bearer <jwt>` (or `Authorization: Bearer <jwt>`) used by `GuardClient`.
    2. Studio `X-TB-*` headers for backward-compatible local testing.
    """
    bearer = x_authorization or authorization
    if bearer and bearer.lower().startswith("bearer "):
        raw_tok = bearer[7:].strip()
        claims = decode_tb_jwt(raw_tok)
        role_val = UserRole(str(claims.get("authority") or "TENANT_ADMIN").upper())
        cid = claims.get("customerId")
        if cid == TB_NULL_UUID:
            cid = None
        return AuthContext(
            role=role_val,
            tenant_id=str(claims.get("tenantId") or "tenant-001"),
            customer_id=cid,
            actor=str(claims.get("sub") or "tenant-admin@tianjiao.local"),
        )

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


# =============================================================================
# 1. ThingsBoard Native Auth & User Endpoints (`/api/auth/*`, `/api/userInfos/all`)
# =============================================================================


@router.get("/auth/context", response_model=AuthContext)
def read_auth_context(auth: AuthContext = Depends(get_auth_context)) -> AuthContext:
    return auth


@router.post("/auth/login")
def login(payload: Dict[str, str] = Body(...)) -> Dict[str, Any]:
    """
    ThingsBoard `/api/auth/login` + Studio Session Resolver:
    Returns `{token, refreshToken}` (consumed by `GuardClient`) alongside studio session fields.
    """
    raw_user = (payload.get("username") or "").strip().lower()
    alias_map = {
        "zh@tianjiao.local": "zh",
        "tenant-admin@tianjiao.local": "zh",
        "tenant@thingsboard.org": "tenant@126.com",
        "kh@client.local": "kh",
        "customer-001@client.local": "kh",
    }
    username = alias_map.get(raw_user, raw_user)
    password = payload.get("password") or ""
    acct = DEMO_ACCOUNTS.get(username)
    allowed_passwords = {acct["password"], *acct.get("alt_passwords", [])} if acct else set()
    if not acct or password not in allowed_passwords:
        raise HTTPException(
            status_code=401,
            detail="用户名或密码错误（支持 tenant@126.com / 12345678，或演示账号 zh / kh 密码 123456）",
        )

    default_scene_id: Optional[str] = None
    with get_conn() as conn:
        if acct["role"] == UserRole.CUSTOMER_USER and acct["customer_id"]:
            c_row = conn.execute("SELECT additional_info FROM customer WHERE id = ?", (acct["customer_id"],)).fetchone()
            if c_row:
                info = json.loads(c_row["additional_info"] or "{}")
                default_scene_id = info.get("defaultTopologyId")
            if default_scene_id:
                exists = conn.execute(
                    "SELECT id FROM dashboard WHERE id = ? AND customer_id = ? AND kind = 'instance'",
                    (default_scene_id, acct["customer_id"]),
                ).fetchone()
                if not exists:
                    default_scene_id = None
            if not default_scene_id:
                first_inst = conn.execute(
                    "SELECT id FROM dashboard WHERE customer_id = ? AND kind = 'instance' ORDER BY updated_time DESC LIMIT 1",
                    (acct["customer_id"],),
                ).fetchone()
                default_scene_id = first_inst["id"] if first_inst else None
        else:
            first_topo = conn.execute(
                "SELECT id FROM dashboard WHERE tenant_id = ? AND kind = 'instance' ORDER BY updated_time DESC LIMIT 1",
                (acct["tenant_id"],),
            ).fetchone()
            default_scene_id = first_topo["id"] if first_topo else None

    claims = {
        "sub": acct["actor"],
        "userId": acct["user_id"],
        "username": username,
        "displayName": acct["display_name"],
        "authority": acct["role"].value,
        "scopes": [acct["role"].value],
        "tenantId": acct["tenant_id"],
        "customerId": acct["customer_id"] or TB_NULL_UUID,
    }
    access_token = issue_tb_jwt(claims, ttl_sec=9000)
    refresh_token = issue_tb_jwt({**claims, "tokenType": "REFRESH"}, ttl_sec=86400 * 7)

    return {
        "token": access_token,
        "refreshToken": refresh_token,
        "username": username,
        "role": acct["role"].value,
        "authority": acct["role"].value,
        "tenant_id": acct["tenant_id"],
        "customer_id": acct["customer_id"],
        "actor": acct["actor"],
        "display_name": acct["display_name"],
        "default_scene_id": default_scene_id,
        "default_dashboard_id": default_scene_id,
    }


@router.post("/auth/token")
def refresh_tb_token(payload: Dict[str, str] = Body(...)) -> Dict[str, str]:
    """ThingsBoard `POST /api/auth/token` refresh endpoint."""
    raw_refresh = (payload.get("refreshToken") or "").strip()
    if not raw_refresh:
        raise HTTPException(status_code=401, detail="refreshToken is required")
    claims = decode_tb_jwt(raw_refresh)
    clean_claims = {k: v for k, v in claims.items() if k not in ("iat", "exp", "tokenType")}
    return {
        "token": issue_tb_jwt(clean_claims, ttl_sec=9000),
        "refreshToken": issue_tb_jwt({**clean_claims, "tokenType": "REFRESH"}, ttl_sec=86400 * 7),
    }


@router.post("/auth/logout")
def logout_tb_session() -> Dict[str, str]:
    """ThingsBoard `POST /api/auth/logout`."""
    return {"status": "ok"}


@router.get("/auth/user")
def get_tb_current_user(auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    """
    ThingsBoard `GET /api/auth/user` (`GuardClient.login` & `GuardServerProvider.listAlarmAssignees`).
    """
    matched = next((v for v in DEMO_ACCOUNTS.values() if v["actor"] == auth.actor), None)
    uid = matched["user_id"] if matched else f"user-{auth.role.value.lower()}"
    disp = matched["display_name"] if matched else auth.actor
    cid = auth.customer_id or TB_NULL_UUID
    return {
        "id": {"id": uid, "entityType": "USER"},
        "tenantId": {"id": auth.tenant_id, "entityType": "TENANT"},
        "customerId": {"id": cid, "entityType": "CUSTOMER"},
        "email": auth.actor,
        "authority": auth.role.value,
        "name": disp,
        "firstName": disp,
        "lastName": "",
    }


@router.get("/userInfos/all")
def list_tb_user_infos(
    pageSize: int = Query(default=200, ge=1, le=500),
    page: int = Query(default=0, ge=0),
    includeCustomers: bool = Query(default=True),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `GET /api/userInfos/all?includeCustomers=true` used for alarm assignee selection."""
    seen_ids = set()
    items: List[Dict[str, Any]] = []
    for key in ("tenant@126.com", "customer@126.com", "zh", "kh"):
        acct = DEMO_ACCOUNTS[key]
        if not includeCustomers and acct["role"] == UserRole.CUSTOMER_USER:
            continue
        if auth.role == UserRole.CUSTOMER_USER and acct["customer_id"] not in (auth.customer_id, None):
            continue
        uid = acct["user_id"]
        if uid in seen_ids:
            continue
        seen_ids.add(uid)
        items.append({
            "id": {"id": uid, "entityType": "USER"},
            "tenantId": {"id": acct["tenant_id"], "entityType": "TENANT"},
            "customerId": {"id": acct["customer_id"] or TB_NULL_UUID, "entityType": "CUSTOMER"},
            "email": acct["actor"],
            "name": acct["display_name"],
            "firstName": acct["display_name"],
            "lastName": "",
            "authority": acct["role"].value,
        })
    total = len(items)
    sliced = items[page * pageSize : (page + 1) * pageSize]
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": sliced,
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
    }


# =============================================================================
# 2. ThingsBoard Native Tenant / Customer Entity Endpoints
# =============================================================================


def _format_tb_device_row(r: Any) -> Dict[str, Any]:
    return {
        "id": {"id": r["id"], "entityType": "DEVICE"},
        "tenantId": {"id": r["tenant_id"], "entityType": "TENANT"},
        "customerId": {"id": r["customer_id"] or TB_NULL_UUID, "entityType": "CUSTOMER"},
        "deviceProfileId": {"id": r["device_profile_id"], "entityType": "DEVICE_PROFILE"},
        "name": r["name"],
        "type": r["type"],
        "label": r["label"],
        "additionalInfo": {"deviceVirtual": False},
    }


def _format_tb_asset_row(r: Any) -> Dict[str, Any]:
    return {
        "id": {"id": r["id"], "entityType": "ASSET"},
        "tenantId": {"id": r["tenant_id"], "entityType": "TENANT"},
        "customerId": {"id": r["customer_id"] or TB_NULL_UUID, "entityType": "CUSTOMER"},
        "assetProfileId": {"id": r["asset_profile_id"], "entityType": "ASSET_PROFILE"},
        "name": r["name"],
        "type": r["type"],
        "label": r["label"],
        "additionalInfo": {},
    }


@router.get("/tenant/devices")
def list_tb_tenant_devices(
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=100, ge=1, le=500),
    type: Optional[str] = Query(default=None),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """ThingsBoard `GET /api/tenant/devices` (`GuardServerProvider.listRawDevices`)."""
    clauses = ["tenant_id = ?"]
    params: List[Any] = [auth.tenant_id]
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
        rows = conn.execute(f"SELECT * FROM device WHERE {where} ORDER BY id LIMIT ? OFFSET ?", [*params, pageSize, page * pageSize]).fetchall()
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": [_format_tb_device_row(r) for r in rows],
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
    }


@router.get("/customer/{customer_id}/devices")
def list_tb_customer_devices(
    customer_id: str,
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=100, ge=1, le=500),
    type: Optional[str] = Query(default=None),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `GET /api/customer/{customerId}/devices` (`GuardServerProvider.listRawDevices`)."""
    _assert_customer_access(auth, customer_id)
    clauses = ["tenant_id = ?", "customer_id = ?"]
    params: List[Any] = [auth.tenant_id, customer_id]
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
        rows = conn.execute(f"SELECT * FROM device WHERE {where} ORDER BY id LIMIT ? OFFSET ?", [*params, pageSize, page * pageSize]).fetchall()
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": [_format_tb_device_row(r) for r in rows],
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
    }


@router.get("/tenant/assets")
def list_tb_tenant_assets(
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=100, ge=1, le=500),
    type: Optional[str] = Query(default=None),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """ThingsBoard `GET /api/tenant/assets`."""
    clauses = ["tenant_id = ?"]
    params: List[Any] = [auth.tenant_id]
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
        rows = conn.execute(f"SELECT * FROM asset WHERE {where} ORDER BY id LIMIT ? OFFSET ?", [*params, pageSize, page * pageSize]).fetchall()
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": [_format_tb_asset_row(r) for r in rows],
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
    }


@router.get("/customer/{customer_id}/assets")
def list_tb_customer_assets(
    customer_id: str,
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=100, ge=1, le=500),
    type: Optional[str] = Query(default=None),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `GET /api/customer/{customerId}/assets`."""
    _assert_customer_access(auth, customer_id)
    clauses = ["tenant_id = ?", "customer_id = ?"]
    params: List[Any] = [auth.tenant_id, customer_id]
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
        rows = conn.execute(f"SELECT * FROM asset WHERE {where} ORDER BY id LIMIT ? OFFSET ?", [*params, pageSize, page * pageSize]).fetchall()
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {
        "data": [_format_tb_asset_row(r) for r in rows],
        "totalPages": total_pages,
        "totalElements": total,
        "hasNext": (page + 1) < total_pages,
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


@router.get("/customers")
def list_customers(
    pageSize: Optional[int] = Query(default=None, ge=1, le=500),
    page: int = Query(default=0, ge=0),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Any:
    """
    Dual-mode ThingsBoard `/api/customers` endpoint:
    - When `pageSize` is passed (`3d-ngx` `listPlatformCustomers`), returns TB `PageData` with `{id: {id, entityType: 'CUSTOMER'}, title, name}`.
    - When `pageSize` is omitted, returns legacy `List[CustomerOut]`.
    """
    with get_conn() as conn:
        if auth.role == UserRole.CUSTOMER_USER:
            rows = conn.execute("SELECT * FROM customer WHERE tenant_id = ? AND id = ?", (auth.tenant_id, auth.customer_id)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM customer WHERE tenant_id = ? ORDER BY id", (auth.tenant_id,)).fetchall()

    if textSearch:
        q = textSearch.strip().lower()
        rows = [r for r in rows if q in (r["title"] or "").lower() or q in r["id"].lower()]

    if pageSize is not None:
        total = len(rows)
        sliced = rows[page * pageSize : (page + 1) * pageSize]
        total_pages = (total + pageSize - 1) // pageSize if total else 0
        data = [
            {
                "id": {"id": r["id"], "entityType": "CUSTOMER"},
                "tenantId": {"id": r["tenant_id"], "entityType": "TENANT"},
                "title": r["title"],
                "name": r["title"],
                "additionalInfo": json.loads(r["additional_info"] or "{}"),
            }
            for r in sliced
        ]
        return {"data": data, "totalPages": total_pages, "totalElements": total, "hasNext": (page + 1) < total_pages}

    return [
        CustomerOut(
            id=r["id"],
            tenant_id=r["tenant_id"],
            title=r["title"],
            additional_info=json.loads(r["additional_info"] or "{}"),
        )
        for r in rows
    ]


def _tb_customer_payload(r: Any) -> Dict[str, Any]:
    return {
        "id": {"id": r["id"], "entityType": "CUSTOMER"},
        "tenantId": {"id": r["tenant_id"], "entityType": "TENANT"},
        "title": r["title"],
        "name": r["title"],
        "additionalInfo": json.loads(r["additional_info"] or "{}"),
    }


@router.get("/customer/{customer_id}")
def get_tb_customer(customer_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    _assert_customer_access(auth, customer_id, allow_unassigned=False)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")
    return _tb_customer_payload(row)


@router.get("/customer/{customer_id}/shortInfo")
def get_tb_customer_short_info(customer_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    _assert_customer_access(auth, customer_id, allow_unassigned=False)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")
    info = json.loads(row["additional_info"] or "{}")
    return {"title": row["title"], "isPublic": bool(info.get("isPublic", False))}


@router.get("/customer/{customer_id}/title")
def get_tb_customer_title(customer_id: str, auth: AuthContext = Depends(get_auth_context)) -> str:
    _assert_customer_access(auth, customer_id, allow_unassigned=False)
    with get_conn() as conn:
        row = conn.execute("SELECT title FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")
    return str(row["title"])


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
        rows = conn.execute(f"SELECT * FROM asset WHERE {where} ORDER BY id LIMIT ? OFFSET ?", [*params, pageSize, page * pageSize]).fetchall()

    data = [AssetOut(**dict(r)).model_dump() for r in rows]
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {"data": data, "totalPages": total_pages, "totalElements": total, "hasNext": (page + 1) < total_pages}


@router.get("/asset/{asset_id}", response_model=AssetOut)
def get_asset(asset_id: str, auth: AuthContext = Depends(get_auth_context)) -> AssetOut:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM asset WHERE id = ? AND tenant_id = ?", (asset_id, auth.tenant_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found")
    _assert_customer_access(auth, row["customer_id"], allow_unassigned=row["type"] in INTERNAL_SYSTEM_ASSET_TYPES)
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
        rows = conn.execute(f"SELECT * FROM device WHERE {where} ORDER BY id LIMIT ? OFFSET ?", [*params, pageSize, page * pageSize]).fetchall()

    data = [DeviceOut(**dict(r)).model_dump() for r in rows]
    total_pages = (total + pageSize - 1) // pageSize if total else 0
    return {"data": data, "totalPages": total_pages, "totalElements": total, "hasNext": (page + 1) < total_pages}


@router.get("/device/{device_id}", response_model=DeviceOut)
def get_device(device_id: str, auth: AuthContext = Depends(get_auth_context)) -> DeviceOut:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM device WHERE id = ? AND tenant_id = ?", (device_id, auth.tenant_id)).fetchone()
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
    """Recursively assemble the customer/site IoT asset & device hierarchy (excluding system dictionary/model assets)."""
    with get_conn() as conn:
        if auth.role == UserRole.CUSTOMER_USER:
            assets = conn.execute("SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ?", (auth.tenant_id, auth.customer_id)).fetchall()
            devices = conn.execute("SELECT * FROM device WHERE tenant_id = ? AND customer_id = ?", (auth.tenant_id, auth.customer_id)).fetchall()
        else:
            assets = conn.execute("SELECT * FROM asset WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()
            devices = conn.execute("SELECT * FROM device WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()
        relations = conn.execute("SELECT * FROM relation WHERE relation_type = 'Contains'").fetchall()
        attr_rows = conn.execute("SELECT * FROM attribute_kv").fetchall()

    assets = [r for r in assets if r["type"] not in INTERNAL_SYSTEM_ASSET_TYPES]
    attrs_by_entity: Dict[tuple[str, str], Dict[str, Any]] = {}
    for ar in attr_rows:
        attrs_by_entity.setdefault((ar["entity_type"], ar["entity_id"]), {})[ar["attribute_key"]] = extract_typed_value(ar)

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


# =============================================================================
# 3. ThingsBoard Native Telemetry & Attribute Endpoints (`/api/plugins/telemetry/*`)
# =============================================================================


@router.get("/plugins/telemetry/{entity_type}/{entity_id}/keys/timeseries", response_model=List[str])
def list_tb_timeseries_keys(
    entity_type: EntityType,
    entity_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> List[str]:
    """ThingsBoard `GET /api/plugins/telemetry/{entityType}/{entityId}/keys/timeseries`."""
    with get_conn() as conn:
        rows = conn.execute("SELECT key FROM ts_kv_latest WHERE entity_id = ? ORDER BY key ASC", (entity_id,)).fetchall()
    return [r["key"] for r in rows]


@router.get("/plugins/telemetry/{entity_type}/{entity_id}/keys/attributes", response_model=List[str])
def list_tb_attribute_keys_all(
    entity_type: EntityType,
    entity_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> List[str]:
    """ThingsBoard `GET /api/plugins/telemetry/{entityType}/{entityId}/keys/attributes`."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT DISTINCT attribute_key FROM attribute_kv WHERE entity_type = ? AND entity_id = ? ORDER BY attribute_key ASC",
            (entity_type.value, entity_id),
        ).fetchall()
    return [r["attribute_key"] for r in rows]


@router.get("/plugins/telemetry/{entity_type}/{entity_id}/keys/attributes/{scope}", response_model=List[str])
def list_tb_attribute_keys_by_scope(
    entity_type: EntityType,
    entity_id: str,
    scope: AttributeScope,
    auth: AuthContext = Depends(get_auth_context),
) -> List[str]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT attribute_key FROM attribute_kv WHERE entity_type = ? AND entity_id = ? AND attribute_type = ? ORDER BY attribute_key ASC",
            (entity_type.value, entity_id, scope.value),
        ).fetchall()
    return [r["attribute_key"] for r in rows]


@router.get(
    "/plugins/telemetry/{entity_type}/{entity_id}/values/attributes",
    response_model=List[AttributeKVOut],
)
def get_all_scope_attributes(
    entity_type: EntityType,
    entity_id: str,
    keys: Optional[str] = Query(default=None),
    key: Optional[List[str]] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> List[AttributeKVOut]:
    wanted = set()
    if keys:
        wanted.update(k.strip() for k in keys.split(",") if k.strip())
    if key:
        for item in key:
            wanted.update(k.strip() for k in item.split(",") if k.strip())
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM attribute_kv WHERE entity_type = ? AND entity_id = ? ORDER BY attribute_key",
            (entity_type.value, entity_id),
        ).fetchall()
    seen = set()
    result: List[AttributeKVOut] = []
    for r in rows:
        ak = r["attribute_key"]
        if wanted and ak not in wanted:
            continue
        if ak in seen:
            continue
        seen.add(ak)
        result.append(AttributeKVOut(key=ak, value=extract_typed_value(r), lastUpdateTs=r["last_update_ts"]))
    return result


@router.get(
    "/plugins/telemetry/{entity_type}/{entity_id}/values/attributes/{scope}",
    response_model=List[AttributeKVOut],
)
def get_attributes(
    entity_type: EntityType,
    entity_id: str,
    scope: AttributeScope,
    keys: Optional[str] = Query(default=None),
    key: Optional[List[str]] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> List[AttributeKVOut]:
    wanted = set()
    if keys:
        wanted.update(k.strip() for k in keys.split(",") if k.strip())
    if key:
        for item in key:
            wanted.update(k.strip() for k in item.split(",") if k.strip())
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM attribute_kv
            WHERE entity_type = ? AND entity_id = ? AND attribute_type = ?
            ORDER BY attribute_key
            """,
            (entity_type.value, entity_id, scope.value),
        ).fetchall()
        tenant_row = (
            conn.execute("SELECT additional_info, created_time FROM tenant WHERE id = ?", (entity_id,)).fetchone()
            if entity_type == EntityType.TENANT and scope == AttributeScope.SERVER_SCOPE
            else None
        )
    seen_keys = set()
    result: List[AttributeKVOut] = []
    for r in rows:
        ak = r["attribute_key"]
        seen_keys.add(ak)
        if wanted and ak not in wanted:
            continue
        result.append(AttributeKVOut(key=ak, value=extract_typed_value(r), lastUpdateTs=r["last_update_ts"]))
    if tenant_row:
        t_info = json.loads(tenant_row["additional_info"] or "{}")
        t_settings = t_info.get("settings") or {}
        from app.services.geo_astronomy_service import DEFAULT_QWEATHER_API_HOST, resolve_tenant_weather_config

        wx_cfg = resolve_tenant_weather_config(tenant_id=entity_id)
        defaults = {
            "llm_provider": t_settings.get("llm_provider", t_settings.get("provider", "deepseek")),
            "provider": t_settings.get("provider", t_settings.get("llm_provider", "deepseek")),
            "default_text_model": t_settings.get("default_text_model", t_settings.get("llm_model", "deepseek-flash")),
            "llm_base_url": t_settings.get("llm_base_url", "https://api.deepseek.com/v1"),
            "llm_api_key": t_settings.get("llm_api_key", ""),
            "llm_model": t_settings.get("llm_model", t_settings.get("default_text_model", "deepseek-flash")),
            "weather_provider": wx_cfg["provider"],
            "qweather_enabled": wx_cfg["enabled"],
            "qweather_api_host": wx_cfg["api_host"],
            "qweather_base_url": wx_cfg["api_host"],
            "qweather_api_key": t_settings.get("qweather_api_key", ""),
            "qweather_runtime_status": {
                "provider": wx_cfg["provider"],
                "enabled": wx_cfg["enabled"],
                "apiHost": wx_cfg["api_host"],
                "configured": wx_cfg["configured"],
                "keySource": wx_cfg["key_source"],
                "maskedKey": wx_cfg["masked_key"],
                "defaultHostFrom150": DEFAULT_QWEATHER_API_HOST,
            },
        }
        for k, v in defaults.items():
            if k not in seen_keys and (not wanted or k in wanted):
                result.append(AttributeKVOut(key=k, value=v, lastUpdateTs=tenant_row["created_time"]))
    return result


@router.post("/plugins/telemetry/{entity_type}/{entity_id}/attributes/{scope}")
@router.post("/plugins/telemetry/{entity_type}/{entity_id}/{scope}")
def save_attributes(
    entity_type: EntityType,
    entity_id: str,
    scope: AttributeScope,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    ts = now_ms()
    expanded_payload = dict(payload)
    weather_touched = False
    if entity_type == EntityType.TENANT and scope == AttributeScope.SERVER_SCOPE:
        prov_val = expanded_payload.get("llm_provider") or expanded_payload.get("provider")
        if prov_val is not None:
            expanded_payload["llm_provider"] = str(prov_val).strip()
            expanded_payload["provider"] = str(prov_val).strip()
        model_val = expanded_payload.get("default_text_model") or expanded_payload.get("llm_model")
        if model_val is not None:
            expanded_payload["default_text_model"] = str(model_val).strip()
            expanded_payload["llm_model"] = str(model_val).strip()
        if "api_key" in expanded_payload and "llm_api_key" not in expanded_payload and expanded_payload["api_key"] is not None:
            expanded_payload["llm_api_key"] = str(expanded_payload["api_key"]).strip()

        from app.services.geo_astronomy_service import clear_live_weather_cache, normalize_qweather_api_host

        if "weather_provider" in expanded_payload and expanded_payload["weather_provider"] is not None:
            wp = str(expanded_payload["weather_provider"]).strip().lower()
            expanded_payload["weather_provider"] = wp if wp in {"qweather", "open_meteo", "sensor_only"} else "qweather"
            weather_touched = True
        if "qweather_enabled" in expanded_payload and expanded_payload["qweather_enabled"] is not None:
            expanded_payload["qweather_enabled"] = bool(expanded_payload["qweather_enabled"])
            weather_touched = True
        raw_qw_host = expanded_payload.get("qweather_api_host") or expanded_payload.get("qweather_base_url")
        if raw_qw_host is not None or "qweather_api_host" in expanded_payload or "qweather_base_url" in expanded_payload:
            norm_host = normalize_qweather_api_host(str(raw_qw_host or ""))
            expanded_payload["qweather_api_host"] = norm_host
            expanded_payload["qweather_base_url"] = norm_host
            weather_touched = True
        if "qweather_appkey" in expanded_payload and "qweather_api_key" not in expanded_payload:
            expanded_payload["qweather_api_key"] = str(expanded_payload.get("qweather_appkey") or "").strip()
            weather_touched = True
        if "qweather_api_key" in expanded_payload and expanded_payload["qweather_api_key"] is not None:
            clean_qw_key = str(expanded_payload["qweather_api_key"]).strip()
            expanded_payload["qweather_api_key"] = clean_qw_key
            expanded_payload["qweather_appkey"] = clean_qw_key
            weather_touched = True

    with get_conn() as conn:
        for key, val in expanded_payload.items():
            typed = split_typed_value(val)
            conn.execute(
                """
                INSERT OR REPLACE INTO attribute_kv
                (entity_type, entity_id, attribute_type, attribute_key, str_v, long_v, dbl_v, bool_v, json_v, last_update_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (entity_type.value, entity_id, scope.value, key, typed["str_v"], typed["long_v"], typed["dbl_v"], typed["bool_v"], typed["json_v"], ts),
            )
        if entity_type == EntityType.TENANT and scope == AttributeScope.SERVER_SCOPE:
            t_row = conn.execute("SELECT additional_info FROM tenant WHERE id = ?", (entity_id,)).fetchone()
            if t_row:
                t_info = json.loads(t_row["additional_info"] or "{}")
                t_settings = t_info.get("settings") or {}
                for k in (
                    "llm_provider", "provider", "default_text_model", "llm_base_url", "llm_api_key", "llm_model",
                    "weather_provider", "qweather_api_host", "qweather_base_url", "qweather_api_key",
                ):
                    if k in expanded_payload and expanded_payload[k] is not None:
                        t_settings[k] = str(expanded_payload[k]).strip()
                if "qweather_enabled" in expanded_payload and expanded_payload["qweather_enabled"] is not None:
                    t_settings["qweather_enabled"] = bool(expanded_payload["qweather_enabled"])
                if "sceneTransitionConfig" in expanded_payload and expanded_payload["sceneTransitionConfig"] is not None:
                    t_settings["sceneTransitionConfig"] = expanded_payload["sceneTransitionConfig"]
                t_info["settings"] = t_settings
                conn.execute("UPDATE tenant SET additional_info = ? WHERE id = ?", (json.dumps(t_info, ensure_ascii=False), entity_id))
    if weather_touched:
        from app.services.geo_astronomy_service import clear_live_weather_cache

        clear_live_weather_cache()
    return {"status": "ok", "entityType": entity_type.value, "entityId": entity_id, "updatedKeys": list(expanded_payload.keys()), "ts": ts}


def _query_history_range(
    entity_id: str,
    keys: str,
    start_ts: int,
    end_ts: int,
    interval: int = 0,
    agg: str = "NONE",
    limit: int = 500,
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
            [entity_id, *key_list, start_ts, end_ts, limit * len(key_list)],
        ).fetchall()

    grouped: Dict[str, List[Dict[str, Any]]] = {k: [] for k in key_list}
    for r in rows:
        grouped[r["key"]].append({"ts": r["ts"], "value": extract_typed_value(r)})

    agg_upper = agg.upper()
    if interval > 0 and agg_upper in ("AVG", "MIN", "MAX", "SUM", "COUNT"):
        aggregated: Dict[str, List[Dict[str, Any]]] = {}
        for k, points in grouped.items():
            buckets: Dict[int, List[float]] = {}
            for p in points:
                if isinstance(p["value"], (int, float)) and not isinstance(p["value"], bool):
                    b_ts = start_ts + ((p["ts"] - start_ts) // interval) * interval
                    buckets.setdefault(b_ts, []).append(float(p["value"]))
            agg_pts: List[Dict[str, Any]] = []
            for b_ts in sorted(buckets.keys()):
                vals = buckets[b_ts]
                if agg_upper == "AVG":
                    val: Any = round(sum(vals) / len(vals), 3)
                elif agg_upper == "MIN":
                    val = min(vals)
                elif agg_upper == "MAX":
                    val = max(vals)
                elif agg_upper == "COUNT":
                    val = len(vals)
                else:
                    val = round(sum(vals), 3)
                agg_pts.append({"ts": b_ts, "value": val})
            aggregated[k] = agg_pts
        return aggregated
    return grouped


@router.get("/plugins/telemetry/{entity_type}/{entity_id}/values/timeseries")
def get_tb_timeseries_unified(
    entity_type: EntityType,
    entity_id: str,
    keys: Optional[str] = Query(default=None),
    startTs: Optional[int] = Query(default=None),
    endTs: Optional[int] = Query(default=None),
    interval: int = Query(default=0, ge=0),
    agg: str = Query(default="NONE"),
    limit: int = Query(default=500, ge=1, le=5000),
    useStrictDataTypes: Optional[bool] = Query(default=True),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, List[Dict[str, Any]]]:
    """
    ThingsBoard Unified Timeseries Endpoint:
    - When `startTs` & `endTs` are provided (`GuardServerProvider.getTelemetryHistory`), performs range/agg query.
    - Otherwise returns latest values (`ts_kv_latest`).
    """
    if startTs is not None and endTs is not None:
        return _query_history_range(entity_id, keys or "", startTs, endTs, interval=interval, agg=agg, limit=limit)

    key_filter = [k.strip() for k in keys.split(",") if k.strip()] if keys else None
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM ts_kv_latest WHERE entity_id = ? ORDER BY key", (entity_id,)).fetchall()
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
    return _query_history_range(entity_id, keys, startTs, endTs, interval=interval, agg=agg, limit=limit)


async def _ingest_tb_telemetry(entity_id: str, entity_type: str, body: Any) -> Dict[str, Any]:
    """Accepts ThingsBoard flat `{k: v}`, `{ts, values: {k: v}}`, or list of `{ts, values}`."""
    default_ts = now_ms()
    entries: List[tuple[int, Dict[str, Any]]] = []
    if isinstance(body, dict):
        if "values" in body and isinstance(body["values"], dict):
            entries.append((int(body.get("ts") or default_ts), body["values"]))
        else:
            entries.append((default_ts, body))
    elif isinstance(body, list):
        for item in body:
            if isinstance(item, dict) and isinstance(item.get("values"), dict):
                entries.append((int(item.get("ts") or default_ts), item["values"]))
    if not entries:
        raise HTTPException(status_code=400, detail="Invalid telemetry payload")

    with get_conn() as conn:
        for ts_val, kv in entries:
            for k, v in kv.items():
                typed = split_typed_value(v)
                conn.execute(
                    "INSERT OR REPLACE INTO ts_kv_latest (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (entity_id, k, ts_val, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO ts_kv (entity_id, key, ts, bool_v, str_v, long_v, dbl_v, json_v) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (entity_id, k, ts_val, typed["bool_v"], typed["str_v"], typed["long_v"], typed["dbl_v"], typed["json_v"]),
                )

    for ts_val, kv in entries:
        await telemetry_broker.publish_telemetry(entity_id, ts_val, kv, entity_type=entity_type)
    return {"status": "ok", "entityId": entity_id, "pointsWritten": sum(len(kv) for _, kv in entries)}


@router.post("/plugins/telemetry/{entity_type}/{entity_id}/timeseries/{scope}")
async def save_tb_entity_telemetry(
    entity_type: EntityType,
    entity_id: str,
    scope: str,
    payload: Any = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `POST /api/plugins/telemetry/{entityType}/{entityId}/timeseries/ANY`."""
    return await _ingest_tb_telemetry(entity_id, entity_type.value, payload)


@router.post("/v1/{access_token}/telemetry")
async def save_tb_device_token_telemetry(
    access_token: str,
    payload: Any = Body(...),
) -> Dict[str, Any]:
    """ThingsBoard device transport `POST /api/v1/{accessToken}/telemetry`."""
    return await _ingest_tb_telemetry(access_token, "DEVICE", payload)


# =============================================================================
# 4. ThingsBoard Native One-Way & Two-Way RPC + Heat Pump Manual §17 Interlocks
# =============================================================================


async def _execute_tb_device_rpc(
    device_id: str,
    payload: Dict[str, Any],
    auth: AuthContext,
) -> Dict[str, Any]:
    with get_conn() as conn:
        dev = conn.execute("SELECT * FROM device WHERE id = ? AND tenant_id = ?", (device_id, auth.tenant_id)).fetchone()
    if not dev:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' not found")
    _assert_customer_access(auth, dev["customer_id"])

    method = str(payload.get("method") or "setSystemPower").strip()
    raw_params = payload.get("params")
    params = raw_params if isinstance(raw_params, dict) else {"value": raw_params}
    modbus_reg = "40051"
    interlock_note: Optional[str] = None

    if method in ("start", "powerOn"):
        energy_simulator.set_forced_alarm(device_id, False)
        energy_simulator.set_device_running(device_id, True)
        ts = now_ms()
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE alarm SET status = 'CLEARED_ACK', clear_ts = ?, ack_ts = CASE WHEN ack_ts = 0 THEN ? ELSE ack_ts END
                WHERE originator_id = ? AND status IN ('ACTIVE_UNACK', 'ACTIVE_ACK')
                """,
                (ts, ts, device_id),
            )
        modbus_reg = "40051"
    elif method in ("stop", "powerOff"):
        energy_simulator.set_device_running(device_id, False)
        modbus_reg = "40051"
    elif method == "setSystemPower":
        run_flag = bool(params.get("running", params.get("power", True)))
        energy_simulator.set_device_running(device_id, run_flag)
        if run_flag:
            ts = now_ms()
            with get_conn() as conn:
                conn.execute(
                    """
                    UPDATE alarm SET status = 'CLEARED_ACK', clear_ts = ?, ack_ts = CASE WHEN ack_ts = 0 THEN ? ELSE ack_ts END
                    WHERE originator_id = ? AND status IN ('ACTIVE_UNACK', 'ACTIVE_ACK')
                    """,
                    (ts, ts, device_id),
                )
        modbus_reg = "40051"
    elif method in ("setRuntimeState", "setDeviceStatus"):
        target_status = str(params.get("state") or params.get("status") or params.get("value") or "running").strip().lower()
        energy_simulator.set_runtime_status(device_id, target_status)
        modbus_reg = "40051"
        if target_status in ("running", "standby", "idle", "maint"):
            ts = now_ms()
            with get_conn() as conn:
                conn.execute(
                    """
                    UPDATE alarm SET status = 'CLEARED_ACK', clear_ts = ?, ack_ts = CASE WHEN ack_ts = 0 THEN ? ELSE ack_ts END
                    WHERE originator_id = ? AND status IN ('ACTIVE_UNACK', 'ACTIVE_ACK')
                    """,
                    (ts, ts, device_id),
                )
    elif method in ("setMode", "setSystemMode"):
        # Manual §17 Modbus 40052: Mode switch allowed when 30001 in {0, 1, 4, 6, 7, 8, 9}
        modbus_reg = "40052"
        run_state = energy_simulator.get_unit_run_state(device_id)
        if bool(params.get("strictInterlock", False)) and run_state == 5:
            raise HTTPException(
                status_code=409,
                detail="手册 §17 联锁拦截：寄存器 30001=5（压缩机加载运行中）禁止直接写入 40052 切换冷热模式，请先切待机/停机",
            )
        if run_state == 5:
            interlock_note = "已按手册 §17 自动执行卸载待机 -> 40052 模式切换 -> 恢复运行序列"
        target_mode = int(params.get("mode", 0))
        if target_mode not in (0, 1):
            raise HTTPException(status_code=400, detail="Modbus 40052 模式仅允许 0(制冷) 或 1(制热)")
        energy_simulator.set_chiller_mode(device_id, target_mode)
    elif method in ("setSetpoint", "setWaterSetpoint", "setCoolSetpoint", "setCoolingSetpoint", "setHeatSetpoint", "setHeatingSetpoint"):
        sp_val = float(params.get("setpoint_c", params.get("setpoint", params.get("value", 7.0))))
        if method in ("setHeatSetpoint", "setHeatingSetpoint"):
            cur_mode = 1
        elif method in ("setCoolSetpoint", "setCoolingSetpoint"):
            cur_mode = 0
        else:
            cur_mode = energy_simulator.get_chiller_mode(device_id)
        if cur_mode == 0:
            modbus_reg = "40062"
            if not (5.0 <= sp_val <= 25.0):
                raise HTTPException(status_code=400, detail="Modbus 40062 制冷设定温度超出手册允许范围 5.0~25.0°C (寄存器值 50~250)")
        else:
            modbus_reg = "40063"
            if not (15.0 <= sp_val <= 55.0):
                raise HTTPException(status_code=400, detail="Modbus 40063 制热设定温度超出手册允许范围 15.0~55.0°C (寄存器值 150~550)")
        energy_simulator.set_chiller_setpoint(device_id, sp_val)
    elif method in ("resetAlarm", "resetHydronicAlarm", "resetOutdoorAlarm"):
        modbus_reg = "40054" if method == "resetHydronicAlarm" else "40057"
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
        "modbusRegister": modbus_reg,
        "interlockNote": interlock_note,
        "running": energy_simulator.is_device_running(device_id),
        "latest": batch.get(device_id, {}),
    }


@router.post("/rpc/oneway/{device_id}")
async def send_tb_rpc_oneway(
    device_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `POST /api/rpc/oneway/{deviceId}` (`GuardServerProvider.sendCommand`)."""
    return await _execute_tb_device_rpc(device_id, payload, auth)


@router.post("/rpc/twoway/{device_id}")
async def send_tb_rpc_twoway(
    device_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `POST /api/rpc/twoway/{deviceId}`."""
    return await _execute_tb_device_rpc(device_id, payload, auth)


@router.post("/plugins/rpc/oneway/{device_id}")
async def send_tb_plugin_rpc_oneway(
    device_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    return await _execute_tb_device_rpc(device_id, payload, auth)


@router.post("/plugins/rpc/twoway/{device_id}")
async def send_device_rpc(
    device_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    return await _execute_tb_device_rpc(device_id, payload, auth)


# =============================================================================
# 5. ThingsBoard Native Alarms (`/api/alarms`, `ack`, `clear`, `assign`)
# =============================================================================


@router.get("/alarms")
def list_alarms(
    status: Optional[str] = Query(default=None),
    pageSize: Optional[int] = Query(default=None, ge=1, le=500),
    page: int = Query(default=0, ge=0),
    sortProperty: Optional[str] = Query(default=None),
    sortOrder: Optional[str] = Query(default="DESC"),
    limit: int = Query(default=30, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
) -> Any:
    """
    Dual-mode ThingsBoard Alarm Listing:
    - When `pageSize` is supplied (`GuardServerProvider.getAlarms`), returns TB `PageData` with `id: {id, entityType: "ALARM"}`.
    - When `pageSize` is omitted (`studioApi.listAlarms` / `test_api.py`), returns legacy list with string `id`.
    """
    where_parts = ["tenant_id = ?"]
    params: List[Any] = [auth.tenant_id]
    if auth.role == UserRole.CUSTOMER_USER and auth.customer_id:
        where_parts.append("(customer_id = ? OR customer_id IS NULL)")
        params.append(auth.customer_id)
    if status:
        where_parts.append("status = ?")
        params.append(status)
    where_sql = " AND ".join(where_parts)

    eff_limit = pageSize if pageSize is not None else limit
    eff_offset = (page * pageSize) if pageSize is not None else 0

    with get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) AS cnt FROM alarm WHERE {where_sql}", params).fetchone()["cnt"]
        rows = conn.execute(
            f"SELECT * FROM alarm WHERE {where_sql} ORDER BY CASE WHEN status LIKE 'ACTIVE%' THEN 0 ELSE 1 END, start_ts DESC LIMIT ? OFFSET ?",
            [*params, eff_limit, eff_offset],
        ).fetchall()
        dev_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM device WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()}
        asset_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM asset WHERE tenant_id = ?", (auth.tenant_id,)).fetchall()}

    tb_paged_mode = pageSize is not None
    items: List[Dict[str, Any]] = []
    for r in rows:
        orig_name = dev_names.get(r["originator_id"]) or asset_names.get(r["originator_id"]) or r["originator_id"]
        try:
            details_obj = json.loads(r["details"]) if r["details"] else {}
        except Exception:
            details_obj = {"raw": r["details"]}
        assignee_id = r["assignee_id"] if "assignee_id" in r.keys() else None
        items.append({
            "id": {"id": r["id"], "entityType": "ALARM"} if tb_paged_mode else r["id"],
            "tenantId": {"id": r["tenant_id"], "entityType": "TENANT"} if tb_paged_mode else r["tenant_id"],
            "customerId": ({"id": r["customer_id"] or TB_NULL_UUID, "entityType": "CUSTOMER"} if tb_paged_mode else r["customer_id"]),
            "originator": {"id": r["originator_id"], "entityType": r["originator_type"]},
            "originatorName": orig_name,
            "type": r["type"],
            "severity": r["severity"],
            "status": r["status"],
            "assigneeId": {"id": assignee_id, "entityType": "USER"} if (tb_paged_mode and assignee_id) else assignee_id,
            "startTs": r["start_ts"],
            "endTs": r["end_ts"],
            "ackTs": r["ack_ts"],
            "clearTs": r["clear_ts"],
            "details": details_obj,
        })

    if tb_paged_mode:
        total_pages = (total + pageSize - 1) // pageSize if total else 0
        return {
            "data": items,
            "totalPages": total_pages,
            "totalElements": total,
            "hasNext": (page + 1) < total_pages,
        }
    return items


@router.post("/alarm/{alarm_id}/ack")
def ack_alarm(
    alarm_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM alarm WHERE id = ? AND tenant_id = ?", (alarm_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Alarm with id [{alarm_id}] is not found")
        next_status = "ACTIVE_ACK" if row["status"].startswith("ACTIVE") else "CLEARED_ACK"
        conn.execute("UPDATE alarm SET status = ?, ack_ts = ? WHERE id = ?", (next_status, ts, alarm_id))
    return {"id": alarm_id, "status": next_status, "ackTs": ts}


@router.post("/alarm/{alarm_id}/clear")
async def clear_alarm(
    alarm_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM alarm WHERE id = ? AND tenant_id = ?", (alarm_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Alarm with id [{alarm_id}] is not found")
        orig_id = row["originator_id"]
        conn.execute(
            "UPDATE alarm SET status = 'CLEARED_ACK', clear_ts = ?, ack_ts = CASE WHEN ack_ts = 0 THEN ? ELSE ack_ts END WHERE id = ?",
            (ts, ts, alarm_id),
        )
    energy_simulator.set_forced_alarm(orig_id, False)
    await energy_simulator.step_once()
    return {"id": alarm_id, "status": "CLEARED_ACK", "clearTs": ts, "originatorId": orig_id}


@router.post("/alarm/{alarm_id}/assign/{assignee_id}")
def assign_tb_alarm(
    alarm_id: str,
    assignee_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """ThingsBoard `POST /api/alarm/{alarmId}/assign/{assigneeId}`."""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM alarm WHERE id = ? AND tenant_id = ?", (alarm_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Alarm with id [{alarm_id}] is not found")
        conn.execute("UPDATE alarm SET assignee_id = ? WHERE id = ?", (assignee_id, alarm_id))
    return {"id": alarm_id, "assigneeId": {"id": assignee_id, "entityType": "USER"}, "status": row["status"]}


@router.post("/alarm/simulate")
async def simulate_real_alarm(
    code: str = Query(default="SW754", description="Heat Pump manual fault code, e.g. SW754 | RT823 | VF115 | WT787 | WP804 | SW753"),
    deviceId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """Trigger an authentic Heat Pump fault alarm from ThingsBoard `device_model` `faultCodes` dictionary."""
    code_up = code.strip().upper()
    with get_conn() as conn:
        fault_res = query_tb_fault_codes(conn, auth.tenant_id, code=code_up, device_id=deviceId)
        if deviceId:
            dev_row = conn.execute("SELECT id, name, customer_id FROM device WHERE id = ? AND tenant_id = ?", (deviceId, auth.tenant_id)).fetchone()
        else:
            target_type = "HVAC_HEAT_PUMP" if not code_up.startswith("PQ_") else "POWER_QUALITY_ANALYZER"
            dev_row = conn.execute("SELECT id, name, customer_id FROM device WHERE tenant_id = ? AND type = ? ORDER BY id ASC LIMIT 1", (auth.tenant_id, target_type)).fetchone()

    if not dev_row:
        raise HTTPException(status_code=404, detail="Target device not found")

    dev_id = dev_row["id"]
    if fault_res["items"]:
        entry = fault_res["items"][0]
        severity = entry.get("severity", "CRITICAL")
        msg = f"{dev_row['name']}：{code_up} {entry.get('desc', '')}（处置：{entry.get('solution', '')}）"
        reset_reg = entry.get("modbusResetReg", "40057")
    else:
        severity = "MAJOR"
        msg = f"{dev_row['name']}：触发保护告警 [{code_up}]"
        reset_reg = "40057"

    energy_simulator.set_forced_alarm(dev_id, True, code=code_up)
    alarm_id = energy_simulator.create_tb_alarm(
        dev_id,
        "DEVICE",
        code_up,
        severity,
        {"message": msg, "code": code_up, "modbusResetReg": reset_reg},
        customer_id=dev_row["customer_id"],
    )
    await energy_simulator.step_once()
    return {"alarmId": alarm_id, "code": code_up, "originatorId": dev_id, "severity": severity, "message": msg, "modbusResetReg": reset_reg}


@router.post("/simulator/alarm/{entity_id}")
async def control_simulator_alarm(
    entity_id: str,
    active: Optional[bool] = Query(default=True, description="true=force alarm, false=clear, null=auto"),
    code: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    energy_simulator.set_forced_alarm(entity_id, active, code=code)
    batch = await energy_simulator.step_once()
    return {"entityId": entity_id, "forcedAlarm": active, "latest": batch.get(entity_id, {})}


# =============================================================================
# 6. `guard-energy` Aligned Dictionary, Fault Codes & Scene Storage Endpoints
# =============================================================================


@router.get("/energy/core-dictionaries")
def get_energy_core_dictionaries(auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    """
    `guard-energy` `GET /api/energy/core-dictionaries` (`packages/data-adapter/src/metric-diagnosis.ts`):
    Returns `version` and `standardKeys[]` with mode-aware `diagnosis` read from TB `ASSET(type='energy_dictionary')`.
    """
    with get_conn() as conn:
        return load_tb_core_dictionaries(conn, auth.tenant_id)


@router.get("/energy/fault-codes")
def get_energy_fault_codes(
    code: Optional[str] = Query(default=None),
    deviceId: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """
    `guard-energy` `GET /api/energy/fault-codes` (`twin-unit-maindata-plan.md` §33):
    Reads model-level `faultCodes` from `ASSET(type='device_model')` `SERVER_SCOPE` attributes.
    """
    with get_conn() as conn:
        return query_tb_fault_codes(conn, auth.tenant_id, code=code, device_id=deviceId, category=category)


@router.get("/energy/scene-template-options")
def get_energy_scene_template_options(auth: AuthContext = Depends(get_auth_context)) -> List[Dict[str, Any]]:
    """`guard-energy` `GET /api/energy/scene-template-options` (accessible to both TENANT_ADMIN and CUSTOMER_USER)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, title, revision, configuration, updated_time FROM dashboard WHERE tenant_id = ? AND kind = 'template' ORDER BY updated_time DESC",
            (auth.tenant_id,),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        cfg = json.loads(r["configuration"])
        extra = cfg.get("ngxTemplateMeta") or {}
        style_pack = extra.get("stylePack") or "hvac-hud-v1@1.0.0"
        out.append({
            "id": r["id"],
            "label": r["title"],
            "displayName": r["title"],
            "name": r["title"],
            "description": cfg.get("meta", {}).get("description", ""),
            "templateVersion": extra.get("templateVersion") or f"1.{int(r['revision'] or 1)}.0",
            "stylePack": style_pack,
            "packId": extra.get("packId") or style_pack.split("@")[0],
            "packVersion": extra.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0"),
            "hasModel": bool(extra.get("hasModel", True)),
            "glbObjectKey": extra.get("glbObjectKey") or f"scene-template/{auth.tenant_id}/{r['id']}/model.glb",
            "glb": {
                "objectKey": extra.get("glbObjectKey") or f"scene-template/{auth.tenant_id}/{r['id']}/model.glb",
                "fileName": extra.get("glbFileName") or "tianjiao.glb",
            },
            "revision": r["revision"],
            "interfaces": cfg.get("interfaces", []),
            "widgetCount": len(cfg.get("widgets", [])),
            "updatedTime": r["updated_time"],
        })
    return out


@router.get("/energy/customers/{customer_id}/default-scene")
def get_energy_customer_default_scene(
    customer_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """`guard-energy` `GET /api/energy/customers/{customerId}/default-scene` (`SceneStorageApi`)."""
    if auth.role == UserRole.CUSTOMER_USER and auth.customer_id != customer_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    with get_conn() as conn:
        cust = conn.execute("SELECT additional_info FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
        if not cust:
            return {"customerId": customer_id, "topologyId": None}
        info = json.loads(cust["additional_info"] or "{}")
        topo_id = info.get("defaultTopologyId")
    return {"customerId": customer_id, "topologyId": topo_id}


@router.put("/energy/customers/{customer_id}/default-scene")
def put_energy_customer_default_scene(
    customer_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    topology_id = str(payload.get("topologyId") or "").strip() or None
    with get_conn() as conn:
        cust = conn.execute("SELECT additional_info FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
        if not cust:
            raise HTTPException(status_code=404, detail=f"Customer '{customer_id}' not found")
        info = json.loads(cust["additional_info"] or "{}")
        info["defaultTopologyId"] = topology_id
        conn.execute("UPDATE customer SET additional_info = ? WHERE id = ?", (json.dumps(info, ensure_ascii=False), customer_id))
    return {"customerId": customer_id, "topologyId": topology_id}


@router.delete("/energy/customers/{customer_id}/default-scene")
def delete_energy_customer_default_scene(
    customer_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    with get_conn() as conn:
        cust = conn.execute("SELECT additional_info FROM customer WHERE id = ? AND tenant_id = ?", (customer_id, auth.tenant_id)).fetchone()
        if cust:
            info = json.loads(cust["additional_info"] or "{}")
            info.pop("defaultTopologyId", None)
            conn.execute("UPDATE customer SET additional_info = ? WHERE id = ?", (json.dumps(info, ensure_ascii=False), customer_id))
    return {"customerId": customer_id, "topologyId": None}


def _read_topology_attr(topology_id: str, attr_key: str, default_doc: Dict[str, Any]) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE' AND attribute_key = ?",
            (topology_id, attr_key),
        ).fetchone()
    if not row:
        return default_doc
    val = extract_typed_value(row)
    return val if isinstance(val, dict) else default_doc


def _write_topology_attr(topology_id: str, attr_key: str, doc: Dict[str, Any]) -> Dict[str, Any]:
    ts = now_ms()
    typed = split_typed_value(doc)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO attribute_kv
            (entity_type, entity_id, attribute_type, attribute_key, str_v, long_v, dbl_v, bool_v, json_v, last_update_ts)
            VALUES ('ASSET', ?, 'SERVER_SCOPE', ?, ?, ?, ?, ?, ?, ?)
            """,
            (topology_id, attr_key, typed["str_v"], typed["long_v"], typed["dbl_v"], typed["bool_v"], typed["json_v"], ts),
        )
    return doc


@router.get("/energy/topologies/{topology_id}/scene-widgets")
def get_energy_scene_widgets(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    saved = _read_topology_attr(topology_id, "sceneWidgets", {})
    if saved and isinstance(saved.get("widgets"), list) and len(saved["widgets"]) > 0:
        return saved
    from app.routers.tb_energy_ngx import build_default_ngx_scene_widgets
    return build_default_ngx_scene_widgets(topology_id, auth)


@router.put("/energy/topologies/{topology_id}/scene-widgets")
def put_energy_scene_widgets(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    return _write_topology_attr(topology_id, "sceneWidgets", payload)


@router.get("/energy/topologies/{topology_id}/scene-bindings")
def get_energy_scene_bindings(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    return _read_topology_attr(topology_id, "sceneBindings", {"schemaVersion": "1.0.0", "bindings": []})


@router.put("/energy/topologies/{topology_id}/scene-bindings")
def put_energy_scene_bindings(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    return _write_topology_attr(topology_id, "sceneBindings", payload)


@router.get("/energy/topologies/{topology_id}/scene-jumps")
def get_energy_scene_jumps(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    return _read_topology_attr(topology_id, "sceneJumps", {"jumps": []})


@router.put("/energy/topologies/{topology_id}/scene-jumps")
def put_energy_scene_jumps(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    return _write_topology_attr(topology_id, "sceneJumps", payload)


# =============================================================================
# 7. ThingsBoard Native Tenant Customers Lookup (`/api/tenant/customers`)
# =============================================================================


@router.get("/tenant/customers")
def list_tenant_customers(
    customerTitle: Optional[str] = Query(default=None),
    pageSize: int = Query(default=100, ge=1, le=500),
    page: int = Query(default=0, ge=0),
    textSearch: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Any:
    """
    ThingsBoard native `/api/tenant/customers`:
    - With `customerTitle`: ThingsBoard `getTenantCustomer` exact lookup.
    - Otherwise: ThingsBoard `PageData<Customer>` pagination.
    """
    if customerTitle is not None:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM customer WHERE tenant_id = ? AND title = ?",
                (auth.tenant_id, customerTitle.strip()),
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Customer '{customerTitle}' not found")
        return _tb_customer_payload(row)

    return list_customers(pageSize=pageSize, page=page, textSearch=textSearch, auth=auth)
