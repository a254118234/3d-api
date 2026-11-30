# AGENTS.md · 3d-api (`http://127.0.0.1:8090/`) 跨模型研发与权限边界契约

本文档面向所有接入 `/Volumes/Data/workspace/3d-api` 的大模型与开发助手（DeepSeek、WorkBuddy、Codewhale、Cursor 等）。无需向用户重复询问历史背景，直接依据本文档及 `docs/` 下两份细则即可无缝接续开发。

## 1. 先定位任务层级：你要改的是哪一层？

动手前先对照下表确认任务归属层级，**严禁跨层乱改**：

| 层级 | 名称 | 覆盖文件 / 数据表 | 谁能改 & 怎么改 | 严禁事项 |
| --- | --- | --- | --- | --- |
| **L0** | **平台引擎与后端内核层** | `app/static/index.html`、`app/routers/*.py`、`app/services/*.py`、`app/models/*.py`、`app/db.py` | 仅在升级**全平台通用能力**（如新增全局着色器、新增通用 API、加固安全护栏）时受控修改；改后必跑 `scripts/verify_boundaries.py` 与 `pytest` | **严禁为了单个客户或单个项目硬编码业务分支、设备 ID 或固定坐标到 L0 内核** |
| **L1** | **标准场景模板母本层** | `tpl-sx5h-campus`、`tpl-chiller-unit` 及其模板文件包（`PROMPT-模板提示词.md`、`GOVERNANCE-权限与开发边界.md`、`SKILL.md`、`object-binding.json`、`scene-jumps.json`、`style-pack.json`） | `TENANT_ADMIN` 通过 `/api/energy/scene-templates/{id}/files/content` 更新母本文档，或由验证成熟的实例通过 `promote-template` 脱敏升版生成新母本 | 数据库中母本 `readonly=1`，**禁止跳过实例直接把客户私有数据写进母本** |
| **L2** | **客户三维实例与沙箱微件层** | `inst-*` 实例配置、`dashboard_revision`（L1 声明式 JSON Patch）、`dashboard_code_override`（L2 沙箱 ESM 微件 `overrides/*.js`）、`hitVolumes[]`（透明空间碰撞盒） | 日常交付新医院/园区/机房项目的**默认工作区**：本地 `scripts/twin_asset_cli.py` 预处理 `.glb`/`.splat` → 按模板 `assetPolicy` 上传或注册 → 弹窗选模板派生 → 拓扑角色自动挂接 → L1 调布局 / L2 写沙箱微件 | `pure-glb` 实例严禁写入 `.splat/.ply`；全策略严禁添加 `spatialProxies` 悬浮气泡扎点；微件严禁访问 `window`/`document`/`fetch` |

详细细则见：
- 权限矩阵与 8 项产品硬标准：[`docs/ARCHITECTURE-AND-BOUNDARIES.md`](./docs/ARCHITECTURE-AND-BOUNDARIES.md)
- 核心结构调整 SOP 与模板实例化 6 步开发指南：[`docs/TEMPLATE-INSTANTIATION-PLAYBOOK.md`](./docs/TEMPLATE-INSTANTIATION-PLAYBOOK.md)
- 本地确定性 3DGS / GLB 资产预处理与清单生成 CLI：[`scripts/twin_asset_cli.py`](./scripts/twin_asset_cli.py)

## 2. 当前纯净数据基线（未经用户明确要求不得增删）

- **2 个标准示范客户**：
  1. `customer-001`（**天骄科技园**，场站 `asset-park-001`，含 `area` / `space` / `item` 三层资产分组库与反向场景索引）
  2. `customer-002`（**山西省第五人民医院**，场站 `asset-park-002`，含完整三层资产分组库、10 号楼地下冷热源机房 24 台设备拓扑与实时遥测）
- **2 个纯 GLB 标准母本**（`kind='template'`, `assetPolicy='pure-glb'`, `readonly=1`, `spatialProxies=[]`）：
  1. `tpl-sx5h-campus`：园区/院区冷热源总览标准模板（`/models/shanxi_5th_hospital.glb`）
  2. `tpl-chiller-unit`：风冷热泵冷热机柜组标准模板（`/models/tianjiao.glb`）
- **4 个纯 GLB 客户实例**（`kind='instance'`, `assetPolicy='pure-glb'`, `readonly=0`, `spatialProxies=[]`）：
  1. `inst-sx5h-campus`：天骄科技园 · 园区冷热源总览（`/models/shanxi_5th_hospital.glb`，8 栋 `Bldg_*` 楼体直点与下钻）
  2. `inst-sx5h-chiller`：天骄科技园 · 风冷热泵冷热机柜组（`/models/tianjiao.glb`，9 台模块机、离心泵、风机旋转与管道水流）
  3. `inst-sx5h-hospital`：山西省第五人民医院 · 全院区总览（基于静态资源 `/models/sx5h_real_campus.glb`，20 栋医疗与保障建筑直点，点击 `10号住院楼` 3000ms 无声过场下钻地下机房）
  4. `inst-sx5h-basement`：山西省第五人民医院 · 10号楼地下冷热源机房（基于静态资源 `/models/sx5h_basement_plant.glb`，900 冷吨磁悬浮离心机、真空锅炉、模块机群、多环路水泵组等 33 台设备直点检视 + 112 路管道水流，点击 `住院楼` 立管返回全院区）
