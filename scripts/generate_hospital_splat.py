from __future__ import annotations

import json
import math
import random
import sqlite3
import struct
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_FILE = BASE_DIR / "app" / "static" / "splats" / "hospital_campus.splat"
DB_FILE = BASE_DIR / "data" / "tb_mock.db"
OUT_FILE.parent.mkdir(parents=True, exist_ok=True)


def pack_splat(x: float, y: float, z: float, sx: float, sy: float, sz: float, r: int, g: int, b: int, a: int) -> bytes:
    return struct.pack(
        "<ffffffBBBBBBBB",
        x, y, z,
        sx, sy, sz,
        max(0, min(255, r)),
        max(0, min(255, g)),
        max(0, min(255, b)),
        max(0, min(255, a)),
        255, 128, 128, 128,
    )


def add_box(buf: bytearray, cx: float, cy: float, cz: float, wx: float, wy: float, wz: float, color: tuple[int, int, int], count: int, sz: float = 0.065) -> None:
    r0, g0, b0 = color
    for _ in range(count):
        face = random.randint(0, 5)
        u = random.uniform(-0.5, 0.5)
        v = random.uniform(-0.5, 0.5)
        if face == 0:
            x, y, z = cx + u * wx, cy + 0.5 * wy, cz + v * wz
        elif face == 1:
            x, y, z = cx + u * wx, cy - 0.5 * wy, cz + v * wz
        elif face == 2:
            x, y, z = cx + 0.5 * wx, cy + u * wy, cz + v * wz
        elif face == 3:
            x, y, z = cx - 0.5 * wx, cy + u * wy, cz + v * wz
        elif face == 4:
            x, y, z = cx + u * wx, cy + v * wy, cz + 0.5 * wz
        else:
            x, y, z = cx + u * wx, cy + v * wy, cz - 0.5 * wz
        j = random.randint(-10, 10)
        buf.extend(pack_splat(x, y, z, sz, sz, sz, r0 + j, g0 + j, b0 + j, 242))


def add_glass_bands(buf: bytearray, cx: float, cy: float, cz: float, wx: float, wy: float, wz: float, floors: int) -> None:
    """Add crisp horizontal glass curtain-wall window bands on front & back of hospital buildings."""
    for f in range(floors):
        fy = cy - wy * 0.42 + (f + 0.5) * (wy * 0.84 / floors)
        add_box(buf, cx, fy, cz + wz * 0.505, wx * 0.92, wy * 0.38 / floors, 0.04, (92, 178, 232), 420, 0.04)
        add_box(buf, cx, fy, cz - wz * 0.505, wx * 0.92, wy * 0.38 / floors, 0.04, (82, 165, 220), 360, 0.04)


def add_tree(buf: bytearray, tx: float, tz: float) -> None:
    add_box(buf, tx, -1.05, tz, 0.22, 0.9, 0.22, (112, 82, 58), 160, 0.045)
    for _ in range(380):
        a = random.uniform(0, math.pi * 2)
        p = random.uniform(-math.pi / 2, math.pi / 2)
        rad = random.uniform(0.25, 0.72)
        x = tx + rad * math.cos(p) * math.cos(a)
        y = -0.35 + rad * math.sin(p) * 0.85
        z = tz + rad * math.cos(p) * math.sin(a)
        buf.extend(pack_splat(x, y, z, 0.075, 0.075, 0.075, 42 + random.randint(-10, 18), 148 + random.randint(-18, 22), 72 + random.randint(-10, 15), 235))


