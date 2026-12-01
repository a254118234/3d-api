from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from app.db import (
    build_declarative_compressor_diag_widgets,
    build_declarative_hvac_pq_widgets,
    build_declarative_hydronic_antifreeze_widgets,
    extract_typed_value,
    get_conn,
    get_db_path,
    now_ms,
    split_typed_value,
)
from app.models.tb_models import AuthContext, UserRole
from app.routers.tb_core import get_auth_context, require_tenant_admin
from app.services.topology_service import (
    INTERNAL_SYSTEM_ASSET_TYPES,
    auto_bind_instance_to_topology,
    build_dashboard_runtime_context,
    display_name_of,
    get_customer_sites_with_regions,
)

router = APIRouter(prefix="/api", tags=["Guard-Energy & 3D-NGX Native Scene/Topology APIs"])

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR") or Path(__file__).resolve().parents[3])
NGX_REPO_DIR = Path(os.environ.get("NGX_REPO_DIR") or (WORKSPACE_DIR / "3d-ngx"))
CAMPUS_GLB_PATH = NGX_REPO_DIR / "apps" / "web" / "public" / "models" / "shanxi_5th_hospital.glb"
CHILLER_GLB_PATH = NGX_REPO_DIR / "apps" / "web" / "public" / "models" / "tianjiao.glb"
DEFAULT_GLB_PATH = CHILLER_GLB_PATH


def _resolve_builtin_glb_path(hint: str) -> Path:
    h = hint or ""
    if "sx5h_real_campus" in h or "sx5h-real-campus" in h:
        p = NGX_REPO_DIR / "apps" / "web" / "public" / "models" / "sx5h_real_campus.glb"
        if p.exists():
            return p
    if "sx5h_basement_plant" in h or "sx5h-basement" in h:
        p = NGX_REPO_DIR / "apps" / "web" / "public" / "models" / "sx5h_basement_plant.glb"
        if p.exists():
            return p
    if any(k in h for k in ("shanxi_5th_hospital", "sx5h-campus", "tianjiao-campus", "campus")):
        return CAMPUS_GLB_PATH if CAMPUS_GLB_PATH.exists() else DEFAULT_GLB_PATH
    return CHILLER_GLB_PATH

STYLE_PACKS_CATALOG: Dict[str, Any] = {
    "packs": [
        {
            "packId": "hvac-hud-v1",
            "packVersion": "1.0.0",
            "stylePack": "hvac-hud-v1@1.0.0",
            "label": "风冷热泵机房 HUD 套装",
            "description": "冷热源水力管三态流速、主机运行状态环、工况判据浮层与自适应钢结构底座",
            "suitability": "风冷热泵机房 / 集中冷热站",
            "defaultBaseType": "steel-rail",
            "requireWeatherSite": False,
            "render": {
                "pipe": {"flowSpeed": 1.0, "idleOpacity": 0.42},
                "valve": {"openColor": "#22c55e", "closedColor": "#ef4444", "tintClosed": True},
                "device": {"statusRing": True, "staleFadeMs": 180000},
            },
        },
        {
            "packId": "campus-daynight-v1",
            "packVersion": "1.0.0",
            "stylePack": "campus-daynight-v1@1.0.0",
            "label": "园区全景昼夜联动套装",
            "description": "院区/科技园室外昼夜光照与环境干球温度联动展示",
            "suitability": "综合能源园区总览",
            "defaultBaseType": "none",
            "requireWeatherSite": True,
            "render": {
                "pipe": {"flowSpeed": 0.85, "idleOpacity": 0.5},
                "valve": {"openColor": "#38bdf8", "closedColor": "#64748b", "tintClosed": False},
                "device": {"statusRing": True, "staleFadeMs": 300000},
            },
        },
    ],
    "baseTypes": [
        {"code": "auto", "label": "自动适配", "hint": "风冷热泵主机采用减振钢结构导轨，水泵采用混凝土基座"},
        {"code": "steel-rail", "label": "钢结构减振导轨"},
        {"code": "concrete-pad", "label": "混凝土惰性台座"},
        {"code": "none", "label": "无附加底座"},
    ],
    "maxBytes": 48 * 1024 * 1024,
    "storeEnabled": True,
}

TOPOLOGY_VIEWS: List[Dict[str, Any]] = [
    {"code": "area", "label": "用能区域", "scopeLabel": "具体分区", "allLabel": "该场站下全部用能区域"},
    {"code": "physical", "label": "物理结构", "scopeLabel": "", "allLabel": "覆盖整个场站"},
    {"code": "item", "label": "冷热与配电分项", "scopeLabel": "具体分项", "allLabel": "该场站下全部分项"},
    {"code": "space", "label": "空间位置", "scopeLabel": "具体机房/楼宇", "allLabel": "该场站下全部空间位置"},
]


def _object_store_dir() -> Path:
    d = get_db_path().parent / "object_store"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_obj_file(object_key: str) -> Path:
    digest = hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:24]
    ext = Path(object_key).suffix or ".bin"
    return _object_store_dir() / f"{digest}{ext}"


def _template_card_from_row(row: Any, tenant_id: str, include_keys: bool = True) -> Dict[str, Any]:
    cfg = json.loads(row["configuration"] or "{}")
    meta = cfg.get("meta") or {}
    extra = cfg.get("ngxTemplateMeta") or {}
    tpl_id = row["id"]
    style_pack = extra.get("stylePack") or "hvac-hud-v1@1.0.0"
    pack_id = extra.get("packId") or style_pack.split("@")[0]
    pack_ver = extra.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0")
    ver = extra.get("templateVersion") or f"1.{int(row['revision'] or 1)}.0"
    glb_key = extra.get("glbObjectKey") or f"scene-template/{tenant_id}/{tpl_id}/model.glb"
    glb_fname = extra.get("glbFileName") or ("shanxi_5th_hospital.glb" if "campus" in tpl_id else "tianjiao.glb")
    has_model = bool(extra.get("hasModel", True))
    asset_policy = str(extra.get("assetPolicy") or meta.get("assetPolicy") or "pure-glb")
    card: Dict[str, Any] = {
        "id": tpl_id,
        "label": row["title"],
        "displayName": row["title"],
        "name": row["title"],
        "description": meta.get("description") or "基于风冷热泵手册标准点位与语义角色构建的可复用三维场景模板",
        "templateVersion": ver,
        "assetPolicy": asset_policy,
        "stylePack": style_pack,
        "packId": pack_id,
        "packVersion": pack_ver,
        "hasModel": has_model,
        "glbFileName": glb_fname,
        "sourceTemplateId": row["source_template_id"],
        "revision": row["revision"],
        "interfaces": cfg.get("interfaces", []),
        "widgetCount": len(cfg.get("widgets", [])),
        "updatedTime": row["updated_time"],
    }
    if include_keys and has_model:
        card["glbObjectKey"] = glb_key
        card["glb"] = {"objectKey": glb_key, "fileName": glb_fname}
        if extra.get("styleFiles"):
            card["styleFiles"] = extra["styleFiles"]
    return card


CHILLER_TEMPLATE_PACK_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "template-packs" / "tpl-chiller-unit"

CHILLER_PACK_ORDERED_FILES: List[str] = [
    "PROMPT-模板提示词.md",
    "GOVERNANCE-权限与开发边界.md",
    "SKILL.md",
    "README-母本.md",
    "references/layout-spec.md",
    "references/pipeline-pitfalls.md",
    "references/bootstrap-checklist.md",
    "models/天骄科技园.md",
    "models/冷热源机房.md",
    "scada3d-seed.json",
    "template.json",
    "binding-plan.json",
    "scene-form.json",
    "object-binding.json",
    "gaps.json",
    "unit-manual-2026-04.md",
    "manifest.json",
]

SHARED_V3_INCREMENTAL_SPEC = """
## 增量演进规范汇总（v3.0 全量特性基线）

### 1. 纯 GLB 零扎点直交互体系（Zero Floating Pins）
- **全面移除 3D 悬浮扎点**：院区总览（`shanxi_5th_hospital.glb`）与冷热机柜组（`tianjiao.glb`）的 `spatialProxies` 均固定为空数组 `[]`，三维视口内不渲染任何悬浮气泡标牌（已移除立式管道离心泵、模块机 1#/2# 及第五人民医院院区全部悬浮扎点）。
- **院区楼体指向高亮与点击联动**：基于子网格 8 角点世界坐标包围盒（`subBoxes`）窄相射线检测，院区全部 8 栋建筑单体（`Bldg_*`）支持鼠标悬停整栋脉冲发光高亮、地面三维投影虚线选框、楼顶轻量化悬浮铭牌及直接点击：
  - 点击 `Bldg_HVAC_冷热源风冷热泵机房`：触发 **3000ms 无声 WebGL2 过场动画**下钻进入二级冷热机柜组场景。
  - 点击 `Bldg_HYD_板式换热与水力输配站`：相机平滑聚焦并展开循环水泵组运行遥测与控制抽屉。
  - 点击其余 6 栋医疗/住院/门诊楼宇：相机平滑聚焦并打开楼宇冷热负荷分摊、总供回水温差 ΔT、`[⌖ 单体隔离]` 与二级机房跳转抽屉；点击空白画布自动收起抽屉。
- **机房设备直接点击检视**：冷热机柜组内的模块式风冷热泵、立式管道离心泵、定压补水装置直接通过鼠标指向高亮与点击三维设备网格打开详情抽屉，支持 `[⌖ 单体隔离]` 独立检视单台设备。

### 2. 风机水平中心自转与故障红色停转闭环
- **水平中心轴旋转**：机柜顶部轴流风机（`_fan` / `fan` 网格）围绕自身局部几何中心水平 Y 轴做平移归零矩阵旋转 `T(center) · R_y(θ) · T(-center)`，消除竖直翻滚与偏心公转。
- **状态与转速、色彩强绑定**：`running` 运行态匀速旋转；`stopped` / `standby` 停止或待机态立即停止转动；`fault` / `alarm` 故障态立即停转并叠加高对比度红色故障发光材质（`#EF4444`）。

### 3. 管道轴向水流着色器与独立水流开关
- **贴面轴向流动箭头**：隐藏 `_flow` 实体白锥网格，基于管道主轴投影纹理坐标 `uv.u` 在片元着色器中生成高对比度 V 型轴向流动脉冲箭头（供水红 `#C8312C`、回水蓝 `#3E7CA6`）。
- **独立控制开关**：视口工具条提供 `[⇢ 水流]` 独立开关，仅控制管道流动相位启停，与主机运行状态解耦，并兼容 `[实体 | 透明 | 剖面]` 三态切换。

### 4. 三维大气天穹与全息罗盘舞台画布（4 套主题）
- **立体空间画布**：采用 WebGL2 真三维透视大气天穹着色器（`skyProg`）搭配贴合模型底面下方的半透明全息工程蓝图网格与 72 刻度方位罗盘底座（`stageProg`），不铺设遮挡视线的实心地坪板，PBR 半球环境光随主题实时同步。
- **四套内置主题**：支持一键切换 `🌌 星穹蓝图 (blueprint)`、`🌅 晨曦天际 (dawn)`、`✨ 极光深空 (aurora)`、`🏛 冰川展厅 (studio)`。

### 5. 六套完全静音（Zero Audio）游戏级过场动画
- **全程无声设计**：所有过场动画彻底移除音频合成器（零 `AudioContext` 音效输出），切换过程保持 100% 安静无干扰。
- **3 套游戏级三维城市破雾激光过场 + 3 套 AIoT 智能装配过场（3000ms）**：
  1. `🏙 城市迷雾·青电裂空 (city-cyan-rift)`：三维城市建筑群剪影笼罩动态体积迷雾，不规则弯曲青色高能激光束横扫裂空、驱散浓雾揭示目标场景。
  2. `🌆 城市迷雾·赤焰曲光 (city-crimson-arc)`：暮色三维城市迷雾中多道非对称曲率赤金激光弧光交错破雾。
  3. `🌃 城市迷雾·翡翠涡流 (city-emerald-vortex)`：暗夜三维都市迷雾配合翡翠量子弯曲光束旋涡散雾。
  4. `⚡ 量子蓝图装配 (quantum-assembly)`、`💠 晶格全息重构 (crystal-holo)`、`🔥 热能流场汇聚 (thermal-flux)`。
  - 视口右下角内置 `🎬 过场` 快捷选择与即时预览入口。

### 6. 模板库 4 字精简按钮、新建直传 GLB 与缩略图弹窗选模
- **按钮文案 ≤ 4 字**：模板库卡片操作按钮统一采用 `📂 文件`、`🚀 预览`、`🧬 派生` 等 4 字以内短词，单行紧凑排列不换行。
- **新建大屏直传模型与弹窗选模**：新建客户可视化大屏支持直接上传本地 `.glb` 二进制模型注册入平台模型目录（自动拦截 `.splat`/`.ply`），并通过弹出框展示带高清缩略图预览的模板卡片列表。
"""


def _build_template_prompt_spec_md(tpl_title: str, is_chiller: bool) -> str:
    scene_scope = (
        "二级精益机房场景（`tianjiao.glb`，9 台模块式风冷热泵 + 立式管道离心泵组 + 供回水集分水器管网）"
        if is_chiller
        else "一级医院院区总览场景（`shanxi_5th_hospital.glb`，8 栋院区医疗与机房单体建筑 + 室外冷热供回水干管）"
    )
    interaction_block = (
        """- **三维交互方式（零悬浮扎点）**：
  - `spatialProxies: []`，不生成立式管道离心泵、模块机 1#、模块机 2# 等任何悬浮气泡扎点。
  - 鼠标悬停设备网格触发脉冲高亮与设备悬浮简卡；直接点击模块机、离心泵或补水设备网格展开右侧实时遥测、手册 §18 故障码诊断与远程启停抽屉，支持 `[⌖ 单体隔离]`。
- **风机与管道动态表现**：
  - 顶部轴流风机围绕自身几何中心水平 Y 轴旋转；运行态转动、停止态停转、故障态停转并呈 `#EF4444` 红色发光告警。
  - 管道采用轴向 `uv.u` V 型流动着色器与 `[⇢ 水流]` 独立开关，支持 `[实体 | 透明 | 剖面]` 渲染模式。"""
        if is_chiller
        else """- **三维交互方式（零悬浮扎点 + 楼体直点）**：
  - `spatialProxies: []`，删除第五人民医院三维场景内全部悬浮扎点，视口保持干净通透。
  - 院区全部 8 栋 `Bldg_*` 楼体支持子网格 `subBoxes` 精准射线拾取：鼠标指向楼体时整栋建筑脉冲高亮、地面绘制三维透视虚线底座框并浮现楼宇铭牌；直接点击楼体执行业务动作：
    - 点击 `Bldg_HVAC_冷热源风冷热泵机房` → 触发 **3000ms 无声过场动画**下钻至「风冷热泵冷热机柜组」。
    - 点击 `Bldg_HYD_板式换热与水力输配站` → 聚焦水力站并打开循环水泵组运行抽屉。
    - 点击住院主楼/医技门诊楼等 6 栋医疗建筑 → 平滑聚焦相机并展开楼宇负荷分摊、总供回水温差 ΔT、`[⌖ 单体隔离]` 与机房下钻抽屉。
- **室外管网表现**：
  - `Pipe_HVAC_室外空调供回水管网` 区分供水红 `#C8312C` 与回水蓝 `#3E7CA6`，支持轴向水流脉冲与 `[⇢ 水流]` 独立开关。"""
    )
    return f"""# {tpl_title} · 模板提示词与全量设计规范 (PROMPT)

## 1. 场景定位与适用范围
- **目标场景**：{scene_scope}
- **核心架构边界**：100% 纯 `.glb` 三维几何模型驱动，禁用 `.splat` / `.ply` 高斯泼溅，3D 视口顶部不放置卡片切换横条，所有组件通过语义角色（`inlet_meter`、`heat_pump_units`、`circulating_pumps`）自动绑定设备点位，零设备 UUID 硬编码。

## 2. 三维视口交互与动效标准
{interaction_block}

## 3. 空间大气画布与无声游戏级过场标准
- **空间画布主题（4 套）**：采用 WebGL2 三维透视大气天穹（`skyProg`）+ 半透明全息工程蓝图与 72 刻度方位罗盘底座（`stageProg`），内置 `🌌 星穹蓝图`、`🌅 晨曦天际`、`✨ 极光深空`、`🏛 冰川展厅` 四套主题一键切换。
- **无声三维过场（6 套 · Zero Audio）**：场景跳转全程静音无声（不创建音频上下文，无任何背景音效），内置 3 套游戏级「三维城市迷雾 + 不规则弯曲激光破雾」过场（`city-cyan-rift` 青电裂空、`city-crimson-arc` 赤焰曲光、`city-emerald-vortex` 翡翠涡流）与 3 套 AIoT 智能装配过场（`quantum-assembly`、`crystal-holo`、`thermal-flux`），时长 3000ms。

## 4. 模板库与新建大屏工作流规范
- **模板卡片紧凑按钮**：卡片按钮文案统一不超过 4 个字符（`📂 文件`、`🚀 预览`、`🧬 派生`），保证窄卡片下不换行。
- **模型上传与弹窗选模**：新建客户可视化大屏支持直接上传本地 `.glb` 模型至平台模型目录，并通过带高清缩略图的弹出框模板卡列表选择母本。

## 5. AI Studio 双轨扩展提示词参考（声明式主题词）
- **L1 声明式布局编排主题**：
  - 水力侧温差 ΔT（2.8~8.0°C）、板换水侧压降（40~85 kPa）与冬季防冻裕度监测卡片组编排
  - 进线电能质量（YDPQ200 三相电压不平衡度、电流谐波 THD）与主机群负荷对比卡片编排
- **L2 隔离沙箱微件定制主题**：
  - 涡旋压缩机排气过热度（排气温度 ≤96°C）与变频驱动 IPM 温升包络诊断微件
  - 手册 §18 故障码自动联查与 Modbus 40057/40054 远程复位闭环微件
  - 医院分楼宇冷热负荷分摊对比与峰谷电价实时电费折算微件
"""


