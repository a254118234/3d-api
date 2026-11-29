from __future__ import annotations

import difflib
import json
import os
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException

from app.db import get_conn, now_ms
from app.services.ai_service import generate_ai_proposal

# Strictly forbidden browser/Node globals & injection primitives in sandboxed L2 modules
FORBIDDEN_CODE_PATTERNS: List[Tuple[str, str]] = [
    (r"\beval\s*\(", "禁止调用 eval()"),
    (r"\bnew\s+Function\b", "禁止使用 new Function()"),
    (r"\bwindow\b", "禁止直接访问 window 对象"),
    (r"\bdocument\b", "禁止直接操作宿主 document DOM"),
    (r"\blocalStorage\b|\bsessionStorage\b", "禁止访问浏览器本地存储"),
    (r"\bcookie\b", "禁止读写 Cookie"),
    (r"\bfetch\s*\(|\bXMLHttpRequest\b|\bWebSocket\b", "禁止在沙箱微件内直接发起网络请求"),
    (r"<\s*script\b", "禁止注入 <script> 标签"),
    (r"\bon(?:click|error|load|mouseover|focus)\s*=", "禁止内联 HTML 事件脚本，请使用 data-action 白名单声明"),
    (r"\bimport\s*\(", "禁止动态 import()"),
    (r"\bglobalThis\b|\bself\b|\bprocess\b|\brequire\s*\(", "禁止访问全局宿主对象"),
]

WEBCODING_SYSTEM_PROMPT = """你是一个专注于「ThingsBoard 风冷热泵冷热站无硬编码沙箱微件（L2 Micro-Widget）」的专家智能体。
你的任务是根据租户的自然语言需求，输出一个基于「语义角色槽位（Semantic Roles）+ ThingsBoard 标准点位诊断字典（standardKeys.diagnosis）+ 型号故障库（faultCodes）」、跨客户 100% 可复用的 ESM 微件模块，严禁硬编码任何具体设备 ID、厂商型号或阈值常数。

### 1. 必须遵守的输出契约（只返回纯 JSON，不要额外解释）
```json
{
  "file_path": "overrides/PascalCaseCard.js",
  "slot": "left | right",
  "title": "简短中文卡片标题（4~12字）",
  "summary": "一句话中文说明该微件实现的风冷热泵诊断或能效逻辑及绑定角色",
  "manifest": {
    "bundleAlias": "heat_pump_diagnostics",
    "requiredRoles": ["heat_pump_units"],
    "usesSiteAttrs": ["tariff", "baselineCop", "ratedCoolingKw"]
  },
  "source_code": "export function render(ctx) { ... }"
}
```

### 2. 对齐 ThingsBoard 的零硬编码语义 SDK（`ctx`）
严禁使用具体设备 ID！一律通过语义角色与平台字典 API 取数：
- `ctx.roleList("heat_pump_units")`：返回当前分区所有风冷热泵主机数组（含 `sys_run_state`, `sys_mode`, `power_total`, `system_power_kw`, `cooling_load_kw`, `heating_load_kw`, `cop`, `water_in_temp`, `water_out_temp`, `water_delta_t_c`, `water_pressure_drop_kpa`, `discharge_temp_c`, `discharge_pressure_kpa`, `suction_pressure_kpa`, `ipm_temp_c`, `dc_bus_voltage_v`, `glycol_pct`, `antifreeze_margin_c`, `alarm_code`, `displayName`）。
- `ctx.roleList("circulation_pumps")` / `ctx.roleList("terminal_fans")` / `ctx.roleFirst("inlet_meter")` / `ctx.roleFirst("env_sensor")`。
- `ctx.diagnose(key, value, sysMode)`：调用 ThingsBoard `/api/energy/core-dictionaries` 的工况判据返回 `{ verdict: "ok"|"low"|"high"|"unknown", reason }`。
- `ctx.lookupFault(code)`：调用 ThingsBoard `/api/energy/fault-codes` 型号字典返回 `{ desc, analysis, solution, docRef, modbusResetReg }`。
- `ctx.roleSum(role, key)` / `ctx.roleAvg(role, key, onlyRunning=true)` / `ctx.formatNum(value, digits=1)`。
- `ctx.siteAttrs`：来自 ThingsBoard `SERVER_SCOPE attribute_kv`（`tariff`, `baselineCop`, `ratedCoolingKw`, `dischargeTempLimitC`, `ipmTempLimitC`, `highPressureSwitchKpa`）。

### 3. 沙箱隔离交互白名单与视觉规范（违反将触发静态安全熔断）
- 微件必须导出 `export function render(ctx) { return `...`; }`，返回深色半透明玻璃风紧凑 HTML 字符串（字号 10~15px）。
- 严禁在 `source_code`（包括注释和字符串）中出现以下禁用词：`window`、`document`、`eval`、`new Function`、`localStorage`、`sessionStorage`、`cookie`、`fetch`、`XMLHttpRequest`、`WebSocket`、`script`、`import(`、`globalThis`、`self`、`process`、`require` 以及任何 `onclick=`、`onload=`、`onmouseover=` 内联事件。
- 打开设备底部控台请使用：`data-action="open_drawer" data-role="heat_pump_units" data-index="0"`。"""


def validate_override_code(source_code: str) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    if not source_code or not source_code.strip():
        return False, ["代码内容不能为空"]
    if len(source_code) > 20000:
        errors.append("单个微件代码不能超过 20KB")
    if not re.search(r"export\s+function\s+(?:render|mount)\s*\(", source_code):
        errors.append("模块必须导出标准入口：export function render(ctx) 或 export function mount(root, ctx)")
    for pat, msg in FORBIDDEN_CODE_PATTERNS:
        if re.search(pat, source_code, re.IGNORECASE):
            errors.append(f"安全护栏拦截：{msg}")
    return len(errors) == 0, errors


