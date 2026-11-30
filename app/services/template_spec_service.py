from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from app.db import BASE_DIR, get_conn, get_db_path

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR") or BASE_DIR.parent)
NGX_REPO_DIR = Path(os.environ.get("NGX_REPO_DIR") or (WORKSPACE_DIR / "3d-ngx"))
CAMPUS_GLB_PATH = NGX_REPO_DIR / "apps" / "web" / "public" / "models" / "shanxi_5th_hospital.glb"
CHILLER_GLB_PATH = NGX_REPO_DIR / "apps" / "web" / "public" / "models" / "tianjiao.glb"
DEFAULT_GLB_PATH = CHILLER_GLB_PATH
CHILLER_TEMPLATE_PACK_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "template-packs" / "tpl-chiller-unit"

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

SHARED_V4_PARITY_AND_BEYOND_SPEC = """
## 增量演进规范汇总（v4.0 · 150 十大核心思想平台化吸收与全面超越）

### 1. 架构守恒铁律（黄金可移植性测试）
- **零孤岛、零外源私有路由、零项目硬编码**：严禁在 `app/static/` 下嵌入独立静态页面 `<iframe>` 孤岛，严禁注册非 ThingsBoard 对齐的私有兼容路由，严禁在 L0 渲染内核写死特定医院/楼栋/设备 ID。任何视觉、空间与交互能力必须抽象为 `Scene3DItem` 声明式配置或 `ASSET/DEVICE` `SERVER_SCOPE` 标准属性，换任意医院/园区/机房 `.glb` 无需改动一行 L0 代码即可直接复用。

### 2. 150 十大核心工程思想 100% 平台化内化
1. **场景优先（Scene-First）呼吸让位与非对称视锥偏移（`viewOffset`）**：顶栏提供 `[🏛 纯净实景]` 一键收展，两侧毛玻璃看板收起后保留 `18px` 边缘呼吸把手（`#btnGripLeft` / `#btnGripRight`）；当左右栏或分层面板非对称展开时，自动修正投影矩阵 `proj[8] = -2·dx/w`，确保三维主体始终处于未被遮挡视窗的光学几何中心。
2. **中性工业冷暖补光氛围（`industrial-dark` / `industrial-light`）**：画布主题扩展至 6 套，新增 `#0B1728` 工业深空与 `#EEF2F7` 工业浅底中性双色温补光，确保机房 6 类介质管道标准漆色零偏色。
3. **声明式环境装配契约（根治 Pitfall #25 硬编码顽疾）**：
   - 园区级 `scene.campusEnv`：通过声明式 JSON 描述屋面设备层（`roofPlant` 旧构件矩形遮罩 + 减振台座 + 模块机 + 双风机冷却塔）、周边城市肌理（`surroundingPlan` 多断面市政干道、高架桥及匝道桥墩、公园多边形耳切绿化与双湖面、住宅天际线）及 3 档 LOD 道具（`propsSpec` 程序化乔木灌木、停车场车辆、夜间路灯光晕、医疗科室差异化亮窗率）。
   - 机房级 `scene.plantEnv`：通过 `mezzanineDecks` 声明二层钢结构格栅平台与立柱护栏（`[⌖ 单体隔离]` 时自动联隐不挡视线），通过 `pipeColorRules` 声明多介质管线前缀着色规则（冷冻回水 `#7CB3DD`、冷冻供水 `#3E7CA6`、采暖热水 `#C8312C`、冷却水 `#1F9A4C`、排风辅管 `#A4ADB4`、燃油管 `#8A5A2F`）。
4. **空间树逐层楼板切片（`floorSliceEnabled`）与跨场景双向恢复**：自动解析 GLB `extras.kind === 'building' | 'floor'` 构建 `RF / NF..1F / B1..Bm` 逐层切片导航；对配置 `entryFloor`（如 `B1`）与 `targetDashboardId` 的楼栋提供地下机房跃迁入口，将当前相机姿态与激活楼层压入 `navStack`，返回上级时毫秒级精准还原。
5. **`gt-nodemo` 真值守门红线**：`telemetryReady === false` 或点位为空/布尔异常时，`formatNum` 严格输出 `"--"`，严禁将 `null` 隐式强转为 `0.0` 或回退伪造静态常数。
6. **工业 6 态语义（`running/standby/fault/alarm/maint/unknown`）与工况筛选栏**：状态指示灯与底部 `#equipStatusFilterBar` 实时统计并联动高亮目标工况设备，非目标工况自动半透明退晕。
7. **视空间法线管道半剖着色器（`vViewNormZ` Cutaway）**：`[剖面]` 模式下片元着色器依据 `vViewNormZ > 0.06` 裁剪管壁前表面，直视管内高对比度轴向流动脉冲。
8. **多风扇逐槽局部轴心保护（`fanSlotKey`）**：按 `nodeIdx:name` 独立缓存每个风机旋转角与世界中心归零矩阵 `T(p)·Ry(θ)·T(-p)`，单机双扇与屋面双扇冷却塔均各自绕自身轮毂水平自转。
9. **地理天文日照（5 时段）× 13 种气象粒子引擎**：后端 `geo_astronomy_service.py` 读取场站 `ASSET` `SERVER_SCOPE` 的 `latitude/longitude/city/timezone` 与 `env_sensor` 实测温光，实时解算 NOAA 太阳高度角/方位角与 `黎明/白天/黄昏/夜晚/深夜` 5 时段，联动前端 13 种天气（晴/少云/多云/阴/轻雾/浓雾/霾/浮尘/小雨/大雨/雷阵雨/小雪/大雪）雨雪沙尘 GPU 粒子、路面湿滑反射与积雪覆盖。
10. **90 帧滑动窗口自适应降档（Auto-Tier `high -> mid -> low`）**：实时监测帧耗时，低算力终端自动降低 DPR、粒子数与周边道具密度，保障交互帧率稳定流畅。

### 3. 超越 150 静态只读展示的五大平台级核心优势
1. **WebSocket 秒级实时遥测总线**：全量绑定 ThingsBoard 标准 `ENTITY_DATA` 订阅，告别静态快照。
2. **能力模型（`rpcMethods`）驱动的双向 Modbus 控制闭环**：设备抽屉原生支持远程启停、冷热设定点下发、水泵变频调节与故障寄存器复位。
3. **同源单引擎跨层级无感跃迁**：园区与地下机房共享同一套 L0 WebGL2 渲染器与 LRU 显存池，无 `<iframe>` 重载黑屏与跨域通信脆弱性。
4. **AI 场景共创双轨架构 + 22 款可复用微件库**：支持自然语言生成 L1 布局 Patch 与 L2 隔离沙箱微件。
5. **L1 母本 `SKILL.md` 向下传承与三路 SHA-256 无损双向同步**：母本工程经验自动注入派生实例 AI 上下文，数据库与本地 Git 模板包双向无损演进。
"""