def generate_hospital_campus() -> None:
    random.seed(2026)
    buf = bytearray()

    # Campus base ground + asphalt road loop + central green plaza
    add_box(buf, 0.0, -1.6, 0.0, 22.0, 0.16, 17.0, (54, 68, 84), 14000, 0.11)
    add_box(buf, 0.0, -1.49, 1.2, 7.2, 0.05, 5.4, (58, 138, 82), 5200, 0.085)
    # Main entrance road & parking stripes
    add_box(buf, 0.0, -1.48, 6.2, 18.0, 0.04, 2.2, (74, 84, 98), 3200, 0.08)

    # 1. 门诊综合大楼 (Center-Back: clean white medical complex + glass bands + red cross)
    add_box(buf, 0.0, 0.6, -4.2, 9.2, 4.2, 3.4, (236, 242, 248), 16000, 0.068)
    add_glass_bands(buf, 0.0, 0.6, -4.2, 9.2, 4.2, 3.4, floors=5)
    # Red Cross emblem on Outpatient Building facade
    add_box(buf, 0.0, 2.35, -2.44, 1.15, 0.34, 0.08, (230, 46, 54), 520, 0.036)
    add_box(buf, 0.0, 2.35, -2.44, 0.34, 1.15, 0.08, (230, 46, 54), 520, 0.036)
    # Entrance canopy
    add_box(buf, 0.0, -0.75, -1.9, 3.8, 0.22, 1.4, (42, 148, 212), 1200, 0.05)

    # 2. 住院大楼 (Left Wing: tall 8-story inpatient tower + helipad on roof)
    add_box(buf, -7.2, 1.6, -2.4, 4.4, 6.2, 4.2, (224, 234, 244), 14500, 0.068)
    add_glass_bands(buf, -7.2, 1.6, -2.4, 4.4, 6.2, 4.2, floors=7)
    # Rooftop helipad pad (yellow ring / H)
    add_box(buf, -7.2, 4.74, -2.4, 2.4, 0.06, 2.4, (72, 86, 102), 900, 0.05)
    add_box(buf, -7.7, 4.79, -2.4, 0.22, 0.05, 1.2, (248, 204, 38), 220, 0.035)
    add_box(buf, -6.7, 4.79, -2.4, 0.22, 0.05, 1.2, (248, 204, 38), 220, 0.035)
    add_box(buf, -7.2, 4.79, -2.4, 1.0, 0.05, 0.22, (248, 204, 38), 220, 0.035)

    # Skybridge corridor connecting Outpatient <-> Inpatient Tower
    add_box(buf, -4.8, 0.85, -3.2, 2.0, 1.15, 1.2, (125, 202, 245), 1800, 0.05)

    # 3. 急诊医技楼 (Right-Front Wing: emergency wing with red accent canopy)
    add_box(buf, 6.8, 0.15, -1.5, 4.8, 3.3, 4.0, (230, 238, 246), 11500, 0.065)
    add_glass_bands(buf, 6.8, 0.15, -1.5, 4.8, 3.3, 4.0, floors=4)
    add_box(buf, 6.8, -0.8, 0.85, 3.2, 0.26, 1.1, (224, 52, 58), 950, 0.048)

    # 4. 后勤冷热源能源站机房 (Right-Back: industrial blue-teal energy station + rooftop chillers)
    add_box(buf, 6.4, -0.3, 3.8, 4.6, 2.4, 3.2, (46, 126, 178), 8200, 0.06)
    # Rooftop cooling towers & chiller fans
    for cx in [5.2, 6.4, 7.6]:
        add_box(buf, cx, 1.25, 3.8, 0.9, 0.75, 1.2, (175, 192, 208), 850, 0.045)
    # 5. 1号高压配电室 (Left-Front: power substation)
    add_box(buf, -6.6, -0.45, 3.6, 3.8, 2.1, 2.8, (186, 142, 68), 6200, 0.06)

    # Trees around campus plaza
    for tx, tz in [(-3.2, 0.8), (3.2, 0.8), (-3.2, 3.4), (3.2, 3.4), (-9.8, 1.0), (9.8, 1.0), (0.0, 3.8)]:
        add_tree(buf, tx, tz)

    OUT_FILE.write_bytes(buf)
    print(f"[GENERATED] {OUT_FILE.name}: {len(buf) / 1024 / 1024:.2f} MB ({len(buf) // 32} gaussians)")


