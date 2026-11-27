from __future__ import annotations

import math
import random
import struct
from pathlib import Path

OUT_FILE = Path(__file__).resolve().parent.parent / "app" / "static" / "splats" / "substation_room.splat"
OUT_FILE.parent.mkdir(parents=True, exist_ok=True)


def pack_splat(x: float, y: float, z: float, sx: float, sy: float, sz: float, r: int, g: int, b: int, a: int) -> bytes:
    # Standard 32-byte antimatter15 .splat format:
    # 3x float32 pos, 3x float32 scale, 4x uint8 rgba, 4x uint8 quaternion (identity = 255,128,128,128)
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


def add_box_surface(buf: bytearray, cx: float, cy: float, cz: float, wx: float, wy: float, wz: float, color: tuple[int, int, int], count: int, splat_size: float = 0.08) -> None:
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
        jitter = random.randint(-14, 14)
        buf.extend(pack_splat(x, y, z, splat_size, splat_size, splat_size, r0 + jitter, g0 + jitter, b0 + jitter, 235))


def generate_substation_room() -> None:
    random.seed(42)
    buf = bytearray()

    # Floor (industrial epoxy dark blue-gray)
    add_box_surface(buf, 0.0, -1.6, 0.0, 10.0, 0.15, 8.0, (42, 60, 82), 8500, 0.09)
    # Back wall & left/right walls
    add_box_surface(buf, 0.0, 0.4, -4.0, 10.0, 4.0, 0.15, (68, 82, 102), 5500, 0.10)
    add_box_surface(buf, -5.0, 0.4, 0.0, 0.15, 4.0, 8.0, (58, 72, 92), 4000, 0.10)
    add_box_surface(buf, 5.0, 0.4, 0.0, 0.15, 4.0, 8.0, (58, 72, 92), 4000, 0.10)

    # Row of 10kV High-Voltage Switchgear Cabinets (left-center)
    for i, x in enumerate([-3.2, -1.8, -0.4]):
        add_box_surface(buf, x, -0.35, -1.6, 1.1, 2.35, 1.1, (195, 206, 218), 3200, 0.065)
        # Status LED indicator strip on front
        led_col = (34, 211, 238) if i == 1 else (52, 211, 153)
        add_box_surface(buf, x, 0.45, -1.03, 0.7, 0.16, 0.05, led_col, 260, 0.04)

    # Smart Meter & Protection Cabinet (highlighted cyan-blue)
    add_box_surface(buf, -2.5, -0.45, 0.6, 1.15, 2.15, 0.95, (48, 130, 185), 3200, 0.065)
    add_box_surface(buf, -2.5, 0.15, 1.1, 0.65, 0.45, 0.04, (56, 220, 255), 380, 0.04)

    # PV Inverter & Transformer Rack (right side, amber-orange industrial housing)
    add_box_surface(buf, 2.6, -0.4, -0.8, 1.5, 2.25, 1.25, (218, 140, 48), 4000, 0.068)
    add_box_surface(buf, 2.6, 0.85, -0.8, 1.1, 0.25, 0.9, (90, 104, 120), 600, 0.05)

    # Overhead Copper Busbar + Ceiling LED Lights
    add_box_surface(buf, 0.0, 1.55, -1.5, 7.6, 0.14, 0.25, (215, 125, 55), 1400, 0.05)
    for lx in [-2.6, 0.0, 2.6]:
        add_box_surface(buf, lx, 2.2, 0.0, 1.4, 0.08, 0.35, (240, 248, 255), 450, 0.06)

    # Yellow safety floor lines
    add_box_surface(buf, 0.0, -1.50, 2.1, 8.6, 0.03, 0.14, (245, 195, 35), 900, 0.045)

    OUT_FILE.write_bytes(buf)
    print(f"[GENERATED] {OUT_FILE.name}: {len(buf) / 1024 / 1024:.2f} MB ({len(buf) // 32} gaussians)")


if __name__ == "__main__":
    generate_substation_room()