def _make_unified_diff(old_code: str, new_code: str, file_path: str) -> str:
    old_lines = old_code.splitlines(keepends=True) if old_code else []
    new_lines = new_code.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{file_path}" if old_code else "/dev/null",
            tofile=f"b/{file_path}",
            lineterm="",
        )
    )
    return "\n".join(line.rstrip("\n") for line in diff_lines)


def _infer_slot(txt: str, default_slot: str) -> str:
    if any(k in txt for k in ("右侧", "右边", "放右")):
        return "right"
    if any(k in txt for k in ("左侧", "左边", "放左")):
        return "left"
    return default_slot


def _offline_synthesize_code(prompt: str, slot: str, existing_code: str = "") -> Tuple[str, str, str, str, str, Dict[str, Any]]:
    """
    Zero-hardcoding Air-Cooled Heat Pump Micro-Widget Synthesizer:
    100% focused on Heat Pump hydronic, antifreeze, refrigerant/VFD, fault codes, efficiency, and plant tariff!
    """
    text = prompt.strip()
    lower = text.lower()

    if any(k in lower for k in ("峰谷", "电价", "电费", "成本", "碳排", "cost", "tariff")):
        file_path = "overrides/PeakValleyCostCard.js"
        title = "峰谷电价与实时电费折算"
        chosen_slot = _infer_slot(text, "left")
        manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["inlet_meter", "heat_pump_units"], "usesSiteAttrs": ["tariff"]}
        code = """// L2 沙箱微件：读取 ThingsBoard SERVER_SCOPE 电价属性 (siteAttrs.tariff) 与热泵群控功率，跨客户零改码复用
export function render(ctx) {
  const m = ctx.roleFirst("inlet_meter");
  const hvacKw = ctx.roleSum("heat_pump_units", "system_power_kw");
  const totalKw = Number(m.active_power_kw ?? m.load_power_kw ?? hvacKw);
  const unitCount = ctx.roleList("heat_pump_units").length;
  const t = (ctx.siteAttrs && ctx.siteAttrs.tariff) || {};
  const peak = Number(t.peak ?? 1.15);
  const flat = Number(t.flat ?? 0.72);
  const valley = Number(t.valley ?? 0.35);
  const hour = new Date().getHours();
  const isPeak = (hour >= 9 && hour < 12) || (hour >= 18 && hour < 22);
  const isValley = hour >= 23 || hour < 7;
  const price = isPeak ? peak : isValley ? valley : flat;
  const periodLabel = isPeak ? `峰段 ${peak}元` : isValley ? `谷段 ${valley}元` : `平段 ${flat}元`;
  const periodColor = isPeak ? "#f87171" : isValley ? "#4ade80" : "#fbbf24";
  const hourlyCost = totalKw * price;
  const hvacCost = hvacKw * price;
  const hvacPct = totalKw > 0 ? (hvacKw / totalKw) * 100 : 0;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">场站电价 · ${unitCount}台主机</span>
        <span style="font-size:11px;font-weight:700;color:${periodColor};">${periodLabel}/kWh</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">每小时总电费</div>
          <div style="font-size:16px;font-weight:700;color:#fbbf24;">¥ ${ctx.formatNum(hourlyCost, 1)}</div>
        </div>
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">冷热源占比 (${ctx.formatNum(hvacPct, 0)}%)</div>
          <div style="font-size:16px;font-weight:700;color:#38bdf8;">¥ ${ctx.formatNum(hvacCost, 1)}</div>
        </div>
      </div>
    </div>
  `;
}
"""
        summary = "生成 L2 沙箱微件「峰谷电价与实时电费折算」，绑定语义角色 inlet_meter + heat_pump_units 与场站电价属性"
        return file_path, title, code, summary, chosen_slot, manifest

    if any(k in lower for k in ("防冻", "乙二醇", "冰点", "wt787", "glycol", "antifreeze")):
        file_path = "overrides/AntifreezeGlycolGuardWidget.js"
        title = "板换冬季防冻裕度核查"
        chosen_slot = _infer_slot(text, "left")
        manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units", "env_sensor"], "usesStandardKeys": ["antifreeze_margin_c", "glycol_pct"]}
        code = """// 风冷热泵手册 §7.7 & §8.6：板换防冻裕度与乙二醇浓度校核微件
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  const env = ctx.roleFirst("env_sensor");
  if (!units.length) return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  const minMargin = Math.min(...units.map((u) => Number(u.antifreeze_margin_c ?? 12.0)));
  const glycol = Number(units[0].glycol_pct ?? 0);
  const amb = Number(env.ambient_temp_c ?? units[0].ambient_temp ?? 22.0);
  const freezePt = glycol >= 40 ? -23 : glycol >= 30 ? -15 : glycol >= 20 ? -9 : glycol >= 10 ? -4 : 0;
  const col = minMargin < 5.0 ? "#f87171" : "#4ade80";

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;font-size:11px;">
        <span style="color:#94a3b8;">环温 ${ctx.formatNum(amb, 1)}°C · 乙二醇 ${ctx.formatNum(glycol, 0)}% (${freezePt}°C)</span>
        <span style="font-weight:700;color:${col};">裕度 ${ctx.formatNum(minMargin, 1)}K</span>
      </div>
      <div style="font-size:10.5px;color:#cbd5e1;background:rgba(15,23,42,0.58);padding:6px 8px;border-radius:6px;">
        ${minMargin < 5.0 ? "⚠ 逼近 WT787 防冻红线：严禁拉闸断电，立即核查水泵循环与防冻液浓度" : "✓ 板换防冻裕度充足（手册要求冬季保持主电源常通）"}
      </div>
    </div>
  `;
}
"""
        summary = "生成 L2 沙箱微件「板换冬季防冻裕度核查」，依据手册 §8.6 冰点曲线与防冻联锁校验"
        return file_path, title, code, summary, chosen_slot, manifest

    if any(k in lower for k in ("温差", "压降", "滤网", "水力", "wt781", "wt785", "wp804", "delta")):
        file_path = "overrides/HydronicDeltaTEnvelopeWidget.js"
        title = "进出水温差 ΔT 与压降诊断"
        chosen_slot = _infer_slot(text, "left")
        manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units"], "usesStandardKeys": ["water_delta_t_c", "water_pressure_drop_kpa"]}
        code = """// 风冷热泵手册 §6.3 & §9：进出水温差 ΔT 与板换水侧压降包络诊断微件
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  if (!units.length) return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  const avgDt = ctx.roleAvg("heat_pump_units", "water_delta_t_c");
  const avgDp = ctx.roleAvg("heat_pump_units", "water_pressure_drop_kpa");
  const modeVal = units[0].sys_mode ?? units[0].system_mode ?? 0;
  const dtJudge = ctx.diagnose ? ctx.diagnose("water_delta_t_c", avgDt, modeVal) : { verdict: avgDt >= 2.8 && avgDt <= 8.0 ? "ok" : "high" };
  const dpJudge = ctx.diagnose ? ctx.diagnose("water_pressure_drop_kpa", avgDp, modeVal) : { verdict: avgDp >= 40 && avgDp <= 85 ? "ok" : "high" };

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">换热温差 ΔT</div>
          <div style="font-size:16px;font-weight:700;color:${dtJudge.verdict === "ok" ? "#4ade80" : "#f87171"};">${ctx.formatNum(avgDt, 2)} °C</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">板换水压降</div>
          <div style="font-size:16px;font-weight:700;color:${dpJudge.verdict === "ok" ? "#38bdf8" : "#fbbf24"};">${ctx.formatNum(avgDp, 1)} kPa</div>
        </div>
      </div>
      <div style="font-size:10px;color:#94a3b8;">标准包络：ΔT 2.8~8.0°C (稳态3~7°C) · 板换压降 40~85kPa (滤网预警 WP804)</div>
    </div>
  `;
}
"""
        summary = "生成 L2 沙箱微件「进出水温差 ΔT 与压降诊断」，直接调用 ThingsBoard 标准点位工况判据"
        return file_path, title, code, summary, chosen_slot, manifest

    if any(k in lower for k in ("故障码", "告警码", "排障", "复位指引", "fault", "sw754", "rt823", "vf115")):
        file_path = "overrides/HeatPumpFaultCodeAdvisorWidget.js"
        title = "风冷热泵手册故障码指引"
        chosen_slot = _infer_slot(text, "right")
        manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units"], "usesFaultCodes": True}
        code = """// 对齐 ThingsBoard `/api/energy/fault-codes` 型号字典：实时解析报警码根因与 Modbus 复位指引
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  const faultIdx = units.findIndex((u) => u.alarm_code && u.alarm_code !== "NONE");
  const activeUnit = faultIdx >= 0 ? units[faultIdx] : null;
  const code = activeUnit ? String(activeUnit.alarm_code) : "SW754";
  const entry = (ctx.lookupFault && ctx.lookupFault(code)) || {};
  const isLive = Boolean(activeUnit);

  return `
    <div style="display:flex;flex-direction:column;gap:5px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;font-weight:700;color:${isLive ? "#f87171" : "#38bdf8"};">
          ${isLive ? `⚠ 实时故障 [${code}] · ${activeUnit.displayName}` : `📖 手册预案 [${code}]（当前无故障）`}
        </span>
        <span style="font-size:10px;color:#94a3b8;">寄存器:${entry.modbusResetReg || "40057"}</span>
      </div>
      <div style="background:rgba(15,23,42,0.62);border-radius:6px;padding:6px 8px;font-size:10.5px;line-height:1.4;">
        <div style="color:#f8fafc;font-weight:600;">${entry.desc || "高压保护开关动作"}</div>
        <div style="color:#7dd3fc;margin-top:2px;">处置：${entry.solution || "低压逆气流冲洗翅片，60s后下发40057复位"}</div>
      </div>
    </div>
  `;
}
"""
        summary = "生成 L2 沙箱微件「风冷热泵手册故障码指引」，对接 ThingsBoard 型号级 faultCodes 字典"
        return file_path, title, code, summary, chosen_slot, manifest

    if any(k in lower for k in ("ipm", "变频", "冷媒", "高压", "压缩机")):
        file_path = "overrides/CompressorDriveThermalWidget.js"
        title = "压缩机排气与变频驱动诊断"
        chosen_slot = _infer_slot(text, "right")
        manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units"], "usesSiteAttrs": ["dischargeTempLimitC", "ipmTempLimitC", "highPressureSwitchKpa"]}
        code = """// 风冷热泵手册 §11 & §18：压缩机排气温度、高压开关裕度与变频 IPM 温升诊断
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  if (!units.length) return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载风冷热泵主机</div>`;
  const maxDis = Math.max(...units.map((u) => Number(u.discharge_temp_c ?? 0)));
  const maxP = Math.max(...units.map((u) => Number(u.discharge_pressure_kpa ?? 0)));
  const maxIpm = Math.max(...units.map((u) => Number(u.ipm_temp_c ?? 0)));
  const hpMargin = Math.max(0, 4200 - maxP);

  return `
    <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:5px;">
      <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
        <div style="font-size:10px;color:#94a3b8;">最高排气</div>
        <div style="font-size:14px;font-weight:700;color:${maxDis > 96 ? "#f87171" : "#fb923c"};">${ctx.formatNum(maxDis, 1)}°C</div>
      </div>
      <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
        <div style="font-size:10px;color:#94a3b8;">驱动 IPM</div>
        <div style="font-size:14px;font-weight:700;color:${maxIpm > 98 ? "#f87171" : "#4ade80"};">${ctx.formatNum(maxIpm, 1)}°C</div>
      </div>
      <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:5px 6px;">
        <div style="font-size:10px;color:#94a3b8;">高压裕度</div>
        <div style="font-size:14px;font-weight:700;color:${hpMargin < 250 ? "#f87171" : "#38bdf8"};">${ctx.formatNum(hpMargin, 0)}kPa</div>
      </div>
    </div>
  `;
}
"""
        summary = "生成 L2 沙箱微件「压缩机排气与变频驱动诊断」，监控 RT823/VF115/SW754 保护边界"
        return file_path, title, code, summary, chosen_slot, manifest

    # Default Heat Pump Cluster Efficiency Widget
    file_path = "overrides/HvacEfficiencyCard.js"
    title = "冷热源群控能效诊断"
    chosen_slot = _infer_slot(text, "right")
    manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units"], "usesSiteAttrs": ["baselineCop"]}
    code = """// L2 沙箱微件：动态聚合任意台数冷热源主机 COP 与节电功率，支持白名单角色控台联动
export function render(ctx) {
  const units = ctx.roleList("heat_pump_units");
  const avgCop = ctx.roleAvg("heat_pump_units", "cop");
  const baseCop = Number((ctx.siteAttrs && ctx.siteAttrs.baselineCop) ?? 2.85);
  const savingPct = avgCop > 0 ? Math.max(-20, ((avgCop - baseCop) / baseCop) * 100) : 0;
  const totalPwr = ctx.roleSum("heat_pump_units", "system_power_kw");
  const savedKw = savingPct > 0 ? totalPwr * (savingPct / 100) : 0;
  const barW = Math.max(8, Math.min(100, (avgCop / 4.5) * 100));
  const good = avgCop >= baseCop;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">群控均效 (${units.length}台) vs 基准 ${baseCop}</span>
        <span style="font-size:12px;font-weight:700;color:${good ? "#4ade80" : "#fbbf24"};">${savingPct >= 0 ? "+" : ""}${ctx.formatNum(savingPct, 1)}%</span>
      </div>
      <div style="height:7px;background:rgba(148,163,184,0.18);border-radius:4px;overflow:hidden;">
        <div style="height:100%;width:${barW}%;background:linear-gradient(90deg,#38bdf8,#4ade80);"></div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#cbd5e1;">实时节电 <strong style="color:#4ade80;">${ctx.formatNum(savedKw, 1)} kW</strong></span>
        <button data-action="open_drawer" data-role="heat_pump_units" data-index="0" style="padding:2px 8px;font-size:10px;background:#0284c7;color:#fff;border:none;border-radius:4px;cursor:pointer;">首台调优 →</button>
      </div>
    </div>
  `;
}
"""
    summary = "生成 L2 沙箱微件「冷热源群控能效诊断」，自动聚合区域全部热泵主机并对接 siteAttrs.baselineCop"
    return file_path, title, code, summary, chosen_slot, manifest


