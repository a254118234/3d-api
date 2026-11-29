from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.db import (
    BASE_DIR,
    DEFAULT_DB_PATH,
    extract_typed_value,
    get_conn,
    get_db_path,
    now_ms,
    split_typed_value,
)
from app.services.template_package_service import (
    _build_portable_contract_fallbacks,
    bump_semver_minor_or_patch,
)
from app.services.template_spec_service import merged_template_text_files

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR") or BASE_DIR.parent)
NGX_REPO_DIR = Path(os.environ.get("NGX_REPO_DIR") or (WORKSPACE_DIR / "3d-ngx"))
DEFAULT_PACKS_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "template-packs"
DEFAULT_INSTANCE_PACKS_DIR = BASE_DIR / "data" / "instance-packs"
DEFAULT_SYNC_BACKUPS_DIR = BASE_DIR / "data" / "sync_backups"

SYNCABLE_TEXT_EXTS = {".md", ".json", ".txt", ".css", ".js", ".svg", ".html", ".csv"}
EXCLUDED_FILENAMES = {".DS_Store", "Thumbs.db"}
VALID_PREFER_MODES = {"safe", "newer", "db", "disk"}


def _is_isolated_custom_db() -> bool:
    """Detect isolated test/audit SQLite DBs (`TB_MOCK_DB_PATH != DEFAULT_DB_PATH`) so tests never pollute real `3d-ngx`."""
    try:
        cur = get_db_path().resolve()
        return cur not in {DEFAULT_DB_PATH.resolve(), (BASE_DIR / "data" / "tb_mock.seed.db").resolve()}
    except Exception:
        return False


def get_template_packs_root() -> Path:
    env_dir = os.environ.get("TEMPLATE_PACKS_DIR")
    if env_dir:
        return Path(env_dir)
    if _is_isolated_custom_db():
        return get_db_path().parent / "template-packs"
    if NGX_REPO_DIR.exists():
        return DEFAULT_PACKS_DIR
    return BASE_DIR / "data" / "template-packs"


def get_instance_packs_root() -> Path:
    env_dir = os.environ.get("INSTANCE_PACKS_DIR")
    if env_dir:
        return Path(env_dir)
    if _is_isolated_custom_db():
        return get_db_path().parent / "instance-packs"
    return DEFAULT_INSTANCE_PACKS_DIR


def get_sync_backups_root() -> Path:
    env_dir = os.environ.get("SYNC_BACKUPS_DIR")
    if env_dir:
        return Path(env_dir)
    if _is_isolated_custom_db():
        return get_db_path().parent / "sync_backups"
    return DEFAULT_SYNC_BACKUPS_DIR


def safe_archive_deleted_template_on_disk(template_id: str) -> Optional[str]:
    """
    When a template is explicitly deleted in DB, move its local folder into `sync_backups/deleted_templates/`
    instead of leaving a zombie folder (which would resurrect on restart) or permanently deleting local files!
    """
    import shutil as _shutil

    if os.environ.get("DISABLE_TEMPLATE_DISK_SYNC") == "1":
        return None
    tpl_dir = get_template_packs_root() / template_id
    if not tpl_dir.is_dir():
        return None
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    dest = get_sync_backups_root() / "deleted_templates" / f"{template_id}-{stamp}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    _shutil.move(str(tpl_dir), str(dest))
    return str(dest)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_safe_rel_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip("/")
    if not norm or ".." in norm.split("/"):
        return False
    return True


def _write_text_if_changed(path: Path, content: str) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except Exception:
            pass
    path.write_text(content, encoding="utf-8")
    return True


def _collect_disk_pack_files(pack_dir: Path) -> Dict[str, Tuple[str, int]]:
    """Return `{rel_path: (content, mtime_ms)}` for all syncable text files under `pack_dir`."""
    out: Dict[str, Tuple[str, int]] = {}
    if not pack_dir.is_dir():
        return out
    for fp in sorted(pack_dir.rglob("*")):
        if not fp.is_file():
            continue
        if fp.name in EXCLUDED_FILENAMES or any(part.startswith(".") for part in fp.relative_to(pack_dir).parts):
            continue
        if fp.suffix.lower() not in SYNCABLE_TEXT_EXTS:
            continue
        rel = fp.relative_to(pack_dir).as_posix()
        if not _is_safe_rel_path(rel):
            continue
        try:
            text = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        mtime_ms = int(fp.stat().st_mtime * 1000)
        out[rel] = (text, mtime_ms)
    return out


def _load_manifest_base_map(disk_files: Dict[str, Tuple[str, int]]) -> Dict[str, Dict[str, Any]]:
    """
    Read the 3-way merge baseline (`BASE`) from `manifest.json` on disk.
    Returns `{rel_path: {"name": rel_path, "bytes": int, "sha256": str}}`.
    """
    if "manifest.json" not in disk_files:
        return {}
    try:
        manifest = json.loads(disk_files["manifest.json"][0])
    except Exception:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for item in manifest.get("files") or []:
        if isinstance(item, dict) and item.get("name") and item.get("sha256"):
            rel = str(item["name"]).replace("\\", "/").lstrip("/")
            out[rel] = {
                "name": rel,
                "bytes": int(item.get("bytes") or 0),
                "sha256": str(item["sha256"]).strip().lower(),
            }
    return out


