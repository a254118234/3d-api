# 核心结构调整与模板实例化开发实战手册 (TEMPLATE INSTANTIATION PLAYBOOK)

本文档为后续接入的研发人员及大模型（DeepSeek、WorkBuddy 等）提供清晰的标准化作业流程（SOP），明确回答两个核心工程问题：
1. **「模板实例化怎么开发？」**（不改内核代码，快速交付新医院/园区/机房三维大屏）
2. **「核心结构怎么调整？」**（确需演进底层引擎、模板契约或标准组件库时的受控变更路径）

---

## 第一部分：模板实例化怎么开发？（日常交付标准路径 · 零改 L0 内核）

当接到「为新医院/新园区搭建三维能源大屏」或「在现有五院实例上定制业务看板」需求时，严格走以下 6 步配置化闭环，**不修改 `index.html` 或后端路由内核**：

### Step 1：使用本地确定性 CLI 体检与预处理 `.glb` / `3DGS (.ply/.splat)` 资产
面对大体量高斯泼溅点云或带大地坐标偏移的 CAD `.glb`，统一在本地终端运行 `scripts/twin_asset_cli.py` 完成确定性预处理与 `<5KB` `asset-manifest.json` 生成（大模型仅需读取轻量 JSON 清单）：
```bash
# 1) 体检任意 .glb / .splat / .ply 并输出轻量清单
./.venv/bin/python scripts/twin_asset_cli.py inspect /path/to/model.glb -o model.asset-manifest.json

# 2) 将 CAD 原点漂移的 .glb 自动水平归零
./.venv/bin/python scripts/twin_asset_cli.py process-glb /path/to/raw_cad.glb -o centered.glb --center

# 3) 将原始 3DGS .ply 归零、裁切离群飞点并压缩为标准 32B/点 .splat
./.venv/bin/python scripts/twin_asset_cli.py process-splat /path/to/scan.ply -o clean_park.splat --center --max-radius 80 --min-alpha 0.06 --max-splats 500000

# 4) 零 HTTP 表单直传、本地一键注册进平台模型目录
./.venv/bin/python scripts/twin_asset_cli.py register clean_park.splat --label "东区实景冷站" --policy hybrid-3dgs-glb
```

### Step 2：按模板 `assetPolicy` 上传或选用模型并标定交互热区（`TENANT_ADMIN`）
- **策略一 `pure-glb`（五院院区与机房标准基线）**：上传或选用标准 `.glb`（自动拦截 `.splat/.ply`），在 Studio 右栏「🔗 三维构件语义绑定器」点选网格构件挂接设备角色或过场跳转。
- **策略二 `hybrid-3dgs-glb`（3DGS 高斯泼溅实景 + 透明碰撞盒双模态）**：选用经 CLI 注册或上传的 32B `.splat` 资产（服务端支持 `HTTP 206 Partial Content` 分片流式加载），在 Studio 右栏「📦 3DGS 透明空间碰撞盒标定器」通过「🎯 焦点取位」标定常态 100% 隐形的空间碰撞盒（`hitVolumes[]`），悬停自动呈现 12 棱透视发光框并支持点击开抽屉或触发 3s 无声过场。

### Step 3：弹窗缩略图选模并派生客户实例
- 在新建向导中打开「选择场景模板」弹出框，浏览带高清缩略图预览的模板卡列表：
  - 园区/医院级总览选 `tpl-sx5h-campus`
  - 机房设备级精益诊断选 `tpl-chiller-unit`
- 选定客户与场站根资产（如 `综合能源园区` 或 `冷热源机房`）后提交（底层调用 `POST /api/energy/topologies` 或 `/api/energy/scene-templates/{id}/clone`）。
- 后端 `auto_bind_instance_to_topology` 自动递归扫描该场站下属设备，按设备类型自动完成语义角色挂接：
  - `POWER_QUALITY_ANALYZER` → `inlet_meter`
  - `HVAC_HEAT_PUMP` → `heat_pump_units`（支持 1..N 台弹性聚合）
  - `HVAC_PUMP` → `circulating_pumps`
  - 同时强制保持 `spatialProxies: []`（零悬浮扎点）。

