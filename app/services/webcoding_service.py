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

# Strictly forbidden browser/Node globals & injection primitives in instance override modules
FORBIDDEN_CODE_PATTERNS: List[Tuple[str, str]] = [
    (r"\beval\s*\(", "禁止调用 eval()"),
    (r"\bnew\s+Function\b", "禁止使用 new Function()"),
    (r"\bwindow\b", "禁止直接访问 window 对象"),
    (r"\bdocument\b", "禁止直接操作 document DOM"),
    (r"\blocalStorage\b|\bsessionStorage\b", "禁止访问浏览器本地存储"),
    (r"\bcookie\b", "禁止读写 Cookie"),
    (r"\bfetch\s*\(|\bXMLHttpRequest\b|\bWebSocket\b", "禁止在前端覆写组件内直接发起网络请求"),
    (r"<\s*script\b", "禁止注入 <script> 标签"),
    (r"\bon(?:click|error|load|mouseover|focus)\s*=", "禁止内联 HTML 事件脚本，请使用 data-open-drawer 白名单属性"),
    (r"\bimport\s*\(", "禁止动态 import()"),
    (r"\bglobalThis\b|\bself\b|\bprocess\b|\brequire\s*\(", "禁止访问全局宿主对象"),
]

WEBCODING_SYSTEM_PROMPT = """你是一个专注于「空调冷热源与供配电 3D 数字孪生大屏」的嵌入式 WebCoding 专家智能体。
你的任务是根据租户的自然语言需求，直接输出一个高质量、零依赖、可立即在浏览器 ESM 沙箱中运行的自定义业务卡片组件，无需用户进行任何手动表单配置。

### 1. 必须遵守的输出契约（只返回纯 JSON，不要额外解释）
```json
{
  "file_path": "overrides/PascalCaseCard.js",
  "slot": "left | right",
  "title": "简短中文卡片标题（4~12字）",
  "summary": "一句话中文说明该组件实现的业务逻辑与交互",
  "source_code": "export function render(ctx) { ... }"
}
```
- **自动排版路由（slot）**：与配电、电费、需量、谐波、功率因数相关的卡片自动放 `"left"`；与空调机组、制冷/制热量、COP、进出水温度、排气温度、节能诊断相关的自动放 `"right"`；若用户明确说“放左侧/放右侧”，严格遵从用户要求。

### 2. 可用实时遥测数据字典（`ctx.telemetry`）
- `ctx.telemetry["dev-meter-001"]`（总进线电能质量分析仪，Class A 级）：
  - `active_power_kw` (总有功功率 kW), `reactive_power_kvar` (无功 kvar), `apparent_power_kva` (视在 kVA)
  - `power_factor` (功率因数 0~1), `frequency_hz` (电网频率 ~50.00Hz)
  - `ua_v`, `ub_v`, `uc_v` (三相相电压 V), `ia_a`, `ib_a`, `ic_a` (三相电流 A)
  - `voltage_unbalance_pct` (三相电压不平衡度 %, 限值 <2.0%), `voltage_thd_pct` (电压总谐波 THDu %, 限值 <5.0%)
  - `realtime_demand_kw` (实时需量 kW), `active_energy_kwh` (累计有功电能 kWh), `voltage_sag_count` (暂降次数)
- `ctx.telemetry["dev-chiller-001"]`（1# 变频风冷热泵机组，额定 300kW）与 `ctx.telemetry["dev-chiller-002"]`（2# 变频风冷热泵机组，额定 130kW）：
  - `running` (boolean), `system_mode` (0=制冷, 1=制热), `cooling_load_kw` (制冷量 kW), `heating_load_kw` (制热量 kW)
  - `system_power_kw` (压缩机输入功率 kW), `cop` (实时能效比), `inlet_water_temp_c` (进水温度 °C), `outlet_water_temp_c` (出水温度 °C)
  - `cool_setpoint_c` (出水设定点 °C), `discharge_temp_c` (压缩机排气温度 °C), `alarm_code` (故障代码或 "NONE")
- 工具函数：`ctx.formatNum(value, digits)` 安全数值格式化。

### 3. 视觉美学规范（深色半透明玻璃态，一次出图即高级）
- 宽度适配 `250px` 紧凑侧栏，使用 `display:flex` / `display:grid`，杜绝溢出。
- 配色规范：背景 `rgba(15,23,42,0.55)`，主文字 `#f8fafc`，次标签 `#94a3b8`（10~11px），数值使用 `font-variant-numeric:tabular-nums`；强调色 `#38bdf8`（青蓝）、`#4ade80`（正常绿）、`#fbbf24`（预警琥珀）、`#f87171`（越限红）。
- 鼓励使用轻量内联 `<svg>` 进度条、环形仪、迷你柱状图增强可视化质感。
- 若需交互按钮，使用白名单属性打开底部设备控台：`data-open-drawer="dev-chiller-001" data-dev-name="1# 风冷热泵机组"`（或 `dev-chiller-002` / `dev-meter-001`）。

### 4. 安全与命名红线（违反将被沙箱拦截）
- 严禁使用 `eval`、`new Function`、`window`、`document`、`localStorage`、`fetch`、`WebSocket`、`<script>`、内联 `onclick=` 等事件属性。
- 严禁在标题、文案或注释中出现任何厂商/平台品牌名称或具体设备型号编号。"""