def _archive_dual_backup(
    scope_kind: str,
    entity_id: str,
    rel_path: str,
    db_content: Optional[str],
    disk_content: Optional[str],
    reason: str,
    batch_stamp: str,
) -> str:
    """
    Persist lossless copies of BOTH `db_content` and `disk_content` into `data/sync_backups/`
    before any conflict hold or overwrite resolution, guaranteeing zero data loss.
    """
    b_dir = get_sync_backups_root() / scope_kind / entity_id / batch_stamp
    safe_sub = rel_path.replace("\\", "/").lstrip("/")
    target_base = b_dir / safe_sub
    target_base.parent.mkdir(parents=True, exist_ok=True)
    if db_content is not None:
        Path(f"{target_base}.db.bak").write_text(db_content, encoding="utf-8")
    if disk_content is not None:
        Path(f"{target_base}.disk.bak").write_text(disk_content, encoding="utf-8")
    meta_file = b_dir / "backup-meta.json"
    existing_meta: List[Dict[str, Any]] = []
    if meta_file.is_file():
        try:
            existing_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            existing_meta = []
    existing_meta.append({
        "file": safe_sub,
        "reason": reason,
        "dbSha256": _sha256_text(db_content) if db_content is not None else None,
        "diskSha256": _sha256_text(disk_content) if disk_content is not None else None,
        "archivedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
    })
    meta_file.write_text(json.dumps(existing_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(b_dir)


def _classify_three_way_file(
    rel: str,
    db_content: Optional[str],
    disk_entry: Optional[Tuple[str, int]],
    base_map: Dict[str, Dict[str, Any]],
) -> str:
    """
    Classify the 3-way state of a single file `rel`:
    - `'in_sync'`: both sides exist and have identical SHA-256
    - `'db_only'`: exists in DB, absent on disk
    - `'disk_only'`: exists on disk, absent in DB
    - `'db_ahead'`: both exist, `disk_sha == base_sha` and `db_sha != base_sha` (only DB changed since last sync)
    - `'disk_ahead'`: both exist, `db_sha == base_sha` and `disk_sha != base_sha` (only Disk changed since last sync)
    - `'conflict'`: both exist, `db_sha != disk_sha`, and neither matches `base_sha` (concurrent edits or unindexed divergence)
    """
    in_db = db_content is not None
    in_disk = disk_entry is not None
    if in_db and not in_disk:
        return "db_only"
    if in_disk and not in_db:
        return "disk_only"
    assert db_content is not None and disk_entry is not None
    disk_content, _ = disk_entry
    db_sha = _sha256_text(db_content)
    disk_sha = _sha256_text(disk_content)
    if db_sha == disk_sha:
        return "in_sync"
    base_info = base_map.get(rel)
    base_sha = base_info["sha256"] if base_info else None
    if base_sha:
        if disk_sha == base_sha and db_sha != base_sha:
            return "db_ahead"
        if db_sha == base_sha and disk_sha != base_sha:
            return "disk_ahead"
    return "conflict"


# ==============================================================================
# 1. L1 Scene Template Bidirectional Sync (`template-packs/<template_id>/`)
# ==============================================================================


def _sanitize_template_widgets_and_scene3d(
    widgets_raw: Any,
    scene3d_raw: Any,
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[Dict[str, Any]], List[str]]:
    warnings: List[str] = []
    cleaned_widgets: Optional[List[Dict[str, Any]]] = None
    if isinstance(widgets_raw, list):
        cleaned_widgets = copy.deepcopy(widgets_raw)
        for w in cleaned_widgets:
            if isinstance(w, dict):
                if w.get("dataSourceIds"):
                    warnings.append(f"widget '{w.get('id')}' stripped non-empty dataSourceIds for L1 purity")
                w["dataSourceIds"] = []
                if isinstance(w.get("props"), dict) and "entityId" in w["props"]:
                    warnings.append(f"widget '{w.get('id')}' stripped props.entityId for L1 purity")
                    w["props"].pop("entityId", None)

    cleaned_scene3d: Optional[Dict[str, Any]] = None
    if isinstance(scene3d_raw, dict):
        cleaned_scene3d = copy.deepcopy(scene3d_raw)
        cleaned_scene3d["spatialProxies"] = []
        for sc in cleaned_scene3d.get("scenes") or []:
            if isinstance(sc, dict):
                if sc.get("spatialProxies"):
                    warnings.append(f"scene '{sc.get('id')}' cleared spatialProxies (Zero-Pin rule)")
                sc["spatialProxies"] = []
                for hv in sc.get("hitVolumes") or []:
                    if isinstance(hv, dict):
                        hv["targetDashboardId"] = None

    return cleaned_widgets, cleaned_scene3d, warnings


def _build_authoritative_db_files(
    template_id: str,
    row: Any,
    ov_rows: List[Any],
    preserved_base_entries: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Build the complete on-disk file map and `manifest.json` for a template row in SQLite."""
    cfg = json.loads(row["configuration"] or "{}")
    meta = cfg.get("meta") or {}
    extra = cfg.get("ngxTemplateMeta") or {}
    revision = int(row["revision"] or 1)
    tpl_version = str(extra.get("templateVersion") or f"1.{revision}.0")
    style_pack = str(
        extra.get("stylePack")
        or ("campus-daynight-v1@1.0.0" if "campus" in template_id else "hvac-hud-v1@1.0.0")
    )
    asset_policy = str(extra.get("assetPolicy") or meta.get("assetPolicy") or "pure-glb")
    if asset_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
        asset_policy = "pure-glb"

    merged_texts = merged_template_text_files(template_id, row, cfg)
    merged_texts.pop("manifest.json", None)

    fallbacks = _build_portable_contract_fallbacks(template_id, row["title"], cfg, style_pack, asset_policy)
    merged_texts["template.json"] = fallbacks["template.json"]
    for k, v in fallbacks.items():
        merged_texts.setdefault(k, v)

    # Keep `object-binding.json`'s `meshBindings` synchronized with `cfg["objectBindings"]` when present
    if isinstance(cfg.get("objectBindings"), list) and cfg["objectBindings"] and "object-binding.json" in merged_texts:
        try:
            ob_doc = json.loads(merged_texts["object-binding.json"])
            if isinstance(ob_doc, dict):
                ob_doc["meshBindings"] = cfg["objectBindings"]
                ob_doc["zeroSpatialPins"] = True
                merged_texts["object-binding.json"] = json.dumps(ob_doc, ensure_ascii=False, indent=2)
        except Exception:
            pass

    if extra.get("evolvedSkills"):
        merged_texts.setdefault(
            "SCENE-EVOLVED-SKILLS.json",
            json.dumps(extra["evolvedSkills"], ensure_ascii=False, indent=2),
        )

    file_map: Dict[str, str] = {}
    for k, v in merged_texts.items():
        rel = k.replace("\\", "/").lstrip("/")
        if _is_safe_rel_path(rel) and not rel.startswith("overrides/") and rel != "overrides-manifest.json":
            file_map[rel] = v

    if ov_rows:
        ov_manifest_list: List[Dict[str, Any]] = []
        for ov in ov_rows:
            raw_fp = str(ov["file_path"] or f"overrides/{ov['id']}.js").lstrip("/")
            arc_fp = raw_fp if raw_fp.startswith("overrides/") else f"overrides/{Path(raw_fp).name}"
            file_map[arc_fp] = str(ov["source_code"] or "")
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
        file_map["overrides-manifest.json"] = json.dumps(ov_manifest_list, ensure_ascii=False, indent=2)

    scenes = (cfg.get("scene3d") or {}).get("scenes") or []
    lead_sc = scenes[0] if scenes else {}
    glb_fname = str(
        extra.get("glbFileName")
        or Path(str(lead_sc.get("modelUrl") or "/models/tianjiao.glb")).name
        or "tianjiao.glb"
    )

    preserved = preserved_base_entries or {}
    manifest_files: List[Dict[str, Any]] = []
    for rel in sorted(set(file_map.keys()) | set(preserved.keys())):
        if rel in preserved:
            manifest_files.append(preserved[rel])
        else:
            text = file_map[rel]
            manifest_files.append({
                "name": rel,
                "bytes": len(text.encode("utf-8")),
                "sha256": _sha256_text(text),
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
        "pureGlb": asset_policy == "pure-glb",
        "zeroSpatialPins": True,
        "updatedTime": int(row["updated_time"] or now_ms()),
        "syncedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "files": manifest_files,
    }
    file_map["manifest.json"] = json.dumps(manifest_obj, ensure_ascii=False, indent=2)
    return file_map, manifest_obj


def _sync_pulled_overrides_to_db(
    conn: Any,
    dashboard_id: str,
    tenant_id: str,
    pulled_map: Dict[str, str],
    all_disk_files: Dict[str, Tuple[str, int]],
    actor: str,
    ts: int,
) -> int:
    """Upsert `overrides/*.js` and `overrides-manifest.json` into `dashboard_code_override` with rollback history."""
    ov_meta_by_path: Dict[str, Dict[str, Any]] = {}
    manifest_src = pulled_map.get("overrides-manifest.json") or (
        all_disk_files["overrides-manifest.json"][0] if "overrides-manifest.json" in all_disk_files else None
    )
    if manifest_src:
        try:
            parsed_list = json.loads(manifest_src)
            if isinstance(parsed_list, list):
                for item in parsed_list:
                    if isinstance(item, dict) and item.get("file_path"):
                        fp_norm = str(item["file_path"]).replace("\\", "/").lstrip("/")
                        ov_meta_by_path[fp_norm] = item
        except Exception:
            pass

    target_js_paths = {
        rel for rel in pulled_map.keys() if rel.startswith("overrides/") and rel.endswith(".js")
    }
    if "overrides-manifest.json" in pulled_map:
        for fp_norm in ov_meta_by_path:
            if fp_norm in all_disk_files:
                target_js_paths.add(fp_norm)

    changed_count = 0
    for fp_rel in sorted(target_js_paths):
        code_str = pulled_map.get(fp_rel)
        if code_str is None and fp_rel in all_disk_files:
            code_str = all_disk_files[fp_rel][0]
        if code_str is None:
            continue

        meta_item = ov_meta_by_path.get(fp_rel) or {}
        existing_ov = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? AND file_path = ?",
            (dashboard_id, tenant_id, fp_rel),
        ).fetchone()

        slot_val = str(meta_item.get("slot") or (existing_ov["slot"] if existing_ov else "right"))
        title_val = str(meta_item.get("title") or (existing_ov["title"] if existing_ov else Path(fp_rel).stem))
        manifest_json_str = (
            json.dumps(meta_item["manifest"], ensure_ascii=False)
            if "manifest" in meta_item and isinstance(meta_item.get("manifest"), dict)
            else (existing_ov["manifest_json"] if existing_ov else "{}")
        )

        if existing_ov:
            if (
                existing_ov["source_code"] == code_str
                and existing_ov["slot"] == slot_val
                and existing_ov["title"] == title_val
                and (existing_ov["manifest_json"] or "{}") == manifest_json_str
            ):
                continue
            next_ov_rev = int(existing_ov["revision"] or 1) + 1
            conn.execute(
                """
                INSERT INTO dashboard_code_revision
                (id, override_id, dashboard_id, revision, source_code_before, manifest_before, actor, summary, created_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"crev-{uuid.uuid4().hex[:12]}",
                    existing_ov["id"],
                    dashboard_id,
                    next_ov_rev,
                    existing_ov["source_code"] or "",
                    existing_ov["manifest_json"] or "{}",
                    actor,
                    f"本地文件同步更新微件 {fp_rel}",
                    ts,
                ),
            )
            conn.execute(
                """
                UPDATE dashboard_code_override
                SET slot = ?, title = ?, manifest_json = ?, source_code = ?, revision = ?, actor = ?, updated_time = ?
                WHERE id = ?
                """,
                (slot_val, title_val, manifest_json_str, code_str, next_ov_rev, actor, ts, existing_ov["id"]),
            )
        else:
            new_ov_id = f"ov-{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO dashboard_code_override
                (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (new_ov_id, dashboard_id, tenant_id, slot_val, fp_rel, title_val, manifest_json_str, code_str, actor, ts),
            )
        changed_count += 1

    return changed_count


def _apply_pulled_files_to_existing_template(
    conn: Any,
    existing_row: Any,
    pulled_map: Dict[str, str],
    all_disk_files: Dict[str, Tuple[str, int]],
    tenant_id: str,
    actor: str,
) -> Dict[str, Any]:
    """
    Apply pulled disk files (`pulled_map`) onto an existing L1 template row in SQLite:
    - Preserves full rollback snapshot in `dashboard_revision`.
    - Increments `dashboard.revision` & bumps `ngxTemplateMeta.templateVersion` so downstream L2 instances detect lossless upgrades.
    - Sanitizes `template.json` (`dataSourceIds=[]`, `spatialProxies=[]`, strips `props.entityId`).
    - Synchronizes `object-binding.json`, `SCENE-EVOLVED-SKILLS.json`, and `overrides/*.js`.
    """
    template_id = existing_row["id"]
    before_str = existing_row["configuration"] or "{}"
    cfg = json.loads(before_str)
    meta = cfg.setdefault("meta", {})
    extra = cfg.setdefault("ngxTemplateMeta", {})
    saved_texts = dict(extra.get("textFiles") or {})

    old_rev = int(existing_row["revision"] or 1)
    old_ver = str(extra.get("templateVersion") or f"1.{old_rev}.0")
    explicit_incoming_ver: Optional[str] = None
    warnings: List[str] = []
    new_title = str(existing_row["title"])

    for rel, content in pulled_map.items():
        if rel in {"manifest.json", "template.json", "overrides-manifest.json"} or rel.startswith("overrides/"):
            continue
        saved_texts[rel] = content

    if "template.json" in pulled_map:
        try:
            tpl_json = json.loads(pulled_map["template.json"])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"本地 {template_id}/template.json JSON 解析失败: {exc}") from exc

        cleaned_w, cleaned_sc3d, w_warns = _sanitize_template_widgets_and_scene3d(
            tpl_json.get("widgets"), tpl_json.get("scene3d")
        )
        warnings.extend(w_warns)
        if cleaned_w is not None:
            cfg["widgets"] = cleaned_w
        if cleaned_sc3d is not None:
            cfg["scene3d"] = cleaned_sc3d
        if isinstance(tpl_json.get("interfaces"), list):
            cfg["interfaces"] = copy.deepcopy(tpl_json["interfaces"])
        if isinstance(tpl_json.get("runtime"), dict):
            cfg["runtime"] = copy.deepcopy(tpl_json["runtime"])
        if isinstance(tpl_json.get("objectBindings"), list):
            cfg["objectBindings"] = copy.deepcopy(tpl_json["objectBindings"])

        inc_meta = tpl_json.get("meta") or {}
        if isinstance(inc_meta, dict):
            if inc_meta.get("name"):
                new_title = str(inc_meta["name"]).strip()
            if "description" in inc_meta:
                meta["description"] = inc_meta["description"]
            if isinstance(inc_meta.get("tags"), list):
                meta["tags"] = inc_meta["tags"]
            if inc_meta.get("assetPolicy") in {"pure-glb", "hybrid-3dgs-glb"}:
                meta["assetPolicy"] = inc_meta["assetPolicy"]
                extra["assetPolicy"] = inc_meta["assetPolicy"]

        inc_ngx = tpl_json.get("ngxTemplateMeta") or {}
        if isinstance(inc_ngx, dict):
            for k_keep in ("stylePack", "assetPolicy", "glbFileName", "evolvedSkills"):
                if k_keep in inc_ngx and inc_ngx[k_keep] is not None:
                    extra[k_keep] = copy.deepcopy(inc_ngx[k_keep])
            if inc_ngx.get("templateVersion") and str(inc_ngx["templateVersion"]).strip() != old_ver:
                explicit_incoming_ver = str(inc_ngx["templateVersion"]).strip()

    if "object-binding.json" in pulled_map:
        try:
            ob_json = json.loads(pulled_map["object-binding.json"])
            if isinstance(ob_json, dict) and isinstance(ob_json.get("meshBindings"), list):
                cfg["objectBindings"] = copy.deepcopy(ob_json["meshBindings"])
        except Exception:
            warnings.append("object-binding.json 解析失败，保留原 meshBindings")

    if "SCENE-EVOLVED-SKILLS.json" in pulled_map:
        try:
            ev_json = json.loads(pulled_map["SCENE-EVOLVED-SKILLS.json"])
            if isinstance(ev_json, list):
                extra["evolvedSkills"] = ev_json
        except Exception:
            warnings.append("SCENE-EVOLVED-SKILLS.json 解析失败，保留原 evolvedSkills")

    extra["textFiles"] = saved_texts
    meta["name"] = new_title

    ts = now_ms()
    changed_ov_count = _sync_pulled_overrides_to_db(
        conn, template_id, tenant_id, pulled_map, all_disk_files, actor, ts
    )

    after_Probe = json.dumps(cfg, ensure_ascii=False, sort_keys=True)
    before_Probe = json.dumps(json.loads(before_str), ensure_ascii=False, sort_keys=True)
    if after_Probe == before_Probe and new_title == existing_row["title"] and changed_ov_count == 0:
        return {
            "changed": False,
            "revision": old_rev,
            "templateVersion": old_ver,
            "changedOverrides": 0,
            "warnings": warnings,
        }

    next_rev = old_rev + 1
    final_ver = explicit_incoming_ver or bump_semver_minor_or_patch(old_ver, next_rev)
    meta["revision"] = next_rev
    extra["templateVersion"] = final_ver
    if extra.get("stylePack") and "@" in str(extra["stylePack"]):
        extra["packId"], extra["packVersion"] = str(extra["stylePack"]).split("@", 1)

    after_str = json.dumps(cfg, ensure_ascii=False)
    conn.execute(
        "UPDATE dashboard SET title = ?, revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
        (new_title, next_rev, after_str, ts, template_id),
    )
    conn.execute(
        """
        INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            f"rev-{uuid.uuid4().hex[:12]}",
            template_id,
            next_rev,
            json.dumps([{"op": "disk-sync-pull", "files": sorted(pulled_map.keys())}], ensure_ascii=False),
            before_str,
            actor,
            f"本地文件双向同步拉取 ({len(pulled_map)} 个文件) -> v{final_ver} (r{next_rev})",
            ts,
        ),
    )
    return {
        "changed": True,
        "revision": next_rev,
        "templateVersion": final_ver,
        "changedOverrides": changed_ov_count,
        "warnings": warnings,
    }


def export_template_to_disk(
    template_id: str,
    tenant_id: str = "tenant-001",
    packs_root: Optional[Path] = None,
    backup_overwritten: bool = True,
) -> Dict[str, Any]:
    """Materialize a single template from SQLite DB to `<packs_root>/<template_id>/`."""
    root = packs_root or get_template_packs_root()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, tenant_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Scene template '{template_id}' not found in DB")
        ov_rows = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
            (template_id, tenant_id),
        ).fetchall()

    tpl_dir = root / template_id
    existing_disk = _collect_disk_pack_files(tpl_dir) if backup_overwritten else {}
    base_map = _load_manifest_base_map(existing_disk) if existing_disk else {}
    file_map, manifest_obj = _build_authoritative_db_files(template_id, row, ov_rows)
    tpl_dir.mkdir(parents=True, exist_ok=True)

    batch_stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    backup_dir: Optional[str] = None
    written: List[str] = []
    skipped: List[str] = []

    for rel, text in sorted(file_map.items()):
        if backup_overwritten and rel != "manifest.json" and rel in existing_disk:
            old_disk_text = existing_disk[rel][0]
            if old_disk_text != text:
                base_sha = (base_map.get(rel) or {}).get("sha256")
                # Archive if disk had unsynced local modifications relative to base
                if not base_sha or _sha256_text(old_disk_text) != base_sha:
                    backup_dir = _archive_dual_backup(
                        "templates", template_id, rel, text, old_disk_text, "db_to_files_overwrite", batch_stamp
                    )
        if _write_text_if_changed(tpl_dir / rel, text):
            written.append(rel)
        else:
            skipped.append(rel)

    res: Dict[str, Any] = {
        "templateId": template_id,
        "direction": "db_to_files",
        "dir": str(tpl_dir),
        "totalFiles": len(file_map),
        "writtenCount": len(written),
        "writtenFiles": written,
        "unchangedCount": len(skipped),
        "templateVersion": manifest_obj["templateVersion"],
        "templateRevision": manifest_obj["templateRevision"],
    }
    if backup_dir:
        res["backupDir"] = backup_dir
    return res


def _import_template_from_disk_dir(
    template_id: str,
    tpl_dir: Path,
    tenant_id: str = "tenant-001",
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    """Import or restore a template into SQLite DB from `<packs_root>/<template_id>/` cleanly."""
    disk_files = _collect_disk_pack_files(tpl_dir)
    if not disk_files:
        return {"templateId": template_id, "direction": "files_to_db", "action": "skipped_empty"}

    pulled_map = {rel: content for rel, (content, _mtime) in disk_files.items() if rel != "manifest.json"}
    manifest: Dict[str, Any] = {}
    if "manifest.json" in disk_files:
        try:
            manifest = json.loads(disk_files["manifest.json"][0])
        except Exception:
            manifest = {}

    tpl_json: Dict[str, Any] = {}
    if "template.json" in disk_files:
        try:
            tpl_json = json.loads(disk_files["template.json"][0])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"本地 {template_id}/template.json 解析失败: {exc}") from exc

    ts = now_ms()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, tenant_id),
        ).fetchone()

        if existing:
            apply_res = _apply_pulled_files_to_existing_template(
                conn, existing, pulled_map, disk_files, tenant_id=tenant_id, actor=actor
            )
            action = "updated" if apply_res["changed"] else "unchanged"
            rev_out = apply_res["revision"]
            ver_out = apply_res["templateVersion"]
            ov_cnt = apply_res["changedOverrides"]
            warns = apply_res["warnings"]
        else:
            # Template missing in DB: reconstruct full record from disk!
            final_title = str(
                manifest.get("templateName")
                or (tpl_json.get("meta") or {}).get("name")
                or template_id
            ).strip()
            asset_policy = str(
                manifest.get("assetPolicy")
                or (tpl_json.get("ngxTemplateMeta") or {}).get("assetPolicy")
                or (tpl_json.get("meta") or {}).get("assetPolicy")
                or "pure-glb"
            ).strip()
            if asset_policy not in {"pure-glb", "hybrid-3dgs-glb"}:
                asset_policy = "pure-glb"
            style_pack = str(
                manifest.get("stylePack")
                or (tpl_json.get("ngxTemplateMeta") or {}).get("stylePack")
                or ("campus-daynight-v1@1.0.0" if "campus" in template_id else "hvac-hud-v1@1.0.0")
            )
            glb_fname = str(
                manifest.get("glbFileName")
                or (tpl_json.get("ngxTemplateMeta") or {}).get("glbFileName")
                or ("shanxi_5th_hospital.glb" if "campus" in template_id else "tianjiao.glb")
            )
            tpl_ver = str(
                manifest.get("templateVersion")
                or (tpl_json.get("ngxTemplateMeta") or {}).get("templateVersion")
                or "1.0.0"
            )
            rev_out = max(1, int(manifest.get("templateRevision") or 1))
            ver_out = tpl_ver
            default_scene_id = "scene-sx5h-campus" if "campus" in template_id else "scene-chiller-unit"
            raw_sc3d = tpl_json.get("scene3d") or {
                "activeSceneId": default_scene_id,
                "lruMaxScenes": 2,
                "spatialProxies": [],
                "scenes": [
                    {
                        "id": default_scene_id,
                        "assetId": "template-root",
                        "name": final_title,
                        "modelType": "glb",
                        "splatUrl": "",
                        "modelUrl": f"/models/{glb_fname}",
                        "camera": {"position": [0.0, 12.0, 24.0], "target": [0.0, 1.2, 0.0], "fov": 45.0},
                        "spatialProxies": [],
                        "overlays": [],
                    }
                ],
            }
            cleaned_w, cleaned_sc3d, warns = _sanitize_template_widgets_and_scene3d(
                tpl_json.get("widgets") or [], raw_sc3d
            )
            text_files = {
                rel: content
                for rel, content in pulled_map.items()
                if rel not in {"template.json", "overrides-manifest.json"} and not rel.startswith("overrides/")
            }
            evolved_skills = list((tpl_json.get("ngxTemplateMeta") or {}).get("evolvedSkills") or [])
            if not evolved_skills and "SCENE-EVOLVED-SKILLS.json" in text_files:
                try:
                    parsed_ev = json.loads(text_files["SCENE-EVOLVED-SKILLS.json"])
                    if isinstance(parsed_ev, list):
                        evolved_skills = parsed_ev
                except Exception:
                    pass

            obj_bindings = tpl_json.get("objectBindings")
            if obj_bindings is None and "object-binding.json" in text_files:
                try:
                    parsed_ob = json.loads(text_files["object-binding.json"])
                    if isinstance(parsed_ob, dict) and isinstance(parsed_ob.get("meshBindings"), list):
                        obj_bindings = parsed_ob["meshBindings"]
                except Exception:
                    obj_bindings = None

            new_cfg: Dict[str, Any] = {
                "schemaVersion": str(tpl_json.get("schemaVersion") or "2.0.0"),
                "meta": {
                    **(tpl_json.get("meta") or {}),
                    "id": template_id,
                    "name": final_title,
                    "kind": "template",
                    "assetPolicy": asset_policy,
                    "readonly": True,
                    "revision": rev_out,
                    "description": str(
                        (tpl_json.get("meta") or {}).get("description") or f"从磁盘模板目录 {template_id} 自动恢复"
                    ),
                },
                "scope": {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"},
                "interfaces": copy.deepcopy(tpl_json.get("interfaces") or []),
                "runtime": copy.deepcopy(
                    tpl_json.get("runtime")
                    or {
                        "layout": {"mode": "grid", "cols": 24, "rowHeight": 32, "width": 1920, "height": 1080},
                        "dataMode": "real",
                        "activeSceneId": (cleaned_sc3d or {}).get("activeSceneId") or default_scene_id,
                    }
                ),
                "dataSources": {
                    "realBindings": [],
                    "roleBindings": {},
                    "demoSnapshotRef": "data/demo_snapshot.json",
                    "historyWindowMs": 7200000,
                    "timeOffsetMs": 0,
                },
                "scene3d": cleaned_sc3d or {},
                "widgets": cleaned_w or [],
                "ngxTemplateMeta": {
                    **(tpl_json.get("ngxTemplateMeta") or {}),
                    "templateVersion": tpl_ver,
                    "assetPolicy": asset_policy,
                    "stylePack": style_pack,
                    "packId": style_pack.split("@")[0],
                    "packVersion": style_pack.split("@")[1] if "@" in style_pack else "1.0.0",
                    "glbObjectKey": f"scene-template/{tenant_id}/{template_id}/{glb_fname}",
                    "glbFileName": glb_fname,
                    "hasModel": True,
                    "evolvedSkills": evolved_skills,
                    "textFiles": text_files,
                },
            }
            if obj_bindings is not None:
                new_cfg["objectBindings"] = copy.deepcopy(obj_bindings)

            conn.execute(
                """
                INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
                VALUES (?, ?, NULL, ?, 'template', 1, NULL, ?, ?, ?)
                """,
                (template_id, tenant_id, final_title, rev_out, json.dumps(new_cfg, ensure_ascii=False), ts),
            )
            ov_cnt = _sync_pulled_overrides_to_db(conn, template_id, tenant_id, pulled_map, disk_files, actor, ts)
            action = "restored_from_disk"

        # Refresh `manifest.json` baseline on disk so subsequent 3-way sync has exact lock hashes
        refreshed_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (template_id,)).fetchone()
        refreshed_ovs = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
            (template_id, tenant_id),
        ).fetchall()

    refreshed_files, _ = _build_authoritative_db_files(template_id, refreshed_row, refreshed_ovs)
    for rel_rf, txt_rf in refreshed_files.items():
        _write_text_if_changed(tpl_dir / rel_rf, txt_rf)

    return {
        "templateId": template_id,
        "direction": "files_to_db",
        "action": action,
        "revision": rev_out,
        "templateVersion": ver_out,
        "updatedCount": len(pulled_map) if action != "unchanged" else 0,
        "updatedFiles": sorted(pulled_map.keys()) if action != "unchanged" else [],
        "restoredOverrides": ov_cnt,
        "warnings": warns,
    }


def _sync_single_template_bidirectional(
    template_id: str,
    tenant_id: str,
    packs_root: Path,
    prefer: str = "safe",
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    """
    3-Way SHA-256 Lossless Bidirectional Reconciliation for an L1 Scene Template:
    - Uses `manifest.json` per-file `sha256` as the common ancestor (`BASE`).
    - Fast-forwards single-sided edits accurately regardless of `git checkout` timestamp resets.
    - Archives dual `.db.bak` + `.disk.bak` snapshots into `data/sync_backups/` on every true 2-sided conflict.
    - Holds conflicts safely when `prefer='safe'` (zero overwrite), or resolves with full rollback history when `prefer in {'newer', 'db', 'disk'}`.
    """
    eff_prefer = prefer if prefer in VALID_PREFER_MODES else "safe"
    tpl_dir = packs_root / template_id
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, tenant_id),
        ).fetchone()
        ov_rows = (
            conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
                (template_id, tenant_id),
            ).fetchall()
            if row
            else []
        )

    disk_exists = tpl_dir.is_dir() and any(
        (tpl_dir / f).is_file() for f in ("template.json", "manifest.json", "SKILL.md")
    )

    if row and not disk_exists:
        return export_template_to_disk(template_id, tenant_id=tenant_id, packs_root=packs_root, backup_overwritten=False)

    if disk_exists and not row:
        return _import_template_from_disk_dir(template_id, tpl_dir, tenant_id=tenant_id, actor=actor)

    if not row and not disk_exists:
        raise HTTPException(status_code=404, detail=f"Template '{template_id}' not found in DB or on disk")

    db_files, _ = _build_authoritative_db_files(template_id, row, ov_rows)
    disk_files = _collect_disk_pack_files(tpl_dir)
    base_map = _load_manifest_base_map(disk_files)
    db_updated_ms = int(row["updated_time"] or 0)

    batch_stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    backup_dir: Optional[str] = None

    written_to_disk: List[str] = []
    pulled_map: Dict[str, str] = {}
    held_conflicts: List[Dict[str, Any]] = []
    resolved_conflicts: List[Dict[str, Any]] = []
    preserved_base_entries: Dict[str, Dict[str, Any]] = {}

    all_keys = sorted((set(db_files.keys()) | set(disk_files.keys())) - {"manifest.json"})
    for rel in all_keys:
        db_content = db_files.get(rel)
        disk_entry = disk_files.get(rel)
        state = _classify_three_way_file(rel, db_content, disk_entry, base_map)

        if state == "in_sync":
            continue
        elif state == "db_only":
            assert db_content is not None
            if _write_text_if_changed(tpl_dir / rel, db_content):
                written_to_disk.append(rel)
        elif state == "disk_only":
            assert disk_entry is not None
            pulled_map[rel] = disk_entry[0]
        elif state == "db_ahead":
            # Only DB changed since last sync (`disk_sha == base_sha`) -> fast-forward DB -> Disk!
            assert db_content is not None
            if _write_text_if_changed(tpl_dir / rel, db_content):
                written_to_disk.append(rel)
        elif state == "disk_ahead":
            # Only Disk changed since last sync (`db_sha == base_sha`) -> fast-forward Disk -> DB!
            assert disk_entry is not None
            pulled_map[rel] = disk_entry[0]
        elif state == "conflict":
            assert db_content is not None and disk_entry is not None
            disk_content, disk_mtime_ms = disk_entry
            backup_dir = _archive_dual_backup(
                "templates",
                template_id,
                rel,
                db_content,
                disk_content,
                f"three_way_conflict_prefer_{eff_prefer}",
                batch_stamp,
            )
            if eff_prefer == "safe":
                # Hold conflict without overwriting either side! Keep old base entry in manifest so 3-way state persists.
                if rel in base_map:
                    preserved_base_entries[rel] = base_map[rel]
                held_conflicts.append({
                    "file": rel,
                    "reason": "both_modified_since_last_sync" if rel in base_map else "diverged_without_base_lock",
                    "dbSha256": _sha256_text(db_content),
                    "diskSha256": _sha256_text(disk_content),
                    "baseSha256": (base_map.get(rel) or {}).get("sha256"),
                    "backupDir": backup_dir,
                })
            else:
                choose_disk = (
                    True
                    if eff_prefer == "disk"
                    else (False if eff_prefer == "db" else (disk_mtime_ms > db_updated_ms + 1000))
                )
                winner = "disk" if choose_disk else "db"
                if choose_disk:
                    pulled_map[rel] = disk_content
                else:
                    if _write_text_if_changed(tpl_dir / rel, db_content):
                        written_to_disk.append(rel)
                resolved_conflicts.append({
                    "file": rel,
                    "winner": winner,
                    "backupDir": backup_dir,
                })

    db_apply_info: Dict[str, Any] = {
        "changed": False,
        "revision": int(row["revision"] or 1),
        "templateVersion": str((json.loads(row["configuration"] or "{}").get("ngxTemplateMeta") or {}).get("templateVersion") or "1.0.0"),
        "changedOverrides": 0,
        "warnings": [],
    }
    if pulled_map:
        with get_conn() as conn:
            fresh_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (template_id,)).fetchone()
            db_apply_info = _apply_pulled_files_to_existing_template(
                conn, fresh_row, pulled_map, disk_files, tenant_id=tenant_id, actor=actor
            )

    # Refresh authoritative derived files on disk when DB was updated by pull (e.g. `template.json` normalized) AND update `manifest.json`
    with get_conn() as conn:
        refreshed_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (template_id,)).fetchone()
        refreshed_ovs = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
            (template_id, tenant_id),
        ).fetchall()

    held_conflict_files = {c["file"] for c in held_conflicts}
    refreshed_files, _ = _build_authoritative_db_files(
        template_id,
        refreshed_row,
        refreshed_ovs,
        preserved_base_entries=preserved_base_entries,
    )
    if pulled_map:
        for rel_rf, txt_rf in refreshed_files.items():
            if rel_rf != "manifest.json" and rel_rf not in held_conflict_files:
                if _write_text_if_changed(tpl_dir / rel_rf, txt_rf) and rel_rf not in pulled_map:
                    written_to_disk.append(rel_rf)

    manifest_needs_update = bool(
        written_to_disk
        or pulled_map
        or "manifest.json" not in disk_files
        or not held_conflicts and any(
            (base_map.get(k) or {}).get("sha256") != _sha256_text(v)
            for k, v in refreshed_files.items()
            if k != "manifest.json"
        )
    )
    if manifest_needs_update:
        if _write_text_if_changed(tpl_dir / "manifest.json", refreshed_files["manifest.json"]):
            written_to_disk.append("manifest.json")

    if held_conflicts:
        action = "conflict_held"
    elif written_to_disk or pulled_map:
        action = "synced"
    else:
        action = "in_sync"

    out: Dict[str, Any] = {
        "templateId": template_id,
        "direction": "bidirectional",
        "prefer": eff_prefer,
        "action": action,
        "revision": db_apply_info["revision"],
        "templateVersion": db_apply_info["templateVersion"],
        "writtenToDiskCount": len(written_to_disk),
        "writtenToDiskFiles": sorted(set(written_to_disk)),
        "pulledToDbCount": len(pulled_map),
        "pulledToDbFiles": sorted(pulled_map.keys()),
        "conflictCount": len(held_conflicts),
        "conflicts": held_conflicts,
        "resolvedConflictCount": len(resolved_conflicts),
        "resolvedConflicts": resolved_conflicts,
        "warnings": db_apply_info["warnings"],
    }
    if backup_dir:
        out["backupDir"] = backup_dir
    return out


def sync_all_templates(
    mode: str = "bidirectional",
    tenant_id: str = "tenant-001",
    template_id: Optional[str] = None,
    prefer: str = "safe",
    packs_root: Optional[Path] = None,
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    """
    Synchronize L1 templates between SQLite DB and `<packs_root>/<template_id>/` with zero data loss.
    - `mode="bidirectional"`: 3-way SHA-256 merge (`prefer="safe"` holds concurrent 2-sided conflicts with backups; `"newer"|"db"|"disk"` resolves with backups + DB revision history).
    - `mode="db_to_files"`: writes DB templates out to disk (backing up any unsynced disk edits first).
    - `mode="files_to_db"`: imports/restores disk templates into DB (recording `dashboard_revision` + bumping `revision`).
    """
    eff_mode = mode if mode in {"bidirectional", "db_to_files", "files_to_db"} else "bidirectional"
    eff_prefer = prefer if prefer in VALID_PREFER_MODES else "safe"
    root = packs_root or get_template_packs_root()
    root.mkdir(parents=True, exist_ok=True)

    with get_conn() as conn:
        db_ids = {
            r["id"]
            for r in conn.execute(
                "SELECT id FROM dashboard WHERE tenant_id = ? AND kind = 'template'",
                (tenant_id,),
            ).fetchall()
        }

    disk_ids = {
        d.name
        for d in root.iterdir()
        if d.is_dir()
        and not d.name.startswith(".")
        and any((d / f).is_file() for f in ("template.json", "manifest.json", "SKILL.md"))
    }

    if template_id:
        target_ids = [template_id]
    elif eff_mode == "db_to_files":
        target_ids = sorted(db_ids)
    elif eff_mode == "files_to_db":
        target_ids = sorted(disk_ids)
    else:
        target_ids = sorted(db_ids | disk_ids)

    results: List[Dict[str, Any]] = []
    total_conflicts = 0
    for tid in target_ids:
        if eff_mode == "db_to_files":
            results.append(export_template_to_disk(tid, tenant_id=tenant_id, packs_root=root))
        elif eff_mode == "files_to_db":
            results.append(_import_template_from_disk_dir(tid, root / tid, tenant_id=tenant_id, actor=actor))
        else:
            r_item = _sync_single_template_bidirectional(
                tid, tenant_id=tenant_id, packs_root=root, prefer=eff_prefer, actor=actor
            )
            total_conflicts += int(r_item.get("conflictCount") or 0)
            results.append(r_item)

    return {
        "ok": True,
        "scope": "templates",
        "mode": eff_mode,
        "prefer": eff_prefer,
        "packsRoot": str(root),
        "syncedCount": len(results),
        "conflictCount": total_conflicts,
        "results": results,
    }


def get_template_sync_status(
    tenant_id: str = "tenant-001",
    packs_root: Optional[Path] = None,
) -> Dict[str, Any]:
    root = packs_root or get_template_packs_root()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM dashboard WHERE tenant_id = ? AND kind = 'template' ORDER BY id ASC",
            (tenant_id,),
        ).fetchall()
        db_map = {r["id"]: r for r in rows}
        ov_map: Dict[str, List[Any]] = {}
        for r in rows:
            ov_map[r["id"]] = conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
                (r["id"], tenant_id),
            ).fetchall()

    disk_dirs: Dict[str, Path] = {}
    if root.is_dir():
        for d in sorted(root.iterdir()):
            if d.is_dir() and not d.name.startswith(".") and any(
                (d / f).is_file() for f in ("template.json", "manifest.json", "SKILL.md")
            ):
                disk_dirs[d.name] = d

    items: List[Dict[str, Any]] = []
    for tid in sorted(set(db_map.keys()) | set(disk_dirs.keys())):
        in_db = tid in db_map
        in_disk = tid in disk_dirs
        if in_db and not in_disk:
            items.append({
                "templateId": tid,
                "title": db_map[tid]["title"],
                "revision": db_map[tid]["revision"],
                "status": "db_only",
                "inDb": True,
                "inDisk": False,
            })
        elif in_disk and not in_db:
            disk_files = _collect_disk_pack_files(disk_dirs[tid])
            items.append({
                "templateId": tid,
                "title": tid,
                "status": "disk_only",
                "inDb": False,
                "inDisk": True,
                "diskFileCount": len(disk_files),
            })
        else:
            db_files, _ = _build_authoritative_db_files(tid, db_map[tid], ov_map[tid])
            disk_files = _collect_disk_pack_files(disk_dirs[tid])
            base_map = _load_manifest_base_map(disk_files)

            db_only_files: List[str] = []
            disk_only_files: List[str] = []
            db_ahead_files: List[str] = []
            disk_ahead_files: List[str] = []
            conflict_files: List[str] = []

            for k in sorted((set(db_files.keys()) | set(disk_files.keys())) - {"manifest.json"}):
                st = _classify_three_way_file(k, db_files.get(k), disk_files.get(k), base_map)
                if st == "db_only":
                    db_only_files.append(k)
                elif st == "disk_only":
                    disk_only_files.append(k)
                elif st == "db_ahead":
                    db_ahead_files.append(k)
                elif st == "disk_ahead":
                    disk_ahead_files.append(k)
                elif st == "conflict":
                    conflict_files.append(k)

            diff_files = sorted(db_ahead_files + disk_ahead_files + conflict_files)
            if conflict_files:
                status = "conflict"
            elif db_only_files or disk_only_files or diff_files:
                status = "diverged"
            else:
                status = "in_sync"

            items.append({
                "templateId": tid,
                "title": db_map[tid]["title"],
                "revision": db_map[tid]["revision"],
                "status": status,
                "inDb": True,
                "inDisk": True,
                "dbFileCount": len(db_files),
                "diskFileCount": len(disk_files),
                "dbOnlyFiles": db_only_files,
                "diskOnlyFiles": disk_only_files,
                "dbAheadFiles": db_ahead_files,
                "diskAheadFiles": disk_ahead_files,
                "conflictFiles": conflict_files,
                "diffFiles": diff_files,
            })

    return {
        "packsRoot": str(root),
        "totalTemplates": len(items),
        "items": items,
    }


def safe_auto_export_template(template_id: str, tenant_id: str = "tenant-001") -> None:
    """
    Safe 3-way export hook after template mutations in DB:
    Uses `bidirectional` with `prefer='safe'` so if a developer concurrently edited a different file
    or even the same file on disk, local disk edits are NEVER silently clobbered!
    """
    if os.environ.get("DISABLE_TEMPLATE_DISK_SYNC") == "1":
        return
    try:
        _sync_single_template_bidirectional(
            template_id,
            tenant_id=tenant_id,
            packs_root=get_template_packs_root(),
            prefer="safe",
            actor="auto-sync-hook",
        )
    except Exception:
        pass


# ==============================================================================
# 2. L2 Customer Scene Instance Bidirectional Sync (`data/instance-packs/<id>/`)
# ==============================================================================

INSTANCE_SYNCED_ATTR_KEYS = ("sceneBindings", "sceneWidgets", "sceneJumps")


def _build_authoritative_instance_db_files(
    instance_id: str,
    row: Any,
    ov_rows: List[Any],
    attr_rows: List[Any],
    preserved_base_entries: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    cfg = json.loads(row["configuration"] or "{}")
    revision = int(row["revision"] or 1)

    attr_map: Dict[str, Any] = {}
    kb_map: Dict[str, Any] = {}
    for ar in attr_rows:
        akey = ar["attribute_key"]
        val = extract_typed_value(ar)
        if akey == "instanceKnowledgeFiles" and isinstance(val, dict):
            kb_map = val
        elif akey in INSTANCE_SYNCED_ATTR_KEYS:
            attr_map[akey] = val

    file_map: Dict[str, str] = {
        "instance.json": json.dumps(
            {
                "id": instance_id,
                "title": row["title"],
                "customerId": row["customer_id"],
                "sourceTemplateId": row["source_template_id"],
                "revision": revision,
                "configuration": cfg,
            },
            ensure_ascii=False,
            indent=2,
        ),
        "attributes.json": json.dumps(attr_map, ensure_ascii=False, indent=2),
    }

    if kb_map:
        kb_index: Dict[str, Dict[str, Any]] = {}
        for fname, meta in sorted(kb_map.items()):
            clean_name = str(fname).replace("\\", "/").lstrip("/")
            if not _is_safe_rel_path(clean_name):
                continue
            rel_kb = f"knowledge/{clean_name}"
            if isinstance(meta, dict):
                file_map[rel_kb] = str(meta.get("content") or "")
                kb_index[clean_name] = {k: v for k, v in meta.items() if k != "content"}
            elif isinstance(meta, str):
                file_map[rel_kb] = meta
                kb_index[clean_name] = {"custom": True}
        file_map["knowledge-manifest.json"] = json.dumps(kb_index, ensure_ascii=False, indent=2)

    if ov_rows:
        ov_manifest_list: List[Dict[str, Any]] = []
        for ov in ov_rows:
            raw_fp = str(ov["file_path"] or f"overrides/{ov['id']}.js").lstrip("/")
            arc_fp = raw_fp if raw_fp.startswith("overrides/") else f"overrides/{Path(raw_fp).name}"
            file_map[arc_fp] = str(ov["source_code"] or "")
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
        file_map["overrides-manifest.json"] = json.dumps(ov_manifest_list, ensure_ascii=False, indent=2)

    preserved = preserved_base_entries or {}
    manifest_files: List[Dict[str, Any]] = []
    for rel in sorted(set(file_map.keys()) | set(preserved.keys())):
        if rel in preserved:
            manifest_files.append(preserved[rel])
        else:
            text = file_map[rel]
            manifest_files.append({
                "name": rel,
                "bytes": len(text.encode("utf-8")),
                "sha256": _sha256_text(text),
            })

    manifest_obj = {
        "packageFormat": "idt-twin-instance-pack/v1",
        "instanceId": instance_id,
        "instanceTitle": row["title"],
        "customerId": row["customer_id"],
        "sourceTemplateId": row["source_template_id"],
        "instanceRevision": revision,
        "updatedTime": int(row["updated_time"] or now_ms()),
        "syncedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
        "files": manifest_files,
    }
    file_map["manifest.json"] = json.dumps(manifest_obj, ensure_ascii=False, indent=2)
    return file_map, manifest_obj


def _apply_pulled_files_to_instance_db(
    conn: Any,
    existing_row: Optional[Any],
    instance_id: str,
    pulled_map: Dict[str, str],
    all_disk_files: Dict[str, Tuple[str, int]],
    tenant_id: str,
    actor: str,
) -> Dict[str, Any]:
    ts = now_ms()
    changed = False
    rev_out = int(existing_row["revision"] or 1) if existing_row else 1

    if existing_row is None:
        if "instance.json" not in all_disk_files:
            raise HTTPException(status_code=400, detail=f"本地实例包 '{instance_id}' 缺少 instance.json，无法恢复")
        inst_doc = json.loads(all_disk_files["instance.json"][0])
        cfg = inst_doc.get("configuration") or {}
        for sc in (cfg.get("scene3d") or {}).get("scenes") or []:
            if isinstance(sc, dict):
                sc["spatialProxies"] = []
        title = str(inst_doc.get("title") or instance_id).strip()
        cust_id = inst_doc.get("customerId") or "customer-001"
        src_tpl = inst_doc.get("sourceTemplateId")
        rev_out = max(1, int(inst_doc.get("revision") or 1))
        conn.execute(
            """
            INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, ?, ?, ?, 'instance', 0, ?, ?, ?, ?)
            """,
            (instance_id, tenant_id, cust_id, title, src_tpl, rev_out, json.dumps(cfg, ensure_ascii=False), ts),
        )
        changed = True
    elif "instance.json" in pulled_map:
        before_str = existing_row["configuration"] or "{}"
        inst_doc = json.loads(pulled_map["instance.json"])
        new_cfg = inst_doc.get("configuration") or json.loads(before_str)
        for sc in (new_cfg.get("scene3d") or {}).get("scenes") or []:
            if isinstance(sc, dict):
                sc["spatialProxies"] = []
        new_title = str(inst_doc.get("title") or existing_row["title"]).strip()
        if json.dumps(new_cfg, sort_keys=True, ensure_ascii=False) != json.dumps(json.loads(before_str), sort_keys=True, ensure_ascii=False) or new_title != existing_row["title"]:
            rev_out = int(existing_row["revision"] or 1) + 1
            new_cfg.setdefault("meta", {})["revision"] = rev_out
            conn.execute(
                "UPDATE dashboard SET title = ?, revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
                (new_title, rev_out, json.dumps(new_cfg, ensure_ascii=False), ts, instance_id),
            )
            conn.execute(
                """
                INSERT INTO dashboard_revision (id, dashboard_id, revision, patch_json, snapshot_before, actor, summary, created_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"rev-{uuid.uuid4().hex[:12]}",
                    instance_id,
                    rev_out,
                    json.dumps([{"op": "instance-disk-sync-pull"}], ensure_ascii=False),
                    before_str,
                    actor,
                    f"本地实例包双向同步拉取 instance.json (r{rev_out})",
                    ts,
                ),
            )
            changed = True

    if "attributes.json" in pulled_map or existing_row is None and "attributes.json" in all_disk_files:
        raw_attr = pulled_map.get("attributes.json") or all_disk_files["attributes.json"][0]
        try:
            attr_doc = json.loads(raw_attr)
            if isinstance(attr_doc, dict):
                for akey, aval in attr_doc.items():
                    if akey in INSTANCE_SYNCED_ATTR_KEYS:
                        typed = split_typed_value(aval)
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO attribute_kv
                            (entity_type, entity_id, attribute_type, attribute_key, bool_v, str_v, long_v, dbl_v, json_v, last_update_ts)
                            VALUES ('ASSET', ?, 'SERVER_SCOPE', ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                instance_id,
                                akey,
                                typed["bool_v"],
                                typed["str_v"],
                                typed["long_v"],
                                typed["dbl_v"],
                                typed["json_v"],
                                ts,
                            ),
                        )
                        changed = True
        except Exception:
            pass

    pulled_kb_files = [k for k in pulled_map if k.startswith("knowledge/")]
    if pulled_kb_files or "knowledge-manifest.json" in pulled_map:
        kb_row = conn.execute(
            "SELECT * FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE' AND attribute_key = 'instanceKnowledgeFiles'",
            (instance_id,),
        ).fetchone()
        kb_map = extract_typed_value(kb_row) if kb_row else {}
        if not isinstance(kb_map, dict):
            kb_map = {}

        kb_manifest: Dict[str, Any] = {}
        kb_m_src = pulled_map.get("knowledge-manifest.json") or (
            all_disk_files["knowledge-manifest.json"][0] if "knowledge-manifest.json" in all_disk_files else None
        )
        if kb_m_src:
            try:
                kb_manifest = json.loads(kb_m_src)
            except Exception:
                kb_manifest = {}

        for rel_kb in pulled_kb_files:
            sub_name = rel_kb[len("knowledge/") :]
            prev_entry = kb_map.get(sub_name) if isinstance(kb_map.get(sub_name), dict) else {}
            m_meta = kb_manifest.get(sub_name) if isinstance(kb_manifest.get(sub_name), dict) else {}
            kb_map[sub_name] = {
                **prev_entry,
                **m_meta,
                "content": pulled_map[rel_kb],
                "updatedAt": ts,
            }
            if "custom" not in kb_map[sub_name]:
                kb_map[sub_name]["custom"] = True

        typed_kb = split_typed_value(kb_map)
        conn.execute(
            """
            INSERT OR REPLACE INTO attribute_kv
            (entity_type, entity_id, attribute_type, attribute_key, bool_v, str_v, long_v, dbl_v, json_v, last_update_ts)
            VALUES ('ASSET', ?, 'SERVER_SCOPE', 'instanceKnowledgeFiles', ?, ?, ?, ?, ?, ?)
            """,
            (
                instance_id,
                typed_kb["bool_v"],
                typed_kb["str_v"],
                typed_kb["long_v"],
                typed_kb["dbl_v"],
                typed_kb["json_v"],
                ts,
            ),
        )
        changed = True

    ov_cnt = _sync_pulled_overrides_to_db(conn, instance_id, tenant_id, pulled_map, all_disk_files, actor, ts)
    if ov_cnt > 0:
        changed = True

    return {"changed": changed, "revision": rev_out, "changedOverrides": ov_cnt}


