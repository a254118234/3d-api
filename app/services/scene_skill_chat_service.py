from __future__ import annotations

import copy
import json
import os
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import httpx
from fastapi import HTTPException

from app.db import extract_typed_value, get_conn, now_ms
from app.models.dashboard import JsonPatchOp
from app.services.ai_service import generate_ai_proposal
from app.services.patch_service import apply_patch
from app.services.webcoding_service import (
    WEBCODING_SYSTEM_PROMPT,
    _offline_synthesize_code,
    apply_code_override,
    post_openai_chat_completion,
    resolve_tenant_llm_config,
    validate_override_code,
)

SCENE_CHAT_DDL = """
CREATE TABLE IF NOT EXISTS scene_chat_message (
    id TEXT PRIMARY KEY,
    dashboard_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content TEXT NOT NULL,
    action_json TEXT DEFAULT '{}',
    skill_delta_json TEXT DEFAULT '{}',
    created_time INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scene_chat_dash_time
    ON scene_chat_message (dashboard_id, created_time ASC);
"""


def ensure_scene_chat_table() -> None:
    with get_conn() as conn:
        conn.executescript(SCENE_CHAT_DDL)


def desensitize_skill_text(text: str) -> str:
    """
    Strip concrete customer / device IDs so every distilled skill is 100% semantic-role portable
    when saved into a new template and inherited by downstream projects.
    """
    s = (text or "").strip()
    s = re.sub(r"\bdev-chiller-\d+\b", "heat_pump_units(热泵主机角色)", s, flags=re.I)
    s = re.sub(r"\bdev-inv-\d+\b", "circulation_pumps(循环水泵角色)", s, flags=re.I)
    s = re.sub(r"\bdev-meter-\d+\b", "inlet_meter(总进线电表角色)", s, flags=re.I)
    s = re.sub(r"\bdev-plc-\d+\b", "plc_controllers(群控PLC角色)", s, flags=re.I)
    s = re.sub(r"\bdev-env-\d+\b", "env_sensor(室外环境角色)", s, flags=re.I)
    s = re.sub(r"\bcustomer-\d+\b", "目标客户场站", s, flags=re.I)
    s = re.sub(r"\basset-[a-z0-9-]+\b", "目标资产分组节点", s, flags=re.I)
    return s


def _extract_rule_params(text: str) -> Dict[str, Any]:
    """Extract numeric domain thresholds taught by the user in natural language."""
    params: Dict[str, Any] = {}
    txt = text or ""

    m_af = re.search(r"(?:防冻[^\d]{0,10}|裕度[^\d]{0,8})(\d+(?:\.\d+)?)\s*(?:K|℃|°C|度)", txt, re.I)
    if m_af:
        params["antifreezeMarginMinK"] = float(m_af.group(1))

    m_dt_min = re.search(r"温差[^\d]{0,10}(?:低于|小于|下限|底线)[^\d]{0,4}(\d+(?:\.\d+)?)\s*(?:K|℃|°C|度)?", txt, re.I)
    if m_dt_min:
        params["waterDeltaTMinC"] = float(m_dt_min.group(1))

    m_cop = re.search(r"(?:基准\s*COP|COP\s*(?:基准|底线|目标|不低于))[^\d]{0,6}(\d+(?:\.\d+)?)", txt, re.I)
    if m_cop:
        params["baselineCop"] = float(m_cop.group(1))

    m_dp = re.search(r"(?:压降|压差)[^\d]{0,10}(?:超过|高于|上限|阈值)[^\d]{0,4}(\d+(?:\.\d+)?)\s*kPa", txt, re.I)
    if m_dp:
        params["platePressureDropWarnKpa"] = float(m_dp.group(1))

    m_freq = re.search(r"(?:频率|水泵)[^\d]{0,10}(\d+(?:\.\d+)?)\s*Hz", txt, re.I)
    if m_freq:
        params["pumpHighFreqWarnHz"] = float(m_freq.group(1))

    return params


def _infer_roles_from_text(text: str) -> List[str]:
    roles: List[str] = []
    if any(k in text for k in ("热泵", "模块机", "压缩机", "板换", "防冻", "冷媒", "出水", "回水", "温差", "cop", "COP")):
        roles.append("heat_pump_units")
    if any(k in text for k in ("水泵", "循环泵", "离心泵", "二次泵", "一次泵", "频率", "水力")):
        roles.append("circulation_pumps")
    if any(k in text for k in ("电表", "电费", "电价", "峰谷", "进线", "负荷", "不平衡")):
        roles.append("inlet_meter")
    if any(k in text for k in ("环温", "室外", "气象", "防冻")):
        roles.append("env_sensor")
    if any(k in text for k in ("PLC", "plc", "群控", "从站")):
        roles.append("plc_controllers")
    return roles or ["heat_pump_units"]


