#!/usr/bin/env python3
"""
Bidirectional Template Sync CLI (SQLite DB <-> 3d-ngx/apps/web/public/template-packs/)

Usage:
    ./.venv/bin/python scripts/sync_templates.py status
    ./.venv/bin/python scripts/sync_templates.py bidirectional
    ./.venv/bin/python scripts/sync_templates.py db_to_files
    ./.venv/bin/python scripts/sync_templates.py files_to_db
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from app.db import get_db_path, init_db  # noqa: E402
from app.services.template_disk_sync_service import (  # noqa: E402
    get_template_sync_status,
    sync_all_templates,
)


def main() -> None:
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "bidirectional").strip().lower()
    template_id = sys.argv[2].strip() if len(sys.argv) > 2 else None
    if not get_db_path().is_file() or cmd in {"bidirectional", "files_to_db"}:
        init_db()
    if cmd == "status":
        res = get_template_sync_status()
    elif cmd in {"bidirectional", "db_to_files", "files_to_db"}:
        res = sync_all_templates(mode=cmd, template_id=template_id)
    else:
        print(f"Unsupported mode: {cmd}. Use: status | bidirectional | db_to_files | files_to_db", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