def sync_single_instance_bidirectional(
    instance_id: str,
    tenant_id: str = "tenant-001",
    packs_root: Optional[Path] = None,
    prefer: str = "safe",
    actor: str = "disk-sync",
    mode: str = "bidirectional",
) -> Dict[str, Any]:
    eff_prefer = prefer if prefer in VALID_PREFER_MODES else "safe"
    root = packs_root or get_instance_packs_root()
    inst_dir = root / instance_id

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'instance'",
            (instance_id, tenant_id),
        ).fetchone()
        ov_rows = (
            conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
                (instance_id, tenant_id),
            ).fetchall()
            if row
            else []
        )
        attr_rows = (
            conn.execute(
                "SELECT * FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'",
                (instance_id,),
            ).fetchall()
            if row
            else []
        )

    disk_files = _collect_disk_pack_files(inst_dir)
    disk_exists = "instance.json" in disk_files or "manifest.json" in disk_files

    if not row and not disk_exists:
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' not found in DB or on disk")

    if mode == "db_to_files" or (row and not disk_exists):
        if not row:
            return {"instanceId": instance_id, "direction": "db_to_files", "action": "skipped_missing_db"}
        file_map, _ = _build_authoritative_instance_db_files(instance_id, row, ov_rows, attr_rows)
        base_map = _load_manifest_base_map(disk_files)
        batch_stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
        backup_dir: Optional[str] = None
        written: List[str] = []
        for rel, text in sorted(file_map.items()):
            if rel != "manifest.json" and rel in disk_files and disk_files[rel][0] != text:
                bsha = (base_map.get(rel) or {}).get("sha256")
                if not bsha or _sha256_text(disk_files[rel][0]) != bsha:
                    backup_dir = _archive_dual_backup(
                        "instances", instance_id, rel, text, disk_files[rel][0], "instance_db_to_files", batch_stamp
                    )
            if _write_text_if_changed(inst_dir / rel, text):
                written.append(rel)
        res = {
            "instanceId": instance_id,
            "direction": "db_to_files",
            "dir": str(inst_dir),
            "writtenCount": len(written),
            "writtenFiles": written,
        }
        if backup_dir:
            res["backupDir"] = backup_dir
        return res

    if mode == "files_to_db" or (disk_exists and not row):
        pulled_all = {k: v[0] for k, v in disk_files.items() if k != "manifest.json"}
        with get_conn() as conn:
            apply_res = _apply_pulled_files_to_instance_db(
                conn, row, instance_id, pulled_all, disk_files, tenant_id=tenant_id, actor=actor
            )
            ref_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (instance_id,)).fetchone()
            ref_ovs = conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
                (instance_id, tenant_id),
            ).fetchall()
            ref_attrs = conn.execute(
                "SELECT * FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'",
                (instance_id,),
            ).fetchall()
        ref_files, _ = _build_authoritative_instance_db_files(instance_id, ref_row, ref_ovs, ref_attrs)
        for rel_rf, txt_rf in ref_files.items():
            _write_text_if_changed(inst_dir / rel_rf, txt_rf)
        return {
            "instanceId": instance_id,
            "direction": "files_to_db",
            "action": "restored_from_disk" if row is None else ("updated" if apply_res["changed"] else "unchanged"),
            "revision": apply_res["revision"],
            "updatedCount": len(pulled_all) if apply_res["changed"] else 0,
        }

    # Full 3-way bidirectional reconciliation for L2 instance
    assert row is not None
    db_files, _ = _build_authoritative_instance_db_files(instance_id, row, ov_rows, attr_rows)
    base_map = _load_manifest_base_map(disk_files)
    db_updated_ms = int(row["updated_time"] or 0)
    batch_stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    backup_dir = None

    written_to_disk: List[str] = []
    pulled_map: Dict[str, str] = {}
    held_conflicts: List[Dict[str, Any]] = []
    preserved_base: Dict[str, Dict[str, Any]] = {}

    for rel in sorted((set(db_files.keys()) | set(disk_files.keys())) - {"manifest.json"}):
        db_content = db_files.get(rel)
        disk_entry = disk_files.get(rel)
        st = _classify_three_way_file(rel, db_content, disk_entry, base_map)
        if st == "in_sync":
            continue
        elif st in {"db_only", "db_ahead"}:
            assert db_content is not None
            if _write_text_if_changed(inst_dir / rel, db_content):
                written_to_disk.append(rel)
        elif st in {"disk_only", "disk_ahead"}:
            assert disk_entry is not None
            pulled_map[rel] = disk_entry[0]
        elif st == "conflict":
            assert db_content is not None and disk_entry is not None
            disk_content, disk_mtime_ms = disk_entry
            backup_dir = _archive_dual_backup(
                "instances", instance_id, rel, db_content, disk_content, f"instance_conflict_{eff_prefer}", batch_stamp
            )
            if eff_prefer == "safe":
                if rel in base_map:
                    preserved_base[rel] = base_map[rel]
                held_conflicts.append({"file": rel, "backupDir": backup_dir})
            else:
                choose_disk = (
                    True
                    if eff_prefer == "disk"
                    else (False if eff_prefer == "db" else (disk_mtime_ms > db_updated_ms + 1000))
                )
                if choose_disk:
                    pulled_map[rel] = disk_content
                elif _write_text_if_changed(inst_dir / rel, db_content):
                    written_to_disk.append(rel)

    if pulled_map:
        with get_conn() as conn:
            fresh_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (instance_id,)).fetchone()
            _apply_pulled_files_to_instance_db(
                conn, fresh_row, instance_id, pulled_map, disk_files, tenant_id=tenant_id, actor=actor
            )

    with get_conn() as conn:
        ref_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (instance_id,)).fetchone()
        ref_ovs = conn.execute(
            "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
            (instance_id, tenant_id),
        ).fetchall()
        ref_attrs = conn.execute(
            "SELECT * FROM attribute_kv WHERE entity_type = 'ASSET' AND entity_id = ? AND attribute_type = 'SERVER_SCOPE'",
            (instance_id,),
        ).fetchall()
    held_inst_conflicts = {c["file"] for c in held_conflicts}
    ref_files, _ = _build_authoritative_instance_db_files(
        instance_id, ref_row, ref_ovs, ref_attrs, preserved_base_entries=preserved_base
    )
    if pulled_map:
        for rel_rf, txt_rf in ref_files.items():
            if rel_rf != "manifest.json" and rel_rf not in held_inst_conflicts:
                if _write_text_if_changed(inst_dir / rel_rf, txt_rf) and rel_rf not in pulled_map:
                    written_to_disk.append(rel_rf)
    if written_to_disk or pulled_map or "manifest.json" not in disk_files:
        if _write_text_if_changed(inst_dir / "manifest.json", ref_files["manifest.json"]):
            written_to_disk.append("manifest.json")

    return {
        "instanceId": instance_id,
        "direction": "bidirectional",
        "prefer": eff_prefer,
        "action": "conflict_held" if held_conflicts else ("synced" if (written_to_disk or pulled_map) else "in_sync"),
        "writtenToDiskCount": len(written_to_disk),
        "writtenToDiskFiles": sorted(set(written_to_disk)),
        "pulledToDbCount": len(pulled_map),
        "pulledToDbFiles": sorted(pulled_map.keys()),
        "conflictCount": len(held_conflicts),
        "conflicts": held_conflicts,
    }