GOVERNANCE_BOUNDARY_SPEC_MD = """# 跨模型协作、权限边界与模板实例化开发规范 (GOVERNANCE v3.0)

## 1. 唯一运行主平台与跨模型交接总则
- **唯一活跃主平台**：`http://127.0.0.1:8090/`（仓库目录 `/Volumes/Data/workspace/3d-api`，承载完整 FastAPI 后端与 `app/static/index.html` WebGL2 数字孪生工作台）。
- **静态资产共享库**：`/Volumes/Data/workspace/3d-ngx` 提供共享 `.glb` 模型与 `template-packs/` 模板包本地开发目录，不再作为 `:5173` 前端主入口启动，且 `3d-ngx/apps/web/vite.config.ts` 保持冻结不可修改。
- **三路无损双向同步**：支持开发人员在数据库与本地 `template-packs/` / `data/instance-packs/` 目录之间执行基于 `manifest.json` SHA-256 基线的三路无损双向同步（`./.venv/bin/python scripts/sync_templates.py`），双端并发修改自动归档备份、零数据丢失。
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
   - 准则：数据库中母本 `readonly=1` 不可被实例补丁直接篡改；母本演进通过模板文件编辑、三路无损磁盘同步（自动递增 `revision` 并记录快照）或从验证通过的客户实例调用 `POST /api/ai-studio/topologies/{id}/promote-template` 升版沉淀。
3. **L2 客户实例层（日常交付工作区）**：
   - 范围：`inst-*` 客户三维大屏实例、`dashboard_revision`（L1 布局补丁栈）与 `dashboard_code_override`（L2 沙箱微件栈）。
   - 准则：所有客户个性化看板调整、卡片增删、机理诊断微件均在 L2 实例层完成，100% 绑定语义角色（`inlet_meter`、`heat_pump_units`、`circulation_pumps`）与标准点位字典，随时支持一键回滚。

## 4. 模板实例化标准 6 步流水线（无需改动内核）
1. **准备或上传纯 GLB 模型**：确认模型为原点归零的标准 `.glb`（严禁 `.splat/.ply`），在新建大屏弹窗直接上传至 `/api/energy/scene-catalog/upload` 或选用平台既有模型。
2. **弹窗缩略图选模**：通过高清缩略图模板选择器选定院区母本 `tpl-sx5h-campus` 或机房母本 `tpl-chiller-unit`。
3. **场站作用域与语义角色自动挂接**：调用 `POST /api/energy/topologies`（或一键派生），由 `auto_bind_instance_to_topology` 自动完成场站下设备角色绑定，保持 `spatialProxies: []` 零扎点。
4. **L1 声明式布局微调**：通过 `/api/ai-studio/topologies/{id}/patch/preview` → `apply` 调整左右玻璃栏卡片槽位与标题。
5. **L2 隔离沙箱微件扩展**：需要定制算法卡片时，在 `overrides/*.js` 编写纯 `export function render(ctx)` 模块，经 `validate_override_code` 11 项安全规则校验后挂载至实例，并可发布至租户微件库复用。
6. **验收与母本反哺**：核验楼体/设备直点、风机故障红光停转、轴向水流、大气画布与无声过场无误后交付客户；若具备行业通用价值，调用 `promote-template` 脱敏沉淀为新版本母本。
"""


