from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class EntityType(str, Enum):
    TENANT = "TENANT"
    CUSTOMER = "CUSTOMER"
    ASSET = "ASSET"
    DEVICE = "DEVICE"
    DASHBOARD = "DASHBOARD"


class AttributeScope(str, Enum):
    SERVER_SCOPE = "SERVER_SCOPE"
    SHARED_SCOPE = "SHARED_SCOPE"
    CLIENT_SCOPE = "CLIENT_SCOPE"


class DashboardKind(str, Enum):
    TEMPLATE = "template"
    INSTANCE = "instance"
    MIRROR = "mirror"


class UserRole(str, Enum):
    TENANT_ADMIN = "TENANT_ADMIN"
    CUSTOMER_USER = "CUSTOMER_USER"


class AuthContext(BaseModel):
    """Simulated ThingsBoard multi-tenant / customer auth context."""

    role: UserRole = UserRole.TENANT_ADMIN
    tenant_id: str = "tenant-001"
    customer_id: Optional[str] = None
    actor: str = "tenant-admin@tianjiao.local"


class TenantOut(BaseModel):
    id: str
    title: str
    created_time: int
    additional_info: Dict[str, Any] = Field(default_factory=dict)


class CustomerOut(BaseModel):
    id: str
    tenant_id: str
    title: str
    additional_info: Dict[str, Any] = Field(default_factory=dict)


class AssetProfileOut(BaseModel):
    id: str
    tenant_id: str
    name: str
    default_rule_chain_id: Optional[str] = None
    description: Optional[str] = None


class DeviceProfileOut(BaseModel):
    id: str
    tenant_id: str
    name: str
    type: str
    transport_type: str


class AssetOut(BaseModel):
    id: str
    tenant_id: str
    customer_id: Optional[str] = None
    asset_profile_id: str
    name: str
    type: str
    label: Optional[str] = None


class DeviceOut(BaseModel):
    id: str
    tenant_id: str
    customer_id: Optional[str] = None
    device_profile_id: str
    name: str
    type: str
    label: Optional[str] = None


class RelationOut(BaseModel):
    from_id: str
    from_type: EntityType
    to_id: str
    to_type: EntityType
    relation_type_group: str = "COMMON"
    relation_type: str = "Contains"
    additional_info: Dict[str, Any] = Field(default_factory=dict)


class AssetTreeNode(BaseModel):
    id: str
    entity_type: EntityType
    name: str
    type: str
    label: Optional[str] = None
    customer_id: Optional[str] = None
    attributes: Dict[str, Any] = Field(default_factory=dict)
    children: List["AssetTreeNode"] = Field(default_factory=list)


AssetTreeNode.model_rebuild()


class AttributeKVIn(BaseModel):
    key: str
    value: Any


class AttributeKVOut(BaseModel):
    key: str
    value: Any
    lastUpdateTs: int


class TelemetryPoint(BaseModel):
    ts: int
    value: Any


class DashboardSummaryOut(BaseModel):
    id: str
    tenant_id: str
    customer_id: Optional[str] = None
    title: str
    kind: DashboardKind
    readonly: bool
    source_template_id: Optional[str] = None
    revision: int
    updated_time: int


class DashboardDetailOut(DashboardSummaryOut):
    configuration: Dict[str, Any]


class CloneDashboardRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    customer_id: str = Field(..., min_length=1)
    active_scene_id: Optional[str] = None


class SnapshotOut(BaseModel):
    id: str
    dashboard_id: str
    tenant_id: str
    snapshot_type: str
    payload: Dict[str, Any]
    desensitized: bool
    created_time: int


class RevisionOut(BaseModel):
    id: str
    dashboard_id: str
    revision: int
    patch_json: List[Dict[str, Any]]
    snapshot_before: Dict[str, Any]
    actor: str
    summary: str
    created_time: int