- **测试账号**：
  - 租户管理员（`TENANT_ADMIN`）：`tenant@126.com` / `12345678`（简写别名 `zh` / `123456`）
  - 天骄科技园客户只读账号（`CUSTOMER_USER`）：`customer@126.com` / `12345678`（简写别名 `kh` / `123456`）
  - 山西省第五人民医院客户只读账号（`CUSTOMER_USER`）：`customer2@126.com` / `12345678`（简写别名 `kh2` / `123456`）

## 3. 已定型的视觉、资产治理与交互硬标准（不得回退）

1. **双模态 `assetPolicy` 受控治理 + 全策略零悬浮气泡扎点**：
   - `pure-glb`（五院双场景默认基线）：100% 纯二进制 `.glb`，子网格 `subBoxes` 窄相射线拾取 + 悬停脉冲高亮 + 地面虚线底座框 + 直接点击交互。
   - `hybrid-3dgs-glb`（面向无人机/激光扫描园区与复杂机房实景）：先通过本地 `python scripts/twin_asset_cli.py process-splat` 将原始 `.ply`/`.splat` 归零裁切为标准 32B `.splat` 并生成 `<5KB` `.asset-manifest.json` 清单，前端由 WebGL2 实例化高斯泼溅管线（`splatProg`）共享大气天穹与罗盘舞台渲染，并通过 `hitVolumes[]` 透明空间碰撞盒实现常态 100% 隐形、悬停 12 棱发光线框、点击联动抽屉或 3s 过场。
   - 所有策略下 `spatialProxies` 固定为 `[]`，顶栏 `🧭 同组场景` 支持按用能区域/空间位置/配电分项平级跳转。
2. **风机动画与故障联动**：轴流风机绕自身几何中心水平 Y 轴旋转；运行态旋转、停止态停转、故障态停转并叠加 `#EF4444` 红色发光高亮。
3. **管道水流与独立开关**：隐藏 `_flow` 白锥网格，采用沿管轴 `uv.u` V 型流动着色器，由视口 `[⇢ 水流]` 独立控制水流相位，支持 `[实体 | 透明 | 剖面]` 与 `[⌖ 单体隔离]`。
4. **三维大气天穹与全息罗盘画布**：WebGL2 `skyProg` 天穹 + `stageProg` 72 刻度全息罗盘底座，内置 `blueprint`、`dawn`、`aurora`、`studio` 四套主题一键切换。
5. **无声游戏级过场动画（Zero Audio）**：严禁使用 `AudioContext` 播放任何过场声音；内置 6 套 3000ms WebGL2 过场（含 `city-cyan-rift`、`city-crimson-arc`、`city-emerald-vortex` 三套三维城市迷雾 + 不规则弯曲激光破雾过场，及三套智能装配过场）。
6. **模板卡 ≤4 字按钮 & 传模/选模交互**：模板卡片按钮文案 ≤4 字不换行（`🧬 派生`、`📂 文件`、`🚀 预览`、`⬇ 导出`）；新建大屏支持直接上传本地 `.glb` 至模型目录，并通过带高清缩略图的弹出框选择模板。
7. **标准模板包 ZIP（`sha256` 哈希锁）导出/导入与实例无损升版同步**：
   - 母本导出/导入：`GET /api/energy/scene-templates/{id}/export-zip` 打包 `manifest.json`（逐文件 `bytes` + `sha256` 锁）与完整契约套件，`POST /api/energy/scene-templates/import-zip`（及 `scripts/twin_asset_cli.py export-template | verify-template-zip | import-template`）严格校验哈希完整性与 `assetPolicy`，阻断任何篡改或基线保护母本覆盖。
   - 实例无损升版：`GET /api/energy/topologies/{id}/template-upgrade-check` 与 `POST /api/energy/topologies/{id}/sync-template` 自动检测来源母本版本演进，在 100% 保留实例场站/设备角色绑定、`objectBindings`、`hitVolumes[]` 及专属 L1/L2 定制微件的前提下增量合并新版母本卡片与微件，并写入 `dashboard_revision` 支持一键回滚。
8. **模板 Skills 驱动的单一 AI 场景对话共创与技能向下继承飞轮**：
   - 摒弃繁琐的手工 L1/L2 双轨切换表单，顶栏 `💬 AI 场景共创` 默认打开单一连贯 Chat 框（三维构件与碰撞盒工具按需折叠于 `🛠 工具`）。
   - `GET /api/ai-studio/topologies/{id}/chat/context` 自动挂载来源母本的 `SKILL.md`、`PROMPT-模板提示词.md`、历代传承 `inheritedSkills` 与当前语义角色初始化 AI 上下文；`POST /api/ai-studio/topologies/{id}/chat/turn` 在多轮业务开发与运维经验对话中自动提炼脱敏 `learnedSkills`；通过 `promote-template` 保存为新母本时，所有演进沉淀的新知识技能自动固化进新母本 `SKILL.md` 并向下一代派生实例完整继承。

## 4. 每次修改后的强制校验命令

无论使用 DeepSeek、WorkBuddy 还是其他模型，完成代码或配置修改后必须执行以下两条命令并确保全部通过：

```bash
cd /Volumes/Data/workspace/3d-api
./.venv/bin/python scripts/verify_boundaries.py
./.venv/bin/pytest -q
```