def object_store_dir() -> Path:
    d = get_db_path().parent / "object_store"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_obj_file(object_key: str) -> Path:
    digest = hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:24]
    ext = Path(object_key).suffix or ".bin"
    return object_store_dir() / f"{digest}{ext}"


def resolve_builtin_glb_path(hint: str) -> Path:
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


def resolve_catalog_scene_glb_path(scene_id_or_url: str) -> Tuple[Path, Dict[str, Any]]:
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
            return object_store_dir() / str(matched["diskFile"]), matched
        return resolve_builtin_glb_path(f"{matched.get('id')} {matched.get('fileName')}"), matched

    m_custom = re.search(r"/api/energy/custom-models/([0-9a-f]{8,24})/([^/?#]+)", scene_id_or_url or "")
    if m_custom:
        sha, fn = m_custom.group(1), m_custom.group(2)
        ext = ".splat" if fn.lower().endswith(".splat") else ".glb"
        return object_store_dir() / f"custom-{sha}{ext}", {"id": f"scene-custom-{sha}", "name": fn, "fileName": fn}

    p = resolve_builtin_glb_path(scene_id_or_url)
    return p, {"id": scene_id_or_url, "name": p.name, "fileName": p.name}


def build_template_prompt_spec_md(tpl_title: str, is_chiller: bool) -> str:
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
- **核心架构边界**：100% 纯 `.glb` 三维几何模型驱动，禁用 `.splat` / `.ply` 高斯泼溅，3D 视口顶部不放置卡片切换横条，所有组件通过语义角色（`inlet_meter`、`heat_pump_units`、`circulation_pumps`）自动绑定设备点位，零设备 UUID 硬编码。

## 2. 三维视口交互与动效标准
{interaction_block}

## 3. 空间大气画布、天文气象与无声游戏级过场标准
- **空间画布主题（6 套）**：采用 WebGL2 三维透视大气天穹（`skyProg`）+ 半透明全息工程蓝图与 72 刻度方位罗盘底座（`stageProg`），内置 `🌌 星穹蓝图`、`🌅 晨曦天际`、`✨ 极光深空`、`🏛 冰川展厅`、`🌑 工业深空 (#0B1728)`、`⬜ 工业浅底 (#EEF2F7)` 六套主题一键切换；园区场景支持基于场站经纬度的 NOAA 5 时段日照 × 13 种粒子天气联动，以及逐层楼板切片（`floorSliceEnabled`）、声明式 `campusEnv`/`plantEnv`、`viewOffset` 呼吸让位与 `gt-nodemo` 真值守门。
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