def _merge_skill_lists(
    inherited: List[Dict[str, Any]],
    learned: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Combine inherited + learned skills and compute merged numeric domain rule overrides."""
    merged_params: Dict[str, Any] = {}
    all_items: List[Dict[str, Any]] = []
    for item in list(inherited or []) + list(learned or []):
        if not isinstance(item, dict):
            continue
        all_items.append(item)
        if isinstance(item.get("ruleParams"), dict):
            merged_params.update(item["ruleParams"])
    return all_items, merged_params


def _extract_template_skill_highlights(skill_md: str, prompt_md: str) -> List[str]:
    """Pull concise core bullets from the source template's SKILL.md & PROMPT-模板提示词.md."""
    highlights: List[str] = []
    for src in (skill_md, prompt_md):
        for line in (src or "").splitlines():
            s = line.strip()
            if s.startswith(("- ", "* ")) and 10 <= len(s) <= 110:
                clean = re.sub(r"^[-*]\s+", "", s).strip()
                if clean not in highlights:
                    highlights.append(clean)
            if len(highlights) >= 6:
                break
        if len(highlights) >= 6:
            break
    if not highlights:
        highlights = [
            "零硬编码语义角色绑定（heat_pump_units / circulation_pumps / inlet_meter / env_sensor）",
            "全策略空间零悬浮气泡扎点（spatialProxies: []），支持构件直点或 3DGS 隐形碰撞盒",
            "基于 ThingsBoard 标准点位字典（standardKeys）与型号故障码库（faultCodes）驱动诊断",
        ]
    return highlights[:6]


def render_evolved_skills_markdown_section(skills: List[Dict[str, Any]], heading: str = "## 场景共创演进沉淀技能（Scene Evolved Skills）") -> str:
    if not skills:
        return ""
    lines: List[str] = [
        "",
        heading,
        "",
        "> 以下领域判据、组件配方与三维交互约定由真实场景对话共创过程自动提炼并脱敏固化，派生新实例时自动初始化至 AI 上下文：",
        "",
    ]
    for idx, sk in enumerate(skills, start=1):
        cat = sk.get("category") or "业务技能"
        title = sk.get("title") or f"演进技能 #{idx}"
        rule = sk.get("rule") or ""
        roles = "、".join(sk.get("roles") or ["heat_pump_units"])
        params_str = ""
        if isinstance(sk.get("ruleParams"), dict) and sk["ruleParams"]:
            kv = ", ".join(f"`{k}={v}`" for k, v in sk["ruleParams"].items())
            params_str = f" · 参数契约：{kv}"
        origin = f"（继承自母本 `{sk['inheritedFrom']}`）" if sk.get("inheritedFrom") else ""
        lines.append(f"{idx}. **[{cat}] {title}**{origin}：适用语义角色 `{roles}`{params_str} —— {rule}")
    lines.append("")
    return "\n".join(lines)


def compile_effective_skill_markdown(
    base_skill_md: str,
    source_tpl_id: Optional[str],
    source_tpl_title: str,
    inherited_skills: List[Dict[str, Any]],
    learned_skills: List[Dict[str, Any]],
    role_summary: Dict[str, int],
) -> str:
    """Build the complete live SKILL.md for an instance or template."""
    stripped_base = re.sub(
        r"\n## 场景共创演进沉淀技能[\s\S]*$",
        "",
        (base_skill_md or "").strip(),
    )
    parts = [stripped_base]
    if inherited_skills:
        parts.append(
            render_evolved_skills_markdown_section(
                inherited_skills,
                heading=f"## 历代母本向下传承技能（继承自 {source_tpl_title or source_tpl_id or '上级母本'}）",
            )
        )
    if learned_skills:
        parts.append(
            render_evolved_skills_markdown_section(
                learned_skills,
                heading="## 当前场景对话共创演进技能（保存为新母本时自动向下继承）",
            )
        )
    if role_summary:
        role_desc = " · ".join(f"`{k}`×{v}" for k, v in role_summary.items() if v > 0) or "待绑定设备角色"
        parts.append(f"\n### 当前实例挂载角色快照\n- 已自动识别语义角色：{role_desc}\n")
    return "\n".join(p for p in parts if p).strip() + "\n"


def compile_template_inherited_skill_files(
    parent_text_files: Dict[str, str],
    new_tpl_title: str,
    source_instance_id: str,
    source_instance_title: str,
    inherited_skills: List[Dict[str, Any]],
    learned_skills: List[Dict[str, Any]],
    object_bindings: List[Dict[str, Any]],
    hit_volumes: List[Dict[str, Any]],
    l2_overrides: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """
    When saving an instance as a new template (`promote_instance_to_template`):
    1. Merge & deduplicate `inherited_skills + learned_skills` + 3D binding conventions + L2 widget recipes.
    2. Bake the evolved knowledge directly into `SKILL.md`, `skills/SKILL.md`, and `PROMPT-模板提示词.md`
       so any future instance derived from this new template inherits the full evolved skill set!
    """
    merged_evolved: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _push(item: Dict[str, Any]) -> None:
        sig = f"{item.get('title', '').strip()}::{item.get('rule', '').strip()}"
        if not sig or sig in seen_keys:
            return
        seen_keys.add(sig)
        clean_item = copy.deepcopy(item)
        clean_item["title"] = desensitize_skill_text(str(clean_item.get("title") or ""))
        clean_item["rule"] = desensitize_skill_text(str(clean_item.get("rule") or ""))
        clean_item.setdefault("inheritedFrom", source_instance_title)
        merged_evolved.append(clean_item)

    for sk in inherited_skills or []:
        if isinstance(sk, dict):
            _push(sk)
    for sk in learned_skills or []:
        if isinstance(sk, dict):
            _push(sk)

    # Also auto-capture any custom 3D mesh bindings / hitVolumes / L2 widgets if not already documented
    if object_bindings:
        nodes_preview = "、".join(str(b.get("nodeName") or "") for b in object_bindings[:4] if b.get("nodeName"))
        _push({
            "id": f"sk-objbind-{uuid.uuid4().hex[:6]}",
            "category": "三维构件语义绑定",
            "title": f"三维网格直点交互规范（{len(object_bindings)} 项构件映射）",
            "rule": f"已建立构件节点（如 {nodes_preview}）到语义角色的零扎点直点映射契约，派生新场景时保持同构角色抽屉交互。",
            "roles": list({str(b.get("hmiRole") or "heat_pump_units") for b in object_bindings}),
            "createdAt": now_ms(),
        })
    if hit_volumes:
        _push({
            "id": f"sk-hv-{uuid.uuid4().hex[:6]}",
            "category": "3DGS 空间碰撞盒规范",
            "title": f"透明空间碰撞盒标定经验（{len(hit_volumes)} 处隐形热区）",
            "rule": "实景或混合模型采用常态 100% 隐形 hitVolumes 碰撞盒，悬停触发 12 棱线框高亮并联动语义角色抽屉。",
            "roles": list({str(hv.get("hmiRole") or "heat_pump_units") for hv in hit_volumes}),
            "createdAt": now_ms(),
        })
    for ov in l2_overrides or []:
        ov_title = str(ov["title"] if isinstance(ov, dict) else ov["title"])
        ov_fp = str(ov["file_path"] if isinstance(ov, dict) else ov["file_path"])
        _push({
            "id": f"sk-l2-{uuid.uuid4().hex[:6]}",
            "category": "沙箱业务微件配方",
            "title": f"可复用语义微件「{ov_title}」",
            "rule": f"已随母本内置 `{ov_fp}` 零硬编码微件，派生下一代实例时自动随模板挂载并绑定对应语义角色。",
            "roles": ["heat_pump_units"],
            "createdAt": now_ms(),
        })

    out_texts = dict(parent_text_files or {})
    base_skill = out_texts.get("SKILL.md") or f"# {new_tpl_title} · 场景核心 SKILL\n"
    stripped_skill = re.sub(r"\n## (?:场景共创演进沉淀技能|历代母本向下传承技能)[\s\S]*$", "", base_skill.strip())
    evolved_block = render_evolved_skills_markdown_section(
        merged_evolved,
        heading=f"## 场景共创演进沉淀技能（由源实例「{source_instance_title}」演进固化并向下继承）",
    )
    final_skill_md = (stripped_skill + "\n" + evolved_block).strip() + "\n"
    out_texts["SKILL.md"] = final_skill_md
    out_texts["skills/SKILL.md"] = final_skill_md

    base_prompt = out_texts.get("PROMPT-模板提示词.md") or f"# {new_tpl_title} · AI 初始化提示词\n"
    stripped_prompt = re.sub(r"\n## 场景共创演进沉淀技能[\s\S]*$", "", base_prompt.strip())
    out_texts["PROMPT-模板提示词.md"] = (stripped_prompt + "\n" + evolved_block).strip() + "\n"
    out_texts["SCENE-EVOLVED-SKILLS.json"] = json.dumps(merged_evolved, ensure_ascii=False, indent=2)

    return merged_evolved, out_texts


def _load_template_texts_and_inherited_skills(
    conn: Any,
    dash_row: Any,
    cfg: Dict[str, Any],
) -> Tuple[Optional[str], str, str, str, Dict[str, str], List[Dict[str, Any]]]:
    from app.services.template_spec_service import default_template_markdown_files, merged_template_text_files

    is_tpl = dash_row["kind"] == "template"
    src_tpl_id = dash_row["id"] if is_tpl else (dash_row["source_template_id"] or (cfg.get("meta") or {}).get("sourceTemplateId"))
    tpl_row = None
    if src_tpl_id:
        tpl_row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (src_tpl_id, dash_row["tenant_id"]),
        ).fetchone()

    if tpl_row:
        tpl_cfg = json.loads(tpl_row["configuration"] or "{}")
        tpl_extra = tpl_cfg.get("ngxTemplateMeta") or {}
        tpl_title = tpl_row["title"]
        tpl_ver = str(tpl_extra.get("templateVersion") or f"1.{tpl_row['revision']}.0")
        asset_policy = str(tpl_extra.get("assetPolicy") or (tpl_cfg.get("meta") or {}).get("assetPolicy") or "pure-glb")
        tpl_texts = merged_template_text_files(tpl_row["id"], tpl_row, tpl_cfg)
        tpl_evolved = list(tpl_extra.get("evolvedSkills") or [])
    else:
        tpl_title = dash_row["title"]
        tpl_ver = "1.0.0"
        asset_policy = str((cfg.get("ngxTopologyMeta") or {}).get("assetPolicy") or (cfg.get("meta") or {}).get("assetPolicy") or "pure-glb")
        hint = "tpl-chiller-unit" if "chiller" in dash_row["id"] else "tpl-sx5h-campus"
        tpl_texts = default_template_markdown_files(dash_row["title"], "", hint)
        tpl_evolved = []

    inst_extra = (cfg.get("ngxTemplateMeta") if is_tpl else cfg.get("ngxTopologyMeta")) or {}
    explicit_inherited = list(inst_extra.get("inheritedSkills") or [])
    # Deduplicate union of template's `evolvedSkills` + instance's `inheritedSkills`
    merged_inherited: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for sk in tpl_evolved + explicit_inherited:
        if not isinstance(sk, dict):
            continue
        sig = f"{sk.get('title', '')}::{sk.get('rule', '')}"
        if sig not in seen:
            seen.add(sig)
            merged_inherited.append(sk)

    return src_tpl_id, tpl_title, tpl_ver, asset_policy, tpl_texts, merged_inherited


def get_scene_skill_chat_context(
    dashboard_id: str,
    tenant_id: str,
    instance_knowledge_files: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Initialize & return the full AI Chat context for a scene instance (or template preview):
    - Source template's core `SKILL.md` & `PROMPT-模板提示词.md` highlights
    - Downward-inherited `inheritedSkills[]` from parent template(s)
    - Current scene's `learnedSkills[]` accumulated during conversational co-creation
    - Bound semantic roles summary + live `effectiveSkillMarkdown` + persistent `messages[]`
    - Accepts stateless `instance_knowledge_files` directly from the pure-frontend Copy-on-Write KB
      (for 1:1 Java ThingsBoard decoupling), falling back to TB `SERVER_SCOPE` attributes only when omitted.
    """
    ensure_scene_chat_table()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"未找到场景或模板 '{dashboard_id}'")

        cfg = json.loads(row["configuration"] or "{}")
        src_tpl_id, tpl_title, tpl_ver, asset_policy, tpl_texts, inherited_skills = _load_template_texts_and_inherited_skills(
            conn, row, cfg
        )
        is_tpl = row["kind"] == "template"
        extra = (cfg.get("ngxTemplateMeta") if is_tpl else cfg.get("ngxTopologyMeta")) or {}
        learned_skills: List[Dict[str, Any]] = list(
            (extra.get("evolvedSkills") if is_tpl else extra.get("learnedSkills")) or []
        )

        role_bindings = (cfg.get("dataSources") or {}).get("roleBindings") or {}
        role_summary = {k: len(v) for k, v in role_bindings.items() if isinstance(v, list)}
        highlights = _extract_template_skill_highlights(
            tpl_texts.get("SKILL.md", ""),
            tpl_texts.get("PROMPT-模板提示词.md", ""),
        )
        if isinstance(instance_knowledge_files, dict):
            inst_kb_map = instance_knowledge_files
        else:
            kb_row = conn.execute(
                """
                SELECT * FROM attribute_kv
                WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'instanceKnowledgeFiles'
                """,
                (dashboard_id,),
            ).fetchone()
            inst_kb_map = extract_typed_value(kb_row) if kb_row else {}
            if not isinstance(inst_kb_map, dict):
                inst_kb_map = {}

        effective_md = compile_effective_skill_markdown(
            base_skill_md=tpl_texts.get("SKILL.md", ""),
            source_tpl_id=src_tpl_id,
            source_tpl_title=tpl_title,
            inherited_skills=inherited_skills if not is_tpl else [],
            learned_skills=learned_skills,
            role_summary=role_summary,
        )
        if inst_kb_map:
            kb_snippets: List[str] = ["", "## 当前实例知识库专属覆写与本地导入规程（仅作用于本实例）", ""]
            for fname, meta in list(inst_kb_map.items())[:8]:
                if isinstance(meta, dict) and meta.get("content"):
                    tag = "本地导入/自定义" if meta.get("custom") else "母本覆写"
                    snippet = str(meta.get("content") or "").strip()[:900]
                    kb_snippets.append(f"### [{tag}] `{fname}`\n{snippet}\n")
            effective_md = effective_md.rstrip() + "\n" + "\n".join(kb_snippets)

        msg_rows = conn.execute(
            "SELECT * FROM scene_chat_message WHERE dashboard_id = ? AND tenant_id = ? ORDER BY created_time ASC",
            (dashboard_id, tenant_id),
        ).fetchall()

    llm_cfg = resolve_tenant_llm_config(tenant_id=tenant_id)
    messages: List[Dict[str, Any]] = []
    for mr in msg_rows:
        messages.append({
            "id": mr["id"],
            "role": mr["role"],
            "content": mr["content"],
            "action": json.loads(mr["action_json"] or "{}"),
            "skillDelta": json.loads(mr["skill_delta_json"] or "{}"),
            "createdTime": mr["created_time"],
        })

    if not messages:
        role_txt = (
            "、".join(f"{k}({v}台)" for k, v in role_summary.items() if v > 0)
            if any(v > 0 for v in role_summary.values())
            else "语义角色契约槽位"
        )
        inherited_note = (
            f"，并自动继承了上级母本演进沉淀的 **{len(inherited_skills)} 项实战技能**"
            if inherited_skills
            else ""
        )
        llm_note = (
            f"（当前已连接在线大模型 `{llm_cfg['provider']} / {llm_cfg['model']}`）"
            if llm_cfg["configured"]
            else ""
        )
        welcome = (
            f"已挂载来源母本「**{tpl_title}** (`v{tpl_ver}` · `{asset_policy}`)」的核心 Skills 上下文{inherited_note}{llm_note}，"
            f"识别当前场景绑定：{role_txt}。\n\n"
            f"你可以直接用自然语言告诉我：\n"
            f"- **开发业务卡片/诊断逻辑**（如：“在右侧加一个峰谷电费与冷热源占比卡片”、“做一个冬季防冻裕度预警微件”）\n"
            f"- **工况分析与知识库问答**（如：“结合当前实时测点分析热泵运行工况并给出调优建议？”）\n"
            f"- **沉淀现场运维经验**（如：“记住：本院冬季防冻裕度底线按 8.5K 考核，水压降超 88kPa 提示清洗滤网”）\n\n"
            f"每次迭代产生的新经验都会自动沉淀进当前场景的 **Skills**；当你将本场景**保存为新模板**时，这些新技能会完整向下继承给下一代实例。"
        )
        messages.append({
            "id": "welcome-init",
            "role": "assistant",
            "content": welcome,
            "action": {"kind": "context_init"},
            "skillDelta": {},
            "createdTime": int(row["updated_time"] or now_ms()),
        })

    _, merged_rule_params = _merge_skill_lists(inherited_skills, learned_skills)
    return {
        "dashboardId": dashboard_id,
        "dashboardTitle": row["title"],
        "kind": row["kind"],
        "readonly": bool(row["readonly"]),
        "llmEngine": {
            "configured": llm_cfg["configured"],
            "provider": llm_cfg["provider"],
            "model": llm_cfg["model"],
            "baseUrl": llm_cfg["base_url"],
            "maskedKey": llm_cfg["masked_key"],
        },
        "sourceTemplate": {
            "id": src_tpl_id,
            "title": tpl_title,
            "version": tpl_ver,
            "assetPolicy": asset_policy,
            "highlights": highlights,
        },
        "roleSummary": role_summary,
        "instanceKbCount": len(inst_kb_map),
        "inheritedSkills": inherited_skills if not is_tpl else [],
        "learnedSkills": learned_skills,
        "totalActiveSkillCount": len(highlights) + (len(inherited_skills) if not is_tpl else 0) + len(learned_skills),
        "mergedRuleParams": merged_rule_params,
        "effectiveSkillMarkdown": effective_md,
        "messages": messages,
    }


def _classify_chat_intent(message: str) -> str:
    txt = (message or "").strip()
    lower = txt.lower()

    build_verbs = ("加一个", "加一张", "新增", "创建一个", "做一张", "做一个", "开发", "生成", "写一个", "添加", "删除", "移除", "去掉", "移到", "放到", "改名", "重命名", "切换")
    teach_markers = ("记住", "约定", "规则：", "规则:", "经验：", "经验:", "沉淀", "考核标准", "考核底线", "判断标准", "运维经验", "以后按", "阈值设为", "底线按", "底线是")
    question_markers = ("有哪些", "是什么", "怎么", "如何", "查看当前", "介绍一下", "目前绑了", "什么技能")

    if any(m in txt for m in teach_markers) and not any(v in txt for v in ("做一张", "做一个", "写一个", "加一张", "加一个", "删除", "移除")):
        return "teach_skill"

    if (txt.endswith(("?", "？")) or any(q in txt for q in question_markers)) and not any(v in txt for v in build_verbs):
        return "explain_context"

    l1_ops = ("删除", "移除", "去掉", "隐藏", "移到左", "移到右", "放到左", "放到右", "改名为", "重命名", "切换场景", "演示模式", "实时模式")
    if any(op in lower for op in l1_ops):
        return "declarative_build"

    # Explicit standard declarative card requests
    if any(k in lower for k in ("声明式", "标准卡")) or (
        any(k in lower for k in ("新增", "添加", "加一张", "加一个"))
        and any(k in lower for k in ("三相", "告警列表", "负荷曲线", "受控设备"))
    ):
        return "declarative_build"

    return "sandbox_widget"


def _synthesize_skill_aware_widget(
    prompt: str,
    merged_params: Dict[str, Any],
    all_skills: List[Dict[str, Any]],
) -> Tuple[str, str, str, str, str, Dict[str, Any]]:
    """
    Skill-aware micro-widget synthesizer:
    Starts from `_offline_synthesize_code` and dynamically injects any thresholds / domain rules
    inherited from the source template or taught in earlier Chat turns (`merged_params`)!
    """
    file_path, title, code, summary, chosen_slot, manifest = _offline_synthesize_code(prompt, "auto")

    # Apply learned/inherited threshold overrides directly into synthesized ESM widget!
    applied_notes: List[str] = []
    if "AntifreezeGlycolGuardWidget" in file_path and "antifreezeMarginMinK" in merged_params:
        lim = float(merged_params["antifreezeMarginMinK"])
        code = code.replace("minMargin < 5.0", f"minMargin < {lim}")
        code = code.replace("手册要求冬季保持主电源常通", f"已应用本场景演进判据：安全裕度底线 ≥ {lim}K")
        title = f"冬季防冻裕度核查 (≥{lim:g}K)"
        applied_notes.append(f"防冻裕度底线 {lim:g}K")

    if "HydronicDeltaTEnvelopeWidget" in file_path:
        if "waterDeltaTMinC" in merged_params:
            dt_min = float(merged_params["waterDeltaTMinC"])
            code = code.replace("2.8", f"{dt_min:g}")
            applied_notes.append(f"温差下限 {dt_min:g}°C")
        if "platePressureDropWarnKpa" in merged_params:
            dp_max = float(merged_params["platePressureDropWarnKpa"])
            code = code.replace("85", f"{dp_max:g}")
            applied_notes.append(f"板换压降上限 {dp_max:g}kPa")

    if "HvacEfficiencyCard" in file_path and "baselineCop" in merged_params:
        bcop = float(merged_params["baselineCop"])
        code = code.replace("2.85", f"{bcop:g}")
        applied_notes.append(f"能效基准 COP {bcop:g}")

    # Pump frequency custom request support
    if any(k in prompt for k in ("水泵", "循环泵", "二次泵")) and "电价" not in prompt and "防冻" not in prompt:
        warn_hz = float(merged_params.get("pumpHighFreqWarnHz", 48.0))
        file_path = "overrides/HydronicPumpFreqCard.js"
        title = f"循环水泵变频与功耗监控"
        manifest = {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["circulation_pumps"]}
        code = f"""// 场景共创微件：绑定语义角色 circulation_pumps，自动套用场景 Skills 频率判据 ({warn_hz:g}Hz)
export function render(ctx) {{
  const pumps = ctx.roleList("circulation_pumps");
  if (!pumps.length) return `<div style="font-size:11px;color:#94a3b8;">当前分区未挂载循环水泵角色</div>`;
  const totalKw = ctx.roleSum("circulation_pumps", "pv_power_kw") || ctx.roleSum("circulation_pumps", "power_kw");
  const avgHz = ctx.roleAvg("circulation_pumps", "pump_freq") || ctx.roleAvg("circulation_pumps", "frequency_hz");
  const warn = avgHz > {warn_hz};
  return `
    <div style="display:flex;flex-direction:column;gap:6px;">
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">水泵群总功率 (${{pumps.length}}台)</div>
          <div style="font-size:16px;font-weight:700;color:#38bdf8;">${{ctx.formatNum(totalKw, 1)}} kW</div>
        </div>
        <div style="background:rgba(15,23,42,0.58);border-radius:6px;padding:6px 8px;">
          <div style="font-size:10px;color:#94a3b8;">平均运行频率 (阈值 {warn_hz:g}Hz)</div>
          <div style="font-size:16px;font-weight:700;color:${{warn ? "#fbbf24" : "#4ade80"}};">${{ctx.formatNum(avgHz, 1)}} Hz</div>
        </div>
      </div>
      <div style="font-size:10px;color:#cbd5e1;">${{warn ? "⚠ 接近工频满载区间，建议核查二次网压差设定" : "✓ 处于高效变频输配经济区"}}</div>
    </div>
  `;
}}
"""
        summary = f"生成循环水泵变频与功耗监控微件（套用频率阈值 {warn_hz:g}Hz）"
        if "pumpHighFreqWarnHz" in merged_params:
            applied_notes.append(f"水泵高频预警 {warn_hz:g}Hz")

    if applied_notes:
        summary = f"{summary}（已自动套用场景 Skills 判据：{'、'.join(applied_notes)}）"

    return file_path, title, code, summary, chosen_slot, manifest


def _collect_live_scene_telemetry_digest(dashboard_id: str, tenant_id: str) -> str:
    """Build a compact real-time telemetry & active alarm digest for LLM scene Q&A."""
    with get_conn() as conn:
        row = conn.execute("SELECT configuration FROM dashboard WHERE id = ? AND tenant_id = ?", (dashboard_id, tenant_id)).fetchone()
        if not row:
            return "暂无实时测点快照"
        cfg = json.loads(row["configuration"] or "{}")
        role_bindings = (cfg.get("dataSources") or {}).get("roleBindings") or {}
        dev_ids: List[str] = []
        for ids in role_bindings.values():
            if isinstance(ids, list):
                for did in ids:
                    if did not in dev_ids:
                        dev_ids.append(did)
        lines: List[str] = []
        wanted_keys = (
            "running", "sys_run_state", "power_total", "active_power_kw", "cop",
            "water_out_temp", "water_in_temp", "water_delta_t_c", "water_pressure_drop_kpa",
            "discharge_temp_c", "antifreeze_margin_c", "pump_freq", "ambient_temp", "alarm_code",
        )
        for did in dev_ids[:8]:
            d_row = conn.execute("SELECT name FROM device WHERE id = ?", (did,)).fetchone()
            dname = d_row["name"] if d_row else did
            kv_rows = conn.execute(
                f"SELECT * FROM ts_kv_latest WHERE entity_id = ? AND key IN ({','.join('?' for _ in wanted_keys)})",
                [did, *wanted_keys],
            ).fetchall()
            if kv_rows:
                kvs = ", ".join(f"{r['key']}={extract_typed_value(r)}" for r in kv_rows)
                lines.append(f"- {dname} ({did}): {kvs}")
        alarms = conn.execute(
            "SELECT type, severity, status, details FROM alarm WHERE tenant_id = ? AND status LIKE 'ACTIVE%' ORDER BY start_ts DESC LIMIT 4",
            (tenant_id,),
        ).fetchall()
        if alarms:
            lines.append("当前活跃告警:")
            for a in alarms:
                try:
                    msg = json.loads(a["details"] or "{}").get("message") or a["type"]
                except Exception:
                    msg = a["type"]
                lines.append(f"- [{a['severity']}/{a['type']}] {msg}")
    return "\n".join(lines) if lines else "当前未采集到设备实时测点"


async def _call_skill_enriched_qa_llm(
    prompt: str,
    effective_skill_md: str,
    telemetry_digest: str,
    llm_cfg: Dict[str, Any],
) -> Tuple[str, Dict[str, Any]]:
    sys_prompt = (
        "你是「智慧医院风冷热泵冷热站数字孪生平台」的场景共创专家智能体。\n"
        "请结合当前场景挂载的母本 Skills、实例专属知识库规程以及下方实时遥测与告警快照，"
        "用专业、凝练、条理清晰的中文直接回答用户问题（控制在 120~280 字以内，给出具体数值判据与可执行建议，不要输出多余寒暄）。\n\n"
        f"### 当前场景实时遥测与告警快照\n{telemetry_digest}\n\n"
        f"### 当前场景生效 Skills 与实例知识库上下文\n{effective_skill_md[:5500]}"
    )
    return await post_openai_chat_completion(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": prompt},
        ],
        api_key=llm_cfg["api_key"],
        base_url=llm_cfg["base_url"],
        model=llm_cfg["model"],
        provider=llm_cfg["provider"],
        temperature=0.25,
        max_tokens=1536,
    )


async def _call_skill_enriched_llm(
    prompt: str,
    effective_skill_md: str,
    api_key: str,
    base_url: str,
    model: str,
    provider: str = "deepseek",
) -> Tuple[str, str, str, str, str, Dict[str, Any], Dict[str, Any]]:
    sys_prompt = (
        WEBCODING_SYSTEM_PROMPT
        + "\n\n### 4. 当前场景已挂载的母本、演进 Skills 与实例知识库上下文（开发时必须严格遵循其中的领域判据与阈值）\n"
        + effective_skill_md[:6000]
    )
    raw, meta = await post_openai_chat_completion(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": f"用户对话开发需求：{prompt}\n请只输出符合上述契约的纯 JSON 对象。"},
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
    raw_fp = str(parsed.get("file_path") or "overrides/CustomSceneSkillWidget.js").strip()
    if not raw_fp.startswith("overrides/"):
        raw_fp = "overrides/" + raw_fp.split("/")[-1]
    if not raw_fp.endswith(".js"):
        raw_fp += ".js"
    return (
        raw_fp,
        str(parsed.get("title") or "场景共创业务微件"),
        str(parsed.get("source_code") or ""),
        str(parsed.get("summary") or "基于场景 Skills 上下文生成的零硬编码微件"),
        str(parsed.get("slot") or "right"),
        dict(parsed.get("manifest") or {"bundleAlias": "heat_pump_diagnostics", "requiredRoles": ["heat_pump_units"]}),
        meta,
    )


def _append_learned_skill_to_instance(
    dashboard_id: str,
    tenant_id: str,
    skill_entry: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Persist a newly distilled reusable skill onto the instance's `ngxTopologyMeta.learnedSkills`."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT configuration, readonly FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not row or bool(row["readonly"]):
            return []
        cfg = json.loads(row["configuration"] or "{}")
        extra = cfg.setdefault("ngxTopologyMeta", {})
        learned: List[Dict[str, Any]] = list(extra.get("learnedSkills") or [])

        # Update in place if same title or same target file_path, otherwise append
        replaced = False
        for idx, existing in enumerate(learned):
            if (
                existing.get("title") == skill_entry.get("title")
                or (skill_entry.get("artifactRef") and existing.get("artifactRef") == skill_entry.get("artifactRef"))
            ):
                merged_rp = {**(existing.get("ruleParams") or {}), **(skill_entry.get("ruleParams") or {})}
                learned[idx] = {**existing, **skill_entry, "ruleParams": merged_rp}
                replaced = True
                break
        if not replaced:
            learned.append(skill_entry)

        extra["learnedSkills"] = learned
        conn.execute(
            "UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?",
            (json.dumps(cfg, ensure_ascii=False), now_ms(), dashboard_id),
        )
    return learned


async def run_scene_skill_chat_turn(
    dashboard_id: str,
    tenant_id: str,
    actor: str,
    message: str,
    auto_apply: bool = True,
    llm_provider: Optional[str] = None,
    llm_api_key: Optional[str] = None,
    llm_base_url: Optional[str] = None,
    llm_model: Optional[str] = None,
    instance_knowledge_files: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Unified Conversational Co-Creation Turn:
    1. Initializes context from the instance's source template `SKILL.md` + `inheritedSkills` + `learnedSkills` + stateless `instance_knowledge_files`.
    2. Understands user message in a single Chat box (domain rule teaching, context Q&A, layout change, or custom widget build).
    3. Applies valid changes cleanly (recording revision snapshots for 1-click undo) AND automatically distills
       reusable, desensitized `learnedSkills` onto the scene so they evolve continuously and inherit downward
       when saved as a new template!
    """
    prompt = (message or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="请输入对话内容")

    ctx_before = get_scene_skill_chat_context(
        dashboard_id, tenant_id, instance_knowledge_files=instance_knowledge_files
    )
    llm_cfg = resolve_tenant_llm_config(
        tenant_id=tenant_id,
        llm_provider=llm_provider,
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
    )
    ts_user = now_ms()
    user_msg_id = f"cmsg-{uuid.uuid4().hex[:10]}"

    with get_conn() as conn:
        dash_row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not dash_row:
            raise HTTPException(status_code=404, detail=f"未找到场景 '{dashboard_id}'")
        conn.execute(
            """
            INSERT INTO scene_chat_message (id, dashboard_id, tenant_id, role, content, action_json, skill_delta_json, created_time)
            VALUES (?, ?, ?, 'user', ?, '{}', '{}', ?)
            """,
            (user_msg_id, dashboard_id, tenant_id, prompt, ts_user),
        )

    is_readonly = bool(dash_row["readonly"])
    intent = _classify_chat_intent(prompt)
    # Also extract any inline threshold taught even inside a build prompt!
    inline_params = _extract_rule_params(prompt)
    merged_params = {**ctx_before["mergedRuleParams"], **inline_params}
    all_skills = list(ctx_before["inheritedSkills"]) + list(ctx_before["learnedSkills"])

    reply_text = ""
    action_payload: Dict[str, Any] = {"intent": intent, "applied": False}
    skill_delta: Dict[str, Any] = {}

    if is_readonly and intent != "explain_context":
        reply_text = (
            f"当前打开的是只读标准母本「**{dash_row['title']}**」，受母本不可变护栏保护不能直接修改。\n"
            f"请先点击顶栏 **🧬 克隆为实例** 派生一个具体场站场景，即可在对话框中自由开发业务并演进 Skills。"
        )
        action_payload = {"intent": intent, "applied": False, "readonlyBlocked": True}

    elif intent == "explain_context":
        if llm_cfg["configured"]:
            try:
                tele_digest = _collect_live_scene_telemetry_digest(dashboard_id, tenant_id)
                qa_reply, qa_meta = await _call_skill_enriched_qa_llm(
                    prompt, ctx_before["effectiveSkillMarkdown"], tele_digest, llm_cfg
                )
                if qa_reply:
                    reply_text = qa_reply
                    action_payload = {
                        "intent": "explain_context",
                        "applied": False,
                        "engine": f"{llm_cfg['provider']}/{qa_meta.get('model') or llm_cfg['model']}",
                        "latencyMs": qa_meta.get("latencyMs"),
                    }
            except Exception:
                reply_text = ""
        if not reply_text:
            src = ctx_before["sourceTemplate"]
            inh_cnt = len(ctx_before["inheritedSkills"])
            lrn_cnt = len(ctx_before["learnedSkills"])
            role_str = "、".join(f"`{k}`({v}台)" for k, v in ctx_before["roleSummary"].items() if v > 0) or "暂无已绑定设备"
            param_str = (
                "、".join(f"`{k}={v}`" for k, v in merged_params.items())
                if merged_params
                else "使用母本默认标准工况包络（ΔT 2.8~8.0°C、防冻裕度 ≥5K、压降 40~85kPa）"
            )
            reply_text = (
                f"当前场景基于母本「**{src['title']}** (`v{src['version']}`)」初始化上下文：\n"
                f"- **已挂载语义角色**：{role_str}\n"
                f"- **母本传承演进技能**：{inh_cnt} 项 · **本场景新增习得技能**：{lrn_cnt} 项\n"
                f"- **当前生效领域判据**：{param_str}\n\n"
                f"你可以直接告诉我需要新增的指标卡片或现场经验，我会自动结合上述上下文生成并持续更新本场景的 Skills。"
            )
            action_payload = {"intent": "explain_context", "applied": False, "engine": "builtin-offline"}

    elif intent == "teach_skill":
        clean_rule = desensitize_skill_text(prompt)
        roles = _infer_roles_from_text(prompt)
        short_title = re.sub(r"^(?:请)?(?:帮我)?(?:记住|约定|记录|沉淀)(?:一下|一条)?[:：，,\s]*", "", clean_rule)[:22].strip() or "现场运维判据约定"
        new_skill = {
            "id": f"sk-{uuid.uuid4().hex[:8]}",
            "category": "现场运维与诊断判据",
            "title": short_title,
            "rule": clean_rule,
            "roles": roles,
            "ruleParams": inline_params,
            "sourceTurnId": user_msg_id,
            "createdAt": now_ms(),
        }
        updated_learned = _append_learned_skill_to_instance(dashboard_id, tenant_id, new_skill)
        skill_delta = {"added": new_skill, "learnedCount": len(updated_learned)}
        param_ack = (
            f"（已提取结构化阈值参数：{', '.join(f'`{k}={v}`' for k, v in inline_params.items())}，后续生成相关诊断卡片将自动套用）"
            if inline_params
            else ""
        )
        reply_text = (
            f"已将这条业务经验脱敏提炼并写入当前场景的 **Skills 知识库**{param_ack}：\n"
            f"- **技能条目**：{new_skill['title']}\n"
            f"- **关联语义角色**：`{', '.join(roles)}`\n\n"
            f"接下来在当前场景继续对话开发时我会自动遵循该规则；当你把本场景**保存为新模板**时，该技能也会一并写入母本 `SKILL.md` 向下继承。"
        )
        action_payload = {"intent": "teach_skill", "applied": True, "reloadDashboard": False}

    elif intent == "declarative_build":
        pre_rev = int(dash_row["revision"] or 1)
        prop = generate_ai_proposal(dashboard_id, prompt)
        if prop.valid and auto_apply:
            patch_res = apply_patch(
                dashboard_id=dashboard_id,
                patch_ops=prop.patch,
                summary=prop.summary,
                actor=actor,
                confirmed=True,
            )
            new_skill = {
                "id": f"sk-{uuid.uuid4().hex[:8]}",
                "category": "大屏布局与声明式编排",
                "title": desensitize_skill_text(prop.summary)[:26],
                "rule": f"{desensitize_skill_text(prop.summary)}（{desensitize_skill_text(prop.rationale)}）",
                "roles": _infer_roles_from_text(prompt),
                "ruleParams": inline_params,
                "sourceTurnId": user_msg_id,
                "createdAt": now_ms(),
            }
            updated_learned = _append_learned_skill_to_instance(dashboard_id, tenant_id, new_skill)
            skill_delta = {"added": new_skill, "learnedCount": len(updated_learned)}
            action_payload = {
                "intent": "declarative_build",
                "track": "l1_patch",
                "applied": True,
                "reloadDashboard": True,
                "summary": prop.summary,
                "newRevision": patch_res.revision,
                "rollbackRevision": pre_rev,
            }
            reply_text = (
                f"已完成大屏编排并实时生效：**{prop.summary}**（修订版本 `r{patch_res.revision}`）。\n"
                f"同时已将该编排模式沉淀至当前场景 Skills，支持随时点击下方按钮一键撤回。"
            )
        else:
            err_msg = "；".join(prop.validation_errors) if prop.validation_errors else "未能生成有效补丁"
            reply_text = f"该布局调整未通过架构护栏校验：{err_msg}"
            action_payload = {"intent": "declarative_build", "applied": False, "errors": prop.validation_errors}

    else:
        # `sandbox_widget`: Skill-initialized zero-hardcoding micro-widget build
        used_engine = "builtin-l2-sandbox"
        latency_ms: Optional[int] = None
        if llm_cfg["configured"]:
            try:
                file_path, title, source_code, summary, chosen_slot, manifest, llm_meta = await _call_skill_enriched_llm(
                    prompt,
                    ctx_before["effectiveSkillMarkdown"],
                    llm_cfg["api_key"],
                    llm_cfg["base_url"],
                    llm_cfg["model"],
                    provider=llm_cfg["provider"],
                )
                ok_llm, _ = validate_override_code(source_code)
                if ok_llm:
                    used_engine = f"{llm_cfg['provider']}/{llm_meta.get('model') or llm_cfg['model']}"
                    latency_ms = llm_meta.get("latencyMs")
                else:
                    file_path, title, source_code, summary, chosen_slot, manifest = _synthesize_skill_aware_widget(
                        prompt, merged_params, all_skills
                    )
            except Exception:
                file_path, title, source_code, summary, chosen_slot, manifest = _synthesize_skill_aware_widget(
                    prompt, merged_params, all_skills
                )
        else:
            file_path, title, source_code, summary, chosen_slot, manifest = _synthesize_skill_aware_widget(
                prompt, merged_params, all_skills
            )

        chosen_slot = "left" if any(k in prompt for k in ("左侧", "左边", "放左")) else ("right" if any(k in prompt for k in ("右侧", "右边", "放右")) else chosen_slot)
        ok, errors = validate_override_code(source_code)
        if ok and auto_apply:
            with get_conn() as conn:
                prev_ov = conn.execute(
                    "SELECT revision FROM dashboard_code_override WHERE dashboard_id = ? AND file_path = ?",
                    (dashboard_id, file_path),
                ).fetchone()
            prev_ov_rev = int(prev_ov["revision"]) if prev_ov else 0

            applied = apply_code_override(
                dashboard_id=dashboard_id,
                tenant_id=tenant_id,
                slot=chosen_slot,
                file_path=file_path,
                title=title,
                source_code=source_code,
                summary=summary,
                actor=actor,
                manifest=manifest,
            )
            req_roles = list(manifest.get("requiredRoles") or _infer_roles_from_text(prompt))
            new_skill = {
                "id": f"sk-{uuid.uuid4().hex[:8]}",
                "category": "业务机理与诊断微件",
                "title": f"「{title}」语义诊断配方",
                "rule": f"{desensitize_skill_text(summary)}（挂载槽位 `{chosen_slot}`，模块 `{file_path}`）",
                "roles": req_roles,
                "ruleParams": inline_params,
                "artifactRef": file_path,
                "sourceTurnId": user_msg_id,
                "createdAt": now_ms(),
            }
            updated_learned = _append_learned_skill_to_instance(dashboard_id, tenant_id, new_skill)
            skill_delta = {"added": new_skill, "learnedCount": len(updated_learned)}
            action_payload = {
                "intent": "sandbox_widget",
                "track": "l2_widget",
                "applied": True,
                "reloadDashboard": True,
                "slot": chosen_slot,
                "file_path": file_path,
                "title": title,
                "summary": summary,
                "codeRevision": applied["revision"],
                "prevCodeRevision": prev_ov_rev,
                "engine": used_engine,
                "latencyMs": latency_ms,
            }
            reply_text = (
                f"已结合母本与场景 Skills 为你构建并挂载 **「{title}」**（位于{'左侧' if chosen_slot == 'left' else '右侧'}栏，`{file_path}`）。\n"
                f"- **实现说明**：{summary}\n"
                f"- **技能演进**：已自动将该业务微件配方与判据沉淀至当前场景 Skills，保存为新母本时将自动向下继承。"
            )
        else:
            err_msg = "；".join(errors) if errors else "代码校验未通过"
            reply_text = f"组件构建被沙箱安全护栏拦截：{err_msg}"
            action_payload = {"intent": "sandbox_widget", "applied": False, "errors": errors}

    ts_asst = now_ms()
    asst_msg_id = f"cmsg-{uuid.uuid4().hex[:10]}"
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO scene_chat_message (id, dashboard_id, tenant_id, role, content, action_json, skill_delta_json, created_time)
            VALUES (?, ?, ?, 'assistant', ?, ?, ?, ?)
            """,
            (
                asst_msg_id,
                dashboard_id,
                tenant_id,
                reply_text,
                json.dumps(action_payload, ensure_ascii=False),
                json.dumps(skill_delta, ensure_ascii=False),
                ts_asst,
            ),
        )

    updated_ctx = get_scene_skill_chat_context(
        dashboard_id, tenant_id, instance_knowledge_files=instance_knowledge_files
    )
    return {
        "ok": True,
        "dashboardId": dashboard_id,
        "userMessageId": user_msg_id,
        "assistantMessage": {
            "id": asst_msg_id,
            "role": "assistant",
            "content": reply_text,
            "action": action_payload,
            "skillDelta": skill_delta,
            "createdTime": ts_asst,
        },
        "context": updated_ctx,
    }


def remove_learned_scene_skill(dashboard_id: str, tenant_id: str, skill_id: str) -> Dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT configuration, readonly FROM dashboard WHERE id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"未找到场景 '{dashboard_id}'")
        if bool(row["readonly"]):
            raise HTTPException(status_code=403, detail="只读母本不支持直接移除实例习得技能")
        cfg = json.loads(row["configuration"] or "{}")
        extra = cfg.setdefault("ngxTopologyMeta", {})
        before = list(extra.get("learnedSkills") or [])
        after = [s for s in before if str(s.get("id")) != str(skill_id)]
        extra["learnedSkills"] = after
        conn.execute(
            "UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?",
            (json.dumps(cfg, ensure_ascii=False), now_ms(), dashboard_id),
        )
    return get_scene_skill_chat_context(dashboard_id, tenant_id)


def clear_scene_chat_history(dashboard_id: str, tenant_id: str) -> Dict[str, Any]:
    ensure_scene_chat_table()
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM scene_chat_message WHERE dashboard_id = ? AND tenant_id = ?",
            (dashboard_id, tenant_id),
        )
    return get_scene_skill_chat_context(dashboard_id, tenant_id)