### Step 4：用 L1 JSON Patch 编排左右悬浮栏布局
若需调整派生实例的卡片标题、槽位顺序或增删内置声明式卡片：
1. 调用 `POST /api/ai-studio/topologies/{instance_id}/propose`（自然语言生成补丁）或直接构造 RFC 6902 Patch 调用 `POST /api/ai-studio/topologies/{instance_id}/patch/preview`。
2. 审阅返回的 `diff` 与 `errors`（`patch_service._validate_architectural_boundaries` 会自动拦截任何试图注入 `.splat`、添加 `spatialProxies` 扎点或篡改 `siteId` 的越界操作）。
3. 携带 `confirmed: true` 调用 `POST /api/ai-studio/topologies/{instance_id}/patch/apply` 落库并生成新版本号，支持随时通过 `/rollback` 一键回退。

### Step 5：用 L2 隔离沙箱编写定制业务微件（`overrides/*.js`）
若内置卡片无法满足特定医院的机理计算（如特殊科室冷热分摊、峰谷电费精细折算、防冻液冰点曲线预警）：
1. 通过 `POST /api/ai-studio/topologies/{instance_id}/code/propose`（支持配置 DeepSeek 等 OpenAI 兼容 API Key，或使用离线内置合成引擎）生成 ESM 微件代码：
   ```javascript
   export function render(ctx) {
     const units = ctx.roleList("heat_pump_units");
     const avgDt = ctx.roleAvg("heat_pump_units", "water_delta_t_c");
     const judge = ctx.diagnose("water_delta_t_c", avgDt, 0);
     return `<div>平均温差：${ctx.formatNum(avgDt, 2)} °C (${judge.verdict})</div>`;
   }
   ```
2. 通过 `validate_override_code` 安全扫描后调用 `/code/apply` 挂载至实例左侧或右侧栏。
3. 若该微件适合推广给其他医院复用，调用 `POST /api/ai-studio/widget-library/publish` 发布至租户微件库。

### Step 6：模板包 ZIP 跨环境导出/导入与派生实例无损升版（正反向飞轮闭环）
1. **实例反哺沉淀新母本**：当某个客户实例打磨成熟，调用 `POST /api/ai-studio/topologies/{instance_id}/promote-template` 剥离客户设备 UUID，生成 `readonly=1` 的新一代标准模板母本。
2. **标准模板包 `.zip` 导出与 `sha256` 校验导入**：
   - 在模板库点击卡片 `⬇ 导出`（调用 `GET /api/energy/scene-templates/{id}/export-zip?includeModel=false|true` 或 CLI `python scripts/twin_asset_cli.py export-template <id> -o pkg.zip`），自动打包 `manifest.json`（含逐文件 `sha256` 哈希锁与字节数）、`template.json`、`binding-plan.json`、`PROMPT-模板提示词.md`、`GOVERNANCE-权限与开发边界.md`、`SKILL.md` 及沙箱微件。
   - 跨环境交付时点击 `📦 导入模板包 (.zip)`（调用 `POST /api/energy/scene-templates/import-zip` 或 CLI `verify-template-zip` / `import-template`），服务端逐文件校验 `sha256` 哈希锁（任何篡改或缺文件直接返回 `HTTP 400`）。
3. **派生实例检测母本新版与无损升版同步**：
   - 当母本迭代升版后，关联派生实例自动点亮 `⬆ 母本有新版` 徽标（`GET /api/energy/topologies/{id}/template-upgrade-check`）。
   - 执行 `POST /api/energy/topologies/{id}/sync-template` 时，系统增量合并母本新增/更新的声明式卡片与 L2 微件，**100% 保留客户现场已绑定的设备角色、三维构件映射 `objectBindings`、3DGS 透明碰撞盒 `hitVolumes` 与实例专属微件**，并自动生成 `dashboard_revision` 快照支持随时一键回滚。

