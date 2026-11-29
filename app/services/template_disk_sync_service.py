from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.db import BASE_DIR, get_conn, now_ms

WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR") or BASE_DIR.parent)
NGX_REPO_DIR = Path(os.environ.get("NGX_REPO_DIR") or (WORKSPACE_DIR / "3d-ngx"))
DEFAULT_PACKS_DIR = NGX_REPO_DIR / "apps" / "web" / "public" / "template-packs"

SYNCABLE_TEXT_EXTS = {".md", ".json", ".txt", ".css", ".js", ".svg", ".html"}
EXCLUDED_FILENAMES = {".DS_Store", "Thumbs.db"}


def get_template_packs_root() -> Path:
    env_dir = os.environ.get("TEMPLATE_PACKS_DIR")
    if env_dir:
        return Path(env_dir)
    if NGX_REPO_DIR.exists():
        return DEFAULT_PACKS_DIR
    return BASE_DIR / "data" / "template-packs"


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


def _collect_disk_template_files(tpl_dir: Path) -> Dict[str, Tuple[str, int]]:
    """Return `{rel_path: (content, mtime_ms)}` for all text files under `tpl_dir`."""
    out: Dict[str, Tuple[str, int]] = {}
    if not tpl_dir.is_dir():
        return out
    for fp in sorted(tpl_dir.rglob("*")):
        if not fp.is_file():
            continue
        if fp.name in EXCLUDED_FILENAMES or fp.name.startswith("."):
            continue
        if fp.suffix.lower() not in SYNCABLE_TEXT_EXTS:
            continue
        rel = fp.relative_to(tpl_dir).as_posix()
        if not _is_safe_rel_path(rel):
            continue
        try:
            text = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        mtime_ms = int(fp.stat().st_mtime * 1000)
        out[rel] = (text, mtime_ms)
    return out


