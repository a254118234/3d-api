---
name: twin-template-governance
description: 3d-api (http://127.0.0.1:8090/) 数字孪生大屏平台跨模型无缝交接、RBAC 权限边界、L0/L1/L2 核心结构与模板实例化标准规范
---

# 数字孪生平台跨模型研发与模板实例化规范 (SKILL v3.0)

## 1. 适用范围与主平台定位
- **唯一活跃主平台**：`/Volumes/Data/workspace/3d-api`（运行于 `http://127.0.0.1:8090/`）。
- **参考静态仓库**：`/Volumes/Data/workspace/3d-ngx` 仅提供 `/models/*.glb` 与 `/template-packs/*` 静态资源，`vite.config.ts` 冻结不改。
- **核心文档索引**：
  - 架构与权限边界：`/Volumes/Data/workspace/3d-api/docs/ARCHITECTURE-AND-BOUNDARIES.md`
  - 核心调整与模板实例化 SOP：`/Volumes/Data/workspace/3d-api/docs/TEMPLATE-INSTANTIATION-PLAYBOOK.md`

## 2. 三层修改边界与 RBAC 权限铁律
1. **L0 内核保护区**（`index.html`、`app/routers/*`、`app/services/*`、`app/db.py`）：交付客户项目时零改动内核；仅升级全平台通用底座时受控修改，严禁写死客户设备 UUID。
2. **L1 模板母本区**（`tpl-sx5h-campus`、`tpl-chiller-unit`）：`readonly=1`，包含 `PROMPT-模板提示词.md`、`GOVERNANCE-权限与开发边界.md`、`SKILL.md` 及 JSON 契约套件，禁止实例补丁直接覆写。
3. **L2 客户实例区**（`inst-*`）：日常交付默认工作区，通过上传/选用纯 `.glb` → 弹窗缩略图选模 → 语义角色自动挂接 → L1 JSON Patch（需 `confirmed=true`）→ L2 隔离沙箱微件（`overrides/*.js`）完成开发。
4. **角色权限边界**：`CUSTOMER_USER` 仅可只读查看本客户实例；模板管理、模型上传、实例派生与 AI Studio 编排一律强制 `TENANT_ADMIN`。

## 3. 产品与三维视口 6 项硬标准
1. **100% 纯 `.glb` 模型，零高斯泼溅（`.splat/.ply`）**。
2. **双场景零 3D 扎点（`spatialProxies: []`）**：五院 8 栋 `Bldg_*` 楼体与机柜组设备全部采用 `subBoxes` 窄相射线拾取、指向脉冲高亮、地面虚线框与直接点击交互。
3. **风机水平中心自转 + 故障 `#EF4444` 红色高亮停转**。
4. **管道轴向 `uv.u` 水流着色器 + `[⇢ 水流]` 独立开关**。
5. **4 套三维大气天穹 + 72 刻度全息罗盘底座主题**（`blueprint` / `dawn` / `aurora` / `studio`）。
6. **6 套 3000ms 全静音（Zero Audio）WebGL2 过场动画**（含 3 套游戏级三维城市迷雾 + 不规则弯曲激光破雾过场）。

## 4. 变更验收门禁
每次完成开发后执行：
```bash
cd /Volumes/Data/workspace/3d-api && ./.venv/bin/python scripts/verify_boundaries.py
```
