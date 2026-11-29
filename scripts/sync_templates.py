#!/usr/bin/env python3
"""
Zero-Data-Loss 3-Way Bidirectional Sync CLI (SQLite DB <-> Local Files)

Supports both:
  - L1 Scene Templates (`3d-ngx/apps/web/public/template-packs/<template_id>/`)
  - L2 Scene Instances (`3d-api/data/instance-packs/<instance_id>/`)

Usage:
    ./.venv/bin/python scripts/sync_templates.py status [--scope all|templates|instances]
    ./.venv/bin/python scripts/sync_templates.py bidirectional [--scope all|templates|instances] [--prefer safe|newer|db|disk] [target_id]
    ./.venv/bin/python scripts/sync_templates.py db_to_files [--scope all|templates|instances] [target_id]
    ./.venv/bin/python scripts/sync_templates.py files_to_db [--scope all|templates|instances] [target_id]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.db import get_db_path, init_db, seed_db  # noqa: E402
from app.services.template_disk_sync_service import (  # noqa: E402
    get_instance_packs_root,
    get_template_sync_status,
    sync_all_instances,
    sync_all_templates,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="3-Way SHA-256 Lossless DB <-> Disk Bidirectional Sync CLI")
    parser.add_argument(
        "mode",
        nargs="?",
        default="bidirectional",
        choices=["status", "bidirectional", "db_to_files", "files_to_db"],
        help="Sync direction or status inspection (default: bidirectional)",
    )
    parser.add_argument(
        "target_id",
        nargs="?",
        default=None,
        help="Optional specific template_id or instance_id",
    )
    parser.add_argument(
        "--scope",
        default="templates",
        choices=["templates", "instances", "all"],
        help="Sync scope: templates (default), instances, or all",
    )
    parser.add_argument(
        "--prefer",
        default="safe",
        choices=["safe", "newer", "db", "disk"],
        help="Conflict strategy when BOTH DB and Disk edited the same file since last sync (default: safe holds conflict & backs up both)",
    )
    args = parser.parse_args()

    if not get_db_path().is_file() or args.mode in {"bidirectional", "files_to_db"}:
        init_db()
        seed_db()

    if args.mode == "status":
        out: Dict[str, Any] = {}
        if args.scope in {"templates", "all"}:
            out["templates"] = get_template_sync_status()
        if args.scope in {"instances", "all"}:
            out["instancesRoot"] = str(get_instance_packs_root())
        print(json.dumps(out["templates"] if args.scope == "templates" else out, ensure_ascii=False, indent=2))
        return

    if args.scope == "templates":
        res = sync_all_templates(mode=args.mode, template_id=args.target_id, prefer=args.prefer, actor="cli-sync")
    elif args.scope == "instances":
        res = sync_all_instances(mode=args.mode, instance_id=args.target_id, prefer=args.prefer, actor="cli-sync")
    else:
        tpl_res = sync_all_templates(
            mode=args.mode,
            template_id=args.target_id if (args.target_id and not args.target_id.startswith("inst-")) else None,
            prefer=args.prefer,
            actor="cli-sync",
        )
        inst_res = sync_all_instances(
            mode=args.mode,
            instance_id=args.target_id if (args.target_id and args.target_id.startswith("inst-")) else None,
            prefer=args.prefer,
            actor="cli-sync",
        )
        res = {
            "ok": True,
            "mode": args.mode,
            "prefer": args.prefer,
            "scope": "all",
            "templates": tpl_res,
            "instances": inst_res,
        }

    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