def load_chiller_template_pack_files(tpl_title: str = "风冷热泵冷热机柜组标准模板") -> Dict[str, str]:
    out: Dict[str, str] = {
        "PROMPT-模板提示词.md": build_template_prompt_spec_md(tpl_title, is_chiller=True),
        "GOVERNANCE-权限与开发边界.md": GOVERNANCE_BOUNDARY_SPEC_MD,
    }
    if CHILLER_TEMPLATE_PACK_DIR.exists():
        for rel in CHILLER_PACK_ORDERED_FILES:
            if rel in {"PROMPT-模板提示词.md", "GOVERNANCE-权限与开发边界.md"}:
                continue
            fp = CHILLER_TEMPLATE_PACK_DIR / rel
            if fp.is_file():
                text = fp.read_text(encoding="utf-8")
                if rel == "SKILL.md":
                    if "v3.0 全量特性基线" not in text:
                        text = text.rstrip() + "\n\n" + SHARED_V3_INCREMENTAL_SPEC.strip() + "\n"
                    if "v4.0 · 150 十大核心思想" not in text:
                        text = text.rstrip() + "\n\n" + SHARED_V4_PARITY_AND_BEYOND_SPEC.strip() + "\n"
                out[rel] = text
    return out


def default_template_markdown_files(tpl_title: str, tpl_desc: str, template_id: str = "") -> Dict[str, str]:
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
        pack_files = load_chiller_template_pack_files(tpl_title)
        pack_files["requirements.md"] = req_md
        return pack_files

    prompt_md = build_template_prompt_spec_md(tpl_title, is_chiller=False)
    skill_md = f"""---
name: campus-hvac-3d-showcase
description: 综合医院/园区级冷热源纯 GLB 零扎点楼体直点交互、三维大气画布与无声破雾过场标准规范
---

# {tpl_title} · 三维构建与 AI 双轨编排规范 (SKILL v3.0)

## 1. 架构与三维交互硬红线
1. **100% 纯 GLB 几何模型**：禁用 `.splat` / `.ply` 高斯泼溅资产；统一采用 1:500 CAD 重建的 `shanxi_5th_hospital.glb`，保持清晰建筑立面轮廓与低显存开销。
2. **零设备 UUID 硬编码**：所有卡片、楼宇抽屉与告警联动绑定语义角色（`inlet_meter`、`heat_pump_units`、`circulation_pumps`）与标准点位 `code`，派生新院区实例时由拓扑自动绑定器完成挂接。
3. **零 3D 扎点 + 全楼体指向高亮与直接点击**：三维场景 `spatialProxies` 固定为空数组 `[]`（删除院区全部悬浮扎点），3D 视口上方不堆叠横向场景切换卡片条；全部 8 栋 `Bldg_*` 单体建筑支持子网格 `subBoxes` 精准拾取、整栋脉冲高亮、地面三维虚线选框与直接点击（点击 `Bldg_HVAC_冷热源风冷热泵机房` 触发 **3000ms 全静音 WebGL2 三维城市破雾激光/智能装配过场**下钻至「风冷热泵冷热机柜组」；点击其余楼宇聚焦相机并展开分楼宇负荷与温差抽屉）。

## 2. 院区宏观监控指标体系
- **总进线与能效宏观层**：冷热站实时总有功功率 `power_total` (kW)、进线电压三相不平衡度、总供冷/供热负荷率 `load_rate` (%)、综合能效比 `cop`。
- **室外冷热干管水力层**：总供水温度 `water_out_temp` (°C)、总回水温度 `water_in_temp` (°C)、干管供回水温差 `water_delta_t_c` (标准包络 2.8~8.0°C)，干管支持供水红 `#C8312C` / 回水蓝 `#3E7CA6` 轴向水流动画与 `[⇢ 水流]` 独立开关。
- **分楼宇冷热供需与告警层**：11F 住院主楼、北翼综合楼、4F 弧形医技门诊楼、6 号医技综合楼、综合业务楼、1 号康复门诊主楼分区负荷分摊与单体隔离检视，微观压缩机/风机/阀门参数下钻至二级机柜组大屏查看。

## 3. AI 双轨构建（L1 + L2）准则
- **L1 声明式编排**：通过 RFC 6902 JSON Patch 调整左右悬浮玻璃栏槽位、角色绑定或标题，变更前生成 Diff 预览并写入版本回滚栈。
- **L2 隔离沙箱微件**：定制 ECharts 图表或 SVG 水力拓扑图时输出 ES Module 至 `sandbox="allow-scripts"` 隔离容器，通过 `postMessage` 只读接收标准遥测快照。

{SHARED_V3_INCREMENTAL_SPEC}

{SHARED_V4_PARITY_AND_BEYOND_SPEC}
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


def build_runtime_contract_files(template_id: str, row: Any, cfg: Dict[str, Any]) -> Dict[str, str]:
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
            "objectBindings": cfg.get("objectBindings", []),
        }, ensure_ascii=False, indent=2)
        contracts["binding-plan.json"] = json.dumps({
            "schemaVersion": "1.0.0",
            "strategy": "semantic-role-auto-bind",
            "zeroHardcodedDeviceIds": True,
            "roleMappings": [
                {"role": "inlet_meter", "deviceType": "SMART_ENERGY_METER", "requiredKeys": ["power_total", "voltage_unbalance_pct", "thd_current_pct"]},
                {"role": "heat_pump_units", "deviceType": "HVAC_HEAT_PUMP", "cardinality": "1..N", "requiredKeys": ["water_in_temp", "water_out_temp", "water_delta_t_c", "load_rate", "cop"]},
                {"role": "circulation_pumps", "deviceType": "HVAC_PUMP", "cardinality": "1..N", "requiredKeys": ["freq_hz", "power_kw", "running"]},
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
            "meshBindings": cfg.get("objectBindings") or [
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
            "peekGlassWithAsymmetricViewOffset": True,
            "gtNoDemoTruthGate": True,
            "canvasThemes": ["blueprint", "dawn", "aurora", "studio", "industrial-dark", "industrial-light"],
            "defaultCanvasTheme": "dawn" if is_campus else "industrial-dark",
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


def merged_template_text_files(template_id: str, row: Any, cfg: Dict[str, Any]) -> Dict[str, str]:
    """
    Merge default template docs + runtime contract files + persisted `ngxTemplateMeta.textFiles`.
    Persisted `saved` entries ALWAYS win when non-empty so developer edits are never silently discarded.
    """
    defaults = default_template_markdown_files(row["title"], cfg.get("meta", {}).get("description", ""), template_id)
    runtime_contracts = build_runtime_contract_files(template_id, row, cfg)
    saved = dict((cfg.get("ngxTemplateMeta") or {}).get("textFiles") or {})
    merged = dict(defaults)
    for k, v in runtime_contracts.items():
        merged.setdefault(k, v)
    for k, v in saved.items():
        if v is None or (isinstance(v, str) and not v.strip()):
            continue
        merged[k] = str(v)
    if "SKILL.md" in merged and "v4.0 · 150 十大核心思想" not in merged["SKILL.md"]:
        merged["SKILL.md"] = merged["SKILL.md"].rstrip() + "\n\n" + SHARED_V4_PARITY_AND_BEYOND_SPEC.strip() + "\n"
    if "PROMPT-模板提示词.md" in merged and "industrial-dark" not in merged["PROMPT-模板提示词.md"]:
        is_ch = "chiller" in template_id or "机柜" in (row["title"] or "")
        merged["PROMPT-模板提示词.md"] = build_template_prompt_spec_md(row["title"], is_chiller=is_ch)
    if "style-pack.json" in merged and "industrial-dark" not in merged["style-pack.json"]:
        merged["style-pack.json"] = runtime_contracts["style-pack.json"]
    return merged