def _build_authoritative_db_files(
    template_id: str,
    row: Any,
    ov_rows: List[Any],
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Build the complete on-disk file map for a template row in SQLite."""
    from app.routers.tb_energy_ngx import _merged_template_text_files
    from app.services.template_package_service import _build_portable_contract_fallbacks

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

    merged_texts = _merged_template_text_files(template_id, row, cfg)
    merged_texts.pop("manifest.json", None)

    fallbacks = _build_portable_contract_fallbacks(template_id, row["title"], cfg, style_pack, asset_policy)
    merged_texts["template.json"] = fallbacks["template.json"]
    for k, v in fallbacks.items():
        merged_texts.setdefault(k, v)

    file_map: Dict[str, str] = {}
    for k, v in merged_texts.items():
        rel = k.replace("\\", "/").lstrip("/")
        if _is_safe_rel_path(rel):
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

    manifest_files = [
        {
            "name": rel,
            "bytes": len(text.encode("utf-8")),
            "sha256": _sha256_text(text),
        }
        for rel, text in sorted(file_map.items())
    ]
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


def export_template_to_disk(
    template_id: str,
    tenant_id: str = "tenant-001",
    packs_root: Optional[Path] = None,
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

    file_map, manifest_obj = _build_authoritative_db_files(template_id, row, ov_rows)
    tpl_dir = root / template_id
    tpl_dir.mkdir(parents=True, exist_ok=True)

    written: List[str] = []
    skipped: List[str] = []
    for rel, text in sorted(file_map.items()):
        if _write_text_if_changed(tpl_dir / rel, text):
            written.append(rel)
        else:
            skipped.append(rel)

    return {
        "templateId": template_id,
        "direction": "db_to_files",
        "dir": str(tpl_dir),
        "totalFiles": len(file_map),
        "writtenCount": len(written),
        "writtenFiles": written,
        "unchangedCount": len(skipped),
        "templateVersion": manifest_obj["templateVersion"],
    }


def _import_template_from_disk_dir(
    template_id: str,
    tpl_dir: Path,
    tenant_id: str = "tenant-001",
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    """Import or restore a template into SQLite DB from `<packs_root>/<template_id>/`."""
    disk_files = _collect_disk_template_files(tpl_dir)
    if not disk_files:
        return {"templateId": template_id, "direction": "files_to_db", "action": "skipped_empty"}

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
        except Exception:
            tpl_json = {}

    text_files: Dict[str, str] = {}
    for rel, (content, _mtime) in disk_files.items():
        if rel in {"manifest.json", "overrides-manifest.json"} or rel.startswith("overrides/"):
            continue
        text_files[rel] = content

    ts = now_ms()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM dashboard WHERE id = ? AND tenant_id = ? AND kind = 'template'",
            (template_id, tenant_id),
        ).fetchone()

        if existing:
            cfg = json.loads(existing["configuration"] or "{}")
            meta = cfg.setdefault("meta", {})
            extra = cfg.setdefault("ngxTemplateMeta", {})
            saved_texts = dict(extra.get("textFiles") or {})

            updated_files: List[str] = []
            for rel, content in text_files.items():
                if saved_texts.get(rel) != content:
                    saved_texts[rel] = content
                    updated_files.append(rel)

            if tpl_json:
                if isinstance(tpl_json.get("widgets"), list):
                    cleaned_w = copy.deepcopy(tpl_json["widgets"])
                    for w in cleaned_w:
                        if isinstance(w, dict):
                            w["dataSourceIds"] = []
                            if isinstance(w.get("props"), dict):
                                w["props"].pop("entityId", None)
                    cfg["widgets"] = cleaned_w
                if isinstance(tpl_json.get("interfaces"), list):
                    cfg["interfaces"] = copy.deepcopy(tpl_json["interfaces"])
                if isinstance(tpl_json.get("scene3d"), dict):
                    sc3d = copy.deepcopy(tpl_json["scene3d"])
                    for sc in sc3d.get("scenes") or []:
                        if isinstance(sc, dict):
                            sc["spatialProxies"] = []
                    cfg["scene3d"] = sc3d

            extra["textFiles"] = saved_texts
            new_title = str(
                manifest.get("templateName")
                or (tpl_json.get("meta") or {}).get("name")
                or existing["title"]
            ).strip()
            meta["name"] = new_title

            if not updated_files and new_title == existing["title"]:
                return {
                    "templateId": template_id,
                    "direction": "files_to_db",
                    "action": "unchanged",
                    "updatedCount": 0,
                }

            next_rev = int(existing["revision"] or 1) + 1
            meta["revision"] = next_rev
            conn.execute(
                "UPDATE dashboard SET title = ?, revision = ?, configuration = ?, updated_time = ? WHERE id = ?",
                (new_title, next_rev, json.dumps(cfg, ensure_ascii=False), ts, template_id),
            )
            action = "updated"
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
            rev = max(1, int(manifest.get("templateRevision") or 1))
            default_scene_id = "scene-sx5h-campus" if "campus" in template_id else "scene-chiller-unit"
            scene3d = copy.deepcopy(
                tpl_json.get("scene3d")
                or {
                    "activeSceneId": default_scene_id,
                    "lruMaxScenes": 2,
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
            )
            for sc in scene3d.get("scenes") or []:
                if isinstance(sc, dict):
                    sc["spatialProxies"] = []

            widgets = copy.deepcopy(tpl_json.get("widgets") or [])
            for w in widgets:
                if isinstance(w, dict):
                    w["dataSourceIds"] = []
                    if isinstance(w.get("props"), dict):
                        w["props"].pop("entityId", None)

            new_cfg: Dict[str, Any] = {
                "schemaVersion": str(tpl_json.get("schemaVersion") or "2.0.0"),
                "meta": {
                    **(tpl_json.get("meta") or {}),
                    "id": template_id,
                    "name": final_title,
                    "kind": "template",
                    "assetPolicy": asset_policy,
                    "readonly": True,
                    "revision": rev,
                    "description": str((tpl_json.get("meta") or {}).get("description") or f"从磁盘模板目录 {template_id} 自动恢复"),
                },
                "scope": {"siteId": None, "siteName": None, "rootAssetId": None, "regionLabel": "全区总览"},
                "interfaces": copy.deepcopy(tpl_json.get("interfaces") or []),
                "runtime": copy.deepcopy(
                    tpl_json.get("runtime")
                    or {
                        "layout": {"mode": "grid", "cols": 24, "rowHeight": 32, "width": 1920, "height": 1080},
                        "dataMode": "real",
                        "activeSceneId": scene3d.get("activeSceneId") or default_scene_id,
                    }
                ),
                "dataSources": {
                    "realBindings": [],
                    "roleBindings": {},
                    "demoSnapshotRef": "data/demo_snapshot.json",
                    "historyWindowMs": 7200000,
                    "timeOffsetMs": 0,
                },
                "scene3d": scene3d,
                "widgets": widgets,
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
                    "textFiles": text_files,
                },
            }
            if tpl_json.get("objectBindings") is not None:
                new_cfg["objectBindings"] = copy.deepcopy(tpl_json["objectBindings"])

            conn.execute(
                """
                INSERT INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
                VALUES (?, ?, NULL, ?, 'template', 1, NULL, ?, ?, ?)
                """,
                (template_id, tenant_id, final_title, rev, json.dumps(new_cfg, ensure_ascii=False), ts),
            )
            updated_files = sorted(text_files.keys())
            action = "restored_from_disk"

        # Restore L2 overrides if present on disk
        restored_ov = 0
        if "overrides-manifest.json" in disk_files:
            try:
                ov_list = json.loads(disk_files["overrides-manifest.json"][0])
            except Exception:
                ov_list = []
            if isinstance(ov_list, list):
                for ov_item in ov_list:
                    fp_rel = str(ov_item.get("file_path") or "").lstrip("/")
                    if fp_rel in disk_files:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO dashboard_code_override
                            (id, dashboard_id, tenant_id, slot, file_path, title, manifest_json, source_code, revision, actor, updated_time)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                            """,
                            (
                                f"ov-{uuid.uuid4().hex[:10]}",
                                template_id,
                                tenant_id,
                                str(ov_item.get("slot") or "right"),
                                fp_rel,
                                str(ov_item.get("title") or Path(fp_rel).stem),
                                json.dumps(ov_item.get("manifest") or {}, ensure_ascii=False),
                                disk_files[fp_rel][0],
                                actor,
                                ts,
                            ),
                        )
                        restored_ov += 1

    return {
        "templateId": template_id,
        "direction": "files_to_db",
        "action": action,
        "updatedCount": len(updated_files),
        "updatedFiles": updated_files,
        "restoredOverrides": restored_ov,
    }