def register_hospital_dashboard_in_db() -> None:
    if not DB_FILE.exists():
        print("[SKIP DB] tb_mock.db not found yet")
        return
    ts = int(time.time() * 1000)
    conn = sqlite3.connect(str(DB_FILE))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT configuration FROM dashboard WHERE id = 'dash-inst-glb-001'").fetchone()
        if not row:
            row = conn.execute("SELECT configuration FROM dashboard WHERE id = 'dash-inst-001'").fetchone()
        if not row:
            return
        cfg = json.loads(row["configuration"])

        hospital_scene = {
            "id": "scene-hospital-001",
            "assetId": "asset-park-001",
            "name": "智慧医院园区全景 (3DGS)",
            "modelType": "splat",
            "splatUrl": "/assets/splats/hospital_campus.splat",
            "modelUrl": "/assets/splats/hospital_campus.splat",
            "camera": {"position": [0.0, 22.0, 36.0], "target": [0.0, 0.0, 0.0], "fov": 46.0},
            "spatialProxies": [
                {
                    "id": "proxy-hosp-outpatient",
                    "entityType": "ASSET",
                    "entityId": "asset-pv-001",
                    "label": "门诊综合大楼",
                    "shape": "box",
                    "position": [0.0, 2.8, -4.2],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [9.2, 4.2, 3.4],
                    "onClickAction": {
                        "type": "navigate_dashboard",
                        "targetDashboardId": "dash-inst-pv-001",
                        "targetSceneId": "scene-park-001",
                        "targetAssetId": "asset-pv-001",
                    },
                },
                {
                    "id": "proxy-hosp-inpatient",
                    "entityType": "ASSET",
                    "entityId": "asset-ess-001",
                    "label": "住院大楼（停机坪）",
                    "shape": "box",
                    "position": [-7.2, 3.8, -2.4],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [4.4, 6.2, 4.2],
                    "onClickAction": {
                        "type": "focus_only",
                        "targetDashboardId": None,
                        "targetSceneId": None,
                        "targetAssetId": "asset-ess-001",
                    },
                },
                {
                    "id": "proxy-hosp-hvac",
                    "entityType": "ASSET",
                    "entityId": "asset-hvac-001",
                    "label": "医院冷热源能源站（点此进 GLB/机房）",
                    "shape": "box",
                    "position": [6.4, 1.4, 3.8],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [4.6, 2.4, 3.2],
                    "onClickAction": {
                        "type": "navigate_dashboard",
                        "targetDashboardId": "dash-inst-glb-001",
                        "targetSceneId": "scene-glb-park-001",
                        "targetAssetId": "asset-hvac-001",
                    },
                },
                {
                    "id": "proxy-hosp-sub",
                    "entityType": "ASSET",
                    "entityId": "asset-sub-001",
                    "label": "医院 10kV 配电室",
                    "shape": "box",
                    "position": [-6.6, 1.2, 3.6],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [3.8, 2.1, 2.8],
                    "onClickAction": {
                        "type": "navigate_dashboard",
                        "targetDashboardId": "dash-inst-sub-001",
                        "targetSceneId": "scene-substation-001",
                        "targetAssetId": "asset-sub-001",
                    },
                },
            ],
            "overlays": [
                {"id": "ov-hosp-load", "entityId": "dev-meter-001", "telemetryKey": "load_power_kw", "label": "医院总用电负荷", "unit": "kW", "anchor": [0.0, 4.0, -4.2], "alarmThreshold": 850.0},
                {"id": "ov-hosp-cool", "entityId": "dev-chiller-001", "telemetryKey": "cooling_load_kw", "label": "冷热站制冷负荷", "unit": "kW", "anchor": [6.4, 2.5, 3.8], "alarmThreshold": None},
                {"id": "ov-hosp-temp", "entityId": "dev-chiller-001", "telemetryKey": "chilled_supply_temp_c", "label": "冷冻供水温度", "unit": "°C", "anchor": [6.4, 3.5, 3.8], "alarmThreshold": 8.2},
            ],
        }

        scenes = [s for s in cfg["scene3d"]["scenes"] if s["id"] != "scene-hospital-001"]
        scenes.insert(0, hospital_scene)
        cfg["scene3d"]["scenes"] = scenes
        cfg["scene3d"]["activeSceneId"] = "scene-hospital-001"
        cfg["runtime"]["activeSceneId"] = "scene-hospital-001"
        cfg["meta"]["id"] = "dash-inst-hospital-001"
        cfg["meta"]["name"] = "智慧医院园区综合能源大屏（3DGS）"
        cfg["meta"]["kind"] = "instance"
        cfg["meta"]["readonly"] = False
        cfg["meta"]["revision"] = 1

        conn.execute(
            """
            INSERT OR REPLACE INTO dashboard (id, tenant_id, customer_id, title, kind, readonly, source_template_id, revision, configuration, updated_time)
            VALUES (?, 'tenant-001', 'customer-001', ?, 'instance', 0, 'dash-tpl-energy-001', 1, ?, ?)
            """,
            ("dash-inst-hospital-001", cfg["meta"]["name"], json.dumps(cfg, ensure_ascii=False), ts),
        )

        snap = conn.execute("SELECT payload FROM dashboard_snapshot WHERE dashboard_id = 'dash-inst-001' LIMIT 1").fetchone()
        if snap:
            conn.execute(
                """
                INSERT OR REPLACE INTO dashboard_snapshot (id, dashboard_id, tenant_id, snapshot_type, payload, desensitized, created_time)
                VALUES ('snap-demo-hosp-001', 'dash-inst-hospital-001', 'tenant-001', 'demo', ?, 0, ?)
                """,
                (snap["payload"], ts),
            )
        conn.commit()
        print("[DB OK] Registered dash-inst-hospital-001 in live tb_mock.db")
    finally:
        conn.close()


if __name__ == "__main__":
    generate_hospital_campus()
    register_hospital_dashboard_in_db()