GOVERNANCE_BOUNDARY_SPEC_MD = """# 跨模型协作、权限边界与模板实例化开发规范 (GOVERNANCE v3.0)

## 1. 唯一运行主平台与跨模型交接总则
- **唯一活跃主平台**：`http://127.0.0.1:8090/`（仓库目录 `/Volumes/Data/workspace/3d-api`，承载完整 FastAPI 后端与 `app/static/index.html` WebGL2 数字孪生工作台）。
- **静态资产共享库**：`/Volumes/Data/workspace/3d-ngx` 仅提供共享 `.glb` 模型与 `template-packs/` 静态文件，不再作为 `:5173` 前端主入口启动，且 `3d-ngx/apps/web/vite.config.ts` 保持冻结不可修改。
- **无缝交接入口**：外部开发工具（DeepSeek、WorkBuddy、Codewhale、Cursor 等）介入时，直接读取工作区根 `AGENTS.md`、`3d-api/AGENTS.md`、`3d-api/docs/ARCHITECTURE-AND-BOUNDARIES.md`、`3d-api/docs/TEMPLATE-INSTANTIATION-PLAYBOOK.md` 及本模板包 `PROMPT-模板提示词.md` / `GOVERNANCE-权限与开发边界.md`。

## 2. 四类角色权限矩阵（RBAC 与 AI 边界）
| 角色标识 | 典型主体 | 允许的操作范围 | 禁止越权的红线 |
| --- | --- | --- | --- |
| `CUSTOMER_USER` | 医院/园区运行值班员 (`customer@126.com`) | 查看本客户授权场站三维实例、实时遥测、楼体/设备抽屉与历史回放 | 禁止访问 `/api/ai-studio/*`、禁止修改模板或实例布局、禁止上传/删除模型、禁止跨客户读取 |
| `TENANT_ADMIN` | 租户实施工程师 (`tenant@126.com`) | 上传 `.glb` 至平台目录、弹窗选择模板派生客户实例、执行 L1 补丁与 L2 沙箱微件编排、将成熟实例反向沉淀为新母本 | 禁止直接覆写 `readonly=1` 基线模板运行配置、禁止上传 `.splat/.ply`、禁止写入悬浮 3D 扎点 |
| `AI_STUDIO_AGENT` | 平台内置双轨构建器 (支持切换 DeepSeek 等模型) | 仅对客户实例 (`kind='instance'`) 生成 L1 RFC6902 Patch 预览或 L2 `overrides/*.js` 沙箱微件代码，经人工确认门控后落库 | 禁止绕过 `confirmed=true` 门控、禁止硬编码设备 UUID、禁止在 L2 微件访问 `window/document/fetch` |
| `CORE_ENGINE_DEV` | 平台核心研发与外部 AI 编程助手 | 按 `TEMPLATE-INSTANTIATION-PLAYBOOK.md` 演进模板契约或受控升级 L0 渲染/后端内核，修改后必跑 `scripts/verify_boundaries.py` | 禁止破坏双模板双实例纯净基线、禁止恢复 3D 扎点或过场音频、禁止泄露密钥或改动冻结配置 |

## 3. L0 / L1 / L2 三层架构与修改边界
1. **L0 平台内核层（受控保护区）**：
   - 范围：`app/static/index.html`（WebGL2 渲染管线、天穹与全息罗盘着色器、6 套无声过场、`subBoxes` 射线拾取）、`app/routers/*`、`app/services/*`、`app/db.py`。
   - 准则：**常规交付新客户、新医院或新机房项目时零修改 L0 代码**；仅当升级全平台通用渲染/交互能力时才按受控流程变更，并通过 `python scripts/verify_boundaries.py` 验收。
2. **L1 模板母本层（版本化契约区）**：
   - 范围：`tpl-sx5h-campus`、`tpl-chiller-unit` 及其 `PROMPT-模板提示词.md`、`SKILL.md`、`object-binding.json`、`scene-jumps.json`、`style-pack.json`。
   - 准则：数据库中母本 `readonly=1` 不可被实例补丁直接篡改；母本演进通过模板文件编辑接口或从验证通过的客户实例调用 `POST /api/ai-studio/topologies/{id}/promote-template` 升版沉淀。
3. **L2 客户实例层（日常交付工作区）**：
   - 范围：`inst-*` 客户三维大屏实例、`dashboard_revision`（L1 布局补丁栈）与 `dashboard_code_override`（L2 沙箱微件栈）。
   - 准则：所有客户个性化看板调整、卡片增删、机理诊断微件均在 L2 实例层完成，100% 绑定语义角色（`inlet_meter`、`heat_pump_units`、`circulating_pumps`）与标准点位字典，随时支持一键回滚。

## 4. 模板实例化标准 6 步流水线（无需改动内核）
1. **准备或上传纯 GLB 模型**：确认模型为原点归零的标准 `.glb`（严禁 `.splat/.ply`），在新建大屏弹窗直接上传至 `/api/energy/scene-catalog/upload` 或选用平台既有模型。
2. **弹窗缩略图选模**：通过高清缩略图模板选择器选定院区母本 `tpl-sx5h-campus` 或机房母本 `tpl-chiller-unit`。
3. **场站作用域与语义角色自动挂接**：调用 `POST /api/energy/topologies`（或一键派生），由 `auto_bind_instance_to_topology` 自动完成场站下设备角色绑定，保持 `spatialProxies: []` 零扎点。
4. **L1 声明式布局微调**：通过 `/api/ai-studio/topologies/{id}/patch/preview` → `apply` 调整左右玻璃栏卡片槽位与标题。
5. **L2 隔离沙箱微件扩展**：需要定制算法卡片时，在 `overrides/*.js` 编写纯 `export function render(ctx)` 模块，经 `validate_override_code` 11 项安全规则校验后挂载至实例，并可发布至租户微件库复用。
6. **验收与母本反哺**：核验楼体/设备直点、风机故障红光停转、轴向水流、大气画布与无声过场无误后交付客户；若具备行业通用价值，调用 `promote-template` 脱敏沉淀为新版本母本。
"""


def _load_chiller_template_pack_files(tpl_title: str = "风冷热泵冷热机柜组标准模板") -> Dict[str, str]:
    out: Dict[str, str] = {
        "PROMPT-模板提示词.md": _build_template_prompt_spec_md(tpl_title, is_chiller=True),
        "GOVERNANCE-权限与开发边界.md": GOVERNANCE_BOUNDARY_SPEC_MD,
    }
    if CHILLER_TEMPLATE_PACK_DIR.exists():
        for rel in CHILLER_PACK_ORDERED_FILES:
            if rel in {"PROMPT-模板提示词.md", "GOVERNANCE-权限与开发边界.md"}:
                continue
            fp = CHILLER_TEMPLATE_PACK_DIR / rel
            if fp.is_file():
                text = fp.read_text(encoding="utf-8")
                if rel == "SKILL.md" and "v3.0 全量特性基线" not in text:
                    text = text.rstrip() + "\n\n" + SHARED_V3_INCREMENTAL_SPEC.strip() + "\n"
                out[rel] = text
    return out


def _default_template_markdown_files(tpl_title: str, tpl_desc: str, template_id: str = "") -> Dict[str, str]:
    is_chiller = any(k in f"{template_id} {tpl_title}" for k in ("chiller", "机柜", "机组", "热泵")) and not any(
        k in f"{template_id} {tpl_title}" for k in ("医院", "院区", "campus")
    )
    req_md = f"""# {tpl_title} · 场景搭建需求说明

## 1. 监控对象与业务目标
- 聚焦风冷热泵冷热站群控运行状态、水侧进出水温差 ΔT（2.8~8.0°C）、板换压降（40~85 kPa）及冬季防冻裕度监控。
- {tpl_desc}

## 2. 核心标准点位口径
- 主机功率：`power_total` (kW)，负荷率：`load_rate` (%)
- 进/出水温度：`water_in_temp` / `water_out_temp` (°C)，换热温差：`water_delta_t_c` (°C)
- 压缩机与驱动：`discharge_temp_c` (≤96°C)、`discharge_pressure_kpa` (≤4200kPa)、`ipm_temp_c` (≤98°C)

## 3. 三维视口、画布与过场标准
- 零 3D 悬浮扎点（`spatialProxies: []`），楼体与机房设备全部采用鼠标指向高亮 + 直接点击网格交互。
- 风机水平中心自转且故障红色高亮停转；管道轴向 `uv.u` 水流箭头配独立 `[⇢ 水流]` 开关。
- 4 套三维大气天穹 + 全息罗盘底座画布主题；6 套 3000ms 全静音（Zero Audio）游戏级城市破雾激光与智能装配过场。
"""
    if is_chiller:
        pack_files = _load_chiller_template_pack_files(tpl_title)
        pack_files["requirements.md"] = req_md
        return pack_files

    prompt_md = _build_template_prompt_spec_md(tpl_title, is_chiller=False)
    skill_md = f"""---
name: campus-hvac-3d-showcase
description: 综合医院/园区级冷热源纯 GLB 零扎点楼体直点交互、三维大气画布与无声破雾过场标准规范
---

# {tpl_title} · 三维构建与 AI 双轨编排规范 (SKILL v3.0)

## 1. 架构与三维交互硬红线
1. **100% 纯 GLB 几何模型**：禁用 `.splat` / `.ply` 高斯泼溅资产；统一采用 1:500 CAD 重建的 `shanxi_5th_hospital.glb`，保持清晰建筑立面轮廓与低显存开销。
2. **零设备 UUID 硬编码**：所有卡片、楼宇抽屉与告警联动绑定语义角色（`inlet_meter`、`heat_pump_units`、`circulating_pumps`）与标准点位 `code`，派生新院区实例时由拓扑自动绑定器完成挂接。
3. **零 3D 扎点 + 全楼体指向高亮与直接点击**：三维场景 `spatialProxies` 固定为空数组 `[]`（删除院区全部悬浮扎点），3D 视口上方不堆叠横向场景切换卡片条；全部 8 栋 `Bldg_*` 单体建筑支持子网格 `subBoxes` 精准拾取、整栋脉冲高亮、地面三维虚线选框与直接点击（点击 `Bldg_HVAC_冷热源风冷热泵机房` 触发 **3000ms 全静音 WebGL2 三维城市破雾激光/智能装配过场**下钻至「风冷热泵冷热机柜组」；点击其余楼宇聚焦相机并展开分楼宇负荷与温差抽屉）。

## 2. 院区宏观监控指标体系
- **总进线与能效宏观层**：冷热站实时总有功功率 `power_total` (kW)、进线电压三相不平衡度、总供冷/供热负荷率 `load_rate` (%)、综合能效比 `cop`。
- **室外冷热干管水力层**：总供水温度 `water_out_temp` (°C)、总回水温度 `water_in_temp` (°C)、干管供回水温差 `water_delta_t_c` (标准包络 2.8~8.0°C)，干管支持供水红 `#C8312C` / 回水蓝 `#3E7CA6` 轴向水流动画与 `[⇢ 水流]` 独立开关。
- **分楼宇冷热供需与告警层**：11F 住院主楼、北翼综合楼、4F 弧形医技门诊楼、6 号医技综合楼、综合业务楼、1 号康复门诊主楼分区负荷分摊与单体隔离检视，微观压缩机/风机/阀门参数下钻至二级机柜组大屏查看。

## 3. AI 双轨构建（L1 + L2）准则
- **L1 声明式编排**：通过 RFC 6902 JSON Patch 调整左右悬浮玻璃栏槽位、角色绑定或标题，变更前生成 Diff 预览并写入版本回滚栈。
- **L2 隔离沙箱微件**：定制 ECharts 图表或 SVG 水力拓扑图时输出 ES Module 至 `sandbox="allow-scripts"` 隔离容器，通过 `postMessage` 只读接收标准遥测快照。

{SHARED_V3_INCREMENTAL_SPEC}
"""
    readme_md = f"""# {tpl_title} · 母本说明 (README v3.0)

本模板包为园区/医院总览级三维数字孪生母本（`campus-daynight-v1@1.0.0`），与二级机房母本 `tpl-chiller-unit`（`hvac-hud-v1@1.0.0`）组成完整的「院区零扎点楼体直点总览 → 3 秒无声游戏级城市破雾过场下钻 → 9 模块风冷热泵机柜组精益诊断」双层标准交付包。

## 母本目录结构
- `PROMPT-模板提示词.md`：汇集双场景零扎点直点交互、风机故障红光停转、轴向水流、4 套三维大气画布、6 套无声过场及弹窗选模的全量模板提示词规范
- `SKILL.md`：园区级纯 GLB 三维视觉红线、楼体拾取规范、语义角色与 AI 双轨构建准则
- `references/layout-spec.md`：左右悬浮毛玻璃栏 + 中央三维大气罗盘画布 + 4 字紧凑按钮规范
- `references/pipeline-pitfalls.md`：1:500 CAD 建筑白模归零、子网格 `subBoxes` 窄相射线拾取与轴向水流着色器避坑指南
- `references/bootstrap-checklist.md`：新医院实例派生、直传 GLB 模型、零扎点核验与无声过场验收清单
- `models/山西省第五人民医院院区.md`：`shanxi_5th_hospital.glb` 全部 10 个真实命名节点与点击交互映射表
- `template.json` / `scada3d-seed.json` / `binding-plan.json` / `object-binding.json` / `scene-jumps.json` / `style-pack.json`：完整声明式骨架与三维交互契约
- `dictionaries/core-dictionaries.json` & `dictionaries/fault-codes.json`：双工况诊断阈值字典与手册 §18 故障码映射
"""
    layout_spec_md = """# 院区总览三维大屏布局与视觉规范 (layout-spec v3.0)

1. **视口比例与零遮挡顶栏**：100vw × 100vh 全屏三维视口，左右悬浮玻璃栏各宽 `340px`（`backdrop-filter: blur(14px)`），视口顶部不设横向卡片切换条，视口内不渲染任何 2D/3D 悬浮扎点。
2. **三维大气天穹与全息罗盘舞台**：底层渲染 WebGL2 透视天穹渐变（`skyProg`）与贴合模型底面下方的 72 刻度全息工程蓝图罗盘（`stageProg`），支持 `blueprint`、`dawn`、`aurora`、`studio` 四套主题一键切换。
3. **模板库与新建弹窗规范**：模板库卡片按钮严格限制在 4 字以内（`📂 文件`、`🚀 预览`、`🧬 派生`）避免换行；新建大屏支持直接上传 `.glb` 模型并通过带高清缩略图的弹窗卡片选择器选定模板。
4. **左栏与右栏职责**：左栏承载全院冷热源总功率 KPI、进线电能质量（YDPQ200）监测与主机群状态；右栏承载室外供回水干管温差包络、按需滑出的楼体详情抽屉（含负荷分摊、`[⌖ 单体隔离]` 与二级机房跳转）。
"""
    pitfalls_md = """# 院区 CAD 转纯 GLB、楼体拾取与动效避坑指南 (pipeline-pitfalls v3.0)

1. **CAD 原点漂移归零**：DWG 施工图带大地坐标偏移时，导出 GLB 前须将院区几何中心平移至 `(0, 0, 0)`，防止深度缓冲精度不足引发屋顶与路面闪烁。
2. **L 形/弧形楼体窄相射线拾取（`subBoxes`）**：医院弧形医技楼与带裙房主楼的整体 AABB 包围盒会覆盖庭院空地，须对每个子网格计算世界变换后的 8 角点精确子包围盒（`subBoxes`）执行窄相射线检测，保证指向与点击严丝合缝。
3. **室外管网防闪烁与轴向水流**：供水红（`#C8312C`）与回水蓝（`#3E7CA6`）干管底面抬高 `≥0.18m`，水流箭头采用沿管轴 `uv.u` 片元着色器绘制并由 `[⇢ 水流]` 独立控制相位，隐藏任何 `_flow` 实体锥网格。
4. **二级机房风机旋转与过场静音**：机房轴流风机须做局部包围盒中心归零后再绕水平 Y 轴旋转，故障态置红并停转；过场动画严禁调用 Web Audio API 发声，确保全流程静音。
"""
    checklist_md = """# 新客户院区场景派生与交付验收清单 (bootstrap-checklist v3.0)

- [ ] 1. 在新建可视化大屏向导中选择已有纯 `.glb` 模型或直接上传本地 `.glb` 模型至平台模型目录
- [ ] 2. 打开带缩略图的弹窗模板卡列表选择 `tpl-sx5h-campus`，核验模板卡片按钮均为 4 字以内无换行
- [ ] 3. 确认派生实例 `spatialProxies` 为空数组 `[]`，院区与二级冷热机柜组三维画面均无悬浮扎点
- [ ] 4. 逐栋悬停并点击 8 栋 `Bldg_*` 建筑单体，验证整栋脉冲高亮、地面虚线框、楼宇负荷抽屉与 `[⌖ 单体隔离]` 正常
- [ ] 5. 切换 4 套三维空间大气画布主题（星穹蓝图/晨曦天际/极光深空/冰川展厅）及 `[⇢ 水流]` 独立开关验证渲染效果
- [ ] 6. 点击 `Bldg_HVAC_冷热源风冷热泵机房` 或右下角 `🎬 过场`，验证 6 套 3000ms 过场（含 3 套三维城市迷雾曲率激光破雾）画面流畅且 100% 静音无声
"""
    campus_model_md = """# 山西省第五人民医院院区 · 1:500 CAD 重建纯 GLB 模型规范

- **模型文件**：`/models/shanxi_5th_hospital.glb`（纯 GLB 几何与建筑立面材质，零高斯泼溅，零悬浮扎点）
- **原始图纸依据**：`提取自空调机房改造图纸.pdf`（1:500 总平面及室外空调冷热水管网改造图）
- **全部 10 个命名节点与直点交互映射**：
  - `Env_CampusGround`：院区硬化地面、绿化与环路基底（非交互背景层）
  - `Bldg_NW_11F住院主楼`：西北侧 11 层住院部主楼 → 指向高亮 + 点击展开住院冷热负荷与单体隔离抽屉
  - `Bldg_NE_北翼综合楼`：东北侧北翼综合医疗楼 → 指向高亮 + 点击展开楼宇负荷抽屉
  - `Bldg_Curve_4F弧形医技门诊楼`：中部 4 层弧形医技门诊核心楼 → 子网格 `subBoxes` 精准拾取 + 点击展开门诊负荷抽屉
  - `Bldg_MidE_6号医技综合楼`：中东侧 6 号医技综合楼 → 指向高亮 + 点击展开楼宇负荷抽屉
  - `Bldg_MidW_综合业务楼`：中西侧综合业务与行政保障楼 → 指向高亮 + 点击展开楼宇负荷抽屉
  - `Bldg_South_1号康复门诊主楼`：南侧 1 号康复门诊主楼 → 指向高亮 + 点击展开楼宇负荷抽屉
  - `Bldg_HVAC_冷热源风冷热泵机房`：室外模块化风冷热泵冷热源机站 → 指向青色脉冲高亮 + 点击直接触发 **3000ms 无声过场下钻**进入 `inst-sx5h-chiller`
  - `Bldg_HYD_板式换热与水力输配站`：板式换热器与二次水力输配泵站 → 指向高亮 + 点击聚焦并展开循环水泵控制抽屉
  - `Pipe_HVAC_室外空调供回水管网`：室外冷冻/采暖供回水干管（供水 `#C8312C` / 回水 `#3E7CA6`），支持轴向水流脉冲与 `[⇢ 水流]` 独立开关
"""
    return {
        "PROMPT-模板提示词.md": prompt_md,
        "GOVERNANCE-权限与开发边界.md": GOVERNANCE_BOUNDARY_SPEC_MD,
        "SKILL.md": skill_md,
        "README-母本.md": readme_md,
        "references/layout-spec.md": layout_spec_md,
        "references/pipeline-pitfalls.md": pitfalls_md,
        "references/bootstrap-checklist.md": checklist_md,
        "models/山西省第五人民医院院区.md": campus_model_md,
        "requirements.md": req_md,
    }