def _sync_single_template_bidirectional(
    template_id: str,
    tenant_id: str,
    packs_root: Path,
    prefer: str = "newer",
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    """Bidirectionally reconcile a template present in both DB and disk."""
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

    disk_exists = tpl_dir.is_dir() and any((tpl_dir / f).is_file() for f in ("template.json", "manifest.json", "SKILL.md"))

    # Case 1: Only in DB -> materialize to disk
    if row and not disk_exists:
        return export_template_to_disk(template_id, tenant_id=tenant_id, packs_root=packs_root)

    # Case 2: Only on disk -> restore into DB
    if disk_exists and not row:
        return _import_template_from_disk_dir(template_id, tpl_dir, tenant_id=tenant_id, actor=actor)

    if not row and not disk_exists:
        raise HTTPException(status_code=404, detail=f"Template '{template_id}' not found in DB or on disk")

    # Case 3: Both exist -> union missing files and reconcile divergent files by timestamp / preference
    if prefer == "db":
        return export_template_to_disk(template_id, tenant_id=tenant_id, packs_root=packs_root)
    if prefer == "disk":
        return _import_template_from_disk_dir(template_id, tpl_dir, tenant_id=tenant_id, actor=actor)

    db_files, _ = _build_authoritative_db_files(template_id, row, ov_rows)
    disk_files = _collect_disk_template_files(tpl_dir)
    db_updated_ms = int(row["updated_time"] or 0)

    written_to_disk: List[str] = []
    pulled_to_db: List[str] = []

    cfg = json.loads(row["configuration"] or "{}")
    extra = cfg.setdefault("ngxTemplateMeta", {})
    saved_texts = dict(extra.get("textFiles") or {})

    all_keys = sorted((set(db_files.keys()) | set(disk_files.keys())) - {"manifest.json"})
    for rel in all_keys:
        in_db = rel in db_files
        in_disk = rel in disk_files

        if in_db and not in_disk:
            if _write_text_if_changed(tpl_dir / rel, db_files[rel]):
                written_to_disk.append(rel)
        elif in_disk and not in_db:
            if rel not in {"overrides-manifest.json"} and not rel.startswith("overrides/"):
                saved_texts[rel] = disk_files[rel][0]
                pulled_to_db.append(rel)
        else:
            db_content = db_files[rel]
            disk_content, disk_mtime_ms = disk_files[rel]
            if db_content == disk_content:
                continue
            # Newer timestamp wins
            if disk_mtime_ms > db_updated_ms + 1000 and rel not in {"overrides-manifest.json"} and not rel.startswith("overrides/"):
                saved_texts[rel] = disk_content
                pulled_to_db.append(rel)
            else:
                if _write_text_if_changed(tpl_dir / rel, db_content):
                    written_to_disk.append(rel)

    if pulled_to_db:
        extra["textFiles"] = saved_texts
        if "template.json" in pulled_to_db:
            try:
                parsed_tpl = json.loads(saved_texts["template.json"])
                if isinstance(parsed_tpl.get("widgets"), list):
                    cfg["widgets"] = parsed_tpl["widgets"]
                if isinstance(parsed_tpl.get("interfaces"), list):
                    cfg["interfaces"] = parsed_tpl["interfaces"]
            except Exception:
                pass
        ts = now_ms()
        with get_conn() as conn:
            conn.execute(
                "UPDATE dashboard SET configuration = ?, updated_time = ? WHERE id = ?",
                (json.dumps(cfg, ensure_ascii=False), ts, template_id),
            )

    # Always refresh manifest.json on disk if anything changed or manifest is missing
    if written_to_disk or pulled_to_db or "manifest.json" not in disk_files:
        with get_conn() as conn:
            refreshed_row = conn.execute("SELECT * FROM dashboard WHERE id = ?", (template_id,)).fetchone()
            refreshed_ovs = conn.execute(
                "SELECT * FROM dashboard_code_override WHERE dashboard_id = ? AND tenant_id = ? ORDER BY id ASC",
                (template_id, tenant_id),
            ).fetchall()
        refreshed_files, _ = _build_authoritative_db_files(template_id, refreshed_row, refreshed_ovs)
        if _write_text_if_changed(tpl_dir / "manifest.json", refreshed_files["manifest.json"]):
            written_to_disk.append("manifest.json")

    return {
        "templateId": template_id,
        "direction": "bidirectional",
        "action": "synced" if (written_to_disk or pulled_to_db) else "in_sync",
        "writtenToDiskCount": len(written_to_disk),
        "writtenToDiskFiles": written_to_disk,
        "pulledToDbCount": len(pulled_to_db),
        "pulledToDbFiles": pulled_to_db,
    }


def sync_all_templates(
    mode: str = "bidirectional",
    tenant_id: str = "tenant-001",
    template_id: Optional[str] = None,
    prefer: str = "newer",
    packs_root: Optional[Path] = None,
    actor: str = "disk-sync",
) -> Dict[str, Any]:
    """
    Synchronize templates between SQLite DB and `<packs_root>/<template_id>/`.
    - `mode="bidirectional"`: restores missing templates/files on either side; newer timestamp wins on conflict.
    - `mode="db_to_files"`: writes DB templates out to disk.
    - `mode="files_to_db"`: imports/restores disk templates into DB.
    """
    eff_mode = mode if mode in {"bidirectional", "db_to_files", "files_to_db"} else "bidirectional"
    eff_prefer = prefer if prefer in {"newer", "db", "disk"} else "newer"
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
    for tid in target_ids:
        if eff_mode == "db_to_files":
            results.append(export_template_to_disk(tid, tenant_id=tenant_id, packs_root=root))
        elif eff_mode == "files_to_db":
            results.append(_import_template_from_disk_dir(tid, root / tid, tenant_id=tenant_id, actor=actor))
        else:
            results.append(
                _sync_single_template_bidirectional(
                    tid, tenant_id=tenant_id, packs_root=root, prefer=eff_prefer, actor=actor
                )
            )

    return {
        "ok": True,
        "mode": eff_mode,
        "prefer": eff_prefer,
        "packsRoot": str(root),
        "syncedCount": len(results),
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
            if d.is_dir() and not d.name.startswith(".") and any((d / f).is_file() for f in ("template.json", "manifest.json", "SKILL.md")):
                disk_dirs[d.name] = d

    items: List[Dict[str, Any]] = []
    for tid in sorted(set(db_map.keys()) | set(disk_dirs.keys())):
        in_db = tid in db_map
        in_disk = tid in disk_dirs
        if in_db and not in_disk:
            items.append({"templateId": tid, "title": db_map[tid]["title"], "status": "db_only", "inDb": True, "inDisk": False})
        elif in_disk and not in_db:
            disk_files = _collect_disk_template_files(disk_dirs[tid])
            items.append({"templateId": tid, "title": tid, "status": "disk_only", "inDb": False, "inDisk": True, "diskFileCount": len(disk_files)})
        else:
            db_files, _ = _build_authoritative_db_files(tid, db_map[tid], ov_map[tid])
            disk_files = _collect_disk_template_files(disk_dirs[tid])
            db_only_files = sorted((set(db_files.keys()) - set(disk_files.keys())) - {"manifest.json"})
            disk_only_files = sorted((set(disk_files.keys()) - set(db_files.keys())) - {"manifest.json"})
            diff_files = sorted(
                k for k in (set(db_files.keys()) & set(disk_files.keys())) - {"manifest.json"}
                if db_files[k] != disk_files[k][0]
            )
            status = "in_sync" if not (db_only_files or disk_only_files or diff_files) else "diverged"
            items.append({
                "templateId": tid,
                "title": db_map[tid]["title"],
                "status": status,
                "inDb": True,
                "inDisk": True,
                "dbFileCount": len(db_files),
                "diskFileCount": len(disk_files),
                "dbOnlyFiles": db_only_files,
                "diskOnlyFiles": disk_only_files,
                "diffFiles": diff_files,
            })

    return {
        "packsRoot": str(root),
        "totalTemplates": len(items),
        "items": items,
    }


def safe_auto_export_template(template_id: str, tenant_id: str = "tenant-001") -> None:
    """Best-effort DB -> Disk sync hook after template mutations (disabled when DISABLE_TEMPLATE_DISK_SYNC=1)."""
    if os.environ.get("DISABLE_TEMPLATE_DISK_SYNC") == "1":
        return
    try:
        export_template_to_disk(template_id, tenant_id=tenant_id)
    except Exception:
        pass