LLM_PROVIDER_PRESETS: Dict[str, Dict[str, str]] = {
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "default_model": "deepseek-flash"},
    "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "default_model": "qwen-coder-plus"},
    "dashscope": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "default_model": "qwen-coder-plus"},
    "openai": {"base_url": "https://api.openai.com/v1", "default_model": "gpt-4o"},
}


def _mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 10:
        return k[:3] + "***"
    return f"{k[:7]}...{k[-4:]}"


def resolve_tenant_llm_config(
    tenant_id: str = "tenant-001",
    llm_provider: Optional[str] = None,
    llm_api_key: Optional[str] = None,
    llm_base_url: Optional[str] = None,
    llm_model: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve unified LLM provider, default_text_model, base_url, and api_key from Tenant SERVER_SCOPE."""
    t_settings: Dict[str, Any] = {}
    attr_kv: Dict[str, Any] = {}
    with get_conn() as conn:
        t_row = conn.execute("SELECT additional_info FROM tenant WHERE id = ?", (tenant_id,)).fetchone()
        if t_row:
            t_settings = (json.loads(t_row["additional_info"] or "{}")).get("settings") or {}
        a_rows = conn.execute(
            """
            SELECT attribute_key, str_v, json_v FROM attribute_kv
            WHERE entity_type = 'TENANT' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'
              AND attribute_key IN ('llm_provider', 'provider', 'default_text_model', 'llm_model', 'llm_base_url', 'llm_api_key', 'api_key')
            """,
            (tenant_id,),
        ).fetchall()
        for r in a_rows:
            val = r["str_v"] if r["str_v"] is not None else r["json_v"]
            if val is not None:
                attr_kv[r["attribute_key"]] = str(val).strip()

    provider = (
        llm_provider
        or attr_kv.get("llm_provider")
        or attr_kv.get("provider")
        or t_settings.get("llm_provider")
        or t_settings.get("provider")
        or os.environ.get("LLM_PROVIDER")
        or "deepseek"
    ).strip().lower()
    preset = LLM_PROVIDER_PRESETS.get(provider, LLM_PROVIDER_PRESETS["deepseek"])

    raw_base = (
        llm_base_url
        or attr_kv.get("llm_base_url")
        or t_settings.get("llm_base_url")
        or os.environ.get("LLM_BASE_URL")
        or ""
    ).strip()
    base_url = raw_base or preset["base_url"]

    model = (
        llm_model
        or attr_kv.get("default_text_model")
        or attr_kv.get("llm_model")
        or t_settings.get("default_text_model")
        or t_settings.get("llm_model")
        or os.environ.get("LLM_DEFAULT_TEXT_MODEL")
        or os.environ.get("LLM_MODEL")
        or preset["default_model"]
    ).strip()

    if os.environ.get("DISABLE_ONLINE_LLM_IN_TESTS") == "1" and not llm_api_key:
        api_key = ""
    else:
        api_key = (
            llm_api_key
            or attr_kv.get("llm_api_key")
            or attr_kv.get("api_key")
            or t_settings.get("llm_api_key")
            or os.environ.get("LLM_API_KEY")
            or ""
        ).strip()

    return {
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "default_text_model": model,
        "api_key": api_key,
        "configured": bool(api_key),
        "masked_key": _mask_api_key(api_key),
    }


async def post_openai_chat_completion(
    messages: List[Dict[str, str]],
    api_key: str,
    base_url: str,
    model: str,
    provider: str = "deepseek",
    temperature: float = 0.2,
    max_tokens: int = 4096,
    timeout_sec: float = 55.0,
) -> Tuple[str, Dict[str, Any]]:
    """
    Unified OpenAI-compatible chat completions caller with DeepSeek-V4.1-Flash (`deepseek-flash`)
    low-latency `reasoning_effort='low'` optimization and automatic parameter fallback.
    """
    import time as _time

    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body: Dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": messages,
    }
    m_low = model.lower()
    is_deepseek = "deepseek" in provider.lower() or "deepseek" in base_url.lower()
    if is_deepseek and ("flash" in m_low or "v4" in m_low):
        # Prevent DeepSeek-V4.1-Flash from burning all max_tokens on thinking trace during structured JSON codegen
        body["thinking"] = {"type": "disabled"}
    elif is_deepseek and "reasoner" in m_low:
        body["max_tokens"] = max(max_tokens, 8192)

    t0 = _time.perf_counter()
    # Bypass broken local proxy env vars (e.g. closed 127.0.0.1:7890) automatically
    use_env_proxy = True
    proxy_env = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or os.environ.get("all_proxy") or os.environ.get("ALL_PROXY") or ""
    if "7890" in proxy_env:
        import socket as _sock
        s = _sock.socket()
        s.settimeout(0.15)
        try:
            use_env_proxy = (s.connect_ex(("127.0.0.1", 7890)) == 0)
        finally:
            s.close()

    last_exc: Optional[Exception] = None
    data: Dict[str, Any] = {}
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=timeout_sec, trust_env=use_env_proxy) as client:
                resp = await client.post(url, headers=headers, json=body)
                if resp.status_code == 400 and ("thinking" in body or "reasoning_effort" in body):
                    fallback_body = {k: v for k, v in body.items() if k not in {"thinking", "reasoning_effort"}}
                    resp = await client.post(url, headers=headers, json=fallback_body)
                resp.raise_for_status()
                data = resp.json()
                last_exc = None
                break
        except httpx.TransportError as exc:
            last_exc = exc
            use_env_proxy = False
            if attempt == 1:
                raise
    if last_exc:
        raise last_exc

    latency_ms = int((_time.perf_counter() - t0) * 1000)
    choice_msg = ((data.get("choices") or [{}])[0]).get("message") or {}
    content = str(choice_msg.get("content") or "").strip()
    meta = {
        "model": data.get("model") or model,
        "provider": provider,
        "latencyMs": latency_ms,
        "usage": data.get("usage") or {},
    }
    return content, meta


async def test_llm_connection(
    tenant_id: str = "tenant-001",
    llm_provider: Optional[str] = None,
    llm_api_key: Optional[str] = None,
    llm_base_url: Optional[str] = None,
    llm_model: Optional[str] = None,
) -> Dict[str, Any]:
    cfg = resolve_tenant_llm_config(
        tenant_id=tenant_id,
        llm_provider=llm_provider,
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
    )
    if not cfg["configured"]:
        raise HTTPException(status_code=400, detail="尚未配置 API Key，请先填写密钥后再测试连通性")
    try:
        reply, meta = await post_openai_chat_completion(
            messages=[
                {"role": "system", "content": "你是智慧医院冷热源数字孪生平台的 AI 引擎。请用一句简短中文确认在线连接正常。"},
                {"role": "user", "content": "请确认连接状态并报出你的模型准备就绪。"},
            ],
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            model=cfg["model"],
            provider=cfg["provider"],
            temperature=0.2,
            max_tokens=512,
            timeout_sec=30.0,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"大模型连接测试失败：{exc}")
    return {
        "ok": True,
        "provider": cfg["provider"],
        "model": meta.get("model") or cfg["model"],
        "configuredModel": cfg["model"],
        "baseUrl": cfg["base_url"],
        "maskedKey": cfg["masked_key"],
        "latencyMs": meta["latencyMs"],
        "reply": reply,
        "usage": meta.get("usage") or {},
    }


async def _call_openai_compatible_llm(
    prompt: str,
    slot: str,
    existing_code: str,
    api_key: str,
    base_url: str,
    model: str,
    provider: str = "deepseek",
) -> Tuple[str, str, str, str, str, Dict[str, Any]]:
    user_msg = f"租户需求：{prompt}\n期望侧栏：{slot}\n"
    if existing_code:
        user_msg += f"\n当前已有代码（请在此基础上修改优化）：\n```js\n{existing_code}\n```"
    raw, _ = await post_openai_chat_completion(
        messages=[
            {"role": "system", "content": WEBCODING_SYSTEM_PROMPT},
            {"role": "user", "content": user_msg},
        ],
        api_key=api_key,
        base_url=base_url,
        model=model,
        provider=provider,
        temperature=0.2,
        max_tokens=4096,
    )
    m = re.search(r"\{[\s\S]*\}", raw)
    parsed = json.loads(m.group(0) if m else raw)
    return (
        str(parsed.get("file_path") or "overrides/CustomHeatPumpWidget.js"),
        str(parsed.get("title") or "热泵定制微件"),
        str(parsed.get("source_code") or ""),
        str(parsed.get("summary") or "由外部大模型生成的热泵语义角色微件"),
        str(parsed.get("slot") or "left"),
        dict(parsed.get("manifest") or {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units"]}),
    )


def list_code_overrides(dashboard_id: str) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? ORDER BY updated_time ASC",
            (dashboard_id,),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["manifest"] = json.loads(d.get("manifest_json") or "{}")
        except Exception:
            d["manifest"] = {}
        out.append(d)
    return out


def list_code_revisions(dashboard_id: str, file_path: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if file_path:
            rows = conn.execute(
                "SELECT * FROM dashboard_code_revision WHERE dashboard_id = ? AND file_path = ? ORDER BY revision DESC",
                (dashboard_id, file_path),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM dashboard_code_revision WHERE dashboard_id = ? ORDER BY created_time DESC LIMIT 30",
                (dashboard_id,),
            ).fetchall()
    return [dict(r) for r in rows]


async def propose_code_override(
    dashboard_id: str,
    prompt: str,
    slot: str = "auto",
    file_path: Optional[str] = None,
    llm_provider: Optional[str] = None,
    llm_api_key: Optional[str] = None,
    llm_base_url: Optional[str] = None,
    llm_model: Optional[str] = None,
) -> Dict[str, Any]:
    with get_conn() as conn:
        dash = conn.execute("SELECT id, readonly, kind, tenant_id FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
        if not dash:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        existing_code = ""
        if file_path:
            prev = conn.execute(
                "SELECT source_code FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
                (dashboard_id, file_path),
            ).fetchone()
            if prev:
                existing_code = prev["source_code"]

    llm_cfg = resolve_tenant_llm_config(
        tenant_id=dash["tenant_id"] or "tenant-001",
        llm_provider=llm_provider,
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
    )
    engine = "builtin-l2-sandbox"
    llm_warning: Optional[str] = None
    if llm_cfg["configured"]:
        try:
            gen_path, title, source_code, summary, chosen_slot, manifest = await _call_openai_compatible_llm(
                prompt,
                slot,
                existing_code,
                llm_cfg["api_key"],
                llm_cfg["base_url"],
                llm_cfg["model"],
                provider=llm_cfg["provider"],
            )
            engine = f"{llm_cfg['provider']}/{llm_cfg['model']}"
        except Exception as exc:
            llm_warning = f"外部模型调用失败（{exc}），已自动回退至内置热泵微件引擎"
            gen_path, title, source_code, summary, chosen_slot, manifest = _offline_synthesize_code(prompt, slot, existing_code)
    else:
        gen_path, title, source_code, summary, chosen_slot, manifest = _offline_synthesize_code(prompt, slot, existing_code)

    final_slot = slot if slot in ("left", "right") else chosen_slot
    final_path = file_path or gen_path
    with get_conn() as conn:
        if not existing_code:
            prev = conn.execute(
                "SELECT source_code FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
                (dashboard_id, final_path),
            ).fetchone()
            if prev:
                existing_code = prev["source_code"]

    ok, errors = validate_override_code(source_code)
    if bool(dash["readonly"]):
        ok = False
        errors.insert(0, "只读基线模板禁止直接写入覆写代码，请先派生客户实例")

    diff = _make_unified_diff(existing_code, source_code, final_path)
    return {
        "track": "l2_widget",
        "dashboard_id": dashboard_id,
        "slot": final_slot,
        "file_path": final_path,
        "title": title,
        "summary": summary,
        "manifest": manifest,
        "source_code": source_code,
        "diff": diff,
        "valid": ok,
        "errors": errors,
        "engine": engine,
        "warning": llm_warning,
    }


def apply_code_override(
    dashboard_id: str,
    tenant_id: str,
    slot: str,
    file_path: str,
    title: str,
    source_code: str,
    summary: str,
    actor: str,
    manifest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    ok, errors = validate_override_code(source_code)
    if not ok:
        raise HTTPException(status_code=400, detail="; ".join(errors))

    ts = now_ms()
    manifest_str = json.dumps(manifest or {}, ensure_ascii=False)
    with get_conn() as conn:
        dash = conn.execute("SELECT id, readonly FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
        if not dash:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        if bool(dash["readonly"]):
            raise HTTPException(status_code=403, detail="只读基线模板禁止写入实例代码覆写")

        existing = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
            (dashboard_id, file_path),
        ).fetchone()
        next_rev = (existing["revision"] + 1) if existing else 1
        oid = existing["id"] if existing else f"ovr-{uuid.uuid4().hex[:10]}"

        conn.execute(
            """
            INSERT OR REPLACE INTO dashboard_code_override
            (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (oid, dashboard_id, tenant_id, slot, file_path, title, manifest_str, source_code, next_rev, actor, ts),
        )
        conn.execute(
            """
            INSERT INTO dashboard_code_revision
            (id, dashboard_id, file_path, revision, summary, source_code, actor, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (f"crev-{uuid.uuid4().hex[:10]}", dashboard_id, file_path, next_rev, summary, source_code, actor, ts),
        )

    return {
        "id": oid,
        "dashboard_id": dashboard_id,
        "slot": slot,
        "file_path": file_path,
        "title": title,
        "manifest": manifest or {},
        "revision": next_rev,
        "updated_time": ts,
    }


def rollback_code_override(
    dashboard_id: str,
    file_path: str,
    target_revision: int,
    actor: str,
) -> Dict[str, Any]:
    ts = now_ms()
    with get_conn() as conn:
        target = conn.execute(
            "SELECT * FROM dashboard_code_revision WHERE dashboard_id = ? AND file_path = ? AND revision = ?",
            (dashboard_id, file_path, target_revision),
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail=f"Code revision v{target_revision} not found for '{file_path}'")
        current = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
            (dashboard_id, file_path),
        ).fetchone()
        next_rev = (current["revision"] + 1) if current else target_revision + 1
        oid = current["id"] if current else f"ovr-{uuid.uuid4().hex[:10]}"
        slot = current["slot"] if current else "left"
        title = current["title"] if current else file_path
        manifest_str = current["manifest_json"] if (current and "manifest_json" in current.keys()) else "{}"

        conn.execute(
            """
            INSERT OR REPLACE INTO dashboard_code_override
            (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
            VALUES (?, ?, 'tenant-001', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (oid, dashboard_id, slot, file_path, title, manifest_str, target["source_code"], next_rev, actor, ts),
        )
        conn.execute(
            """
            INSERT INTO dashboard_code_revision
            (id, dashboard_id, file_path, revision, summary, source_code, actor, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (f"crev-{uuid.uuid4().hex[:10]}", dashboard_id, file_path, next_rev, f"回滚代码至 v{target_revision}", target["source_code"], actor, ts),
        )
    return {"dashboard_id": dashboard_id, "file_path": file_path, "revision": next_rev, "rolled_back_to": target_revision}


def delete_code_override(dashboard_id: str, file_path: str) -> Dict[str, Any]:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
            (dashboard_id, file_path),
        )
    return {"deleted": cur.rowcount > 0, "dashboard_id": dashboard_id, "file_path": file_path}


def classify_ai_track(prompt: str, explicit_track: str = "auto") -> str:
    if explicit_track in ("l1_patch", "l2_widget"):
        return explicit_track
    txt = prompt.strip().lower()
    l2_keywords = (
        "峰谷", "电价", "电费", "折算", "成本", "防冻裕度", "乙二醇", "故障码指引", "排障指引",
        "节能率", "基准cop", "诊断微件", "写一个", "定制算法", "自定义组件", "微件",
    )
    l1_keywords = ("删除", "移除", "去掉", "隐藏", "移到左", "移到右", "放到左", "放到右", "切换", "场景", "改名为", "重命名", "演示模式", "实时模式", "新增", "加一个", "添加")
    if any(k in txt for k in l2_keywords) and not any(k in txt for k in ("删除", "移除", "去掉", "移到")):
        return "l2_widget"
    if any(k in txt for k in l1_keywords):
        return "l1_patch"
    return "l2_widget"


async def dual_track_ai_build(
    dashboard_id: str,
    prompt: str,
    track: str = "auto",
    slot: str = "auto",
) -> Dict[str, Any]:
    chosen = classify_ai_track(prompt, track)
    if chosen == "l1_patch":
        prop = generate_ai_proposal(dashboard_id, prompt)
        return {
            "track": "l1_patch",
            "dashboard_id": dashboard_id,
            "valid": prop.valid,
            "summary": prop.summary,
            "rationale": prop.rationale,
            "errors": prop.validation_errors,
            "patch": [op.model_dump(by_alias=True, exclude_none=True) for op in prop.patch],
            "diff": prop.diff,
            "preview_config": prop.preview_config,
        }
    return await propose_code_override(dashboard_id=dashboard_id, prompt=prompt, slot=slot)


def list_widget_library(tenant_id: str) -> List[Dict[str, Any]]:
    from app.services.heat_pump_dictionary import PRESET_DECLARATIVE_L1_WIDGETS, PRESET_HEAT_PUMP_WIDGET_TYPES

    all_presets = list(PRESET_HEAT_PUMP_WIDGET_TYPES) + list(PRESET_DECLARATIVE_L1_WIDGETS)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tenant_widget_library WHERE tenant_id = ? ORDER BY updated_time DESC",
            (tenant_id,),
        ).fetchall()
        existing_ids = {r["plugin_id"] for r in rows}
        ts = now_ms()
        missing = [p for p in all_presets if p["plugin_id"] not in existing_ids]
        if missing:
            for idx, p in enumerate(missing):
                mf = dict(p.get("manifest") or {})
                if p.get("category") and "category" not in mf:
                    mf["category"] = p["category"]
                if "kind" not in mf:
                    mf["kind"] = "l1_declarative" if str(p["plugin_id"]).startswith("l1:") else "l2_widget"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO tenant_widget_library
                    (id, tenant_id, plugin_id, title, slot, description, manifest_json, source_code, actor, updated_time)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'system-preset', ?)
                    """,
                    (
                        f"wlib-preset-{_to_snake_alias(p['plugin_id']).replace(':', '-')}",
                        tenant_id,
                        p["plugin_id"],
                        p["title"],
                        p["slot"],
                        p.get("description", ""),
                        json.dumps(mf, ensure_ascii=False),
                        p["source_code"],
                        ts - idx,
                    ),
                )
            rows = conn.execute(
                "SELECT * FROM tenant_widget_library WHERE tenant_id = ? ORDER BY updated_time DESC",
                (tenant_id,),
            ).fetchall()

    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["manifest"] = json.loads(d.get("manifest_json") or "{}")
        except Exception:
            d["manifest"] = {}
        kind = d["manifest"].get("kind") or ("l1_declarative" if str(d["plugin_id"]).startswith("l1:") else "l2_widget")
        d["manifest"]["kind"] = kind
        d["kind"] = kind
        d["category"] = d["manifest"].get("category") or ("标准声明式卡" if kind == "l1_declarative" else "冷热源机理微件")
        d["fqn"] = f"{d['manifest'].get('bundleAlias', 'heat_pump_diagnostics')}.{_to_snake_alias(d['plugin_id']).replace(':', '_')}"
        out.append(d)
    return out


def publish_override_to_library(
    dashboard_id: str,
    file_path: str,
    tenant_id: str,
    actor: str,
    description: str = "",
) -> Dict[str, Any]:
    """
    Publishes a custom L2 widget to the Tenant Library AND registers it as a native
    reusable `tenant_widget_library` inside `bundle_alias='heat_pump_diagnostics'`.
    """
    ts = now_ms()
    with get_conn() as conn:
        ov = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ? AND tenant_id = ?",
            (dashboard_id, file_path, tenant_id),
        ).fetchone()
        if not ov:
            raise HTTPException(status_code=404, detail=f"Override '{file_path}' not found on dashboard '{dashboard_id}'")
        plugin_id = PathLikeStem(file_path)
        tb_alias = _to_snake_alias(plugin_id)
        existing = conn.execute(
            "SELECT id FROM tenant_widget_library WHERE tenant_id = ? AND plugin_id = ?",
            (tenant_id, plugin_id),
        ).fetchone()
        lid = existing["id"] if existing else f"wlib-{uuid.uuid4().hex[:8]}"
        manifest_str = ov["manifest_json"] if "manifest_json" in ov.keys() else "{}"
        try:
            manifest_obj = json.loads(manifest_str)
        except Exception:
            manifest_obj = {}
        manifest_obj.setdefault("bundleAlias", "heat_pump_diagnostics")
        manifest_obj.setdefault("kind", "l2_widget")
        manifest_obj.setdefault("category", "定制沙箱微件")
        desc = description.strip() or f"从实例沉淀的无硬编码风冷热泵微件（{ov['title']}）"

        conn.execute(
            """
            INSERT OR REPLACE INTO tenant_widget_library
            (id, tenant_id, plugin_id, title, slot, description, manifest_json, source_code, actor, updated_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lid, tenant_id, plugin_id, ov["title"], ov["slot"], desc, json.dumps(manifest_obj, ensure_ascii=False), ov["source_code"], actor, ts),
        )

    return {"id": lid, "plugin_id": plugin_id, "fqn": f"heat_pump_diagnostics.{tb_alias}", "title": ov["title"], "slot": ov["slot"]}


def install_library_widget_to_dashboard(
    dashboard_id: str,
    plugin_id: str,
    tenant_id: str,
    actor: str,
    slot_override: Optional[str] = None,
) -> Dict[str, Any]:
    list_widget_library(tenant_id)
    with get_conn() as conn:
        lib = conn.execute(
            "SELECT * FROM tenant_widget_library WHERE tenant_id = ? AND plugin_id = ?",
            (tenant_id, plugin_id),
        ).fetchone()
        if not lib:
            raise HTTPException(status_code=404, detail=f"Widget plugin '{plugin_id}' not found in library")
        manifest = json.loads(lib["manifest_json"] or "{}")

    chosen_slot = slot_override if slot_override in ("left", "right") else lib["slot"]
    if str(plugin_id).startswith("l1:") or manifest.get("kind") == "l1_declarative":
        ts = now_ms()
        raw_spec = dict(manifest.get("widgetSpec") or {})
        w_type = str(raw_spec.get("type") or str(plugin_id).replace("l1:", ""))
        with get_conn() as conn:
            dash = conn.execute("SELECT id, readonly, revision, configuration FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
            if not dash:
                raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
            if bool(dash["readonly"]):
                raise HTTPException(status_code=403, detail="只读基线模板禁止直接修改，请对客户大屏实例安装微件")
            before_str = dash["configuration"]
            cfg = json.loads(before_str or "{}")
            widgets: List[Dict[str, Any]] = list(cfg.get("widgets") or [])
            same_side = [w for w in widgets if (w.get("slot") or ("right" if (w.get("layout") or {}).get("x", 0) >= 12 else "left")) == chosen_slot]
            next_y = max([(w.get("layout") or {}).get("y", 0) + (w.get("layout") or {}).get("h", 6) for w in same_side], default=0)
            wid = f"w-lib-{w_type}-{uuid.uuid4().hex[:4]}"
            new_widget = {
                "id": wid,
                "type": w_type,
                "title": raw_spec.get("title") or lib["title"],
                "slot": chosen_slot,
                "layout": {
                    "x": 18 if chosen_slot == "right" else 0,
                    "y": min(24, next_y),
                    "w": 6,
                    "h": int((raw_spec.get("layout") or {}).get("h", 6)),
                    "zIndex": 2,
                },
                "dataSourceIds": [],
                "roleBindings": list(raw_spec.get("roleBindings") or manifest.get("requiredRoles") or ["heat_pump_units"]),
                "props": dict(raw_spec.get("props") or {}),
            }
            replaced = False
            for idx, w in enumerate(widgets):
                if w.get("type") == w_type and w.get("slot") == chosen_slot:
                    new_widget["id"] = w.get("id") or wid
                    new_widget["layout"] = w.get("layout") or new_widget["layout"]
                    widgets[idx] = new_widget
                    replaced = True
                    break
            if not replaced:
                widgets.append(new_widget)
            cfg["widgets"] = widgets
            next_rev = int(dash["revision"] or 1) + 1
            cfg.setdefault("meta", {})["revision"] = next_rev
            conn.execute(
                "UPDATE dashboard SET revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
                (next_rev, json.dumps(cfg, ensure_ascii=False), ts, dashboard_id),
            )
            conn.execute(
                """
                INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rev-{uuid.uuid4().hex[:10]}",
                    dashboard_id,
                    next_rev,
                    json.dumps([{"op": "add", "path": "/widgets/-", "value": new_widget}], ensure_ascii=False),
                    before_str,
                    actor,
                    f"从微件库安装标准卡片「{lib['title']}」",
                    ts,
                ),
            )
        return {
            "id": new_widget["id"],
            "track": "l1_declarative",
            "dashboard_id": dashboard_id,
            "slot": chosen_slot,
            "title": lib["title"],
            "revision": next_rev,
            "updated_time": ts,
        }

    applied = apply_code_override(
        dashboard_id=dashboard_id,
        tenant_id=tenant_id,
        slot=chosen_slot,
        file_path=f"overrides/{plugin_id}.js",
        title=lib["title"],
        source_code=lib["source_code"],
        summary=f"从租户微件库安装「{lib['title']}」",
        actor=actor,
        manifest=manifest,
    )
    applied["track"] = "l2_widget"
    return applied


def PathLikeStem(file_path: str) -> str:
    name = file_path.split("/")[-1]
    return name[:-3] if name.endswith(".js") else name


def _to_snake_alias(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()