def _resolve_instance_scope(conn: Any, row: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    cid = row["customer_id"]
    scope = cfg.get("scope") or {}
    site_id = scope.get("siteId")
    site_name = scope.get("siteName")
    root_id = scope.get("rootAssetId")
    region_label = scope.get("regionLabel")

    if not site_id and cid:
        s_row = conn.execute(
            "SELECT id, name, label FROM asset WHERE customer_id = ? AND type = '综合能源园区' ORDER BY id LIMIT 1",
            (cid,),
        ).fetchone()
        if s_row:
            site_id = s_row["id"]
            site_name = display_name_of(s_row["label"], s_row["name"], s_row["id"])

    if not root_id:
        if "sub" in row["id"]:
            sub = conn.execute(
                "SELECT id, name, label FROM asset WHERE customer_id = ? AND type = '高压配电室' LIMIT 1",
                (cid,),
            ).fetchone()
            if sub:
                root_id = sub["id"]
                region_label = display_name_of(sub["label"], sub["name"], sub["id"])
        elif "pv" in row["id"]:
            pv = conn.execute(
                "SELECT id, name, label FROM asset WHERE customer_id = ? AND type = '空调末端楼宇' LIMIT 1",
                (cid,),
            ).fetchone()
            if pv:
                root_id = pv["id"]
                region_label = display_name_of(pv["label"], pv["name"], pv["id"])

    root_id = root_id or site_id or "asset-park-001"
    if not site_name and site_id:
        sr = conn.execute("SELECT name, label FROM asset WHERE id = ?", (site_id,)).fetchone()
        if sr:
            site_name = display_name_of(sr["label"], sr["name"], site_id)
    if not region_label and root_id:
        rr = conn.execute("SELECT name, label FROM asset WHERE id = ?", (root_id,)).fetchone()
        if rr:
            region_label = display_name_of(rr["label"], rr["name"], root_id)

    return {
        "siteId": site_id or root_id,
        "siteName": site_name or "冷热源综合场站",
        "rootId": root_id,
        "rootName": region_label or site_name or "全区总览",
    }


def _resolve_card_template_sync_fields(conn: Any, row: Any, extra: Dict[str, Any]) -> Dict[str, Any]:
    src_tpl_id = row["source_template_id"]
    synced_rev = int(extra.get("sourceTemplateRevision") or 1)
    if not src_tpl_id or row["kind"] != "instance":
        return {
            "sourceTemplateRevision": synced_rev,
            "latestTemplateRevision": synced_rev,
            "latestTemplateVersion": extra.get("templateVersion") or "1.0.0",
            "templateUpgradeAvailable": False,
        }
    tpl_r = conn.execute(
        "SELECT revision, configuration FROM dashboard WHERE id = ? AND kind = 'template'",
        (src_tpl_id,),
    ).fetchone()
    if not tpl_r:
        return {
            "sourceTemplateRevision": synced_rev,
            "latestTemplateRevision": synced_rev,
            "latestTemplateVersion": extra.get("templateVersion") or "1.0.0",
            "templateUpgradeAvailable": False,
        }
    latest_rev = int(tpl_r["revision"] or 1)
    try:
        tcfg = json.loads(tpl_r["configuration"] or "{}")
        latest_ver = str((tcfg.get("ngxTemplateMeta") or {}).get("templateVersion") or f"1.{latest_rev}.0")
    except Exception:
        latest_ver = f"1.{latest_rev}.0"
    return {
        "sourceTemplateRevision": synced_rev,
        "latestTemplateRevision": latest_rev,
        "latestTemplateVersion": latest_ver,
        "templateUpgradeAvailable": latest_rev > synced_rev,
    }


def _topology_card_from_dashboard_row(conn: Any, row: Any) -> Dict[str, Any]:
    cfg = json.loads(row["configuration"] or "{}")
    extra = cfg.get("ngxTopologyMeta") or {}
    scope_obj = cfg.get("scope") or {}
    sc = _resolve_instance_scope(conn, row, cfg)
    tid = row["tenant_id"]
    did = row["id"]
    style_pack = extra.get("stylePack") or "hvac-hud-v1@1.0.0"
    pack_id = extra.get("packId") or style_pack.split("@")[0]
    pack_ver = extra.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0")
    roots = extra.get("roots") or [sc["rootId"]]
    root_names = extra.get("rootNames") or [sc["rootName"]]
    eff_site_id = extra.get("siteId") or sc["siteId"]
    eff_site_name = extra.get("siteName") or sc["siteName"]
    eff_group_kind = str(extra.get("groupKind") or scope_obj.get("groupKind") or extra.get("viewType") or ("space" if "chiller" in did else "area"))
    eff_view_type = str(extra.get("viewType") or eff_group_kind)
    eff_asset_policy = str(extra.get("assetPolicy") or (cfg.get("meta") or {}).get("assetPolicy") or "pure-glb")
    default_glb_file = "shanxi_5th_hospital.glb" if "campus" in did else "tianjiao.glb"
    glb_obj = extra.get("glb") or {
        "objectKey": f"topology/{tid}/{did}/{default_glb_file}",
        "fileName": default_glb_file,
        "url": f"/models/{default_glb_file}",
    }
    return {
        "id": did,
        "name": row["title"],
        "siteId": eff_site_id,
        "siteName": eff_site_name,
        "viewType": eff_view_type,
        "groupKind": eff_group_kind,
        "assetPolicy": eff_asset_policy,
        "platform": {
            "topologyId": did,
            "siteId": eff_site_id,
            "siteName": eff_site_name,
            "roots": roots,
            "rootNames": root_names,
            "groupKind": eff_group_kind,
            "viewType": eff_view_type,
            "assetPolicy": eff_asset_policy,
            "stylePack": style_pack,
        },
        "description": cfg.get("meta", {}).get("description") or f"{eff_site_name} · {sc['rootName']} 三维数字孪生场景",
        "customerId": row["customer_id"],
        "roots": roots,
        "rootNames": root_names,
        "revision": int(row["revision"] or 1),
        "packId": pack_id,
        "packVersion": pack_ver,
        "stylePack": style_pack,
        "sceneInstance": True,
        "publishState": extra.get("publishState") or "published",
        "templateId": row["source_template_id"] or "dash-tpl-energy-001",
        "templateVersion": extra.get("templateVersion") or "1.1.0",
        **(_resolve_card_template_sync_fields(conn, row, extra)),
        "glb": glb_obj,
    }


def build_default_ngx_scene_widgets(topology_id: str, auth: AuthContext) -> Dict[str, Any]:
    """
    Synthesize a rich, valid `SceneWidgetLayout` (`tianjiao-heat-pump` style) for `3d-ngx`
    when a scene instance has no custom `sceneWidgets` saved yet, so opening any scene in
    `TwinRuntimePage` or `StudioEditorPage` immediately displays live Heat Pump telemetry!
    """
    with get_conn() as conn:
        dash = conn.execute("SELECT * FROM dashboard WHERE id = ?", (topology_id,)).fetchone()
    if not dash:
        return {"schemaVersion": "1.0.0", "widgets": []}
    ctx = build_dashboard_runtime_context(topology_id, auth)
    title = dash["title"]
    scope_ref = {"kind": "topology", "topologyId": topology_id, "topologyName": title}

    heat_pumps = ctx.get("roles", {}).get("heat_pump_units", [])
    meters = ctx.get("roles", {}).get("inlet_meter", [])
    lead_hp_id = heat_pumps[0]["id"] if heat_pumps else None
    meter_id = meters[0]["id"] if meters else lead_hp_id

    widgets: List[Dict[str, Any]] = []
    if meter_id:
        widgets.append(
            {
                "id": "plant-power-kpi",
                "type": "metric-card",
                "x": 2,
                "y": 9,
                "w": 20.4,
                "h": 14,
                "title": "冷热站实时总功率",
                "scope": scope_ref,
                "slots": [
                    {
                        "key": "main",
                        "label": "实时总功率",
                        "telemetryKey": "power_total",
                        "unit": "kW",
                        "deviceId": meter_id,
                    }
                ],
            }
        )
    if heat_pumps:
        widgets.extend(
            [
                {
                    "id": "hp-water-list",
                    "type": "device-list",
                    "x": 2,
                    "y": 25,
                    "w": 20.4,
                    "h": 34,
                    "title": "风冷热泵出水温度监控",
                    "filterText": "热泵",
                    "scope": scope_ref,
                    "slots": [{"key": "value", "label": "板换出水温度", "telemetryKey": "water_out_temp", "unit": "℃"}],
                },
                {
                    "id": "hp-delta-t-kpi",
                    "type": "metric-card",
                    "x": 2,
                    "y": 61,
                    "w": 20.4,
                    "h": 14,
                    "title": "水侧换热温差 ΔT (2.8~8℃)",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "进出水温差",
                            "telemetryKey": "water_delta_t_c",
                            "unit": "℃",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-cop-kpi",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 9,
                    "w": 20.4,
                    "h": 14,
                    "title": "主机实时能效比 COP",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "实时 COP",
                            "telemetryKey": "cop",
                            "unit": "",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-discharge-kpi",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 25,
                    "w": 20.4,
                    "h": 14,
                    "title": "涡旋压缩机排气温度 (≤96℃)",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "排气温度",
                            "telemetryKey": "discharge_temp_c",
                            "unit": "℃",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-antifreeze-kpi",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 41,
                    "w": 20.4,
                    "h": 14,
                    "title": "冬季板换防冻安全裕度",
                    "scope": scope_ref,
                    "slots": [
                        {
                            "key": "main",
                            "label": "防冻裕度",
                            "telemetryKey": "antifreeze_margin_c",
                            "unit": "K",
                            "deviceId": lead_hp_id,
                        }
                    ],
                },
                {
                    "id": "hp-load-compare",
                    "type": "bar-compare",
                    "x": 51,
                    "y": 76,
                    "w": 47,
                    "h": 20,
                    "title": "热泵主机群输出负荷率对比",
                    "filterText": "热泵",
                    "scope": scope_ref,
                    "slots": [{"key": "load", "label": "输出负荷率", "telemetryKey": "load_rate", "unit": "%"}],
                },
            ]
        )
    return {
        "schemaVersion": "1.0.0",
        "templateId": dash["source_template_id"] or "dash-tpl-energy-001",
        "templateVersion": 1,
        "widgets": widgets,
    }


# =============================================================================
# 1. Scene Templates API (`/api/energy/scene-templates*`, `/api/energy/scene-template-assets`)
# =============================================================================


@router.get("/energy/scene-templates")
def list_scene_templates(
    page: int = Query(default=0, ge=0),
    pageSize: Optional[int] = Query(default=None, ge=1, le=500),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Any:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard WHERE tenant_id = ? AND kind = 'template' ORDER BY updated_time DESC",
            (auth.tenant_id,),
        ).fetchall()
    cards = [_template_card_from_row(r, auth.tenant_id, include_keys=True) for r in rows]
    if pageSize is not None:
        sliced = cards[page * pageSize : (page + 1) * pageSize]
        return {"items": sliced, "data": sliced, "total": len(cards), "totalElements": len(cards)}
    return cards


@router.get("/energy/scene-template-options")
def list_scene_template_options(
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard WHERE tenant_id = ? AND kind = 'template' ORDER BY updated_time DESC",
            (auth.tenant_id,),
        ).fetchall()
    cards = [_template_card_from_row(r, auth.tenant_id, include_keys=False) for r in rows]
    return {"items": cards, "data": cards, "total": len(cards)}


@router.post("/energy/scene-templates/import-zip")
async def import_scene_template_zip(
    request: Request,
    mode: str = Query(default="create", description="create | upsert"),
    targetTemplateId: Optional[str] = Query(default=None),
    title: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.template_package_service import import_template_package_zip

    raw_zip, _fname = await _extract_uploaded_bytes(request, "template_package.zip")
    res = import_template_package_zip(
        zip_bytes=raw_zip,
        tenant_id=auth.tenant_id,
        actor=auth.actor,
        mode=mode,
        target_template_id=targetTemplateId,
        title_override=title,
    )
    from app.services.template_disk_sync_service import safe_auto_export_template

    safe_auto_export_template(res["templateId"], auth.tenant_id)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (res["templateId"],)).fetchone()
    card = _template_card_from_row(row, auth.tenant_id, include_keys=True) if row else {}
    return {**res, "template": card}


@router.get("/energy/scene-templates/disk-sync/status")
def get_scene_templates_disk_sync_status(
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.template_disk_sync_service import get_template_sync_status

    return get_template_sync_status(tenant_id=auth.tenant_id)


@router.post("/energy/scene-templates/disk-sync")
def trigger_scene_templates_disk_sync(
    payload: Dict[str, Any] = Body(default={}),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.template_disk_sync_service import sync_all_instances, sync_all_templates

    scope = str(payload.get("scope") or "templates")
    mode = str(payload.get("mode") or "bidirectional")
    prefer = str(payload.get("prefer") or "safe")
    if scope == "instances":
        return sync_all_instances(
            mode=mode,
            tenant_id=auth.tenant_id,
            instance_id=payload.get("instanceId") or payload.get("templateId") or None,
            prefer=prefer,
            actor=auth.actor,
        )
    if scope == "all":
        tpl_res = sync_all_templates(
            mode=mode,
            tenant_id=auth.tenant_id,
            template_id=payload.get("templateId") or None,
            prefer=prefer,
            actor=auth.actor,
        )
        inst_res = sync_all_instances(
            mode=mode,
            tenant_id=auth.tenant_id,
            instance_id=payload.get("instanceId") or None,
            prefer=prefer,
            actor=auth.actor,
        )
        return {
            "ok": True,
            "scope": "all",
            "mode": mode,
            "prefer": prefer,
            "conflictCount": int(tpl_res.get("conflictCount", 0)) + int(inst_res.get("conflictCount", 0)),
            "templates": tpl_res,
            "instances": inst_res,
        }
    return sync_all_templates(
        mode=mode,
        tenant_id=auth.tenant_id,
        template_id=payload.get("templateId") or None,
        prefer=prefer,
        actor=auth.actor,
    )


@router.get("/energy/scene-templates/{template_id}")
def get_scene_template(template_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    return _template_card_from_row(row, auth.tenant_id, include_keys=(auth.role == UserRole.TENANT_ADMIN))


@router.post("/energy/scene-templates")
def create_scene_template(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    name = str(payload.get("name") or "新建风冷热泵三维模板").strip()
    desc = str(payload.get("description") or "").strip()
    tpl_ver = str(payload.get("templateVersion") or "1.0.0").strip()
    style_pack = str(payload.get("stylePack") or "hvac-hud-v1@1.0.0").strip()
    asset_policy = str(payload.get("assetPolicy") or "pure-glb").strip()
    if asset_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
        asset_policy = "pure-glb"
    tpl_id = f"dash-tpl-{uuid.uuid4().hex[:8]}"
    ts = now_ms()

    widgets = (
        build_declarative_hydronic_antifreeze_widgets()
        if ("水力" in name or "防冻" in name)
        else build_declarative_compressor_diag_widgets()
        if ("压缩机" in name or "冷媒" in name)
        else build_declarative_hvac_pq_widgets()
    )
    glb_in = payload.get("glb")
    glb_key = (
        glb_in.get("objectKey")
        if isinstance(glb_in, dict) and glb_in.get("objectKey")
        else f"scene-template/{auth.tenant_id}/{tpl_id}/model.glb"
    )
    cfg = {
        "schemaVersion": "2.0.0",
        "meta": {"id": tpl_id, "name": name, "kind": "template", "assetPolicy": asset_policy, "readonly": True, "revision": 1, "description": desc},
        "scope": {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"},
        "interfaces": [],
        "runtime": {"layout": {"mode": "grid", "cols": 24, "rowHeight": 30, "width": 1920, "height": 1080}, "dataMode": "real", "activeSceneId": "scene-chiller-unit"},
        "dataSources": {"realBindings": [], "roleBindings": {}, "demoSnapshotRef": "snap-hospital-baseline", "historyWindowMs": 3600000, "timeOffsetMs": 0},
        "scene3d": {"activeSceneId": "scene-chiller-unit", "lruMaxScenes": 2, "scenes": [{"id": "scene-chiller-unit", "assetId": "template-root", "name": name, "modelType": "glb", "modelUrl": "/models/tianjiao.glb", "camera": {"position": [18, 12, 22], "target": [0, 1.8, 0], "fov": 42}, "spatialProxies": [], "hitVolumes": [], "overlays": []}]},
        "widgets": widgets,
        "ngxTemplateMeta": {
            "templateVersion": tpl_ver,
            "assetPolicy": asset_policy,
            "stylePack": style_pack,
            "packId": payload.get("packId") or style_pack.split("@")[0],
            "packVersion": payload.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0"),
            "glbObjectKey": glb_key,
            "glbFileName": (glb_in.get("fileName") if isinstance(glb_in, dict) else None) or "tianjiao.glb",
            "hasModel": True,
            "styleFiles": payload.get("styleFiles") or [],
            "textFiles": _default_template_markdown_files(name, desc),
        },
    }
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, NULL, ?, 'template', 1, NULL, 1, ?, ?)
            """,
            (tpl_id, auth.tenant_id, name, json.dumps(cfg, ensure_ascii=False), ts),
        )
        row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (tpl_id,)).fetchone()
    from app.services.template_disk_sync_service import safe_auto_export_template

    safe_auto_export_template(tpl_id, auth.tenant_id)
    return _template_card_from_row(row, auth.tenant_id, include_keys=True)


@router.post("/energy/scene-templates/{template_id}")
def update_scene_template(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        meta = cfg.setdefault("meta", {})
        extra = cfg.setdefault("ngxTemplateMeta", {})
        new_title = str(payload["name"]).strip() if "name" in payload and payload["name"] is not None else row["title"]
        meta["name"] = new_title
        if "description" in payload and payload["description"] is not None:
            meta["description"] = str(payload["description"])
        from app.services.template_package_service import bump_semver_minor_or_patch

        prev_ver = str(extra.get("templateVersion") or f"1.{int(row['revision'] or 1)}.0")
        for k in ("templateVersion", "stylePack", "packId", "packVersion", "styleFiles"):
            if k in payload and payload[k] is not None:
                extra[k] = payload[k]
        if payload.get("assetPolicy") in {"pure-glb", "hybrid-3dgs-glb"}:
            meta["assetPolicy"] = payload["assetPolicy"]
            extra["assetPolicy"] = payload["assetPolicy"]
        if isinstance(payload.get("widgets"), list):
            cleaned_widgets = copy.deepcopy(payload["widgets"])
            for w in cleaned_widgets:
                if isinstance(w, dict):
                    w["dataSourceIds"] = []
                    if isinstance(w.get("props"), dict):
                        w["props"].pop("entityId", None)
            cfg["widgets"] = cleaned_widgets
        if isinstance(payload.get("interfaces"), list):
            cfg["interfaces"] = copy.deepcopy(payload["interfaces"])
        if isinstance(payload.get("glb"), dict) and payload["glb"].get("objectKey"):
            extra["glbObjectKey"] = payload["glb"]["objectKey"]
            extra["glbFileName"] = payload["glb"].get("fileName") or "model.glb"
            extra["hasModel"] = True
        next_rev = int(row["revision"] or 1) + 1
        meta["revision"] = next_rev
        if "templateVersion" not in payload or payload.get("templateVersion") == prev_ver:
            extra["templateVersion"] = bump_semver_minor_or_patch(prev_ver, next_rev)
        conn.execute(
            "UPDATE dashboard SET title = ?, revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (new_title, next_rev, json.dumps(cfg, ensure_ascii=False), ts, template_id),
        )
        updated = conn.execute("SELECT * FROM dashboard WHERE id = ?", (template_id,)).fetchone()
    from app.services.template_disk_sync_service import safe_auto_export_template

    safe_auto_export_template(template_id, auth.tenant_id)
    return _template_card_from_row(updated, auth.tenant_id, include_keys=True)


@router.delete("/energy/scene-templates/{template_id}")
def delete_scene_template(template_id: str, auth: AuthContext = Depends(require_tenant_admin)) -> Dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        )
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    from app.services.template_disk_sync_service import safe_archive_deleted_template_on_disk

    archived_to = safe_archive_deleted_template_on_disk(template_id)
    return {"ok": True, "deleted": template_id, "archivedDiskDir": archived_to}


def _build_runtime_contract_files(template_id: str, row: Any, cfg: Dict[str, Any]) -> Dict[str, str]:
    from app.services.topology_service import load_tb_core_dictionaries, query_tb_fault_codes
    from app.services.webcoding_service import list_widget_library

    tenant_id = row["tenant_id"] or "tenant-001"
    extra = cfg.get("ngxTemplateMeta") or {}
    is_campus = "campus" in template_id or "院区" in (row["title"] or "")
    style_pack_id = "campus-daynight-v1" if is_campus else "hvac-hud-v1"
    pack_def = next((p for p in STYLE_PACKS_CATALOG["packs"] if p["packId"] == style_pack_id), STYLE_PACKS_CATALOG["packs"][0])

    with get_conn() as conn:
        core_dict = load_tb_core_dictionaries(conn, tenant_id)
        fault_dict = query_tb_fault_codes(conn, tenant_id)
    widget_lib = list_widget_library(tenant_id)

    contracts: Dict[str, str] = {}
    if is_campus:
        contracts["scada3d-seed.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "templateId": template_id,
            "siteArchetype": "综合能源医院院区",
            "assets": [
                {"role": "site_root", "type": "综合能源园区", "label": "医院院区总览"},
                {"role": "chiller_station", "type": "冷热源机房", "label": "室外模块化风冷热泵机站", "drillDownTemplateId": "tpl-chiller-unit"},
                {"role": "power_room", "type": "高压配电室", "label": "后勤配电中心"},
                {"role": "hvac_Zone_buildings", "type": "空调末端楼宇", "buildings": ["门诊医技综合楼", "住院部主楼", "感染性疾病楼", "后勤保障楼"]},
            ],
            "semanticInterfaces": cfg.get("interfaces", []),
        }, ensure_ascii=False, indent=2)
        contracts["template.json"] = json.dumps({
            "schemaVersion": cfg.get("schemaVersion", "2.0.0"),
            "meta": cfg.get("meta", {}),
            "interfaces": cfg.get("interfaces", []),
            "runtime": cfg.get("runtime", {}),
            "scene3d": cfg.get("scene3d", {}),
            "widgets": cfg.get("widgets", []),
        }, ensure_ascii=False, indent=2)
        contracts["binding-plan.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "strategy": "semantic-role-auto-bind",
            "zeroHardcodedDeviceIds": True,
            "roleMappings": [
                {"role": "inlet_meter", "deviceType": "POWER_QUALITY_ANALYZER", "requiredKeys": ["power_total", "voltage_unbalance_pct", "thd_current_pct"]},
                {"role": "heat_pump_units", "deviceType": "HVAC_HEAT_PUMP", "cardinality": "1..N", "requiredKeys": ["water_in_temp", "water_out_temp", "water_delta_t_c", "load_rate", "cop"]},
                {"role": "circulating_pumps", "deviceType": "HVAC_PUMP", "cardinality": "1..N", "requiredKeys": ["freq_hz", "power_kw", "running"]},
            ],
        }, ensure_ascii=False, indent=2)
        contracts["scene-form.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "defaultViewType": "area",
            "stylePack": "campus-daynight-v1@1.0.0",
            "requireSiteSelection": True,
            "autoBindSubAssets": True,
        }, ensure_ascii=False, indent=2)
        contracts["object-binding.json"] = json.dumps({
            "schemaVersion": "3.0.0",
            "glbFile": "shanxi_5th_hospital.glb",
            "zeroSpatialPins": True,
            "raycastMode": "per-submesh-8corner-subBoxes",
            "meshBindings": [
                {"nodeName": "Bldg_NW_11F住院主楼", "label": "11F住院主楼", "hoverHighlight": "whole-building", "clickAction": "open-campus-building-drawer"},
                {"nodeName": "Bldg_NE_北翼综合楼", "label": "北翼综合楼", "hoverHighlight": "whole-building", "clickAction": "open-campus-building-drawer"},
                {"nodeName": "Bldg_Curve_4F弧形医技门诊楼", "label": "4F弧形医技门诊楼", "hoverHighlight": "whole-building", "clickAction": "open-campus-building-drawer"},
                {"nodeName": "Bldg_MidE_6号医技综合楼", "label": "6号医技综合楼", "hoverHighlight": "whole-building", "clickAction": "open-campus-building-drawer"},
                {"nodeName": "Bldg_MidW_综合业务楼", "label": "综合业务楼", "hoverHighlight": "whole-building", "clickAction": "open-campus-building-drawer"},
                {"nodeName": "Bldg_South_1号康复门诊主楼", "label": "1号康复门诊主楼", "hoverHighlight": "whole-building", "clickAction": "open-campus-building-drawer"},
                {"nodeName": "Bldg_HVAC_冷热源风冷热泵机房", "label": "冷热源风冷热泵机房", "hoverHighlight": "whole-building-cyan", "clickAction": "drilldown-chiller-scene"},
                {"nodeName": "Bldg_HYD_板式换热与水力输配站", "label": "板式换热与水力输配站", "hoverHighlight": "whole-building", "clickAction": "open-circulation-pumps-drawer"},
                {"nodeName": "Pipe_HVAC_室外空调供回水管网", "medium": "supply_and_return", "supplyColor": "#C8312C", "returnColor": "#3E7CA6", "axialFlowShader": True},
            ],
        }, ensure_ascii=False, indent=2)
        contracts["scene-jumps.json"] = json.dumps({
            "schemaVersion": "3.0.0",
            "jumps": [
                {
                    "triggerNode": "Bldg_HVAC_冷热源风冷热泵机房",
                    "buttonLabel": "进入冷热机柜组",
                    "targetTemplateId": "tpl-chiller-unit",
                    "transition": {
                        "engine": "webgl2-city-fog-laser-and-smart-assembly",
                        "defaultPreset": "city-cyan-rift",
                        "durationMs": 3000,
                        "zeroAudio": True,
                    },
                }
            ],
        }, ensure_ascii=False, indent=2)

    contracts["style-pack.json"] = json.dumps({
        **pack_def,
        "spatialPinsEnabled": False,
        "lighting": {"keyLight": "#FFFFFF", "keyIntensity": 1.3, "skyAmbient": "#8A96A0", "toneMapping": "ACES", "exposure": 1.05, "fovDeg": 35 if not is_campus else 40},
        "hudViewport": {
            "skyDomeShader": True,
            "holographicCompassStage": True,
            "opaqueGroundSlab": False,
            "canvasThemes": ["blueprint", "dawn", "aurora", "studio"],
            "defaultCanvasTheme": "blueprint",
        },
        "fanDynamics": {"axis": "local-center-horizontal-Y", "faultColor": "#EF4444", "stopOnFaultOrIdle": True},
        "pipeFlow": {"mode": "axial-uv-u-chevron", "independentToggle": True},
        "transition3d": {
            "enabled": True,
            "durationMs": 3000,
            "zeroAudio": True,
            "defaultMode": "city-cyan-rift",
            "modes": [
                "city-cyan-rift",
                "city-crimson-arc",
                "city-emerald-vortex",
                "quantum-assembly",
                "crystal-holo",
                "thermal-flux",
            ],
        },
    }, ensure_ascii=False, indent=2)
    contracts["dictionaries/core-dictionaries.json"] = json.dumps(core_dict, ensure_ascii=False, indent=2)
    contracts["dictionaries/fault-codes.json"] = json.dumps(fault_dict, ensure_ascii=False, indent=2)
    contracts["widgets-catalog.json"] = json.dumps({
        "schemaVersion": "1.0.0",
        "totalWidgets": len(widget_lib),
        "items": [
            {
                "id": w.get("id"),
                "title": w.get("title"),
                "track": w.get("track"),
                "category": w.get("category"),
                "slot": w.get("default_slot") or w.get("slot"),
                "description": w.get("description"),
            }
            for w in widget_lib
        ],
    }, ensure_ascii=False, indent=2)
    if is_campus:
        contracts["manifest.json"] = json.dumps({
            "packageFormat": "idt-twin-template-package/v3",
            "templateId": template_id,
            "templateName": row["title"],
            "templateVersion": extra.get("templateVersion") or "3.0.0",
            "skillName": "campus-hvac-3d-showcase",
            "pureGlb": True,
            "zeroSpatialPins": True,
            "glbFileName": extra.get("glbFileName") or "shanxi_5th_hospital.glb",
        }, ensure_ascii=False, indent=2)
    return contracts


def _merged_template_text_files(template_id: str, row: Any, cfg: Dict[str, Any]) -> Dict[str, str]:
    from app.services.template_spec_service import merged_template_text_files

    return merged_template_text_files(template_id, row, cfg)


@router.get("/energy/scene-templates/{template_id}/files")
def list_scene_template_files(template_id: str, auth: AuthContext = Depends(require_tenant_admin)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    cfg = json.loads(row["configuration"] or "{}")
    extra = cfg.get("ngxTemplateMeta") or {}
    text_files = _merged_template_text_files(template_id, row, cfg)
    ordered_keys = list(text_files.keys())
    files: List[Dict[str, Any]] = []
    for fname in ordered_keys:
        ext = Path(fname).suffix.lstrip(".").lower() or "md"
        content_bytes = len(text_files[fname].encode("utf-8"))
        if any(tag in fname for tag in ("SKILL", "PROMPT", "GOVERNANCE", "母本")) or fname.startswith(("references/", "models/")):
            kind = "skill"
        elif fname.startswith("dictionaries/"):
            kind = "dict"
        else:
            kind = "pack"
        files.append({
            "name": fname,
            "kind": kind,
            "ext": ext,
            "size": content_bytes,
            "editable": ext in {"md", "json", "css", "js", "txt", "svg", "html"},
        })
    def _safe_file_size(p: Path) -> Optional[int]:
        try:
            return p.stat().st_size if p.is_file() else None
        except OSError:
            return None

    is_campus = "campus" in template_id or "院区" in (row["title"] or "")
    if is_campus:
        cad_sz = _safe_file_size(WORKSPACE_DIR / "平面图" / "提取自空调机房改造图纸.pdf")
        if cad_sz is not None:
            files.append({
                "name": "提取自空调机房改造图纸.pdf",
                "kind": "pdf",
                "ext": "pdf",
                "size": cad_sz,
                "editable": False,
                "downloadUrl": "/docs/campus-cad-plan.pdf",
            })
    else:
        pdf_sz = _safe_file_size(WORKSPACE_DIR / "设备文档" / "30RBRQ065-750VHS 2026-04 开机运行维护手册.pdf")
        if pdf_sz is not None:
            files.append({
                "name": "30RBRQ065-750VHS 2026-04 开机运行维护手册.pdf",
                "kind": "pdf",
                "ext": "pdf",
                "size": pdf_sz,
                "editable": False,
                "downloadUrl": "/docs/30RBRQ065-750VHS-manual.pdf",
            })
    pq_sz = _safe_file_size(WORKSPACE_DIR / "设备文档" / "YDPQ200电能质量分析仪-雅达技术说明书.pdf")
    if pq_sz is not None:
        files.append({
            "name": "YDPQ200电能质量分析仪-雅达技术说明书.pdf",
            "kind": "pdf",
            "ext": "pdf",
            "size": pq_sz,
            "editable": False,
            "downloadUrl": "/docs/YDPQ200-manual.pdf",
        })
    glb_name = extra.get("glbFileName") or ("shanxi_5th_hospital.glb" if is_campus else "tianjiao.glb")
    glb_path = _resolve_builtin_glb_path(f"{template_id} {glb_name}")
    files.append({
        "name": glb_name,
        "kind": "glb",
        "ext": "glb",
        "size": glb_path.stat().st_size if glb_path.is_file() else 0,
        "editable": False,
        "downloadUrl": f"/models/{glb_name}",
    })
    return {"files": files}


@router.get("/energy/scene-templates/{template_id}/files/content")
def read_scene_template_file_content(
    template_id: str,
    name: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ext = Path(name).suffix.lstrip(".").lower()
    if ext in {"glb", "zip"}:
        raise HTTPException(status_code=400, detail="二进制模型或压缩包不支持文本在线编辑")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
    cfg = json.loads(row["configuration"] or "{}")
    text_files = _merged_template_text_files(template_id, row, cfg)
    if name not in text_files:
        raise HTTPException(status_code=404, detail=f"File '{name}' not found in template")
    content = text_files[name]
    return {"name": name, "ext": ext or "md", "size": len(content.encode("utf-8")), "content": content}


@router.post("/energy/scene-templates/{template_id}/files/content")
def write_scene_template_file_content(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    content = str(payload.get("content") or "")
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
        from app.services.template_package_service import bump_semver_minor_or_patch

        cfg = json.loads(row["configuration"] or "{}")
        meta = cfg.setdefault("meta", {})
        extra = cfg.setdefault("ngxTemplateMeta", {})
        text_files = extra.setdefault("textFiles", _default_template_markdown_files(row["title"], meta.get("description", ""), template_id))
        text_files[name] = content
        if name == "template.json":
            try:
                parsed_tpl = json.loads(content)
                if isinstance(parsed_tpl.get("widgets"), list):
                    for w in parsed_tpl["widgets"]:
                        if isinstance(w, dict):
                            w["dataSourceIds"] = []
                            if isinstance(w.get("props"), dict):
                                w["props"].pop("entityId", None)
                    cfg["widgets"] = parsed_tpl["widgets"]
                if isinstance(parsed_tpl.get("interfaces"), list):
                    cfg["interfaces"] = parsed_tpl["interfaces"]
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"template.json 格式错误: {exc}") from exc
        next_rev = int(row["revision"] or 1) + 1
        meta["revision"] = next_rev
        prev_ver = str(extra.get("templateVersion") or f"1.{int(row['revision'] or 1)}.0")
        extra["templateVersion"] = bump_semver_minor_or_patch(prev_ver, next_rev)
        conn.execute(
            "UPDATE dashboard SET revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (next_rev, json.dumps(cfg, ensure_ascii=False), now_ms(), template_id),
        )
    from app.services.template_disk_sync_service import safe_auto_export_template

    safe_auto_export_template(template_id, auth.tenant_id)
    return {"ok": True, "size": len(content.encode("utf-8")), "revision": next_rev, "templateVersion": extra["templateVersion"]}


@router.post("/energy/scene-templates/{template_id}/files")
def create_scene_template_file(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.template_package_service import bump_semver_minor_or_patch

    name = str(payload.get("name") or "").strip()
    content = str(payload.get("content") or "")
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        meta = cfg.setdefault("meta", {})
        extra = cfg.setdefault("ngxTemplateMeta", {})
        text_files = extra.setdefault("textFiles", _default_template_markdown_files(row["title"], meta.get("description", ""), template_id))
        if name in text_files:
            raise HTTPException(status_code=409, detail=f"文件 '{name}' 已存在")
        text_files[name] = content
        next_rev = int(row["revision"] or 1) + 1
        meta["revision"] = next_rev
        prev_ver = str(extra.get("templateVersion") or f"1.{int(row['revision'] or 1)}.0")
        extra["templateVersion"] = bump_semver_minor_or_patch(prev_ver, next_rev)
        conn.execute(
            "UPDATE dashboard SET revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (next_rev, json.dumps(cfg, ensure_ascii=False), now_ms(), template_id),
        )
    from app.services.template_disk_sync_service import safe_auto_export_template

    safe_auto_export_template(template_id, auth.tenant_id)
    return {"ok": True, "size": len(content.encode("utf-8")), "revision": next_rev, "templateVersion": extra["templateVersion"]}


@router.get("/energy/scene-template-options/{template_id}/model")
def download_scene_template_model(template_id: str, auth: AuthContext = Depends(get_auth_context)) -> Response:
    with get_conn() as conn:
        row = conn.execute("SELECT configuration FROM dashboard WHERE id = ? AND kind = 'template'", (template_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Template not found")
    cfg = json.loads(row["configuration"] or "{}")
    glb_key = (cfg.get("ngxTemplateMeta") or {}).get("glbObjectKey") or f"scene-template/{auth.tenant_id}/{template_id}/model.glb"
    custom_file = _safe_obj_file(glb_key)
    if custom_file.exists():
        return FileResponse(custom_file, media_type="model/gltf-binary")
    fallback_p = _resolve_builtin_glb_path(f"{locals().get('template_id', '')} {locals().get('objectKey', '')}")
    if fallback_p.exists():
        return FileResponse(fallback_p, media_type="model/gltf-binary")
    raise HTTPException(status_code=404, detail="Model file not found")


async def _extract_uploaded_bytes(request: Request, default_name: str) -> Tuple[bytes, str]:
    raw_body = await request.body()
    ctype = request.headers.get("content-type", "")
    m = re.search(r"boundary=([^;]+)", ctype)
    if not m:
        return raw_body, default_name
    boundary = m.group(1).strip().strip('"').encode("latin-1")
    for part in raw_body.split(b"--" + boundary):
        if b"Content-Disposition" not in part:
            continue
        sep = b"\r\n\r\n" if b"\r\n\r\n" in part else b"\n\n"
        if sep not in part:
            continue
        head, content = part.split(sep, 1)
        if content.endswith(b"\r\n"):
            content = content[:-2]
        fn_match = re.search(rb'filename="([^"]+)"', head)
        fname = fn_match.group(1).decode("utf-8", errors="ignore") if fn_match else default_name
        return content, fname
    return raw_body, default_name


@router.post("/energy/scene-template-assets")
async def upload_scene_template_asset(
    request: Request,
    kind: str = Query(default="glb"),
    templateId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    raw, fname = await _extract_uploaded_bytes(request, "model.glb" if kind == "glb" else "pack.zip")
    if str(fname).lower().endswith((".splat", ".ply", ".sog", ".ksplat")):
        raise HTTPException(status_code=400, detail="架构红线拦截：禁止上传高斯泼溅 (.splat/.ply) 资产，仅支持纯 .glb 模型")
    obj_key = (
        f"scene-template/{auth.tenant_id}/{templateId}/{fname}"
        if templateId
        else f"scene-template/{auth.tenant_id}/inbox/{uuid.uuid4().hex[:10]}-{fname}"
    )
    dest = _safe_obj_file(obj_key)
    dest.write_bytes(raw)
    return {
        "ok": True,
        "kind": kind,
        "objectKey": obj_key,
        "fileName": fname,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


@router.get("/energy/scene-template-assets")
def download_scene_template_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Response:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        return FileResponse(custom, media_type="model/gltf-binary")
    fallback_p = _resolve_builtin_glb_path(f"{locals().get('template_id', '')} {locals().get('objectKey', '')}")
    if fallback_p.exists():
        return FileResponse(fallback_p, media_type="model/gltf-binary")
    raise HTTPException(status_code=404, detail=f"Asset '{objectKey}' not found")


@router.delete("/energy/scene-template-assets")
def delete_scene_template_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        custom.unlink()
    return {"ok": True, "deleted": objectKey}


# =============================================================================
# 2. Topologies & 3D Scene Instances API (`/api/energy/topologies*`, `/api/energy/topology-*`)
# =============================================================================


@router.get("/energy/topology-style-packs")
def get_topology_style_packs(auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    return STYLE_PACKS_CATALOG


@router.get("/energy/topologies/views")
def get_topology_views(auth: AuthContext = Depends(get_auth_context)) -> List[Dict[str, Any]]:
    return TOPOLOGY_VIEWS


@router.get("/energy/topologies/scope-options")
def get_topology_scope_options(
    siteId: str = Query(...),
    viewType: str = Query(default="area"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from app.services.topology_service import build_site_asset_scene_index

    eff_gk = viewType if viewType in {"area", "space", "item", "physical"} else "area"
    with get_conn() as conn:
        site_row = conn.execute("SELECT * FROM asset WHERE id = ? AND tenant_id = ?", (siteId, auth.tenant_id)).fetchone()
        if not site_row:
            return {"viewType": eff_gk, "groupKind": eff_gk, "scopeLabel": "具体分区", "allLabel": "覆盖整个场站", "options": []}
        if auth.role == UserRole.CUSTOMER_USER and site_row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        idx_data = build_site_asset_scene_index(conn, auth.tenant_id, siteId)

    site_name = idx_data["siteLabel"]
    bucket = idx_data["groupsByKind"].get(eff_gk) or idx_data["groupsByKind"]["area"]
    options: List[Dict[str, Any]] = []
    for g in bucket["groups"]:
        options.append({
            "id": g["assetId"],
            "name": f"{g['label']}（{g['deviceCount']} 台设备 · {g['statusLabel']}）",
            "label": g["label"],
            "path": f"{site_name} / {g['label']}",
            "type": g["assetType"],
            "level": 0 if g["assetId"] == siteId else 1,
            "groupKind": eff_gk,
            "deviceCount": g["deviceCount"],
            "hasScene": g["hasScene"],
            "statusLabel": g["statusLabel"],
            "recommendedTemplateId": g["recommendedTemplateId"],
        })
    return {
        "viewType": eff_gk,
        "groupKind": eff_gk,
        "scopeLabel": bucket["label"],
        "allLabel": "覆盖整个场站",
        "options": options,
    }


@router.get("/energy/topologies")
def list_energy_topologies(
    page: int = Query(default=0, ge=0),
    pageSize: int = Query(default=100, ge=1, le=500),
    siteId: Optional[str] = Query(default=None),
    customerId: Optional[str] = Query(default=None),
    sceneInstance: Optional[bool] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from app.services.sx5h_hospital_seed import ensure_sx5h_seed_up_to_date

    with get_conn() as conn:
        ensure_sx5h_seed_up_to_date(conn)
        if auth.role == UserRole.CUSTOMER_USER:
            eff_cid = auth.customer_id
        else:
            eff_cid = customerId

        site_clauses = ["tenant_id = ?", "type = '综合能源园区'"]
        site_params: List[Any] = [auth.tenant_id]
        if eff_cid:
            site_clauses.append("customer_id = ?")
            site_params.append(eff_cid)
        site_rows = conn.execute(f"SELECT id, name, label FROM asset WHERE {' AND '.join(site_clauses)} ORDER BY id", site_params).fetchall()
        sites = [{"id": s["id"], "name": display_name_of(s["label"], s["name"], s["id"])} for s in site_rows]

        dash_clauses = ["tenant_id = ?", "kind = 'instance'"]
        dash_params: List[Any] = [auth.tenant_id]
        if eff_cid:
            dash_clauses.append("customer_id = ?")
            dash_params.append(eff_cid)
        rows = conn.execute(f"SELECT * FROM dashboard WHERE {' AND '.join(dash_clauses)} ORDER BY updated_time DESC", dash_params).fetchall()
        cards = [_topology_card_from_dashboard_row(conn, r) for r in rows]

    if siteId:
        cards = [c for c in cards if c.get("siteId") == siteId]
    if sceneInstance is False:
        cards = []
    total = len(cards)
    sliced = cards[page * pageSize : (page + 1) * pageSize]
    return {"sites": sites, "items": sliced, "data": sliced, "total": total, "totalElements": total}


@router.post("/energy/topologies")
def create_energy_topology(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ts = now_ms()
    site_id = str(payload.get("siteId") or payload.get("site_id") or "asset-park-001").strip()
    name = str(payload.get("name") or payload.get("title") or "新建风冷热泵三维场景").strip()
    roots = payload.get("roots") or ([payload.get("root_asset_id")] if payload.get("root_asset_id") else [site_id])
    root_id = str(roots[0]) if roots else site_id
    tpl_id = str(payload.get("templateId") or payload.get("template_id") or "tpl-chiller-unit").strip()
    default_sc = "scene-sx5h-campus" if "campus" in tpl_id else "scene-chiller-unit"
    active_scene_id = str(payload.get("activeSceneId") or payload.get("active_scene_id") or default_sc).strip()
    new_id = f"inst-{uuid.uuid4().hex[:8]}"

    with get_conn() as conn:
        site_row = conn.execute("SELECT * FROM asset WHERE id = ?", (site_id,)).fetchone()
        cid = str(payload.get("customerId") or payload.get("customer_id") or (site_row["customer_id"] if site_row else None) or "customer-001")

        tpl_row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND kind = 'template'", (tpl_id,)).fetchone()
        if not tpl_row:
            tpl_row = conn.execute("SELECT * FROM dashboard WHERE kind = 'template' ORDER BY updated_time DESC LIMIT 1").fetchone()
        base_cfg = json.loads(tpl_row["configuration"]) if tpl_row else {"schemaVersion": "2.0.0", "widgets": build_declarative_hvac_pq_widgets()}

        site_name = str(payload.get("siteName") or payload.get("site_name") or (display_name_of(site_row["label"], site_row["name"], site_id) if site_row else site_id))
        root_row = conn.execute("SELECT * FROM asset WHERE id = ?", (root_id,)).fetchone()
        root_name = str(payload.get("regionLabel") or payload.get("region") or (display_name_of(root_row["label"], root_row["name"], root_id) if root_row else site_name))

        seed_cfg = copy.deepcopy(base_cfg)
        seed_cfg["meta"] = {
            **(seed_cfg.get("meta") or {}),
            "id": new_id,
            "name": name,
            "kind": "instance",
            "readonly": False,
            "revision": 1,
            "sourceTemplateId": tpl_id,
        }
        bound_cfg, bind_report = auto_bind_instance_to_topology(
            conn=conn,
            cfg=seed_cfg,
            tenant_id=auth.tenant_id,
            customer_id=cid,
            site_id=site_id,
            root_asset_id=root_id,
            region_label=root_name,
            active_scene_id=active_scene_id,
        )
        eff_group_kind = str(payload.get("groupKind") or payload.get("viewType") or ("area" if root_id == site_id else "space"))
        if eff_group_kind not in {"area", "space", "item", "physical"}:
            eff_group_kind = "area"
        bound_cfg.setdefault("scope", {})["groupKind"] = eff_group_kind
        chosen_sc = ((bound_cfg.get("scene3d") or {}).get("scenes") or [{}])[0]
        inferred_policy = "hybrid-3dgs-glb" if chosen_sc.get("modelType") == "splat" else "pure-glb"
        eff_asset_policy = str(
            payload.get("assetPolicy")
            or (base_cfg.get("ngxTemplateMeta") or {}).get("assetPolicy")
            or (base_cfg.get("meta") or {}).get("assetPolicy")
            or inferred_policy
        )
        if eff_asset_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
            eff_asset_policy = inferred_policy
        bound_cfg.setdefault("meta", {})["assetPolicy"] = eff_asset_policy
        style_pack = str(payload.get("stylePack") or ("campus-daynight-v1@1.0.0" if "campus" in tpl_id else "hvac-hud-v1@1.0.0"))
        resolved_murl = str(chosen_sc.get("modelUrl") or chosen_sc.get("splatUrl") or ("/models/shanxi_5th_hospital.glb" if active_scene_id == "scene-sx5h-campus" else "/models/tianjiao.glb"))
        resolved_fname = Path(resolved_murl).name or "tianjiao.glb"
        bound_cfg["ngxTopologyMeta"] = {
            "siteId": site_id,
            "siteName": site_name,
            "viewType": payload.get("viewType") or eff_group_kind,
            "groupKind": eff_group_kind,
            "assetPolicy": eff_asset_policy,
            "roots": [root_id],
            "rootNames": [root_name],
            "stylePack": style_pack,
            "packId": payload.get("packId") or style_pack.split("@")[0],
            "packVersion": payload.get("packVersion") or (style_pack.split("@")[1] if "@" in style_pack else "1.0.0"),
            "publishState": payload.get("publishState") or "published",
            "sourceTemplateRevision": int(tpl_row["revision"] or 1) if tpl_row else 1,
            "templateVersion": str(
                payload.get("templateVersion")
                or (base_cfg.get("ngxTemplateMeta") or {}).get("templateVersion")
                or (f"1.{int(tpl_row['revision'] or 1)}.0" if tpl_row else "1.0.0")
            ),
            "inheritedSkills": copy.deepcopy(list((base_cfg.get("ngxTemplateMeta") or {}).get("evolvedSkills") or [])),
            "learnedSkills": [],
            "glb": payload.get("glb") or {
                "objectKey": f"topology/{auth.tenant_id}/{new_id}/{resolved_fname}",
                "fileName": resolved_fname,
                "url": resolved_murl,
            },
        }
        if base_cfg.get("objectBindings") and not bound_cfg.get("objectBindings"):
            bound_cfg["objectBindings"] = copy.deepcopy(base_cfg["objectBindings"])
        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, 'instance', 0, ?, 1, ?, ?)
            """,
            (new_id, auth.tenant_id, cid, name, tpl_id, json.dumps(bound_cfg, ensure_ascii=False), ts),
        )
        if tpl_row:
            tpl_ovs = conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
                (tpl_row["id"], auth.tenant_id),
            ).fetchall()
            for ov in tpl_ovs:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO dashboard_code_override
                    (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        f"ov-{uuid.uuid4().hex[:10]}",
                        new_id,
                        auth.tenant_id,
                        ov["slot"],
                        ov["file_path"],
                        ov["title"],
                        ov["manifest_json"] if "manifest_json" in ov.keys() else "{}",
                        ov["source_code"],
                        auth.actor,
                        ts,
                    ),
                )
        created_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (new_id,)).fetchone()
        card = _topology_card_from_dashboard_row(conn, created_row)
        card["title"] = name
        card["auto_bind_report"] = bind_report
        return card


@router.get("/energy/topologies/{topology_id}")
def get_energy_topology_graph(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        card = _topology_card_from_dashboard_row(conn, row)
        fallback_devs = (
            conn.execute("SELECT id, name, label FROM device WHERE customer_id = ? ORDER BY id", (row["customer_id"],)).fetchall()
            if row["customer_id"]
            else []
        )
    ctx = build_dashboard_runtime_context(topology_id, auth)
    nodes: List[Dict[str, Any]] = []
    for dev_id, dmeta in ctx.get("devices", {}).items():
        nodes.append(
            {
                "id": dev_id,
                "name": dmeta.get("displayName") or dmeta.get("name") or dev_id,
                "label": dmeta.get("displayName") or dev_id,
                "entityType": "DEVICE",
                "entityId": dev_id,
            }
        )
    if not nodes:
        for dr in fallback_devs:
            nodes.append(
                {
                    "id": dr["id"],
                    "name": display_name_of(dr["label"], dr["name"], dr["id"]),
                    "label": display_name_of(dr["label"], dr["name"], dr["id"]),
                    "entityType": "DEVICE",
                    "entityId": dr["id"],
                }
            )
    return {**card, "nodes": nodes}


@router.post("/energy/topologies/{topology_id}")
def update_energy_topology(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        extra = cfg.setdefault("ngxTopologyMeta", {})
        new_title = str(payload["name"]).strip() if "name" in payload and payload["name"] is not None else row["title"]
        cfg.setdefault("meta", {})["name"] = new_title
        for k in ("viewType", "groupKind", "roots", "packId", "packVersion", "stylePack", "publishState", "glb", "styleFiles"):
            if k in payload and payload[k] is not None:
                extra[k] = payload[k]
        if payload.get("assetPolicy") in {"pure-glb", "hybrid-3dgs-glb"}:
            extra["assetPolicy"] = payload["assetPolicy"]
            cfg.setdefault("meta", {})["assetPolicy"] = payload["assetPolicy"]
        if "groupKind" in payload and payload["groupKind"]:
            cfg.setdefault("scope", {})["groupKind"] = str(payload["groupKind"])
        elif "viewType" in payload and payload["viewType"] in {"area", "space", "item", "physical"}:
            extra.setdefault("groupKind", str(payload["viewType"]))
            cfg.setdefault("scope", {})["groupKind"] = str(payload["viewType"])
        if "roots" in payload and isinstance(payload["roots"], list) and payload["roots"]:
            rid = str(payload["roots"][0])
            r_asset = conn.execute("SELECT name, label FROM asset WHERE id = ?", (rid,)).fetchone()
            if r_asset:
                extra["rootNames"] = [display_name_of(r_asset["label"], r_asset["name"], rid)]
        conn.execute(
            "UPDATE dashboard SET title = ?, revision = revision + 1, configuration = ?, updated_time = ? WHERE id = ?",
            (new_title, json.dumps(cfg, ensure_ascii=False), ts, topology_id),
        )
        updated = conn.execute("SELECT * FROM dashboard WHERE id = ?", (topology_id,)).fetchone()
        return _topology_card_from_dashboard_row(conn, updated)


@router.delete("/energy/topologies/{topology_id}")
def delete_energy_topology(topology_id: str, auth: AuthContext = Depends(require_tenant_admin)) -> Dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'instance'", (topology_id, auth.tenant_id))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
    return {"ok": True, "deleted": topology_id}


@router.post("/energy/topology-assets")
async def upload_topology_asset(
    request: Request,
    kind: str = Query(default="glb"),
    siteId: Optional[str] = Query(default=None),
    topologyId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    raw, fname = await _extract_uploaded_bytes(request, "model.glb" if kind == "glb" else "pack.zip")
    if str(fname).lower().endswith((".splat", ".ply", ".sog", ".ksplat")):
        raise HTTPException(status_code=400, detail="架构红线拦截：禁止上传高斯泼溅 (.splat/.ply) 资产，仅支持纯 .glb 模型")
    scope_seg = topologyId or siteId or "inbox"
    obj_key = f"topology/{auth.tenant_id}/{scope_seg}/{fname}"
    dest = _safe_obj_file(obj_key)
    dest.write_bytes(raw)
    return {
        "ok": True,
        "kind": kind,
        "objectKey": obj_key,
        "fileName": fname,
        "size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


@router.get("/energy/topology-assets")
def download_topology_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(get_auth_context),
) -> Response:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        return FileResponse(custom, media_type="model/gltf-binary")
    fallback_p = _resolve_builtin_glb_path(f"{locals().get('template_id', '')} {locals().get('objectKey', '')}")
    if fallback_p.exists():
        return FileResponse(fallback_p, media_type="model/gltf-binary")
    raise HTTPException(status_code=404, detail=f"Topology asset '{objectKey}' not found")


@router.delete("/energy/topology-assets")
def delete_topology_asset(
    objectKey: str = Query(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    custom = _safe_obj_file(objectKey)
    if custom.exists():
        custom.unlink()
    return {"ok": True, "deleted": objectKey}


# =============================================================================
# 3. Site Comprehensive Energy Rollup (`/api/energy/comprehensive`) & AI Chat (`/api/ngx/ai/chat`)
# =============================================================================


@router.get("/energy/comprehensive")
def get_site_comprehensive_energy(
    siteId: str = Query(...),
    gran: str = Query(default="day"),
    from_ts: Optional[int] = Query(default=None, alias="from"),
    to_ts: Optional[int] = Query(default=None, alias="to"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """
    `guard-energy` `GET /api/energy/comprehensive`:
    Provides cold/hot plant electricity usage (kWh), standard coal equivalent (tce),
    tariff cost, and per-device breakdown for `useSiteEnergyStats` & `useEnergyRollup`.
    """
    now = now_ms()
    t_end = to_ts or now
    t_start = from_ts or (t_end - 29 * 86_400_000)
    if (t_end - t_start) > 367 * 86_400_000:
        raise HTTPException(status_code=400, detail="查询时间跨度不能超过 366 天")

    with get_conn() as conn:
        site_row = conn.execute("SELECT * FROM asset WHERE id = ?", (siteId,)).fetchone()
        cid = site_row["customer_id"] if site_row else auth.customer_id
        if auth.role == UserRole.CUSTOMER_USER and cid and cid != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        dev_rows = conn.execute(
            "SELECT id, name, type, label FROM device WHERE customer_id = ? ORDER BY id",
            (cid or "",),
        ).fetchall()
        s_attr_rows = conn.execute(
            "SELECT attribute_key, bool_v, str_v, long_v, dbl_v, json_v FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'",
            (siteId,),
        ).fetchall()
        s_attrs = {r["attribute_key"]: extract_typed_value(r) for r in s_attr_rows}

    rated_cooling = float(s_attrs.get("ratedCoolingKw") or 1200.0)
    base_hourly_kwh = round(max(65.0, min(600.0, 120.0 + rated_cooling * 0.018)), 1)
    tariff_cfg = s_attrs.get("tariff") if isinstance(s_attrs.get("tariff"), dict) else {}
    unit_price = round(
        float(tariff_cfg.get("avg")) if tariff_cfg.get("avg") is not None else (
            (float(tariff_cfg.get("peak", 1.10)) + float(tariff_cfg.get("flat", 0.75)) + float(tariff_cfg.get("valley", 0.36))) / 3.0
        ),
        2,
    )

    step_ms = (
        3_600_000
        if gran == "hour"
        else 86_400_000
        if gran == "day"
        else 30 * 86_400_000
        if gran == "month"
        else 365 * 86_400_000
    )
    hours_per_bucket = step_ms / 3_600_000
    bucket_count = max(1, min(60, int((t_end - t_start) // step_ms) + 1))

    series: List[Dict[str, Any]] = []
    total_kwh = 0.0
    for idx in range(bucket_count):
        bts = t_start + idx * step_ms
        d_obj = dt.datetime.fromtimestamp(bts / 1000.0)
        b_label = (
            d_obj.strftime("%m-%d %H:00")
            if gran == "hour"
            else d_obj.strftime("%Y-%m-%d")
            if gran == "day"
            else d_obj.strftime("%Y-%m")
            if gran == "month"
            else d_obj.strftime("%Y")
        )
        wave = 1.0 + 0.22 * math.sin(idx * 0.65) + 0.08 * math.cos(idx * 1.3)
        elec_kwh = round(base_hourly_kwh * hours_per_bucket * wave, 1)
        tce = round(elec_kwh * 0.1229 / 1000.0, 4)
        total_kwh += elec_kwh
        series.append({"bucket": b_label, "tce": tce, "byKind": {"elec": elec_kwh}})

    total_kwh = round(total_kwh, 1)
    total_tce = round(total_kwh * 0.1229 / 1000.0, 3)
    total_cost = round(total_kwh * unit_price, 2)
    total_co2 = round(total_kwh * 0.5703 / 1000.0, 3)

    hp_devs = [d for d in dev_rows if d["type"] == "HVAC_HEAT_PUMP"]
    aux_devs = [d for d in dev_rows if d["type"] in ("HVAC_PUMP", "HVAC_FAN")]
    counted_devs = hp_devs + aux_devs
    weights = [3.0 if d["type"] == "HVAC_HEAT_PUMP" else 0.7 for d in counted_devs] or [1.0]
    w_sum = sum(weights)

    device_stats: List[Dict[str, Any]] = []
    for d, w in zip(counted_devs, weights):
        d_kwh = round(total_kwh * (w / w_sum), 1)
        device_stats.append(
            {
                "id": d["id"],
                "name": d["name"],
                "label": display_name_of(d["label"], d["name"], d["id"]),
                "kind": "elec",
                "kindName": "电力",
                "unit": "kW·h",
                "usage": d_kwh,
                "tce": round(d_kwh * 0.1229 / 1000.0, 4),
                "cost": round(d_kwh * unit_price, 2),
                "virtual": False,
                "counted": True,
            }
        )

    return {
        "siteId": siteId,
        "from": t_start,
        "to": t_end,
        "granularity": gran,
        "kpi": {
            "tce": total_tce,
            "cost": total_cost,
            "co2": total_co2,
            "deviceCount": len(device_stats),
        },
        "byKind": [
            {
                "code": "elec",
                "name": "电力",
                "unit": "kW·h",
                "usage": total_kwh,
                "tce": total_tce,
                "co2": total_co2,
                "cost": total_cost,
                "pct": 100.0,
            }
        ],
        "series": series,
        "devices": device_stats,
        "warnings": ["平台年度窗口上限为 366 天"] if gran == "year" else [],
    }


@router.post("/ngx/ai/chat")
def ngx_ai_chat_bridge(
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    """
    `3d-ngx` Studio Editor AI Bridge (`POST /api/ngx/ai/chat`):
    Authenticates `TENANT_ADMIN` via `X-Authorization` and returns grounded Heat Pump
    layout planning actions or diagnostic answers.
    """
    messages = payload.get("messages") or []
    last_user = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = str(m.get("content") or "").strip()
            break

    actions: List[Dict[str, Any]] = []
    if any(k in last_user for k in ("标题", "改名", "重命名")):
        actions.append({"op": "set-title", "title": "风冷热泵冷热站运行诊断总览"})
        reply = "已为你规划整屏标题更新方案，确认后即可应用到当前场景布局。"
    elif any(k in last_user for k in ("温差", "压降", "防冻", "排气", "新增", "加")):
        actions.append(
            {
                "op": "add-widget",
                "widget": {
                    "id": f"ai-hp-{uuid.uuid4().hex[:5]}",
                    "type": "metric-card",
                    "x": 77.6,
                    "y": 57,
                    "w": 20.4,
                    "h": 14,
                    "title": "水侧板换压降 (40~85kPa)",
                    "slots": [{"key": "main", "label": "板换水侧压降", "telemetryKey": "water_pressure_drop_kpa", "unit": "kPa"}],
                },
            }
        )
        reply = "已依据风冷热泵手册 §9 水侧压降包络（40~85 kPa，上限 100 kPa）规划新增「水侧板换压降」监测卡片，请确认预览方案。"
    else:
        reply = (
            "已连接风冷热泵标准点位与手册 §18 故障码字典。你可以直接让我：\n"
            "• 新增水侧进出水温差 ΔT、板换压降或冬季防冻裕度卡片\n"
            "• 调整整屏标题或优化主机群负荷对比布局"
        )
    return {"content": reply, "actions": actions}


@router.get("/energy/site-devices")
def list_energy_site_devices(
    siteId: str = Query(...),
    pageSize: int = Query(default=200, ge=1, le=500),
    page: int = Query(default=0, ge=0),
    nameFilter: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    """`guard-energy` `GET /api/energy/site-devices` (`packages/data-adapter/src/list-realtime.ts`)."""
    with get_conn() as conn:
        site_row = conn.execute("SELECT id, customer_id FROM asset WHERE id = ? AND tenant_id = ?", (siteId, auth.tenant_id)).fetchone()
        if site_row and site_row["customer_id"]:
            rows = conn.execute(
                "SELECT id, name, label FROM device WHERE tenant_id = ? AND customer_id = ? ORDER BY id",
                (auth.tenant_id, site_row["customer_id"]),
            ).fetchall()
        else:
            rows = conn.execute("SELECT id, name, label FROM device WHERE tenant_id = ? ORDER BY id", (auth.tenant_id,)).fetchall()
    if nameFilter:
        kw = nameFilter.strip().lower()
        rows = [r for r in rows if kw in f"{r['label'] or ''} {r['name'] or ''}".lower()]
    sliced = rows[page * pageSize : (page + 1) * pageSize]
    has_next = (page + 1) * pageSize < len(rows)
    return {
        "data": [{"id": r["id"], "name": display_name_of(r["label"], r["name"], r["id"])} for r in sliced],
        "hasNext": has_next,
        "truncated": False,
    }


@router.get("/energy/scene-catalog")
def get_energy_scene_catalog(auth: AuthContext = Depends(get_auth_context)) -> List[Dict[str, Any]]:
    from app.services.topology_service import get_scene_catalog
    _ = auth
    return get_scene_catalog()


@router.post("/energy/scene-catalog/upload")
async def upload_scene_catalog_glb(
    request: Request,
    label: Optional[str] = Query(default=None),
    policy: str = Query(default="pure-glb", description="pure-glb | hybrid-3dgs-glb"),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.topology_service import get_scene_catalog, register_custom_scene_model
    from scripts.twin_asset_cli import inspect_any_asset

    raw, orig_fname = await _extract_uploaded_bytes(request, "custom_scene.glb")
    clean_orig = Path(orig_fname or "custom_scene.glb").name
    lower_name = clean_orig.lower()
    eff_policy = policy if policy in {"pure-glb", "hybrid-3dgs-glb"} else "pure-glb"

    if eff_policy == "pure-glb":
        if lower_name.endswith((".splat", ".ply", ".sog", ".ksplat")):
            raise HTTPException(
                status_code=400,
                detail="当前资产策略为 pure-glb，仅允许标准 .glb 模型；如需挂载 3DGS 高斯泼溅实景，请切换策略为 hybrid-3dgs-glb 或使用 scripts/twin_asset_cli.py",
            )
        if not lower_name.endswith(".glb"):
            raise HTTPException(status_code=400, detail="请上传 .glb 格式的标准二进制三维模型文件")
        if len(raw) < 20 or raw[:4] != b"glTF":
            raise HTTPException(status_code=400, detail="无效的 .glb 二进制文件头（缺少 glTF 2.0 魔数标识）")
        ext = ".glb"
        mtype = "glb"
    else:
        if lower_name.endswith(".ply"):
            raise HTTPException(
                status_code=400,
                detail="大体量原始 .ply 点云请先通过本地 CLI（python scripts/twin_asset_cli.py process-splat）裁切压缩为 32 字节 .splat 后注册",
            )
        if lower_name.endswith(".splat"):
            if len(raw) < 32 or (len(raw) % 32) != 0:
                raise HTTPException(status_code=400, detail="无效的 .splat 文件长度（标准 3DGS 记录须为 32 字节整数倍）")
            ext = ".splat"
            mtype = "splat"
        elif lower_name.endswith(".glb"):
            if len(raw) < 20 or raw[:4] != b"glTF":
                raise HTTPException(status_code=400, detail="无效的 .glb 二进制文件头")
            ext = ".glb"
            mtype = "glb"
        else:
            raise HTTPException(status_code=400, detail="hybrid-3dgs-glb 策略仅支持预处理后的 .splat 或 .glb 资产")

    max_bytes = 256 * 1024 * 1024 if eff_policy == "hybrid-3dgs-glb" else int(STYLE_PACKS_CATALOG.get("maxBytes") or (48 * 1024 * 1024))
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"模型体积超出上限 ({max_bytes // (1024 * 1024)} MB)")

    sha_full = hashlib.sha256(raw).hexdigest()
    sha = sha_full[:10]
    disk_name = f"custom-{sha}{ext}"
    disk_path = _object_store_dir() / disk_name
    disk_path.write_bytes(raw)

    manifest_name = f"custom-{sha}.asset-manifest.json"
    manifest_path = _object_store_dir() / manifest_name
    manifest_data = inspect_any_asset(disk_path, manifest_path)

    stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", Path(clean_orig).stem).strip("_") or "custom_model"
    safe_fname = f"{stem}{ext}"
    size_mb = len(raw) / (1024 * 1024)
    size_str = f"{size_mb:.2f} MB" if size_mb >= 1.0 else f"{max(1, len(raw) // 1024)} KB"
    disp_title = (label or "").strip() or stem
    url = f"/api/energy/custom-models/{sha}/{safe_fname}"
    entry: Dict[str, Any] = {
        "id": f"scene-custom-{sha}",
        "name": f"{disp_title} ({'3DGS' if mtype == 'splat' else '上传 GLB'} · {size_str})",
        "fileName": safe_fname,
        "diskFile": disk_name,
        "manifestFile": manifest_name,
        "size": len(raw),
        "sha256": sha_full,
        "builtin": False,
        "modelType": mtype,
        "assetPolicy": eff_policy,
        "splatUrl": url if mtype == "splat" else "",
        "modelUrl": url,
        "camera": manifest_data.get("recommendedCamera") or {"position": [0.0, 18.0, 36.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
        "uploadedTime": now_ms(),
    }
    register_custom_scene_model(entry)
    return {"ok": True, "scene": entry, "manifest": manifest_data, "catalog": get_scene_catalog()}


def _serve_file_with_http_range(fp: Path, request: Request, media_type: str) -> Response:
    file_size = fp.stat().st_size
    range_hdr = request.headers.get("range") or request.headers.get("Range")
    if range_hdr and range_hdr.startswith("bytes="):
        m = re.match(r"bytes=(\d*)-(\d*)", range_hdr.strip())
        if m:
            start_s, end_s = m.group(1), m.group(2)
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else (file_size - 1)
            end = min(end, file_size - 1)
            if 0 <= start <= end < file_size:
                with fp.open("rb") as f:
                    f.seek(start)
                    chunk = f.read(end - start + 1)
                return Response(
                    content=chunk,
                    status_code=206,
                    media_type=media_type,
                    headers={
                        "Accept-Ranges": "bytes",
                        "Content-Range": f"bytes {start}-{end}/{file_size}",
                        "Content-Length": str(len(chunk)),
                    },
                )
    return FileResponse(fp, media_type=media_type, headers={"Accept-Ranges": "bytes"})


@router.get("/energy/custom-models/{model_hash}/{filename}")
def serve_custom_catalog_glb(model_hash: str, filename: str, request: Request) -> Response:
    if not re.fullmatch(r"[0-9a-f]{8,24}", model_hash):
        raise HTTPException(status_code=400, detail="Invalid model hash")
    ext = ".splat" if str(filename).lower().endswith(".splat") else ".glb"
    fp = _object_store_dir() / f"custom-{model_hash}{ext}"
    if not fp.is_file():
        alt_fp = _object_store_dir() / f"custom-{model_hash}{'.glb' if ext == '.splat' else '.splat'}"
        fp = alt_fp if alt_fp.is_file() else fp
    if not fp.is_file():
        raise HTTPException(status_code=404, detail="Custom 3D model not found")
    mtype = "application/octet-stream" if fp.suffix.lower() == ".splat" else "model/gltf-binary"
    return _serve_file_with_http_range(fp, request, mtype)


@router.delete("/energy/scene-catalog/{scene_id}")
def delete_custom_catalog_glb(
    scene_id: str,
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.topology_service import get_scene_catalog, remove_custom_scene_model
    _ = auth
    if scene_id in {"scene-sx5h-campus", "scene-chiller-unit"}:
        raise HTTPException(status_code=400, detail="平台内置基线模型不可删除")
    removed = remove_custom_scene_model(scene_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"未找到自定义模型 '{scene_id}'")
    for fkey in ("diskFile", "manifestFile"):
        fname = removed.get(fkey)
        if fname:
            fp = _object_store_dir() / str(fname)
            if fp.is_file():
                fp.unlink()
    return {"ok": True, "deleted": scene_id, "catalog": get_scene_catalog()}


@router.get("/energy/topologies/{topology_id}/config")
def get_energy_topology_config(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    from app.services.sx5h_hospital_seed import ensure_sx5h_seed_up_to_date

    with get_conn() as conn:
        ensure_sx5h_seed_up_to_date(conn)
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
    if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    return {
        "id": row["id"],
        "tenant_id": row["tenant_id"],
        "customer_id": row["customer_id"],
        "title": row["title"],
        "kind": row["kind"],
        "readonly": bool(row["readonly"]),
        "source_template_id": row["source_template_id"],
        "revision": row["revision"],
        "updated_time": row["updated_time"],
        "configuration": json.loads(row["configuration"] or "{}"),
    }


@router.get("/energy/topologies/{topology_id}/runtime-context")
def get_energy_topology_runtime_context(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    return build_dashboard_runtime_context(topology_id, auth)


@router.get("/energy/topologies/{topology_id}/snapshot")
def get_energy_topology_snapshot(topology_id: str, auth: AuthContext = Depends(get_auth_context)) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard_snapshot WHERE dashboard_id = ? ORDER BY created_time DESC LIMIT 1", (topology_id,)).fetchone()
    if row:
        return {"id": row["id"], "dashboard_id": topology_id, "snapshot_type": row["snapshot_type"], "payload": json.loads(row["payload"] or "{}"), "created_time": row["created_time"]}
    return {"id": f"snap-{topology_id}", "dashboard_id": topology_id, "snapshot_type": "demo", "payload": {"capturedAt": ts, "mode": "demo", "entities": {}}, "created_time": ts}


@router.post("/energy/topologies/{topology_id}/data-mode")
def post_energy_topology_data_mode(
    topology_id: str,
    dataMode: str = Query(default="real"),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT configuration FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        cfg = json.loads(row["configuration"] or "{}")
        cfg.setdefault("runtime", {})["dataMode"] = dataMode
        conn.execute("UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?", (json.dumps(cfg, ensure_ascii=False), now_ms(), topology_id))
    return {"id": topology_id, "dataMode": dataMode}


@router.post("/energy/scene-templates/{template_id}/clone")
def clone_energy_scene_template(
    template_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    created = create_energy_topology(
        payload={
            "name": payload.get("title") or payload.get("name") or "新建冷热源三维场景",
            "customerId": payload.get("customer_id") or payload.get("customerId") or "customer-001",
            "siteId": payload.get("site_id") or payload.get("siteId") or "asset-park-001",
            "roots": [payload.get("root_asset_id") or "asset-park-001"],
            "templateId": template_id,
            "sceneInstance": True,
        },
        auth=auth,
    )
    return get_energy_topology_config(created["id"], auth)


# =============================================================================
# 4. Pure GLB Binary Automated Inspector & Visual Mesh-to-Role Object Bindings
# =============================================================================


def _mat4_mul_py(a: List[float], b: List[float]) -> List[float]:
    out = [0.0] * 16
    for col in range(4):
        c4 = col * 4
        b0, b1, b2, b3 = b[c4], b[c4 + 1], b[c4 + 2], b[c4 + 3]
        out[c4] = a[0] * b0 + a[4] * b1 + a[8] * b2 + a[12] * b3
        out[c4 + 1] = a[1] * b0 + a[5] * b1 + a[9] * b2 + a[13] * b3
        out[c4 + 2] = a[2] * b0 + a[6] * b1 + a[10] * b2 + a[14] * b3
        out[c4 + 3] = a[3] * b0 + a[7] * b1 + a[11] * b2 + a[15] * b3
    return out


def _mat4_from_trs_py(
    t: Optional[List[float]],
    q: Optional[List[float]],
    s: Optional[List[float]],
) -> List[float]:
    tx, ty, tz = (t or [0.0, 0.0, 0.0])[:3]
    qx, qy, qz, qw = (q or [0.0, 0.0, 0.0, 1.0])[:4]
    sx, sy, sz = (s or [1.0, 1.0, 1.0])[:3]
    x2, y2, z2 = qx + qx, qy + qy, qz + qz
    xx, xy, xz = qx * x2, qx * y2, qx * z2
    yy, yz, zz = qy * y2, qy * z2, qz * z2
    wx, wy, wz = qw * x2, qw * y2, qw * z2
    return [
        (1.0 - (yy + zz)) * sx, (xy + wz) * sx, (xz - wy) * sx, 0.0,
        (xy - wz) * sy, (1.0 - (xx + zz)) * sy, (yz + wx) * sy, 0.0,
        (xz + wy) * sz, (yz - wx) * sz, (1.0 - (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _infer_node_suggestion(nm: str, order_idx: int) -> Dict[str, Any]:
    if nm.startswith("Bldg_") or re.search(r"(Building|Tower|住院|门诊|医技|综合楼|康复|感染)", nm, re.I):
        clean_lbl = re.sub(r"^Bldg_[^_]+_", "", nm)
        if re.search(r"(热泵|冷热源|Chiller)", clean_lbl, re.I):
            return {"category": "building_hvac", "label": clean_lbl, "action": "scene_jump", "hmiRole": None, "hmiIndex": 0, "hex": "#4ade80"}
        if re.search(r"(换热|水力|泵站|Hydronic)", clean_lbl, re.I):
            return {"category": "building_hydronic", "label": clean_lbl, "action": "role_drawer", "hmiRole": "circulation_pumps", "hmiIndex": 0, "hex": "#22c55e"}
        return {"category": "building", "label": clean_lbl, "action": "campus_bldg", "hmiRole": None, "hmiIndex": 0, "hex": "#38bdf8"}
    if re.fullmatch(r"[1-9]", nm) or re.search(r"(模块机|热泵|冷水机|主机|Chiller|HeatPump)", nm, re.I):
        m_num = re.search(r"([1-9])", nm)
        idx = (int(m_num.group(1)) - 1) if m_num else max(0, order_idx)
        lbl = f"{nm}# 涡旋风冷热泵机组" if re.fullmatch(r"[1-9]", nm) else nm
        return {"category": "heat_pump", "label": lbl, "action": "role_drawer", "hmiRole": "heat_pump_units", "hmiIndex": idx, "hex": "#38bdf8"}
    if re.search(r"(离心泵|水泵|循环泵|补水|Pump)", nm, re.I):
        m_num = re.search(r"_(\d+)$", nm)
        idx = (int(m_num.group(1)) - 1) if m_num else 0
        return {"category": "pump", "label": nm, "action": "role_drawer", "hmiRole": "circulation_pumps", "hmiIndex": max(0, idx), "hex": "#22c55e"}
    if re.search(r"(PLC|控制柜|配电柜|电表|Meter)", nm, re.I):
        role = "inlet_meter" if re.search(r"(电表|进线|Meter)", nm, re.I) else "plc_controllers"
        return {"category": "plc", "label": nm, "action": "role_drawer", "hmiRole": role, "hmiIndex": 0, "hex": "#f59e0b"}
    return {"category": "equipment", "label": nm, "action": "role_drawer", "hmiRole": "heat_pump_units", "hmiIndex": 0, "hex": "#38bdf8"}


def _inspect_glb_binary_file(fp: Path, scene_entry: Dict[str, Any]) -> Dict[str, Any]:
    import struct

    if not fp.is_file():
        raise HTTPException(status_code=404, detail=f"GLB 模型文件不存在: {fp.name}")
    raw = fp.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise HTTPException(status_code=400, detail="无效的 .glb 二进制头（缺少 glTF 魔数）")
    version, _total_len = struct.unpack_from("<II", raw, 4)
    offset = 12
    gltf: Optional[Dict[str, Any]] = None
    while offset + 8 <= len(raw):
        chunk_len, chunk_type = struct.unpack_from("<II", raw, offset)
        offset += 8
        if chunk_type == 0x4E4F534A:  # JSON
            gltf = json.loads(raw[offset : offset + chunk_len].decode("utf-8"))
            break
        offset += chunk_len
    if not isinstance(gltf, dict):
        raise HTTPException(status_code=400, detail="GLB 文件缺少 JSON 结构块")

    nodes = gltf.get("nodes") or []
    meshes = gltf.get("meshes") or []
    accessors = gltf.get("accessors") or []
    materials = gltf.get("materials") or []
    animations = gltf.get("animations") or []

    min_xyz = [float("inf"), float("inf"), float("inf")]
    max_xyz = [float("-inf"), float("-inf"), float("-inf")]
    total_prims = 0
    fans: List[str] = []
    pipes: List[str] = []
    hidden_flows: List[str] = []
    env_nodes: List[str] = []
    interactive_map: Dict[str, Dict[str, Any]] = {}

    ident = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]

    def walk_node(n_idx: int, parent_mat: List[float], depth: int, group_key: Optional[str]) -> None:
        nonlocal total_prims
        if n_idx < 0 or n_idx >= len(nodes):
            return
        nd = nodes[n_idx]
        nm = str(nd.get("name") or f"Node_{n_idx}").strip()
        if re.search(r"_flow(_\d+)?$", nm, re.I):
            hidden_flows.append(nm)
            return

        local_m = list(nd["matrix"]) if isinstance(nd.get("matrix"), list) and len(nd["matrix"]) == 16 else _mat4_from_trs_py(nd.get("translation"), nd.get("rotation"), nd.get("scale"))
        world_m = _mat4_mul_py(parent_mat, local_m)

        is_fan = bool(re.search(r"(_spin_fan|^fan_|_fan$|风机叶轮|扇叶)", nm, re.I)) and not bool(re.search(r"fan-(rim|recess|hub)", nm, re.I))
        is_pipe = bool(re.search(r"^(Pipe_|L-\d+)|_pipe(_\d+)?$|管网|供水管|回水管|弯头|三通|法兰|变径", nm, re.I))
        is_env = bool(re.search(r"^(Env_|Ground|Road|Terrain|Floor|Site_Ground)|地面|道路|绿化|围墙", nm, re.I))
        is_minor_fitting = bool(re.search(r"^(XV-|V-|PI-|TI-|bolt|nut|screw)", nm, re.I))

        if is_fan and nm not in fans:
            fans.append(nm)
        if is_pipe and nm not in pipes:
            pipes.append(nm)
        if is_env and nm not in env_nodes:
            env_nodes.append(nm)

        is_container_group = (depth == 0 and nd.get("mesh") is None and bool(nd.get("children"))) or nm in {"设备", "管线", "地下设施与管网示意"}
        is_fitting_group = nm.startswith(("弯头", "三通", "两通", "四通", "变径", "法兰"))
        curr_group = group_key
        if not curr_group and not is_pipe and not is_env and not is_fan and not is_minor_fitting and not is_container_group and not is_fitting_group:
            if (
                re.fullmatch(r"[1-9]", nm)
                or nm.startswith(("Bldg_", "立式管道离心泵", "PLC控制柜"))
                or (1 <= depth <= 2 and not nm.lower().startswith(("scene", "root", "world", "sketchfab", "gltf")))
                or re.search(r"(Building|Tower|Chiller|Pump|冷吨|锅炉|模块机|热泵|水泵|冷却塔|软化水|补水|集水器|分水器|水箱|加药|住院|门诊|医技|手术|放射|康复|机房)", nm, re.I)
            ):
                curr_group = nm

        m_idx = nd.get("mesh")
        if isinstance(m_idx, int) and 0 <= m_idx < len(meshes):
            prims = meshes[m_idx].get("primitives") or []
            total_prims += len(prims)
            pick_key = curr_group or (nm if (not is_pipe and not is_env and not is_fan and not is_minor_fitting and not is_fitting_group) else None)
            if pick_key:
                entry = interactive_map.get(pick_key)
                if not entry:
                    sug = _infer_node_suggestion(pick_key, len(interactive_map))
                    entry = {
                        "nodeName": pick_key,
                        "meshCount": 0,
                        **sug,
                    }
                    interactive_map[pick_key] = entry
                entry["meshCount"] += max(1, len(prims))

            for pr in prims:
                pos_acc_idx = (pr.get("attributes") or {}).get("POSITION")
                if isinstance(pos_acc_idx, int) and 0 <= pos_acc_idx < len(accessors):
                    acc = accessors[pos_acc_idx]
                    amin, amax = acc.get("min"), acc.get("max")
                    if isinstance(amin, list) and isinstance(amax, list) and len(amin) >= 3 and len(amax) >= 3:
                        norm_div = 1.0
                        if acc.get("normalized"):
                            norm_div = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}.get(acc.get("componentType"), 1.0)
                        for x0 in (amin[0] / norm_div, amax[0] / norm_div):
                            for y0 in (amin[1] / norm_div, amax[1] / norm_div):
                                for z0 in (amin[2] / norm_div, amax[2] / norm_div):
                                    wx = world_m[0] * x0 + world_m[4] * y0 + world_m[8] * z0 + world_m[12]
                                    wy = world_m[1] * x0 + world_m[5] * y0 + world_m[9] * z0 + world_m[13]
                                    wz = world_m[2] * x0 + world_m[6] * y0 + world_m[10] * z0 + world_m[14]
                                    if wx < min_xyz[0]:
                                        min_xyz[0] = wx
                                    if wx > max_xyz[0]:
                                        max_xyz[0] = wx
                                    if wy < min_xyz[1]:
                                        min_xyz[1] = wy
                                    if wy > max_xyz[1]:
                                        max_xyz[1] = wy
                                    if wz < min_xyz[2]:
                                        min_xyz[2] = wz
                                    if wz > max_xyz[2]:
                                        max_xyz[2] = wz

        for ch_idx in nd.get("children") or []:
            walk_node(ch_idx, world_m, depth + 1, curr_group)

    sc_idx = int(gltf.get("scene") or 0)
    scenes = gltf.get("scenes") or []
    root_nodes = scenes[sc_idx].get("nodes", []) if 0 <= sc_idx < len(scenes) else list(range(len(nodes)))
    for r_idx in root_nodes:
        walk_node(r_idx, ident, 0, None)

    has_bounds = math.isfinite(min_xyz[0]) and math.isfinite(max_xyz[0])
    if has_bounds:
        center = [round((min_xyz[i] + max_xyz[i]) * 0.5, 3) for i in range(3)]
        span = [round(max_xyz[i] - min_xyz[i], 3) for i in range(3)]
        b_min = [round(v, 3) for v in min_xyz]
        b_max = [round(v, 3) for v in max_xyz]
        offset_m = round(math.hypot(center[0], center[2]), 2)
    else:
        center, span, b_min, b_max, offset_m = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0.0

    origin_ok = offset_m < 250.0
    warnings: List[str] = []
    if not origin_ok:
        warnings.append(f"检测到模型水平几何中心偏离原点 {offset_m}m（常见于未归零的大地坐标 CAD 导出），建议归零以防深度缓冲闪烁")
    if not interactive_map:
        warnings.append("未识别到独立命名的楼体或设备子节点，整个模型将作为单一网格渲染")

    return {
        "sceneId": scene_entry.get("id"),
        "sceneName": scene_entry.get("name"),
        "fileName": scene_entry.get("fileName") or fp.name,
        "fileSizeBytes": len(raw),
        "gltfVersion": f"{version}.0",
        "pureGlbVerified": True,
        "stats": {
            "nodeCount": len(nodes),
            "meshCount": len(meshes),
            "primitiveCount": total_prims,
            "materialCount": len(materials),
            "animationCount": len(animations),
            "interactiveCount": len(interactive_map),
            "fanCount": len(fans),
            "pipeCount": len(pipes),
            "hiddenFlowConeCount": len(hidden_flows),
        },
        "bounds": {"min": b_min, "max": b_max, "center": center, "size": span},
        "originHealth": {
            "status": "ok" if origin_ok else "warn_cad_drift",
            "offsetMeters": offset_m,
            "message": "几何中心靠近原点，深度缓冲精度良好" if origin_ok else f"几何中心偏移 {offset_m}m，渲染器已自动归一化居中",
        },
        "interactiveNodes": list(interactive_map.values()),
        "fans": fans[:32],
        "pipes": pipes[:48],
        "environmentNodes": env_nodes[:20],
        "warnings": warnings,
    }


def _resolve_catalog_scene_glb_path(scene_id_or_url: str) -> Tuple[Path, Dict[str, Any]]:
    from app.services.topology_service import get_scene_catalog

    catalog = get_scene_catalog()
    matched = next(
        (
            c
            for c in catalog
            if c.get("id") == scene_id_or_url
            or c.get("modelUrl") == scene_id_or_url
            or c.get("fileName") == scene_id_or_url
        ),
        None,
    )
    if matched:
        if matched.get("diskFile"):
            return _object_store_dir() / str(matched["diskFile"]), matched
        return _resolve_builtin_glb_path(f"{matched.get('id')} {matched.get('fileName')}"), matched

    m_custom = re.search(r"/api/energy/custom-models/([0-9a-f]{8,24})/([^/?#]+)", scene_id_or_url or "")
    if m_custom:
        sha, fn = m_custom.group(1), m_custom.group(2)
        ext = ".splat" if fn.lower().endswith(".splat") else ".glb"
        return _object_store_dir() / f"custom-{sha}{ext}", {"id": f"scene-custom-{sha}", "name": fn, "fileName": fn}

    p = _resolve_builtin_glb_path(scene_id_or_url)
    return p, {"id": scene_id_or_url, "name": p.name, "fileName": p.name}


@router.get("/energy/scene-catalog/{scene_id}/inspect")
def inspect_catalog_glb_model(
    scene_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from scripts.twin_asset_cli import inspect_3dgs

    _ = auth
    fp, entry = _resolve_catalog_scene_glb_path(scene_id)
    if fp.suffix.lower() == ".splat":
        sidecar = _object_store_dir() / str(entry.get("manifestFile") or f"{fp.stem}.asset-manifest.json")
        data = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else inspect_3dgs(fp)
        return {
            **data,
            "sceneId": entry.get("id"),
            "sceneName": entry.get("name"),
            "pureGlbVerified": False,
            "modelType": "splat",
            "assetPolicy": entry.get("assetPolicy") or "hybrid-3dgs-glb",
            "interactiveNodes": [],
        }
    return _inspect_glb_binary_file(fp, entry)


@router.get("/energy/topologies/{topology_id}/object-bindings")
def get_topology_object_bindings(
    topology_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        peer_rows = conn.execute(
            "SELECT id, title FROM dashboard WHERE tenant_id = ? AND kind = 'instance' AND (? IS NULL OR customer_id = ?) ORDER BY updated_time DESC",
            (auth.tenant_id, row["customer_id"], row["customer_id"]),
        ).fetchall()

    cfg = json.loads(row["configuration"] or "{}")
    scenes = (cfg.get("scene3d") or {}).get("scenes") or []
    active_sc_id = (cfg.get("runtime") or {}).get("activeSceneId") or (cfg.get("scene3d") or {}).get("activeSceneId")
    active_sc = next((s for s in scenes if s.get("id") == active_sc_id), scenes[0] if scenes else {})
    model_url = str(active_sc.get("modelUrl") or "/models/tianjiao.glb")
    fp, sc_entry = _resolve_catalog_scene_glb_path(active_sc.get("id") or model_url)
    if not fp.is_file():
        fp, sc_entry = _resolve_catalog_scene_glb_path(model_url)
    inspection = _inspect_glb_binary_file(fp, sc_entry) if fp.is_file() else None

    return {
        "topologyId": topology_id,
        "readonly": bool(row["readonly"]),
        "revision": int(row["revision"] or 1),
        "modelUrl": model_url,
        "bindings": list(cfg.get("objectBindings") or []),
        "availableTargets": [{"id": r["id"], "title": r["title"]} for r in peer_rows if r["id"] != topology_id],
        "availableRoles": [
            {"role": "heat_pump_units", "label": "风冷热泵主机群 (heat_pump_units)"},
            {"role": "circulation_pumps", "label": "冷冻/采暖循环水泵 (circulation_pumps)"},
            {"role": "inlet_meter", "label": "总进线电能表 (inlet_meter)"},
            {"role": "plc_controllers", "label": "群控 PLC 控制柜 (plc_controllers)"},
        ],
        "inspection": inspection,
    }


@router.put("/energy/topologies/{topology_id}/object-bindings")
def save_topology_object_bindings(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    raw_bindings = payload.get("bindings")
    if not isinstance(raw_bindings, list):
        raise HTTPException(status_code=422, detail="bindings 必须为数组")

    allowed_actions = {"role_drawer", "campus_bldg", "scene_jump"}
    cleaned: List[Dict[str, Any]] = []
    seen_nodes: set[str] = set()
    for item in raw_bindings:
        if not isinstance(item, dict):
            continue
        node_name = str(item.get("nodeName") or "").strip()
        if not node_name or node_name in seen_nodes:
            continue
        action = str(item.get("action") or "role_drawer").strip()
        if action not in allowed_actions:
            raise HTTPException(status_code=422, detail=f"不支持的节点绑定动作: {action}")
        seen_nodes.add(node_name)
        cleaned.append(
            {
                "nodeName": node_name,
                "label": str(item.get("label") or node_name).strip()[:64],
                "action": action,
                "hmiRole": str(item.get("hmiRole") or "").strip() or None,
                "hmiIndex": max(0, int(item.get("hmiIndex") or 0)),
                "targetDashboardId": str(item.get("targetDashboardId") or "").strip() or None,
                "hex": str(item.get("hex") or "#38bdf8").strip()[:16],
            }
        )

    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if bool(row["readonly"]) or row["kind"] == "template":
            raise HTTPException(status_code=403, detail="只读基线模板禁止直接修改构件绑定，请在派生的客户实例上配置")

        before_str = row["configuration"] or "{}"
        cfg = json.loads(before_str)
        cfg["objectBindings"] = cleaned
        next_rev = int(row["revision"] or 1) + 1
        cfg.setdefault("meta", {})["revision"] = next_rev

        conn.execute(
            "UPDATE dashboard SET revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (next_rev, json.dumps(cfg, ensure_ascii=False), ts, topology_id),
        )
        conn.execute(
            """
            INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"rev-{uuid.uuid4().hex[:12]}",
                topology_id,
                next_rev,
                json.dumps([{"op": "replace", "path": "/objectBindings", "value": cleaned}], ensure_ascii=False),
                before_str,
                auth.actor,
                f"更新三维模型构件语义绑定（共 {len(cleaned)} 项）",
                ts,
            ),
        )

    return {
        "ok": True,
        "topologyId": topology_id,
        "revision": next_rev,
        "bindings": cleaned,
    }


# =============================================================================
# 5. Asset-Group Driven Reverse Scene Index & Peer Sibling Navigation
#    (Implements PRODUCT-CHARTER §2.3: area / space / item / physical)
# =============================================================================


@router.get("/energy/sites/{site_id}/asset-scene-index")
def get_site_asset_scene_reverse_index(
    site_id: str,
    currentTopologyId: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from app.services.topology_service import build_site_asset_scene_index

    with get_conn() as conn:
        site_row = conn.execute("SELECT customer_id FROM asset WHERE id = ? AND tenant_id = ?", (site_id, auth.tenant_id)).fetchone()
        if not site_row:
            raise HTTPException(status_code=404, detail=f"场站 '{site_id}' 不存在")
        if auth.role == UserRole.CUSTOMER_USER and site_row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        return build_site_asset_scene_index(conn, auth.tenant_id, site_id, current_topology_id=currentTopologyId)


@router.get("/energy/assets/{asset_id}/scenes")
def list_scenes_by_asset_reverse_lookup(
    asset_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from app.services.topology_service import build_site_asset_scene_index

    with get_conn() as conn:
        arow = conn.execute("SELECT * FROM asset WHERE id = ? AND tenant_id = ?", (asset_id, auth.tenant_id)).fetchone()
        if not arow:
            raise HTTPException(status_code=404, detail=f"资产 '{asset_id}' 不存在")
        if auth.role == UserRole.CUSTOMER_USER and arow["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        site_row = (
            arow
            if arow["type"] == "综合能源园区"
            else conn.execute(
                "SELECT * FROM asset WHERE tenant_id = ? AND customer_id = ? AND type = '综合能源园区' ORDER BY id LIMIT 1",
                (auth.tenant_id, arow["customer_id"]),
            ).fetchone()
        )
        if not site_row:
            return {
                "assetId": asset_id,
                "label": display_name_of(arow["label"], arow["name"], asset_id),
                "hasScene": False,
                "statusLabel": "未建场景",
                "boundScenes": [],
            }
        idx_data = build_site_asset_scene_index(conn, auth.tenant_id, site_row["id"])
        bound = idx_data["reverseMap"].get(asset_id, [])
        return {
            "assetId": asset_id,
            "siteId": site_row["id"],
            "label": display_name_of(arow["label"], arow["name"], asset_id),
            "hasScene": len(bound) > 0,
            "statusLabel": "已建场景" if bound else "未建场景",
            "boundScenes": bound,
        }


@router.get("/energy/topologies/{topology_id}/peer-navigation")
def get_topology_peer_group_navigation(
    topology_id: str,
    groupKind: Optional[str] = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from app.services.topology_service import build_site_asset_scene_index

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        card = _topology_card_from_dashboard_row(conn, row)
        if row["kind"] == "template" or not card.get("siteId"):
            site_fallback = conn.execute(
                "SELECT id FROM asset WHERE tenant_id = ? AND type = '综合能源园区' ORDER BY id LIMIT 1",
                (auth.tenant_id,),
            ).fetchone()
            eff_site_id = site_fallback["id"] if site_fallback else "asset-park-001"
        else:
            eff_site_id = card["siteId"]

        idx_data = build_site_asset_scene_index(conn, auth.tenant_id, eff_site_id, current_topology_id=topology_id)

    native_gk = card.get("groupKind") or "area"
    active_gk = groupKind if groupKind in {"area", "space", "item", "physical"} else native_gk
    active_bucket = idx_data["groupsByKind"].get(active_gk) or idx_data["groupsByKind"]["area"]

    return {
        "topologyId": topology_id,
        "topologyTitle": row["title"],
        "kind": row["kind"],
        "platform": card["platform"],
        "nativeGroupKind": native_gk,
        "activeGroupKind": active_gk,
        "siteId": idx_data["siteId"],
        "siteLabel": idx_data["siteLabel"],
        "activeBucket": active_bucket,
        "groupsByKind": idx_data["groupsByKind"],
    }


# =============================================================================
# 6. Invisible 3D Hit-Volumes API for 3DGS / Hybrid Scenes (`hitVolumes[]`)
# =============================================================================


@router.get("/energy/topologies/{topology_id}/hit-volumes")
def get_topology_hit_volumes(
    topology_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")

    cfg = json.loads(row["configuration"] or "{}")
    extra = cfg.get("ngxTopologyMeta") or {}
    scenes = (cfg.get("scene3d") or {}).get("scenes") or []
    act_id = (cfg.get("runtime") or {}).get("activeSceneId") or (cfg.get("scene3d") or {}).get("activeSceneId")
    act_sc = next((s for s in scenes if s.get("id") == act_id), scenes[0] if scenes else {})
    return {
        "topologyId": topology_id,
        "readonly": bool(row["readonly"]),
        "assetPolicy": extra.get("assetPolicy") or (cfg.get("meta") or {}).get("assetPolicy") or "pure-glb",
        "activeSceneId": act_sc.get("id"),
        "modelType": act_sc.get("modelType") or "glb",
        "hitVolumes": list(act_sc.get("hitVolumes") or []),
    }


@router.put("/energy/topologies/{topology_id}/hit-volumes")
def save_topology_hit_volumes(
    topology_id: str,
    payload: Dict[str, Any] = Body(...),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    raw_vols = payload.get("hitVolumes")
    if not isinstance(raw_vols, list):
        raise HTTPException(status_code=422, detail="hitVolumes 必须为数组")

    allowed_actions = {"role_drawer", "campus_bldg", "scene_jump"}
    cleaned: List[Dict[str, Any]] = []
    for idx, v in enumerate(raw_vols):
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or f"hv-{idx + 1}").strip()
        lbl = str(v.get("label") or vid).strip()[:64]
        bmin = v.get("min") or [-0.8, -0.5, -0.8]
        bmax = v.get("max") or [0.8, 0.8, 0.8]
        if not (isinstance(bmin, list) and isinstance(bmax, list) and len(bmin) == 3 and len(bmax) == 3):
            raise HTTPException(status_code=422, detail=f"hitVolume '{vid}' min/max 须为三维坐标数组")
        vmin = [round(min(float(bmin[i]), float(bmax[i])), 3) for i in range(3)]
        vmax = [round(max(float(bmin[i]), float(bmax[i])), 3) for i in range(3)]
        act = str(v.get("action") or "role_drawer").strip()
        if act not in allowed_actions:
            raise HTTPException(status_code=422, detail=f"不支持的碰撞盒动作: {act}")
        cleaned.append({
            "id": vid,
            "label": lbl,
            "min": vmin,
            "max": vmax,
            "action": act,
            "hmiRole": str(v.get("hmiRole") or "").strip() or None,
            "hmiIndex": max(0, int(v.get("hmiIndex") or 0)),
            "targetDashboardId": str(v.get("targetDashboardId") or "").strip() or None,
            "hex": str(v.get("hex") or ("#4ade80" if act == "scene_jump" else "#38bdf8")).strip()[:16],
        })

    ts = now_ms()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?", (topology_id, auth.tenant_id)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if bool(row["readonly"]) or row["kind"] == "template":
            raise HTTPException(status_code=403, detail="只读基线模板禁止直接修改碰撞盒，请在派生的客户实例上标定")

        before_str = row["configuration"] or "{}"
        cfg = json.loads(before_str)
        scenes = (cfg.get("scene3d") or {}).get("scenes") or []
        act_id = (cfg.get("runtime") or {}).get("activeSceneId") or (cfg.get("scene3d") or {}).get("activeSceneId")
        sc_idx = next((i for i, s in enumerate(scenes) if s.get("id") == act_id), 0)
        if scenes:
            scenes[sc_idx]["hitVolumes"] = cleaned
        next_rev = int(row["revision"] or 1) + 1
        cfg.setdefault("meta", {})["revision"] = next_rev

        conn.execute(
            "UPDATE dashboard SET revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (next_rev, json.dumps(cfg, ensure_ascii=False), ts, topology_id),
        )
        conn.execute(
            """
            INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"rev-{uuid.uuid4().hex[:12]}",
                topology_id,
                next_rev,
                json.dumps([{"op": "replace", "path": f"/scene3d/scenes/{sc_idx}/hitVolumes", "value": cleaned}], ensure_ascii=False),
                before_str,
                auth.actor,
                f"标定 3DGS 透明空间碰撞盒（共 {len(cleaned)} 个）",
                ts,
            ),
        )

    return {"ok": True, "topologyId": topology_id, "revision": next_rev, "hitVolumes": cleaned}


# =============================================================================
# 7. Standard Template Package ZIP Export/Import (`sha256` Lock) &
#    Lossless Template-to-Instance Upgrade Detection & Sync
# =============================================================================


@router.get("/energy/scene-templates/{template_id}/export-zip")
def export_scene_template_zip(
    template_id: str,
    includeModel: bool = Query(default=False, description="Whether to bundle binary .glb/.splat inside the ZIP"),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Response:
    from app.services.template_package_service import export_template_package_zip

    zip_bytes, dl_filename, manifest = export_template_package_zip(
        template_id=template_id,
        tenant_id=auth.tenant_id,
        include_model=bool(includeModel),
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{dl_filename}"',
            "X-Template-Package-Format": str(manifest.get("packageFormat") or "idt-twin-template-package/v3"),
            "X-Template-Version": str(manifest.get("templateVersion") or "1.0.0"),
        },
    )


@router.get("/energy/topologies/{topology_id}/template-upgrade-check")
def check_topology_template_upgrade(
    topology_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    from app.services.template_package_service import compute_template_upgrade_status

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (topology_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")
        if row["kind"] != "instance":
            return {
                "topologyId": topology_id,
                "status": "template_self",
                "updateAvailable": False,
                "sourceTemplateId": None,
            }
        return compute_template_upgrade_status(conn, row, auth.tenant_id)


@router.post("/energy/topologies/{topology_id}/sync-template")
def sync_topology_with_template(
    topology_id: str,
    payload: Dict[str, Any] = Body(default={}),
    dryRun: Optional[bool] = Query(default=None),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.template_package_service import sync_instance_with_source_template

    eff_dry_run = bool(dryRun) if dryRun is not None else bool((payload or {}).get("dryRun", False))
    return sync_instance_with_source_template(
        topology_id=topology_id,
        tenant_id=auth.tenant_id,
        actor=auth.actor,
        dry_run=eff_dry_run,
    )


# =============================================================================
# 8. Live Meteorological Feed (`/api/energy/env/weather`) &
#    Read-Only Pure Showcase Share Links (`/api/energy/topologies/{id}/shares`,
#    `/api/energy/public/share-manifest`)
# =============================================================================

SHARE_TTL_MS_MAP: Dict[str, Optional[int]] = {
    "7d": 7 * 86_400_000,
    "30d": 30 * 86_400_000,
    "forever": None,
}


def _load_tenant_share_links(conn: Any, tenant_id: str = "tenant-001") -> Dict[str, Dict[str, Any]]:
    row = conn.execute(
        """
        SELECT json_v, str_v FROM attribute_kv
        WHERE entity_type = 'TENANT' AND entity_id = ?
          AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'scada3d_share_links'
        """,
        (tenant_id,),
    ).fetchone()
    if not row:
        return {}
    raw = row["json_v"] or row["str_v"] or "{}"
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _save_tenant_share_links(conn: Any, tenant_id: str, links_map: Dict[str, Dict[str, Any]]) -> None:
    ts = now_ms()
    conn.execute(
        """
        INSERT INTO attribute_kv (entity_type, entity_id, attribute_type, attribute_key, bool_v, str_v, long_v, dbl_v, json_v, last_update_ts)
        VALUES ('TENANT', ?, 'SERVER_SCOPE', 'scada3d_share_links', NULL, NULL, NULL, NULL, ?, ?)
        ON CONFLICT(entity_type, entity_id, attribute_type, attribute_key) DO UPDATE SET
          json_v = excluded.json_v,
          last_update_ts = excluded.last_update_ts
        """,
        (tenant_id, json.dumps(links_map, ensure_ascii=False), ts),
    )


def _resolve_site_weather_inputs_for_dashboard(conn: Any, row: Any) -> Tuple[Dict[str, Any], List[str], Dict[str, Any]]:
    cfg = json.loads(row["configuration"] or "{}")
    sc = _resolve_instance_scope(conn, row, cfg)
    site_id = sc.get("siteId")
    site_attrs: Dict[str, Any] = {}
    if site_id:
        attr_rows = conn.execute(
            """
            SELECT attribute_key, bool_v, str_v, long_v, dbl_v, json_v
            FROM attribute_kv
            WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'
            """,
            (site_id,),
        ).fetchall()
        for ar in attr_rows:
            val = extract_typed_value(ar)
            if val is not None:
                site_attrs[ar["attribute_key"]] = val

    role_bindings = ((cfg.get("dataSources") or {}).get("roleBindings")) or {}
    env_ids = [str(x) for x in (role_bindings.get("env_sensor") or []) if x]
    if not env_ids and row["customer_id"]:
        d_rows = conn.execute(
            "SELECT id FROM device WHERE customer_id = ? AND type IN ('ENV_SENSOR', 'WEATHER_STATION') ORDER BY id",
            (row["customer_id"],),
        ).fetchall()
        env_ids = [str(r["id"]) for r in d_rows]
    return site_attrs, env_ids, sc


@router.get("/energy/env/weather")
def get_live_site_weather_feed(
    topologyId: Optional[str] = Query(default=None),
    token: Optional[str] = Query(default=None),
    lat: Optional[float] = Query(default=None),
    lon: Optional[float] = Query(default=None),
    city: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """
    Read-only meteorological & solar astronomy feed (platformized alignment of 150 `weather-feed.js`
    & `gt-share-weather-1`): resolves coordinates dynamically from `topologyId` or share `token`,
    fetches live WMO/QWeather weather code & Beaufort wind scale, and falls back to `env_sensor` +
    NOAA solar astronomy when offline. Exposes zero device IDs or credentials.
    """
    from app.services.geo_astronomy_service import compute_site_geo_weather
    from app.services.sx5h_hospital_seed import ensure_sx5h_seed_up_to_date

    with get_conn() as conn:
        ensure_sx5h_seed_up_to_date(conn)
        eff_tid = (topologyId or "").strip()
        if not eff_tid and token:
            links = _load_tenant_share_links(conn, "tenant-001")
            hit = links.get(str(token).strip())
            if hit:
                exp = hit.get("expiresAtMs")
                if not exp or int(exp) > now_ms():
                    eff_tid = str(hit.get("topologyId") or "")

        site_attrs: Dict[str, Any] = {}
        env_ids: List[str] = []
        if eff_tid:
            row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (eff_tid,)).fetchone()
            if row:
                site_attrs, env_ids, _ = _resolve_site_weather_inputs_for_dashboard(conn, row)
        if lat is not None:
            site_attrs["latitude"] = float(lat)
        if lon is not None:
            site_attrs["longitude"] = float(lon)
        if city:
            site_attrs["city"] = str(city).strip()[:32]

        return compute_site_geo_weather(
            conn,
            site_attrs,
            env_device_ids=env_ids,
            include_admin_meta=not bool(token),
        )


@router.post("/energy/weather/test")
def test_energy_weather_connection(
    payload: Dict[str, Any] = Body(default={}),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    from app.services.geo_astronomy_service import test_qweather_connection

    return test_qweather_connection(
        tenant_id=auth.tenant_id,
        weather_provider=(payload or {}).get("weather_provider") or (payload or {}).get("provider") or None,
        qweather_api_host=(payload or {}).get("qweather_api_host") or (payload or {}).get("qweather_base_url") or None,
        qweather_api_key=(payload or {}).get("qweather_api_key") or (payload or {}).get("qweather_appkey") or None,
        location=(payload or {}).get("location") or (payload or {}).get("qweather_location") or None,
        city=str((payload or {}).get("city") or "当前场站"),
    )


@router.get("/energy/topologies/{topology_id}/shares")
def list_topology_share_links(
    topology_id: str,
    auth: AuthContext = Depends(get_auth_context),
) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (topology_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Topology '{topology_id}' not found")
        if auth.role == UserRole.CUSTOMER_USER and row["customer_id"] != auth.customer_id:
            raise HTTPException(status_code=403, detail="Forbidden")

        now = now_ms()
        links = _load_tenant_share_links(conn, auth.tenant_id)
        items = [
            v
            for v in links.values()
            if v.get("topologyId") == topology_id and (not v.get("expiresAtMs") or int(v["expiresAtMs"]) > now)
        ]
        items.sort(key=lambda x: int(x.get("createdAtMs") or 0), reverse=True)

    return {
        "topologyId": topology_id,
        "canCreate": auth.role == UserRole.TENANT_ADMIN and row["kind"] == "instance",
        "items": items,
    }


@router.post("/energy/topologies/{topology_id}/shares")
def create_topology_share_link(
    topology_id: str,
    payload: Dict[str, Any] = Body(default={}),
    auth: AuthContext = Depends(require_tenant_admin),
) -> Dict[str, Any]:
    ttl = str((payload or {}).get("ttl") or "7d").strip()
    if ttl not in SHARE_TTL_MS_MAP:
        raise HTTPException(status_code=422, detail="ttl 仅支持 7d / 30d / forever")
    memo = str((payload or {}).get("memo") or "").strip()[:80]

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'instance'",
            (topology_id, auth.tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Instance '{topology_id}' not found")

        now = now_ms()
        links = _load_tenant_share_links(conn, auth.tenant_id)
        # Reuse existing active link with identical (topologyId, ttl, memo) per `gt-share-link-1`
        for existing in links.values():
            if (
                existing.get("topologyId") == topology_id
                and existing.get("ttl") == ttl
                and str(existing.get("memo") or "") == memo
                and (not existing.get("expiresAtMs") or int(existing["expiresAtMs"]) > now)
            ):
                return {"ok": True, "reused": True, **existing}

        tok = f"sh_{uuid.uuid4().hex[:16]}"
        dur_ms = SHARE_TTL_MS_MAP[ttl]
        exp_ms = (now + dur_ms) if dur_ms is not None else None
        record = {
            "token": tok,
            "topologyId": topology_id,
            "sceneName": row["title"],
            "ttl": ttl,
            "memo": memo,
            "createdAtMs": now,
            "expiresAtMs": exp_ms,
            "path": f"/?view=share&token={tok}",
        }
        links[tok] = record
        _save_tenant_share_links(conn, auth.tenant_id, links)
    return {"ok": True, "reused": False, **record}


@router.get("/energy/public/share-manifest")
def get_public_share_manifest(
    token: Optional[str] = Query(default=None),
    dash: Optional[str] = Query(default=None),
) -> Dict[str, Any]:
    """
    Sanitized read-only presentation manifest for `?view=share` (`gt-share-1`):
    Returns ONLY pure 3D geometry configuration, camera presets, display names, and meteorological
    context. Strips all telemetry, device UUIDs, L2 code overrides, scene jump portals, and admin metadata.
    """
    from app.services.geo_astronomy_service import compute_site_geo_weather
    from app.services.sx5h_hospital_seed import ensure_sx5h_seed_up_to_date

    with get_conn() as conn:
        ensure_sx5h_seed_up_to_date(conn)
        now = now_ms()
        target_id = (dash or "").strip()
        memo = ""
        ttl = "forever"
        if token:
            links = _load_tenant_share_links(conn, "tenant-001")
            rec = links.get(str(token).strip())
            if not rec:
                raise HTTPException(status_code=404, detail="分享链接不存在或已失效")
            if rec.get("expiresAtMs") and int(rec["expiresAtMs"]) <= now:
                raise HTTPException(status_code=410, detail="分享链接已过期")
            target_id = str(rec.get("topologyId") or "")
            memo = str(rec.get("memo") or "")
            ttl = str(rec.get("ttl") or "7d")

        if target_id:
            row = conn.execute("SELECT * FROM dashboard WHERE id = ? AND kind = 'instance'", (target_id,)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM dashboard WHERE kind = 'instance' ORDER BY CASE WHEN id LIKE '%hospital%' THEN 0 WHEN id LIKE '%campus%' THEN 1 ELSE 2 END, updated_time DESC LIMIT 1"
            ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到可展示的三维场景实例")

        cfg = json.loads(row["configuration"] or "{}")
        site_attrs, env_ids, sc_info = _resolve_site_weather_inputs_for_dashboard(conn, row)
        geo_weather = compute_site_geo_weather(
            conn,
            site_attrs,
            env_device_ids=env_ids,
            include_admin_meta=False,
        )

    raw_scene3d = copy.deepcopy(cfg.get("scene3d") or {})
    for sc_item in raw_scene3d.get("scenes") or []:
        sc_item["spatialProxies"] = []
        for hv in sc_item.get("hitVolumes") or []:
            hv["deviceId"] = None
            hv["targetDashboardId"] = None
            hv["hmiRole"] = None

    clean_bindings: List[Dict[str, Any]] = []
    for b in cfg.get("objectBindings") or []:
        if not isinstance(b, dict) or not b.get("nodeName"):
            continue
        clean_bindings.append(
            {
                "nodeName": b.get("nodeName"),
                "label": b.get("label") or b.get("nodeName"),
                "category": b.get("category") or "building",
                "bldgKey": b.get("bldgKey"),
                "entryFloor": b.get("entryFloor"),
                "isFocus": bool(b.get("isFocus")),
                "hex": b.get("hex") or "#38bdf8",
                "action": "campus_bldg" if b.get("bldgKey") or str(b.get("category") or "").startswith("building") else "none",
                "deviceId": None,
                "hmiRole": None,
                "targetDashboardId": None,
            }
        )

    return {
        "v": 1,
        "topologyId": row["id"],
        "sceneName": row["title"],
        "projectName": sc_info.get("siteName") or geo_weather.get("city") or "",
        "ttl": ttl,
        "memo": memo,
        "configuration": {
            "schemaVersion": cfg.get("schemaVersion", "2.0.0"),
            "meta": {
                "id": row["id"],
                "name": row["title"],
                "kind": "instance",
                "readonly": True,
                "shareMode": True,
            },
            "scope": {
                "siteName": sc_info.get("siteName"),
                "regionLabel": sc_info.get("rootName"),
            },
            "runtime": {
                "activeSceneId": (cfg.get("runtime") or {}).get("activeSceneId") or raw_scene3d.get("activeSceneId"),
                "dataMode": "share",
            },
            "scene3d": raw_scene3d,
            "objectBindings": clean_bindings,
            "widgets": [],
        },
        "runtimeContext": {
            "siteAttrs": {
                "city": geo_weather.get("city"),
                "latitude": geo_weather.get("latitude"),
                "longitude": geo_weather.get("longitude"),
                "timezone": geo_weather.get("timezone"),
            },
            "geoWeather": geo_weather,
            "devices": {},
            "roles": {},
        },
    }


