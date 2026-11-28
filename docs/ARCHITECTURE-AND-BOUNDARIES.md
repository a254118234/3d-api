# 架构治理、角色权限与开发边界规范 (ARCHITECTURE & BOUNDARIES)

本文档定义 `3d-api`（`http://127.0.0.1:8090/`）数字孪生平台的**账号权限边界、代码分层边界、模板契约边界与视觉交互红线**。任何研发人员或外部 AI 模型（DeepSeek、WorkBuddy、Codewhale 等）接手开发时均以此为准。

## 1. 平台核心设计哲学：配置与契约驱动，拒绝项目制定制硬编码

检验任意改动的唯一标准：
> **换一家医院/园区、换一套场站设备、换一个标准命名的 `.glb` 模型，这段代码是否无需改动即可复用？**
- 若答案是「能」：说明改动符合平台化抽象，可进入对应层级。
- 若答案是「不能，写死了某台设备 UUID、某个客户名称或某组写死像素坐标」：属于违规硬编码，必须改为语义角色（Semantic Roles）+ 模板契约（Template Contracts）驱动。

## 2. 账号权限矩阵与接口访问边界（RBAC）

后端通过 `app/routers/tb_core.py` 的 `get_auth_context` 与 `require_tenant_admin` 强制鉴权，各角色边界如下：

| 权限域 / API 路由前缀 | `CUSTOMER_USER`（客户运行值班） | `TENANT_ADMIN`（租户实施管理） | 说明与代码守卫位置 |
| --- | --- | --- | --- |
| 登录与会话 `/api/auth/*` | 允许 | 允许 | JWT 携带 `role`、`tenant_id`、`customer_id` |
| 客户名下三维实例只读访问 `GET /api/energy/topologies*` | 仅限自身 `customer_id` 场站 | 租户全量场站 | 跨客户访问直接返回 `HTTP 403 Forbidden` |
| 实时遥测与设备控台抽屉 `/api/plugins/telemetry/*` | 仅限授权场站设备 | 租户全量设备 | 按场站拓扑归属校验 |
| 场景模板库读写 `/api/energy/scene-templates*` | **禁止（403）** | 允许 | `Depends(require_tenant_admin)` 强制拦截 |
| 平台模型目录直传/删除 `/api/energy/scene-catalog/upload` | **禁止（403）** | 允许（按 `policy` 受控校验） | `pure-glb` 仅允许有效 `.glb`；`hybrid-3dgs-glb` 允许预处理 32B `.splat` 与 `.glb`，原始 `.ply` 强制走本地 CLI |
| 透明空间碰撞盒标定 `/api/energy/topologies/{id}/hit-volumes` | 只读（`GET`） | 允许读写（仅限 `readonly=0` 实例） | 常态隐形零气泡扎点，悬停渲染 12 棱透视线框 |
| 拓扑与模板资产上传 `/api/energy/topology-assets` & `scene-template-assets` | **禁止（403）** | 允许（仅限非泼溅资产） | `Depends(require_tenant_admin)` + 后缀拦截 |
| AI Studio 双轨编排与 VFS `/api/ai-studio/*` | **禁止（403）** | 允许（仅可写 `readonly=0` 实例） | `readonly=1` 母本强制拒绝补丁与代码覆写 |

## 3. 代码目录所有权与 L0 / L1 / L2 修改边界

### L0：平台引擎与后端核心层（受保护内核）
- **文件清单**：
  - `app/static/index.html`：WebGL2 PBR 渲染器、大气天穹 `skyProg`、全息罗盘舞台 `stageProg`、6 套无声过场着色器、`subBoxes` 窄相射线拾取、管道轴向水流着色器、管理后台与运行态 UI 框架。
  - `app/routers/tb_energy_ngx.py`：场景模板库、模型目录上传、拓扑实例生命周期、模板契约文件合并分发。
  - `app/routers/ai_studio.py` & `app/services/patch_service.py` & `app/services/vfs_service.py`：VFS 虚拟文件系统映射、L1 RFC6902 JSON Patch 预览/确认门控/版本回滚栈及架构边界校验器 `_validate_architectural_boundaries`。
  - `app/services/webcoding_service.py`：L2 沙箱微件生成器、11 条 AST/正则安全禁令（`FORBIDDEN_CODE_PATTERNS`）及租户可复用微件库。
  - `app/services/topology_service.py`：场站拓扑树解析、`auto_bind_instance_to_topology` 语义角色自动绑定器、实例反哺升版母本 `promote_instance_to_template`。
  - `app/db.py`：SQLite Schema、双模板双实例纯净种子 `seed_db()`、风冷热泵手册标准点位与 §18 故障码字典。
