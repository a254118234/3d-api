from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FORBIDDEN_SCRIPT_KEYS = {
    "script",
    "scripts",
    "code",
    "js",
    "javascript",
    "eval",
    "function",
    "onClickJs",
    "playcanvasScript",
    "handlerCode",
}


def _assert_no_embedded_scripts(obj: Any, path: str = "$") -> None:
    """Enforce Hard Constraint #2: 100% pure declarative JSON, zero hardcoded scripts."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if path == "dashboard.ngxTemplateMeta.textFiles" and str(k).lower().endswith((".md", ".txt")):
                # Documentation Markdown/TXT files in template packages legitimately mention `<script>` in governance rules
                continue
            if k in FORBIDDEN_SCRIPT_KEYS:
                raise ValueError(f"Forbidden imperative script key '{k}' at {path}.{k}")
            _assert_no_embedded_scripts(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_embedded_scripts(item, f"{path}[{idx}]")
    elif isinstance(obj, str):
        lower = obj.lower()
        if "<script" in lower or "javascript:" in lower:
            raise ValueError(f"Forbidden script payload detected at {path}")


class DashboardMeta(BaseModel):
    id: str
    name: str
    kind: Literal["template", "instance", "mirror"]
    readonly: bool
    revision: int = Field(ge=1)
    sourceTemplateId: Optional[str] = None
    assetPolicy: Literal["pure-glb", "hybrid-3dgs-glb"] = "pure-glb"
    description: Optional[str] = None
    tags: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_readonly_template(self) -> "DashboardMeta":
        if self.kind in ("template", "mirror") and not self.readonly:
            raise ValueError(
                f"Dashboard with kind='{self.kind}' MUST have readonly=true (Hard Constraint #3)."
            )
        return self


class ScopeConfig(BaseModel):
    """Dynamic Asset Topology Scope (Site -> Sub-region / Group Asset)."""

    model_config = ConfigDict(extra="allow")
    siteId: Optional[str] = None
    siteName: Optional[str] = None
    rootAssetId: Optional[str] = None
    regionLabel: str = "全区总览"
    groupKind: Optional[Literal["area", "space", "item", "physical"]] = None


class RoleInterfaceSpec(BaseModel):
    """Template-level semantic slot contract (decoupled from concrete device IDs)."""

    role: str
    name: str
    deviceTypes: List[str] = Field(default_factory=list)
    multi: bool = True
    required: bool = False
    blocksCard: bool = False
    description: Optional[str] = None


class LayoutConfig(BaseModel):
    mode: Literal["grid", "free"] = "grid"
    cols: int = Field(default=24, ge=1, le=96)
    rowHeight: int = Field(default=32, ge=8, le=200)
    width: int = Field(default=1920, ge=320)
    height: int = Field(default=1080, ge=240)


class DashboardRuntime(BaseModel):
    layout: LayoutConfig = Field(default_factory=LayoutConfig)
    dataMode: Literal["demo", "real"] = "real"
    activeSceneId: str = "scene-park-001"


class RealBinding(BaseModel):
    id: str
    entityType: Literal["TENANT", "CUSTOMER", "ASSET", "DEVICE", "DASHBOARD"]
    entityId: str
    keys: List[str] = Field(default_factory=list)
    alias: Optional[str] = None
    role: Optional[str] = None


class DashboardDataSources(BaseModel):
    realBindings: List[RealBinding] = Field(default_factory=list)
    roleBindings: Dict[str, List[str]] = Field(default_factory=dict)
    demoSnapshotRef: str = "data/demo_snapshot.json"
    historyWindowMs: int = Field(default=7_200_000, ge=60_000)
    timeOffsetMs: int = 0


class CameraPose(BaseModel):
    position: Tuple[float, float, float] = (0.0, 25.0, 45.0)
    target: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    fov: float = Field(default=45.0, ge=15.0, le=120.0)


class ProxyJumpAction(BaseModel):
    """Declarative click action for a 3D Spatial Proxy (zero hardcoded scripts)."""

    type: Literal["none", "focus_only", "switch_scene", "navigate_dashboard"] = "focus_only"
    targetDashboardId: Optional[str] = None
    targetSceneId: Optional[str] = None
    targetAssetId: Optional[str] = None


class SpatialProxy(BaseModel):
    id: str
    entityType: Literal["ASSET", "DEVICE"]
    entityId: str
    label: str
    role: Optional[str] = None
    shape: Literal["box", "sphere", "mesh"] = "box"
    position: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: Tuple[float, float, float] = (2.0, 2.0, 2.0)
    focusCamera: Optional[CameraPose] = None
    onClickAction: Optional[ProxyJumpAction] = None


class SceneOverlay(BaseModel):
    id: str
    entityId: str = ""
    role: Optional[str] = None
    telemetryKey: str
    label: str
    unit: str = ""
    anchor: Tuple[float, float, float] = (0.0, 3.0, 0.0)
    alarmThreshold: Optional[float] = None


class HitVolumeSpec(BaseModel):
    """Invisible 3D spatial hit-volume for 3DGS / Hybrid scenes (zero floating bubble pins)."""

    id: str
    label: str
    min: Tuple[float, float, float] = (-0.8, -0.5, -0.8)
    max: Tuple[float, float, float] = (0.8, 0.8, 0.8)
    action: Literal["role_drawer", "campus_bldg", "scene_jump"] = "role_drawer"
    hmiRole: Optional[str] = None
    hmiIndex: int = 0
    targetDashboardId: Optional[str] = None
    hex: str = "#38bdf8"


class Scene3DItem(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    assetId: str
    name: str
    modelType: Literal["splat", "glb"] = "glb"
    splatUrl: str = ""
    modelUrl: Optional[str] = None
    camera: CameraPose = Field(default_factory=CameraPose)
    spatialProxies: List[SpatialProxy] = Field(default_factory=list)
    hitVolumes: List[HitVolumeSpec] = Field(default_factory=list)
    overlays: List[SceneOverlay] = Field(default_factory=list)
    viewPresets: List[Dict[str, Any]] = Field(default_factory=list)
    floorSliceEnabled: bool = False
    campusEnv: Optional[Dict[str, Any]] = None
    plantEnv: Optional[Dict[str, Any]] = None


class Scene3DConfig(BaseModel):
    activeSceneId: str
    lruMaxScenes: int = Field(default=3, ge=1, le=16)
    scenes: List[Scene3DItem] = Field(default_factory=list)


class WidgetLayout(BaseModel):
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(ge=1)
    h: int = Field(ge=1)
    zIndex: int = 1


class WidgetConfig(BaseModel):
    id: str
    type: str
    title: str
    slot: Literal["left", "right", "center"] = "left"
    layout: WidgetLayout
    dataSourceIds: List[str] = Field(default_factory=list)
    roleBindings: List[str] = Field(default_factory=list)
    props: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("props")
    @classmethod
    def check_props_declarative(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        _assert_no_embedded_scripts(v, "widget.props")
        return v


class DashboardConfig(BaseModel):
    """Top-level pure declarative JSON Schema for 3d-ngx dashboards."""

    model_config = ConfigDict(extra="allow")
    schemaVersion: str = "2.0.0"
    meta: DashboardMeta
    scope: ScopeConfig = Field(default_factory=ScopeConfig)
    interfaces: List[RoleInterfaceSpec] = Field(default_factory=list)
    runtime: DashboardRuntime
    dataSources: DashboardDataSources
    scene3d: Scene3DConfig
    widgets: List[WidgetConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_declarative_and_references(self) -> "DashboardConfig":
        _assert_no_embedded_scripts(self.model_dump(), "dashboard")
        scene_ids = {s.id for s in self.scene3d.scenes}
        if scene_ids and self.runtime.activeSceneId not in scene_ids:
            raise ValueError(
                f"runtime.activeSceneId '{self.runtime.activeSceneId}' not found in scene3d.scenes"
            )
        widget_ids = [w.id for w in self.widgets]
        if len(widget_ids) != len(set(widget_ids)):
            raise ValueError("Duplicate widget IDs detected in dashboard.widgets")
        return self


# --- RFC 6902 JSON Patch & AI Studio Models ---


class JsonPatchOp(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    op: Literal["add", "remove", "replace", "move", "copy", "test"]
    path: str = Field(..., pattern=r"^/.*")
    value: Any = None
    from_path: Optional[str] = Field(default=None, alias="from")


class PatchPreviewRequest(BaseModel):
    patch: List[JsonPatchOp]
    summary: str = "Manual / AI proposed patch"


class PatchPreviewResponse(BaseModel):
    dashboard_id: str
    valid: bool
    errors: List[str] = Field(default_factory=list)
    current_revision: int
    proposed_revision: int
    diff: List[Dict[str, Any]] = Field(default_factory=list)
    preview_config: Optional[Dict[str, Any]] = None


class PatchApplyRequest(BaseModel):
    patch: List[JsonPatchOp]
    summary: str = Field(..., min_length=1, max_length=240)
    expected_revision: Optional[int] = None
    confirmed: bool = Field(
        default=False,
        description="Must be explicitly true to pass the AI Confirmation Gate (Hard Constraint #4).",
    )


class PatchApplyResponse(BaseModel):
    dashboard_id: str
    revision: int
    revision_id: str
    summary: str
    configuration: Dict[str, Any]


class RollbackRequest(BaseModel):
    target_revision: int = Field(..., ge=1)
    reason: str = "User requested rollback"


class VfsTreeNode(BaseModel):
    path: str
    name: str
    kind: Literal["dir", "file"]
    children: Optional[List["VfsTreeNode"]] = None


VfsTreeNode.model_rebuild()


class VfsFileResponse(BaseModel):
    dashboard_id: str
    vfs_path: str
    readonly: bool
    revision: int
    content: Any


class VfsWriteRequest(BaseModel):
    content: Any
    summary: str = "VFS file update"
    confirmed: bool = True


class AiProposalRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=2000)
    vfs_focus_path: Optional[str] = None


class AiProposalResponse(BaseModel):
    dashboard_id: str
    summary: str
    rationale: str
    patch: List[JsonPatchOp]
    valid: bool
    validation_errors: List[str] = Field(default_factory=list)
    diff: List[Dict[str, Any]] = Field(default_factory=list)
    preview_config: Optional[Dict[str, Any]] = None


class AiBuildRequest(BaseModel):
    """Unified Dual-Track AI Builder Request (L1 Declarative Patch + L2 Sandboxed Widget)."""

    prompt: str = Field(..., min_length=1, max_length=2000)
    track: Literal["auto", "l1_patch", "l2_widget"] = "auto"
    slot: str = "auto"


class PromoteTemplateRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = None


class DesensitizePublishRequest(BaseModel):
    mirror_title: Optional[str] = None
    perturbation_ratio: float = Field(default=0.08, ge=0.01, le=0.35)
    site_alias_prefix: str = "示范能源园区"


class DesensitizePublishResponse(BaseModel):
    source_dashboard_id: str
    mirror_dashboard_id: str
    mirror_title: str
    snapshot_id: str
    desensitized_entity_map: Dict[str, str]
    readonly: bool = True
    kind: Literal["mirror"] = "mirror"