def validate_override_code(source_code: str) -> Tuple[bool, List[str]]:
    """Static security & contract verification for instance-level WebCoding ESM modules."""
    errors: List[str] = []
    if not source_code or not source_code.strip():
        return False, ["代码内容不能为空"]
    if len(source_code) > 20000:
        errors.append("单个覆写组件代码不能超过 20KB")
    if not re.search(r"export\s+function\s+render\s*\(", source_code):
        errors.append("模块必须导出标准入口：export function render(ctx)")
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


def _offline_synthesize_code(prompt: str, slot: str, existing_code: str = "") -> Tuple[str, str, str, str, str]:
    """
    Zero-manual-config HVAC & Power Quality WebCoding synthesizer when no external LLM key is provided.
    Returns (file_path, title, source_code, summary, chosen_slot).
    """
    text = prompt.strip()
    lower = text.lower()

    if any(k in lower for k in ("峰谷", "电价", "电费", "成本", "cost", "tariff")):
        file_path = "overrides/PeakValleyCostCard.js"
        title = "峰谷电价与实时电费折算"
        chosen_slot = _infer_slot(text, "left")
        code = """// 实例级自定义业务组件：峰谷电价与实时电费折算
export function render(ctx) {
  const m = ctx.telemetry["dev-meter-001"] || {};
  const c1 = ctx.telemetry["dev-chiller-001"] || {};
  const c2 = ctx.telemetry["dev-chiller-002"] || {};
  const totalKw = Number(m.active_power_kw ?? m.load_power_kw ?? 0);
  const hvacKw = Number(c1.system_power_kw ?? 0) + Number(c2.system_power_kw ?? 0);
  const hour = new Date().getHours();
  const isPeak = (hour >= 9 && hour < 12) || (hour >= 18 && hour < 22);
  const isValley = hour >= 23 || hour < 7;
  const price = isPeak ? 1.15 : isValley ? 0.35 : 0.72;
  const periodLabel = isPeak ? "峰段 1.15元" : isValley ? "谷段 0.35元" : "平段 0.72元";
  const periodColor = isPeak ? "#f87171" : isValley ? "#4ade80" : "#fbbf24";
  const hourlyCost = totalKw * price;
  const hvacCost = hvacKw * price;
  const hvacPct = totalKw > 0 ? (hvacKw / totalKw) * 100 : 0;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">当前电价时段</span>
        <span style="font-size:11px;font-weight:700;color:${periodColor};">${periodLabel}/kWh</span>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">每小时总电费</div>
          <div style="font-size:16px;font-weight:700;color:#fbbf24;">¥ ${ctx.formatNum(hourlyCost, 1)}</div>
        </div>
        <div style="background:rgba(15,23,42,0.55);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">空调占比 (${ctx.formatNum(hvacPct, 0)}%)</div>
          <div style="font-size:16px;font-weight:700;color:#38bdf8;">¥ ${ctx.formatNum(hvacCost, 1)}</div>
        </div>
      </div>
    </div>
  `;
}
"""
        summary = "生成「峰谷电价与实时电费折算」组件，自动放置于用电侧并按峰/平/谷电价实时核算"
        return file_path, title, code, summary, chosen_slot

    if any(k in lower for k in ("节能", "能效", "cop", "诊断", "efficiency", "省电")):
        file_path = "overrides/HvacEfficiencyCard.js"
        title = "冷热源能效诊断与节能率"
        chosen_slot = _infer_slot(text, "right")
        code = """// 实例级自定义业务组件：冷热源能效诊断与节能率
export function render(ctx) {
  const c1 = ctx.telemetry["dev-chiller-001"] || {};
  const c2 = ctx.telemetry["dev-chiller-002"] || {};
  const cop1 = Number(c1.cop ?? 0);
  const baseCop = 2.85;
  const savingPct = cop1 > 0 ? Math.max(-20, ((cop1 - baseCop) / baseCop) * 100) : 0;
  const totalPwr = Number(c1.system_power_kw ?? 0) + Number(c2.system_power_kw ?? 0);
  const savedKw = savingPct > 0 ? totalPwr * (savingPct / 100) : 0;
  const barW = Math.max(8, Math.min(100, (cop1 / 4.5) * 100));
  const good = cop1 >= 3.0;

  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:11px;color:#94a3b8;">实时 COP vs 基准 ${baseCop}</span>
        <span style="font-size:12px;font-weight:700;color:${good ? "#4ade80" : "#fbbf24"};">${savingPct >= 0 ? "+" : ""}${ctx.formatNum(savingPct, 1)}%</span>
      </div>
      <div style="height:7px;background:rgba(148,163,184,0.18);border-radius:4px;overflow:hidden;">
        <div style="height:100%;width:${barW}%;background:linear-gradient(90deg,#38bdf8,#4ade80);"></div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;">
        <span style="color:#cbd5e1;">实时节电 <strong style="color:#4ade80;">${ctx.formatNum(savedKw, 1)} kW</strong></span>
        <button data-open-drawer="dev-chiller-001" data-dev-name="1# 风冷热泵机组" style="padding:2px 8px;font-size:10px;background:#0284c7;color:#fff;border:none;border-radius:4px;cursor:pointer;">调优设温 →</button>
      </div>
    </div>
  `;
}
"""
        summary = "生成「冷热源能效诊断与节能率」组件，自动放置于空调侧并支持一键打开 1# 热泵设温控台"
        return file_path, title, code, summary, chosen_slot

    if any(k in lower for k in ("评分", "健康", "谐波", "不平衡", "电能质量", "score", "health")):
        file_path = "overrides/PowerQualityScoreCard.js"
        title = "电能质量健康综合评分"
        chosen_slot = _infer_slot(text, "left")
        code = """// 实例级自定义业务组件：电能质量健康综合评分 (0-100)
export function render(ctx) {
  const m = ctx.telemetry["dev-meter-001"] || {};
  const vUnbal = Number(m.voltage_unbalance_pct ?? 0.8);
  const thdu = Number(m.voltage_thd_pct ?? 2.3);
  const pf = Number(m.power_factor ?? 0.96);
  let score = 100;
  if (vUnbal > 2.0) score -= 28;
  else if (vUnbal > 1.2) score -= 8;
  if (thdu > 5.0) score -= 25;
  else if (thdu > 3.5) score -= 7;
  if (pf < 0.92) score -= 12;
  score = Math.max(0, Math.min(100, Math.round(score)));
  const col = score >= 85 ? "#4ade80" : score >= 65 ? "#fbbf24" : "#f87171";

  return `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;">
      <div>
        <div style="font-size:11px;color:#94a3b8;">电网 Class A 健康度</div>
        <div style="font-size:22px;font-weight:800;color:${col};line-height:1.2;">${score} <span style="font-size:11px;color:#94a3b8;">/ 100</span></div>
      </div>
      <div style="font-size:11px;color:#cbd5e1;display:flex;flex-direction:column;gap:2px;text-align:right;">
        <span>不平衡度: <strong>${ctx.formatNum(vUnbal, 2)}%</strong></span>
        <span>谐波 THDu: <strong>${ctx.formatNum(thdu, 2)}%</strong></span>
        <button data-open-drawer="dev-meter-001" data-dev-name="总进线电能质量分析仪" style="margin-top:2px;padding:2px 7px;font-size:10px;background:#334155;color:#7dd3fc;border:none;border-radius:4px;cursor:pointer;">查看三相明细</button>
      </div>
    </div>
  `;
}
"""
        summary = "生成「电能质量健康综合评分」组件，自动放置于用电侧并支持一键查看三相明细"
        return file_path, title, code, summary, chosen_slot

    clean_title = re.sub(r"^(请|帮我|新增|添加|生成|做|写)一个?", "", text).strip()[:16] or "自定义业务监控卡片"
    chosen_slot = _infer_slot(text, "right" if any(k in lower for k in ("空调", "冷", "热", "水", "机组")) else "left")
    file_path = f"overrides/CustomWidget_{uuid.uuid4().hex[:5]}.js"
    code = f"""// 实例级自定义业务组件：{clean_title}
export function render(ctx) {{
  const m = ctx.telemetry["dev-meter-001"] || {{}};
  const c1 = ctx.telemetry["dev-chiller-001"] || {{}};
  const loadKw = Number(m.active_power_kw ?? 0);
  const coolKw = Number(c1.cooling_load_kw ?? 0);
  const outT = Number(c1.outlet_water_temp_c ?? 7.0);
  return `
    <div style="display:flex;flex-direction:column;gap:5px;font-size:11px;">
      <div style="color:#7dd3fc;">需求：${{{json.dumps(text[:36], ensure_ascii=False)}}}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr;gap:4px;">
        <div style="background:rgba(15,23,42,0.55);padding:5px;border-radius:5px;"><div style="color:#94a3b8;font-size:10px;">总有功</div><strong style="color:#38bdf8;">${{ctx.formatNum(loadKw, 1)}} kW</strong></div>
        <div style="background:rgba(15,23,42,0.55);padding:5px;border-radius:5px;"><div style="color:#94a3b8;font-size:10px;">1#冷量</div><strong style="color:#4ade80;">${{ctx.formatNum(coolKw, 1)}} kW</strong></div>
        <div style="background:rgba(15,23,42,0.55);padding:5px;border-radius:5px;"><div style="color:#94a3b8;font-size:10px;">出水温度</div><strong style="color:#fbbf24;">${{ctx.formatNum(outT, 1)}} °C</strong></div>
      </div>
    </div>
  `;
}}
"""
    summary = f"生成自定义业务组件「{clean_title}」（自动放置于{'右' if chosen_slot == 'right' else '左'}侧栏）"
    return file_path, clean_title, code, summary, chosen_slot