def sync_all_instances(
    mode: str = "bidirectional",
    tenant_id: str = "tenant-001",
    instance_id: Optional[str] = None,
    prefer: str = "safe",
    packs_root: Optional[Path] = None,
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    eff_mode = mode if mode in {"bidirectional", "db_to_files", "files_to_db"} else "bidirectional"
    eff_prefer = prefer if prefer in VALID_PREFER_MODES else "safe"
    root = packs_root or get_instance_packs_root()
    root.mkdir(parents=True, exist_ok=True)

    with get_conn() as conn:
        db_ids = {
            r["id"]
            for r in conn.execute(
                "SELECT id FROM dashboard WHERE tenant_id = ? AND kind = 'instance'",
                (tenant_id,),
            ).fetchall()
        }
    disk_ids = {
        d.name
        for d in root.iterdir()
        if d.is_dir() and not d.name.startswith(".") and any((d / f).is_file() for f in ("instance.json", "manifest.json"))
    }

    if instance_id:
        target_ids = [instance_id]
    elif eff_mode == "db_to_files":
        target_ids = sorted(db_ids)
    elif eff_mode == "files_to_db":
        target_ids = sorted(disk_ids)
    else:
        target_ids = sorted(db_ids | disk_ids)

    results = [
        sync_single_instance_bidirectional(
            iid, tenant_id=tenant_id, packs_root=root, prefer=eff_prefer, actor=actor, mode=eff_mode
        )
        for iid in target_ids
    ]
    return {
        "ok": True,
        "scope": "instances",
        "mode": eff_mode,
        "prefer": eff_prefer,
        "packsRoot": str(root),
        "syncedCount": len(results),
        "conflictCount": sum(int(r.get("conflictCount") or 0) for r in results),
        "results": results,
    }
