from __future__ import annotations

import copy
import datetime as dt
import hashlib
import io
import json
import re
import sqlite3
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.db import get_conn, get_db_path, now_ms
from app.models.dashboard import DashboardConfig

BUILTIN_PROTECTED_TEMPLATE_IDS = {"tpl-sx5h-campus", "tpl-chiller-unit"}
MAX_TEMPLATE_ZIP_UNCOMPRESSED_BYTES = 280 * 1024 * 1024


def bump_semver_minor_or_patch(ver_str: str, next_rev: int) -> str:
    """Increment patch version cleanly (e.g. '1.1.0' -> '1.1.1' or fallback '1.{next_rev}.0')."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(.*)$", (ver_str or "").strip())
    if not m:
        return f"1.{next_rev}.0"
    major, minor, patch, suffix = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    return f"{major}.{minor}.{patch + 1}{suffix}"


def _build_portable_contract_fallbacks(
    template_id: str,
    tpl_title: str,
    cfg: Dict[str, Any],
    style_pack: str,
    asset_policy: str,
) -> Dict[str, str]:
    """Ensure every exported template package (campus, chiller, or custom promoted) has complete 8-file contracts."""
    interfaces = cfg.get("interfaces") or []
    widgets = cfg.get("widgets") or []
    plan_items: List[Dict[str, Any]] = []
    for w in widgets:
        props = w.get("props") or {}
        role_ref = props.get("role") or ("inlet_meter" if "电" in str(w.get("title", "")) else "heat_pump_units")
        tkey = props.get("telemetryKey") or (props.get("keys")[0] if isinstance(props.get("keys"), list) and props.get("keys") else "power_total")
        plan_items.append({
            "regionId": w.get("id"),
            "regionTitle": w.get("title"),
            "regionType": w.get("type"),
            "slot": (w.get("layout") or {}).get("slot") or "left",
            "role": role_ref,
            "key": tkey,
            "valueType": "number-series" if w.get("type") == "trend" else "number",
            "allowedSources": ["device-point", "asset-attribute"],
            "preferredSource": "device-point",
            "required": False,
            "blocksCard": False,
            "showsEmptyWhenMissing": True,
        })

    clean_tpl_cfg = copy.deepcopy(cfg)
    if isinstance(clean_tpl_cfg.get("ngxTemplateMeta"), dict):
        clean_tpl_cfg["ngxTemplateMeta"] = {
            k: v for k, v in clean_tpl_cfg["ngxTemplateMeta"].items() if k != "textFiles"
        }
    sc3d_clean = copy.deepcopy(clean_tpl_cfg.get("scene3d") or {})
    if isinstance(sc3d_clean, dict):
        sc3d_clean["spatialProxies"] = []
        for sc_item in sc3d_clean.get("scenes") or []:
            if isinstance(sc_item, dict):
                sc_item["spatialProxies"] = []

    return {
        "template.json": json.dumps(
            {
                "schemaVersion": clean_tpl_cfg.get("schemaVersion", "2.0.0"),
                "meta": clean_tpl_cfg.get("meta", {}),
                "interfaces": interfaces,
                "runtime": clean_tpl_cfg.get("runtime", {}),
                "scene3d": sc3d_clean,
                "widgets": widgets,
                "objectBindings": clean_tpl_cfg.get("objectBindings", []),
                "ngxTemplateMeta": clean_tpl_cfg.get("ngxTemplateMeta", {}),
            },
            ensure_ascii=False,
            indent=2,
        ),
        "binding-plan.json": json.dumps(
            {
                "schemaVersion": "1.0.0",
                "strategy": "semantic-role-auto-bind",
                "zeroHardcodedDeviceIds": True,
                "interfaces": interfaces,
                "widgetSlotPlan": plan_items,
            },
            ensure_ascii=False,
            indent=2,
        ),
        "scene-form.json": json.dumps(
            {
                "schemaVersion": "1.0.0",
                "fields": [
                    {"name": "templateId", "source": "fixed", "value": template_id},
                    {"name": "assetPolicy", "source": "fixed", "value": asset_policy},
                    {"name": "siteId", "source": "platform", "endpoint": "/api/energy/topologies"},
                    {"name": "groupKind", "source": "enum", "options": ["area", "space", "item", "physical"], "default": "area"},
                    {"name": "stylePack", "source": "platform", "endpoint": "/api/energy/topology-style-packs", "default": style_pack},
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        "object-binding.json": json.dumps(
            {
                "schemaVersion": "3.0.0",
                "assetPolicy": asset_policy,
                "zeroSpatialPins": True,
                "matchBy": "objectName" if asset_policy == "pure-glb" else "hitVolumes",
                "description": f"{tpl_title} 三维构件/透明碰撞盒语义角色绑定契约",
                "meshBindings": cfg.get("objectBindings") or [],
            },
            ensure_ascii=False,
            indent=2,
        ),
        "gaps.json": json.dumps(
            {
                "schemaVersion": "1.0.0",
                "templateId": template_id,
                "gaps": [
                    {"kind": "site-scope", "description": "实例层需选定具体客户场站与三层资产分组节点（area/space/item）"},
                    {"kind": "object-or-hitvolume", "description": "新模型可通过 Studio 三维构件绑定器或 3DGS 透明空间碰撞盒标定器微调映射"},
                    {"kind": "site-tariff-envelope", "description": "电价峰平谷时段与换热压降包络从场站 SERVER_SCOPE 属性动态读取"},
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
    }


def export_template_package_zip(
    template_id: str,
    tenant_id: str,
    include_model: bool = False,
) -> Tuple[bytes, str, Dict[str, Any]]:
    """
    Package a scene template into a standard `.zip` archive with `manifest.json` per-file `sha256` locks.
    Aligns with `docs/template-package-spec.md`.
    """
    from app.services.template_spec_service import merged_template_text_files, resolve_catalog_scene_glb_path
    from scripts.twin_asset_cli import inspect_any_asset

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"未找到场景模板 '{template_id}'")
        ov_rows = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
            (template_id, tenant_id),
        ).fetchall()

    cfg = json.loads(row["configuration"] or "{}")
    meta = cfg.get("meta") or {}
    extra = cfg.get("ngxTemplateMeta") or {}
    revision = int(row["revision"] or 1)
    tpl_version = str(extra.get("templateVersion") or f"1.{revision}.0")
    style_pack = str(extra.get("stylePack") or ("campus-daynight-v1@1.0.0" if "campus" in template_id else "hvac-hud-v1@1.0.0"))
    asset_policy = str(extra.get("assetPolicy") or meta.get("assetPolicy") or "pure-glb")
    if asset_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
        asset_policy = "pure-glb"

    merged_texts = merged_template_text_files(template_id, row, cfg)
    merged_texts.pop("manifest.json", None)

    fallbacks = _build_portable_contract_fallbacks(template_id, row["title"], cfg, style_pack, asset_policy)
    # Always write fresh authoritative `template.json` so imported configuration matches DB state 1:1
    merged_texts["template.json"] = fallbacks["template.json"]
    for k, v in fallbacks.items():
        merged_texts.setdefault(k, v)

    # Mirror SKILL.md to `skills/SKILL.md` as specified in `template-package-spec.md` §2 while keeping root `SKILL.md`
    if "SKILL.md" in merged_texts and "skills/SKILL.md" not in merged_texts:
        merged_texts["skills/SKILL.md"] = merged_texts["SKILL.md"]
    if "README-母本.md" in merged_texts and "README.md" not in merged_texts:
        merged_texts["README.md"] = merged_texts["README-母本.md"]

    binary_entries: Dict[str, bytes] = {}
    for name, text in sorted(merged_texts.items()):
        clean_rel = name.lstrip("/").replace("\\", "/")
        if ".." in clean_rel.split("/"):
            continue
        binary_entries[clean_rel] = text.encode("utf-8")

    # Bundle any L2 sandbox overrides attached to this template
    if ov_rows:
        ov_manifest_list: List[Dict[str, Any]] = []
        for ov in ov_rows:
            raw_fp = str(ov["file_path"] or f"overrides/{ov['id']}.js").lstrip("/")
            arc_fp = raw_fp if raw_fp.startswith("overrides/") else f"overrides/{Path(raw_fp).name}"
            code_bytes = str(ov["source_code"] or "").encode("utf-8")
            binary_entries[arc_fp] = code_bytes
            try:
                m_obj = json.loads(ov["manifest_json"] or "{}")
            except Exception:
                m_obj = {}
            ov_manifest_list.append({
                "slot": ov["slot"],
                "file_path": arc_fp,
                "title": ov["title"],
                "manifest": m_obj,
            })
        binary_entries["overrides-manifest.json"] = json.dumps(ov_manifest_list, ensure_ascii=False, indent=2).encode("utf-8")

    scenes = (cfg.get("scene3d") or {}).get("scenes") or []
    lead_sc = scenes[0] if scenes else {}
    glb_fname = str(extra.get("glbFileName") or Path(str(lead_sc.get("modelUrl") or "/models/tianjiao.glb")).name or "tianjiao.glb")
    if include_model:
        fp, _ = resolve_catalog_scene_glb_path(lead_sc.get("id") or lead_sc.get("modelUrl") or glb_fname)
        if fp.is_file():
            model_bytes = fp.read_bytes()
            binary_entries[f"models/{fp.name}"] = model_bytes
            asset_manifest = inspect_any_asset(fp)
            binary_entries[f"models/{fp.stem}.asset-manifest.json"] = json.dumps(asset_manifest, ensure_ascii=False, indent=2).encode("utf-8")

    manifest_files: List[Dict[str, Any]] = []
    for arc_name in sorted(binary_entries.keys()):
        raw = binary_entries[arc_name]
        manifest_files.append({
            "name": arc_name,
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        })

    manifest_obj: Dict[str, Any] = {
        "packageFormat": "idt-twin-template-package/v3",
        "templateId": template_id,
        "templateName": row["title"],
        "templateVersion": tpl_version,
        "templateRevision": revision,
        "assetPolicy": asset_policy,
        "stylePack": style_pack,
        "glbFileName": glb_fname,
        "includeModelBinary": bool(include_model),
        "pureGlb": asset_policy == "pure-glb",
        "zeroSpatialPins": True,
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "counts": {
            "widgets": len(cfg.get("widgets") or []),
            "interfaces": len(cfg.get("interfaces") or []),
            "gaps": 3,
            "l2Overrides": len(ov_rows),
            "files": len(manifest_files),
        },
        "files": manifest_files,
    }
    manifest_bytes = json.dumps(manifest_obj, ensure_ascii=False, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        for arc_name in sorted(binary_entries.keys()):
            zf.writestr(arc_name, binary_entries[arc_name])

    safe_ver = re.sub(r"[^0-9A-Za-z._-]+", "_", tpl_version)
    dl_filename = f"{template_id}-v{safe_ver}.zip"
    return buf.getvalue(), dl_filename, manifest_obj


def _extract_verified_zip_entries(zip_bytes: bytes) -> Tuple[Dict[str, Any], Dict[str, bytes]]:
    if not zip_bytes or len(zip_bytes) < 22:
        raise HTTPException(status_code=400, detail="上传的文件不是有效的 ZIP 模板包")
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail=f"无效或损坏的 ZIP 压缩包: {exc}") from exc

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if not infos:
            raise HTTPException(status_code=400, detail="ZIP 模板包为空")
        total_uncompressed = sum(max(0, i.file_size) for i in infos)
        if total_uncompressed > MAX_TEMPLATE_ZIP_UNCOMPRESSED_BYTES:
            raise HTTPException(status_code=413, detail="ZIP 解压总大小超出安全上限 (280 MB)")

        raw_map: Dict[str, bytes] = {}
        for info in infos:
            norm = info.filename.replace("\\", "/").lstrip("/")
            if not norm or ".." in norm.split("/") or norm.startswith("__MACOSX/"):
                continue
            raw_map[norm] = zf.read(info.filename)

    # Support either root `manifest.json` or single-directory `<pkg>/manifest.json`
    prefix = ""
    if "manifest.json" not in raw_map:
        manifest_candidates = [k for k in raw_map if k.endswith("/manifest.json") and k.count("/") == 1]
        if len(manifest_candidates) == 1:
            prefix = manifest_candidates[0][: -len("manifest.json")]
        else:
            raise HTTPException(status_code=400, detail="模板包缺少根级 manifest.json 元数据清单")

    entries: Dict[str, bytes] = {}
    for k, v in raw_map.items():
        if prefix:
            if k.startswith(prefix):
                entries[k[len(prefix) :]] = v
        else:
            entries[k] = v

    try:
        manifest = json.loads(entries["manifest.json"].decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"manifest.json JSON 解析失败: {exc}") from exc

    files_spec = manifest.get("files")
    if not isinstance(files_spec, list) or not files_spec:
        raise HTTPException(status_code=400, detail="manifest.json 缺少有效的 files 哈希校验列表")

    for f_item in files_spec:
        if not isinstance(f_item, dict) or not f_item.get("name"):
            raise HTTPException(status_code=400, detail="manifest.json files 条目格式非法")
        fname = str(f_item["name"]).replace("\\", "/").lstrip("/")
        expected_sha = str(f_item.get("sha256") or "").strip().lower()
        expected_bytes = f_item.get("bytes")
        if fname not in entries:
            raise HTTPException(status_code=400, detail=f"模板包完整性校验失败：缺失声明文件 '{fname}'")
        actual_raw = entries[fname]
        if isinstance(expected_bytes, int) and len(actual_raw) != expected_bytes:
            raise HTTPException(
                status_code=400,
                detail=f"模板包字节长度校验失败：'{fname}' 期望 {expected_bytes}B，实际 {len(actual_raw)}B",
            )
        actual_sha = hashlib.sha256(actual_raw).hexdigest().lower()
        if not expected_sha or actual_sha != expected_sha:
            raise HTTPException(
                status_code=400,
                detail=f"模板包 sha256 哈希锁校验失败：文件 '{fname}' 已被篡改或损坏",
            )

    if "template.json" not in entries:
        raise HTTPException(status_code=400, detail="模板包缺少核心契约文件 template.json")

    return manifest, entries


def import_template_package_zip(
    zip_bytes: bytes,
    tenant_id: str,
    actor: str,
    mode: str = "create",
    target_template_id: Optional[str] = None,
    title_override: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Verify every file in a `.zip` template package against `manifest.json` sha256 hashes,
    enforce `assetPolicy` (`pure-glb` vs `hybrid-3dgs-glb`) & `spatialProxies == []`,
    register any bundled 3D model, and persist as a `readonly=1` scene template.
    """
    from app.services.topology_service import register_custom_scene_model
    from scripts.twin_asset_cli import inspect_any_asset

    manifest, entries = _extract_verified_zip_entries(zip_bytes)
    try:
        tpl_json = json.loads(entries["template.json"].decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"template.json 解析失败: {exc}") from exc

    asset_policy = str(
        manifest.get("assetPolicy")
        or (tpl_json.get("ngxTemplateMeta") or {}).get("assetPolicy")
        or (tpl_json.get("meta") or {}).get("assetPolicy")
        or "pure-glb"
    ).strip()
    if asset_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
        raise HTTPException(status_code=400, detail=f"不支持的模板资产策略 assetPolicy='{asset_policy}'")

    # Validate bundled binary models (`models/*.glb` or `models/*.splat`) if included
    registered_model_entry: Optional[Dict[str, Any]] = None
    for arc_name, raw in entries.items():
        lower = arc_name.lower()
        if lower.endswith((".ply", ".sog", ".ksplat")):
            raise HTTPException(status_code=400, detail=f"架构红线拦截：模板包内禁止包含原始点云 '{arc_name}'")
        if lower.endswith(".splat") and asset_policy == "pure-glb":
            raise HTTPException(status_code=400, detail=f"架构红线拦截：pure-glb 模板包禁止包含 .splat 资产 ('{arc_name}')")
        if arc_name.startswith("models/") and lower.endswith((".glb", ".splat")):
            ext = ".splat" if lower.endswith(".splat") else ".glb"
            if ext == ".glb" and (len(raw) < 20 or raw[:4] != b"glTF"):
                raise HTTPException(status_code=400, detail=f"模板包内模型 '{arc_name}' 缺少有效 glTF 二进制文件头")
            if ext == ".splat" and (len(raw) < 32 or (len(raw) % 32) != 0):
                raise HTTPException(status_code=400, detail=f"模板包内 3DGS 资产 '{arc_name}' 非标准 32 字节对齐格式")
            sha_full = hashlib.sha256(raw).hexdigest()
            sha = sha_full[:10]
            obj_dir = get_db_path().parent / "object_store"
            obj_dir.mkdir(parents=True, exist_ok=True)
            disk_name = f"custom-{sha}{ext}"
            disk_path = obj_dir / disk_name
            disk_path.write_bytes(raw)
            manifest_name = f"custom-{sha}.asset-manifest.json"
            m_data = inspect_any_asset(disk_path, obj_dir / manifest_name)
            fname_clean = Path(arc_name).name
            mtype = "splat" if ext == ".splat" else "glb"
            url = f"/api/energy/custom-models/{sha}/{fname_clean}"
            registered_model_entry = {
                "id": f"scene-custom-{sha}",
                "name": f"{Path(fname_clean).stem} (模板导入 {mtype.upper()})",
                "fileName": fname_clean,
                "diskFile": disk_name,
                "manifestFile": manifest_name,
                "size": len(raw),
                "sha256": sha_full,
                "builtin": False,
                "modelType": mtype,
                "assetPolicy": asset_policy,
                "splatUrl": url if mtype == "splat" else "",
                "modelUrl": url,
                "camera": m_data.get("recommendedCamera") or {"position": [0.0, 18.0, 36.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
                "uploadedTime": now_ms(),
            }
            register_custom_scene_model(registered_model_entry)

    # Enforce Zero Floating Pins & assetPolicy on scene3d
    scene3d = copy.deepcopy(tpl_json.get("scene3d") or {"activeSceneId": "scene-chiller-unit", "lruMaxScenes": 2, "scenes": []})
    for sc in scene3d.get("scenes") or []:
        if sc.get("spatialProxies"):
            raise HTTPException(status_code=400, detail="架构红线拦截：导入模板禁止包含 spatialProxies 悬浮气泡扎点")
        sc["spatialProxies"] = []
        sc["assetId"] = "template-asset-root"
        sc["overlays"] = []
        for hv in sc.get("hitVolumes") or []:
            if isinstance(hv, dict):
                hv["targetDashboardId"] = None
        if asset_policy == "pure-glb":
            if sc.get("modelType") == "splat" or str(sc.get("modelUrl") or "").lower().endswith(".splat"):
                raise HTTPException(status_code=400, detail="pure-glb 模板场景禁止引用 .splat 资产")
            sc["modelType"] = "glb"
            sc["splatUrl"] = ""
        if registered_model_entry:
            sc["id"] = registered_model_entry["id"]
            sc["modelType"] = registered_model_entry["modelType"]
            sc["modelUrl"] = registered_model_entry["modelUrl"]
            sc["splatUrl"] = registered_model_entry["splatUrl"]
            scene3d["activeSceneId"] = registered_model_entry["id"]

    # Sanitize widgets to ensure zero hardcoded device IDs
    widgets = copy.deepcopy(tpl_json.get("widgets") or [])
    for w in widgets:
        w["dataSourceIds"] = []
        if isinstance(w.get("props"), dict):
            w["props"].pop("entityId", None)

    text_files: Dict[str, str] = {}
    for arc_name, raw in entries.items():
        if arc_name == "manifest.json" or arc_name.startswith(("models/", "overrides/")) or arc_name == "overrides-manifest.json":
            continue
        if Path(arc_name).suffix.lower() in {".md", ".json", ".txt", ".svg"}:
            try:
                text_files[arc_name] = raw.decode("utf-8")
            except UnicodeDecodeError:
                continue

    orig_tpl_id = str(manifest.get("templateId") or (tpl_json.get("meta") or {}).get("id") or "").strip()
    eff_mode = mode if mode in {"create", "upsert"} else "create"
    ts = now_ms()

    with get_conn() as conn:
        existing_row = None
        cand_id = (target_template_id or orig_tpl_id).strip()
        if eff_mode == "upsert" and cand_id:
            if cand_id in BUILTIN_PROTECTED_TEMPLATE_IDS and not target_template_id:
                # Never silently overwrite baseline templates unless targetTemplateId was explicitly specified
                existing_row = None
            else:
                existing_row = conn.execute(
                    "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
                    (cand_id, tenant_id),
                ).fetchone()

        if existing_row:
            final_tpl_id = existing_row["id"]
            next_rev = int(existing_row["revision"] or 1) + 1
            old_cfg = json.loads(existing_row["configuration"] or "{}")
            old_ver = str((old_cfg.get("ngxTemplateMeta") or {}).get("templateVersion") or f"1.{existing_row['revision']}.0")
            incoming_ver = str(manifest.get("templateVersion") or "")
            final_ver = incoming_ver if (incoming_ver and incoming_ver != old_ver) else bump_semver_minor_or_patch(old_ver, next_rev)
        else:
            if cand_id and cand_id not in BUILTIN_PROTECTED_TEMPLATE_IDS:
                clash = conn.execute("SELECT 1 FROM dashboard WHERE id = ?", (cand_id,)).fetchone()
                final_tpl_id = f"dash-tpl-{uuid.uuid4().hex[:8]}" if clash else cand_id
            else:
                final_tpl_id = f"dash-tpl-{uuid.uuid4().hex[:8]}"
            next_rev = 1
            final_ver = str(manifest.get("templateVersion") or "1.0.0")

        final_title = (
            (title_override or "").strip()
            or str(manifest.get("templateName") or (tpl_json.get("meta") or {}).get("name") or "导入三维场景模板").strip()
        )
        style_pack = str(manifest.get("stylePack") or (tpl_json.get("ngxTemplateMeta") or {}).get("stylePack") or "hvac-hud-v1@1.0.0")
        glb_fname = (
            registered_model_entry["fileName"]
            if registered_model_entry
            else str(manifest.get("glbFileName") or (tpl_json.get("ngxTemplateMeta") or {}).get("glbFileName") or "tianjiao.glb")
        )

        evolved_from_pkg = list((tpl_json.get("ngxTemplateMeta") or {}).get("evolvedSkills") or [])
        if not evolved_from_pkg and "SCENE-EVOLVED-SKILLS.json" in text_files:
            try:
                parsed_sk = json.loads(text_files["SCENE-EVOLVED-SKILLS.json"])
                if isinstance(parsed_sk, list):
                    evolved_from_pkg = parsed_sk
            except Exception:
                pass
        ngx_tpl_meta = {
            "templateVersion": final_ver,
            "assetPolicy": asset_policy,
            "stylePack": style_pack,
            "packId": style_pack.split("@")[0],
            "packVersion": style_pack.split("@")[1] if "@" in style_pack else "1.0.0",
            "glbObjectKey": f"scene-template/{tenant_id}/{final_tpl_id}/{glb_fname}",
            "glbFileName": glb_fname,
            "hasModel": True,
            "evolvedSkills": evolved_from_pkg,
            "textFiles": text_files,
        }
        new_cfg: Dict[str, Any] = {
            "schemaVersion": "2.0.0",
            "meta": {
                "id": final_tpl_id,
                "name": final_title,
                "kind": "template",
                "assetPolicy": asset_policy,
                "readonly": True,
                "revision": next_rev,
                "sourceTemplateId": orig_tpl_id or None,
                "description": str((tpl_json.get("meta") or {}).get("description") or f"由标准模板包 {orig_tpl_id or final_tpl_id} (v{final_ver}) 校验导入"),
                "tags": list((tpl_json.get("meta") or {}).get("tags") or ["imported-package"]),
            },
            "scope": {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"},
            "interfaces": copy.deepcopy(tpl_json.get("interfaces") or []),
            "runtime": {
                "layout": (tpl_json.get("runtime") or {}).get("layout") or {"mode": "grid", "cols": 24, "rowHeight": 30, "width": 1920, "height": 1080},
                "dataMode": "real",
                "activeSceneId": scene3d.get("activeSceneId") or "scene-chiller-unit",
            },
            "dataSources": {
                "realBindings": [],
                "roleBindings": {},
                "demoSnapshotRef": "snap-hospital-baseline",
                "historyWindowMs": 3600000,
                "timeOffsetMs": 0,
            },
            "scene3d": scene3d,
            "widgets": widgets,
            "ngxTemplateMeta": ngx_tpl_meta,
        }
        if tpl_json.get("objectBindings") is not None:
            new_cfg["objectBindings"] = copy.deepcopy(tpl_json.get("objectBindings") or [])

        try:
            validated_cfg = DashboardConfig.model_validate(new_cfg).model_dump()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"模板声明式配置 Schema 校验未通过: {exc}") from exc
        # Keep `ngxTemplateMeta` and `objectBindings` alongside validated DashboardConfig fields
        validated_cfg["ngxTemplateMeta"] = ngx_tpl_meta
        if "objectBindings" in new_cfg:
            validated_cfg["objectBindings"] = new_cfg["objectBindings"]

        if existing_row:
            conn.execute(
                "UPDATE dashboard SET title = ?, revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
                (final_title, next_rev, json.dumps(validated_cfg, ensure_ascii=False), ts, final_tpl_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
                VALUES (?, ?, NULL, ?, 'template', 1, ?, ?, ?, ?)
                """,
                (final_tpl_id, tenant_id, final_title, orig_tpl_id or None, next_rev, json.dumps(validated_cfg, ensure_ascii=False), ts),
            )

        imported_l2_count = 0
        if "overrides-manifest.json" in entries:
            try:
                ov_list = json.loads(entries["overrides-manifest.json"].decode("utf-8"))
            except Exception:
                ov_list = []
            if isinstance(ov_list, list):
                for ov_item in ov_list:
                    fp_rel = str(ov_item.get("file_path") or "").lstrip("/")
                    if fp_rel in entries:
                        src_code = entries[fp_rel].decode("utf-8", errors="replace")
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO dashboard_code_override
                            (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                f"ov-{uuid.uuid4().hex[:10]}",
                                final_tpl_id,
                                tenant_id,
                                str(ov_item.get("slot") or "right"),
                                fp_rel,
                                str(ov_item.get("title") or Path(fp_rel).stem),
                                json.dumps(ov_item.get("manifest") or {}, ensure_ascii=False),
                                src_code,
                                next_rev,
                                actor,
                                ts,
                            ),
                        )
                        imported_l2_count += 1

    return {
        "ok": True,
        "action": "updated" if existing_row else "created",
        "templateId": final_tpl_id,
        "title": final_title,
        "templateVersion": final_ver,
        "revision": next_rev,
        "assetPolicy": asset_policy,
        "verifiedFileCount": len(manifest["files"]),
        "widgetCount": len(widgets),
        "importedL2OverrideCount": imported_l2_count,
        "registeredModel": registered_model_entry,
    }


def _widget_declarative_signature(w: Dict[str, Any]) -> str:
    props_clean = {
        k: v
        for k, v in (w.get("props") or {}).items()
        if k not in {"entityId"}
    }
    sig_obj = {
        "type": w.get("type"),
        "title": w.get("title"),
        "layout": w.get("layout"),
        "props": props_clean,
    }
    return json.dumps(sig_obj, sort_keys=True, ensure_ascii=False)


def compute_template_upgrade_status(
    conn: sqlite3.Connection,
    inst_row: Any,
    tenant_id: str,
) -> Dict[str, Any]:
    """
    Compare an instance (`kind='instance'`) against its `source_template_id` (`kind='template'`)
    to detect available upgrades and compute a lossless merge plan.
    """
    inst_cfg = json.loads(inst_row["configuration"] or "{}")
    inst_extra = inst_cfg.get("ngxTopologyMeta") or {}
    src_tpl_id = inst_row["source_template_id"] or (inst_cfg.get("meta") or {}).get("sourceTemplateId")

    if not src_tpl_id:
        return {
            "topologyId": inst_row["id"],
            "status": "standalone",
            "updateAvailable": False,
            "sourceTemplateId": None,
        }

    tpl_row = conn.execute(
        "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
        (src_tpl_id, tenant_id),
    ).fetchone()
    if not tpl_row:
        return {
            "topologyId": inst_row["id"],
            "status": "template_missing",
            "updateAvailable": False,
            "sourceTemplateId": src_tpl_id,
        }

    tpl_cfg = json.loads(tpl_row["configuration"] or "{}")
    tpl_extra = tpl_cfg.get("ngxTemplateMeta") or {}
    latest_rev = int(tpl_row["revision"] or 1)
    latest_ver = str(tpl_extra.get("templateVersion") or f"1.{latest_rev}.0")

    synced_rev = int(inst_extra.get("sourceTemplateRevision") or 1)
    synced_ver = str(inst_extra.get("templateVersion") or f"1.{synced_rev}.0")

    inst_widgets = inst_cfg.get("widgets") or []
    tpl_widgets = tpl_cfg.get("widgets") or []
    inst_w_map = {w["id"]: w for w in inst_widgets if isinstance(w, dict) and w.get("id")}
    tpl_w_map = {w["id"]: w for w in tpl_widgets if isinstance(w, dict) and w.get("id")}

    added_widgets: List[Dict[str, Any]] = []
    updated_widgets: List[Dict[str, Any]] = []
    for wid, tw in tpl_w_map.items():
        if wid not in inst_w_map:
            added_widgets.append({
                "id": wid,
                "title": tw.get("title"),
                "type": tw.get("type"),
                "slot": (tw.get("layout") or {}).get("slot") or "left",
            })
        elif _widget_declarative_signature(tw) != _widget_declarative_signature(inst_w_map[wid]):
            updated_widgets.append({
                "id": wid,
                "oldTitle": inst_w_map[wid].get("title"),
                "newTitle": tw.get("title"),
                "type": tw.get("type"),
                "slot": (tw.get("layout") or {}).get("slot") or "left",
            })

    preserved_custom_widgets = [
        {"id": w["id"], "title": w.get("title"), "type": w.get("type")}
        for w in inst_widgets
        if isinstance(w, dict) and w.get("id") and w["id"] not in tpl_w_map
    ]

    tpl_ovs = conn.execute(
        "SELECT file_path, title, slot, source_code FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
        (src_tpl_id, tenant_id),
    ).fetchall()
    inst_ovs = conn.execute(
        "SELECT file_path, title, slot, source_code FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
        (inst_row["id"], tenant_id),
    ).fetchall()
    inst_ov_map = {r["file_path"]: r for r in inst_ovs}
    tpl_ov_paths = {r["file_path"] for r in tpl_ovs}

    added_l2 = [
        {"file_path": r["file_path"], "title": r["title"], "slot": r["slot"]}
        for r in tpl_ovs
        if r["file_path"] not in inst_ov_map
    ]
    updated_l2 = [
        {"file_path": r["file_path"], "title": r["title"], "slot": r["slot"]}
        for r in tpl_ovs
        if r["file_path"] in inst_ov_map and inst_ov_map[r["file_path"]]["source_code"] != r["source_code"]
    ]
    preserved_inst_l2 = [
        {"file_path": r["file_path"], "title": r["title"], "slot": r["slot"]}
        for r in inst_ovs
        if r["file_path"] not in tpl_ov_paths
    ]

    ds = inst_cfg.get("dataSources") or {}
    scenes = (inst_cfg.get("scene3d") or {}).get("scenes") or [{}]
    hit_vols = scenes[0].get("hitVolumes") or []
    obj_binds = inst_cfg.get("objectBindings") or []

    has_diff = bool(latest_rev > synced_rev or added_widgets or updated_widgets or added_l2 or updated_l2)
    status = "update_available" if (latest_rev > synced_rev) else ("drifted" if has_diff else "up_to_date")

    return {
        "topologyId": inst_row["id"],
        "topologyTitle": inst_row["title"],
        "sourceTemplateId": src_tpl_id,
        "sourceTemplateTitle": tpl_row["title"],
        "syncedTemplateRevision": synced_rev,
        "latestTemplateRevision": latest_rev,
        "syncedTemplateVersion": synced_ver,
        "latestTemplateVersion": latest_ver,
        "status": status,
        "updateAvailable": latest_rev > synced_rev,
        "diff": {
            "addedWidgets": added_widgets,
            "updatedWidgets": updated_widgets,
            "preservedCustomWidgets": preserved_custom_widgets,
            "addedL2Overrides": added_l2,
            "updatedL2Overrides": updated_l2,
            "preservedInstanceL2Overrides": preserved_inst_l2,
        },
        "preservedBindings": {
            "siteId": (inst_cfg.get("scope") or {}).get("siteId"),
            "rootAssetId": (inst_cfg.get("scope") or {}).get("rootAssetId"),
            "boundDeviceCount": len(ds.get("realBindings") or []),
            "roleBindingCount": sum(len(v) for v in (ds.get("roleBindings") or {}).values()),
            "objectBindingCount": len(obj_binds),
            "hitVolumeCount": len(hit_vols),
            "instanceOnlyWidgetCount": len(preserved_custom_widgets),
            "instanceOnlyL2Count": len(preserved_inst_l2),
        },
    }


def sync_instance_with_source_template(
    topology_id: str,
    tenant_id: str,
    actor: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Losslessly upgrade a customer instance to the latest revision of its `source_template_id`:
    - Merges template `widgets`, `interfaces`, `stylePack`, and template L2 `dashboard_code_override`s.
    - 100% preserves instance `scope`, `dataSources.realBindings`, `dataSources.roleBindings`,
      `objectBindings`, `scene3d` (including custom `.glb`/`.splat` and `hitVolumes[]`),
      instance-only custom L1 widgets, and instance-only L2 sandbox widgets.
    - Records a full `dashboard_revision` snapshot for 1-click rollback.
    """
    from app.services.topology_service import DEFAULT_KEYS_BY_TYPE, _collect_subtree_ids, display_name_of

    ts = now_ms()
    with get_conn() as conn:
        inst_row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ?",
            (topology_id, tenant_id),
        ).fetchone()
        if not inst_row:
            raise HTTPException(status_code=404, detail=f"未找到实例 '{topology_id}'")
        if inst_row["kind"] != "instance" or bool(inst_row["readonly"]):
            raise HTTPException(status_code=400, detail="仅派生客户实例支持执行母本无损升版同步")

        plan = compute_template_upgrade_status(conn, inst_row, tenant_id)
        src_tpl_id = plan.get("sourceTemplateId")
        if not src_tpl_id or plan["status"] in {"standalone", "template_missing"}:
            raise HTTPException(status_code=400, detail="当前实例未关联有效来源母本，无法执行同步")

        if dry_run:
            return {"ok": True, "dryRun": True, **plan}

        tpl_row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (src_tpl_id, tenant_id),
        ).fetchone()
        tpl_cfg = json.loads(tpl_row["configuration"] or "{}")
        tpl_extra = tpl_cfg.get("ngxTemplateMeta") or {}
        latest_rev = int(tpl_row["revision"] or 1)
        latest_ver = str(tpl_extra.get("templateVersion") or f"1.{latest_rev}.0")

        before_str = inst_row["configuration"] or "{}"
        inst_cfg = json.loads(before_str)

        # 1. Merge declarative widgets: update/append template widgets while keeping instance dataSourceIds/entityId & custom widgets
        inst_widgets = inst_cfg.get("widgets") or []
        inst_w_map = {w["id"]: w for w in inst_widgets if isinstance(w, dict) and w.get("id")}
        tpl_widgets = tpl_cfg.get("widgets") or []
        tpl_ids = {w["id"] for w in tpl_widgets if isinstance(w, dict) and w.get("id")}

        merged_widgets: List[Dict[str, Any]] = []
        for tw in tpl_widgets:
            wid = tw.get("id")
            if not wid:
                continue
            w_copy = copy.deepcopy(tw)
            if wid in inst_w_map:
                old_w = inst_w_map[wid]
                if old_w.get("dataSourceIds"):
                    w_copy["dataSourceIds"] = copy.deepcopy(old_w["dataSourceIds"])
                if isinstance(old_w.get("props"), dict) and old_w["props"].get("entityId"):
                    w_copy.setdefault("props", {})["entityId"] = old_w["props"]["entityId"]
            merged_widgets.append(w_copy)

        # Append instance-only custom widgets untouched
        for iw in inst_widgets:
            if isinstance(iw, dict) and iw.get("id") and iw["id"] not in tpl_ids:
                merged_widgets.append(copy.deepcopy(iw))

        inst_cfg["widgets"] = merged_widgets

        # 2. Merge semantic `interfaces` and auto-bind any newly introduced role in the instance's asset scope
        old_ifaces = {i["role"]: i for i in (inst_cfg.get("interfaces") or []) if isinstance(i, dict) and i.get("role")}
        tpl_ifaces = [copy.deepcopy(i) for i in (tpl_cfg.get("interfaces") or []) if isinstance(i, dict) and i.get("role")]
        merged_ifaces = list(tpl_ifaces)
        tpl_roles = {i["role"] for i in tpl_ifaces}
        for r_key, old_i in old_ifaces.items():
            if r_key not in tpl_roles:
                merged_ifaces.append(copy.deepcopy(old_i))
        inst_cfg["interfaces"] = merged_ifaces

        ds = inst_cfg.setdefault("dataSources", {})
        role_bindings: Dict[str, List[str]] = ds.setdefault("roleBindings", {})
        real_bindings: List[Dict[str, Any]] = ds.setdefault("realBindings", [])
        bound_dev_ids = {b.get("entityId") for b in real_bindings if isinstance(b, dict) and b.get("entityId")}

        missing_new_ifaces = [iface for iface in tpl_ifaces if iface["role"] not in role_bindings]
        if missing_new_ifaces and inst_row["customer_id"]:
            scope = inst_cfg.get("scope") or {}
            root_id = scope.get("rootAssetId") or scope.get("siteId")
            dev_rows = conn.execute(
                "SELECT * FROM device WHERE tenant_id = ? AND customer_id = ? ORDER BY id ASC",
                (tenant_id, inst_row["customer_id"]),
            ).fetchall()
            dev_map = {r["id"]: dict(r) for r in dev_rows}
            rels = conn.execute("SELECT from_id, from_type, to_id, to_type FROM relation WHERE relation_type = 'Contains'").fetchall()
            children_map: Dict[str, List[Tuple[str, str]]] = {}
            for rel in rels:
                if rel["from_type"] == "ASSET":
                    children_map.setdefault(rel["from_id"], []).append((rel["to_type"], rel["to_id"]))
            if root_id:
                _, scoped_ids = _collect_subtree_ids(root_id, children_map)
                scoped_devs = [dev_map[did] for did in scoped_ids if did in dev_map]
            else:
                scoped_devs = list(dev_map.values())
            for iface in missing_new_ifaces:
                dtypes = set(iface.get("deviceTypes") or [])
                matched = [d for d in scoped_devs if d["type"] in dtypes]
                if not iface.get("multi", True) and matched:
                    matched = matched[:1]
                role_bindings[iface["role"]] = [d["id"] for d in matched]
                for d in matched:
                    if d["id"] not in bound_dev_ids:
                        bound_dev_ids.add(d["id"])
                        real_bindings.append({
                            "id": f"ds-{d['id']}",
                            "entityType": "DEVICE",
                            "entityId": d["id"],
                            "keys": DEFAULT_KEYS_BY_TYPE.get(d["type"], ["running", "alarm_active"]),
                            "alias": display_name_of(d.get("label"), d.get("name"), d["id"]),
                            "role": iface["role"],
                        })

        # 3. Update `ngxTopologyMeta` template revision & version markers while keeping scope/roots/glb/assetPolicy intact
        inst_extra = inst_cfg.setdefault("ngxTopologyMeta", {})
        inst_extra["sourceTemplateRevision"] = latest_rev
        inst_extra["templateVersion"] = latest_ver
        if tpl_extra.get("evolvedSkills"):
            inst_extra["inheritedSkills"] = copy.deepcopy(list(tpl_extra["evolvedSkills"]))
        if tpl_extra.get("stylePack"):
            inst_extra["stylePack"] = tpl_extra["stylePack"]
            inst_extra["packId"] = tpl_extra["stylePack"].split("@")[0]
            inst_extra["packVersion"] = tpl_extra["stylePack"].split("@")[1] if "@" in tpl_extra["stylePack"] else "1.0.0"

        next_inst_rev = int(inst_row["revision"] or 1) + 1
        inst_cfg.setdefault("meta", {})["revision"] = next_inst_rev

        # Ensure `spatialProxies` stays empty
        for sc in (inst_cfg.get("scene3d") or {}).get("scenes") or []:
            sc["spatialProxies"] = []

        conn.execute(
            "UPDATE dashboard SET revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
            (next_inst_rev, json.dumps(inst_cfg, ensure_ascii=False), ts, topology_id),
        )

        # 4. Sync template L2 `dashboard_code_override` entries without touching instance-only L2 overrides
        tpl_ovs = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ?",
            (src_tpl_id, tenant_id),
        ).fetchall()
        synced_l2_cnt = 0
        for ov in tpl_ovs:
            existing_ov = conn.execute(
                "SELECT id, revision FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? AND file_path = ?",
                (topology_id, tenant_id, ov["file_path"]),
            ).fetchone()
            ov_id = existing_ov["id"] if existing_ov else f"ov-{uuid.uuid4().hex[:10]}"
            ov_rev = (int(existing_ov["revision"] or 1) + 1) if existing_ov else 1
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_code_override
                (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ov_id,
                    topology_id,
                    tenant_id,
                    ov["slot"],
                    ov["file_path"],
                    ov["title"],
                    ov["manifest_json"] or "{}",
                    ov["source_code"],
                    ov_rev,
                    actor,
                    ts,
                ),
            )
            synced_l2_cnt += 1

        summary_msg = (
            f"无损同步母本 v{latest_ver} (r{latest_rev})："
            f"新增 {len(plan['diff']['addedWidgets'])} 卡片 / 更新 {len(plan['diff']['updatedWidgets'])} 卡片 / 同步 {synced_l2_cnt} 微件，"
            f"完整保留设备与空间绑定"
        )
        conn.execute(
            """
            INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"rev-{uuid.uuid4().hex[:12]}",
                topology_id,
                next_inst_rev,
                json.dumps([{"op": "sync-template", "sourceTemplateId": src_tpl_id, "targetTemplateRevision": latest_rev}], ensure_ascii=False),
                before_str,
                actor,
                summary_msg,
                ts,
            ),
        )

        updated_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (topology_id,)).fetchone()
        after_status = compute_template_upgrade_status(conn, updated_row, tenant_id)

    return {
        "ok": True,
        "dryRun": False,
        "topologyId": topology_id,
        "newInstanceRevision": next_inst_rev,
        "syncedTemplateRevision": latest_rev,
        "syncedTemplateVersion": latest_ver,
        "summary": summary_msg,
        "appliedDiff": plan["diff"],
        "preservedBindings": after_status["preservedBindings"],
        "upgradeStatus": after_status,
    }