async def _call_openai_compatible_llm(
    prompt: str,
    slot: str,
    existing_code: str,
    api_key: str,
    base_url: str,
    model: str,
) -> Tuple[str, str, str, str, str]:
    """
    Real OpenAI-compatible WebCoding agent with high-leverage prompt template & 2-round self-healing loop.
    """
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": WEBCODING_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"已有代码:\n{existing_code or '(新建组件)'}\n\n租户需求: {prompt}",
        },
    ]

    endpoint = base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    last_err = ""
    async with httpx.AsyncClient(timeout=35.0) as client:
        for _ in range(2):
            resp = await client.post(
                endpoint,
                headers=headers,
                json={"model": model, "messages": messages, "temperature": 0.2},
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            m = re.search(r"\{[\s\S]*\}", content)
            parsed = json.loads(m.group(0) if m else content)
            file_path = str(parsed.get("file_path") or "overrides/AiCustomCard.js")
            if not file_path.startswith("overrides/"):
                file_path = f"overrides/{file_path.lstrip('/')}"
            chosen_slot = str(parsed.get("slot") or (slot if slot in ("left", "right") else "left"))
            if chosen_slot not in ("left", "right"):
                chosen_slot = "left"
            title = str(parsed.get("title") or "AI 自定义组件")
            summary = str(parsed.get("summary") or "AI 生成自定义实例组件")
            source_code = str(parsed.get("source_code") or "")

            ok, errs = validate_override_code(source_code)
            if ok:
                return file_path, title, source_code, summary, chosen_slot
            last_err = "; ".join(errs)
            messages.append({"role": "assistant", "content": content})
            messages.append({"role": "user", "content": f"代码未通过安全/语法校验，请立即修复并重新输出纯 JSON：{last_err}"})

    raise ValueError(f"大模型经过自愈重试仍未通过安全校验：{last_err}")


def list_code_overrides(dashboard_id: str) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? ORDER BY updated_time DESC",
            (dashboard_id,),
        ).fetchall()
    return [dict(r) for r in rows]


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
    llm_api_key: Optional[str] = None,
    llm_base_url: Optional[str] = None,
    llm_model: Optional[str] = None,
) -> Dict[str, Any]:
    with get_conn() as conn:
        dash = conn.execute("SELECT id, readonly, kind FROM dashboard WHERE id = ?", (dashboard_id,)).fetchone()
        if not dash:
            raise HTTPException(status_code=404, detail=f"Dashboard '{dashboard_id}' not found")
        existing_row = None
        if file_path:
            existing_row = conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
                (dashboard_id, file_path),
            ).fetchone()

    existing_code = existing_row["source_code"] if existing_row else ""
    with get_conn() as conn:
        t_row = conn.execute("SELECT additional_info FROM tenant WHERE id = 'tenant-001'").fetchone()
    t_settings = (json.loads(t_row["additional_info"] or "{}") if t_row else {}).get("settings") or {}

    resolved_key = (llm_api_key or t_settings.get("llm_api_key") or os.environ.get("LLM_API_KEY") or "").strip()
    resolved_base = (llm_base_url or t_settings.get("llm_base_url") or os.environ.get("LLM_BASE_URL") or "https://api.deepseek.com/v1").strip()
    resolved_model = (llm_model or t_settings.get("llm_model") or os.environ.get("LLM_MODEL") or "deepseek-chat").strip()

    engine = "builtin-webcoding"
    llm_warning: Optional[str] = None
    if resolved_key:
        try:
            gen_path, title, source_code, summary, chosen_slot = await _call_openai_compatible_llm(
                prompt, slot, existing_code, resolved_key, resolved_base, resolved_model
            )
            engine = f"llm:{resolved_model}"
        except Exception as exc:
            llm_warning = f"外部模型调用失败（{exc}），已自动回退至内置 WebCoding 引擎"
            gen_path, title, source_code, summary, chosen_slot = _offline_synthesize_code(prompt, slot, existing_code)
    else:
        gen_path, title, source_code, summary, chosen_slot = _offline_synthesize_code(prompt, slot, existing_code)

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
        "dashboard_id": dashboard_id,
        "slot": final_slot,
        "file_path": final_path,
        "title": title,
        "summary": summary,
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
) -> Dict[str, Any]:
    ok, errors = validate_override_code(source_code)
    if not ok:
        raise HTTPException(status_code=400, detail="; ".join(errors))

    ts = now_ms()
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
            (id, dashboard_id, tenant_id, slot, file_path, title, source_code, revision, actor, updated_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (oid, dashboard_id, tenant_id, slot, file_path, title, source_code, next_rev, actor, ts),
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

        conn.execute(
            """
            INSERT OR REPLACE INTO dashboard_code_override
            (id, dashboard_id, tenant_id, slot, file_path, title, source_code, revision, actor, updated_time)
            VALUES (?, ?, 'tenant-001', ?, ?, ?, ?, ?, ?, ?)
            """,
            (oid, dashboard_id, slot, file_path, title, target["source_code"], next_rev, actor, ts),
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