---

## 第二部分：核心结构怎么调整？（L0 引擎与 L1 母本受控变更流程）

只有当需求属于**全平台共性底座升级**时，才允许进入核心结构调整流程。请严格按模块职责定点修改，杜绝散弹式改动：

### 场景 A：更新模板提示词、设计规范或节点映射契约（改 L1 母本定义）
- **定位文件**：
  1. `/Volumes/Data/workspace/3d-api/app/routers/tb_energy_ngx.py` 中的 `_build_template_prompt_spec_md`、`GOVERNANCE_BOUNDARY_SPEC_MD`、`_default_template_markdown_files`、`_build_runtime_contract_files`
  2. `/Volumes/Data/workspace/3d-ngx/apps/web/public/template-packs/tpl-chiller-unit/` 下的同步磁盘文档
- **规则**：更新文档版本号标记（如 `v3.0` → `v3.1`），确保 `/api/energy/scene-templates/{id}/files` 与 `/api/ai-studio/topologies/{id}/vfs/tree` 双通道同步生效。

### 场景 B：扩展标准点位阈值字典或设备故障码库（改主数据字典层）
- **定位文件**：
  1. `/Volumes/Data/workspace/3d-api/app/db.py`（默认种子字典与 `seed_db()`）
  2. `/Volumes/Data/workspace/3d-api/app/services/heat_pump_dictionary.py`（预置 L1/L2 微件模板与标准键说明）
- **规则**：只做增量扩展或阈值校准，严禁删除已有标准点位 `code`（如 `power_total`、`water_delta_t_c`、`discharge_temp_c`、`antifreeze_margin_c`），保证既有微件 100% 兼容。

### 场景 C：调整 WebGL2 三维渲染、射线拾取、大气画布或过场动画（改 L0 视口内核）
- **定位文件**：`/Volumes/Data/workspace/3d-api/app/static/index.html`
- **定点模块分区（严禁跨区误伤）**：
  - **画布大气与底座着色器**：搜索 `skyProg`、`stageProg`、`CANVAS_THEMES`（保持无实心地坪遮挡，保持 4 套主题可切换）。
  - **无声过场着色器**：搜索 `PORTAL_TRANSITION_PRESETS`、`startScenePortalTransition`（严禁引入任何 `AudioContext` 声音代码，保持 3000ms 平滑揭幕）。
  - **三维楼体/设备精准射线拾取**：搜索 `subBoxes`、`raycastSceneBuilding`、`openCampusBuildingDrawer`（保持子网格 8 角点窄相检测，禁止回退为粗糙整包围盒或恢复 `spatialProxies` 悬浮扎点）。
  - **风机旋转与故障着色**：搜索 `isFan`、`fanLocalCenter`（保持绕局部几何中心水平 Y 轴旋转，保持故障停转与 `#EF4444` 红光告警）。
  - **管道轴向水流**：搜索 `uPipeFlow`、`pipeFlowEnabled`（保持沿管轴 `uv.u` 箭头脉冲与 `[⇢ 水流]` 独立开关）。
- **语法自检铁律**：每次编辑 `app/static/index.html` 后，必须提取 `<script>` 用 macOS 原生 JavaScriptCore (`jsc`) 校验零语法错误（已集成在 `scripts/verify_boundaries.py` 中）。

### 场景 D：变更后的一键红线与回归验收（必跑门禁）
所有核心结构调整完成后，必须在终端执行：
```bash
cd /Volumes/Data/workspace/3d-api
./.venv/bin/python scripts/verify_boundaries.py
./.venv/bin/pytest -q
```
只有当 `verify_boundaries.py` 输出 **`ALL ARCHITECTURAL & PERMISSION BOUNDARIES VERIFIED`** 且 `pytest` 全部绿灯时，方可提交 Git 记录。