- **准入原则**：
  - 交付具体客户场景时**不动 L0**。
  - 确需演进 L0 内核（例如新增第 7 套全局过场动画、扩展新设备大类的通用角色解析器）时，必须保持对既有双模板双实例 100% 向后兼容，不得破坏任何既有 API 返回结构。

### L1：标准场景模板母本层（只读版本化资产）
- **母本清单**：
  - `tpl-sx5h-campus`（医院院区冷热源总览标准模板，`campus-daynight-v1@1.0.0`）
  - `tpl-chiller-unit`（风冷热泵冷热机柜组标准模板，`hvac-hud-v1@1.0.0`）
- **母本标准资产套件（缺一不可）**：
  - 提示词与治理层：`PROMPT-模板提示词.md`、`GOVERNANCE-权限与开发边界.md`、`SKILL.md`、`README-母本.md`、`requirements.md`
  - 工程参考层：`references/layout-spec.md`、`references/pipeline-pitfalls.md`、`references/bootstrap-checklist.md`、`models/*.md`
  - 机器可读契约层：`template.json`、`scada3d-seed.json`、`binding-plan.json`、`scene-form.json`、`object-binding.json`、`scene-jumps.json`、`style-pack.json`、`dictionaries/core-dictionaries.json`、`dictionaries/fault-codes.json`、`widgets-catalog.json`、`manifest.json`
- **准入原则**：
  - 母本在 `dashboard` 表中固定为 `kind='template', readonly=1`。
  - 任何实例级 L1 Patch 或 L2 Override 写向母本 ID 时，后端均自动拦截返回 `403`。

### L2：客户场景实例与沙箱扩展层（开放敏捷定制区）
- **实例清单**：`inst-sx5h-campus`、`inst-sx5h-chiller` 及后续通过向导派生的 `inst-*` 实例（`kind='instance', readonly=0`）。
- **两条合法定制轨道**：
  1. **轨道一（L1 Declarative JSON Patch）**：增删/移动左右侧栏声明式卡片、修改大屏标题、调整角色槽位映射；必须经过 `patch/preview` 生成 Diff 并携带 `confirmed=true` 调用 `patch/apply`，自动写入 `dashboard_revision` 支持任意历史版本回滚。
  2. **轨道二（L2 Sandboxed ESM Micro-Widget）**：在 `overrides/PascalCaseCard.js` 中导出 `export function render(ctx)`，仅通过 `ctx.roleList()` / `ctx.roleFirst()` / `ctx.diagnose()` / `ctx.lookupFault()` / `ctx.siteAttrs` 读取实时语义数据，运行于无 `allow-same-origin` 的 `<iframe sandbox="allow-scripts">` 隔离容器内；严禁调用 `window`、`document`、`fetch`、`eval`、`localStorage`。

## 4. 冻结与禁区清单（严禁触碰）

1. **禁止修改 `/Volumes/Data/workspace/3d-ngx/apps/web/vite.config.ts` Content**。
2. **禁止篡改五院既有双模板双实例的 `pure-glb` 纯净基线，且禁止通过浏览器把大体量原始 `.ply`/`.glb` 二进制文件传给在线大模型自检（一律使用本地 `scripts/twin_asset_cli.py` 确定性处理并生成 `<5KB` `.asset-manifest.json` 清单）**。
3. **禁止在任何场景（含 `pure-glb` 与 `hybrid-3dgs-glb`）恢复悬浮气泡扎点（`spatialProxies` 必须保持 `[]`）或视口顶部卡片切换横条；3DGS 实景交互统一采用常态隐形的 `hitVolumes[]` 透明空间碰撞盒**。
4. **禁止在三维过场动画中添加任何 `AudioContext` 音效或蜂鸣声（必须保持 100% 静音）**。
5. **禁止在代码、日志或文档中硬编码任何私钥、SSH 凭据或第三方平台 Token**。
