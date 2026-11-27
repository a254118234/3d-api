from __future__ import annotations

import random
import struct
from pathlib import Path

OUT_FILE = Path(__file__).resolve().parent.parent / "app" / "static" / "splats" / "chiller_module.splat"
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


def add_box(buf: bytearray, cx: float, cy: float, cz: float, wx: float, wy: float, wz: float, color: tuple[int, int, int], count: int, sz: float = 0.055) -> None:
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
        j = random.randint(-12, 12)
        buf.extend(pack_splat(x, y, z, sz, sz, sz, r0 + j, g0 + j, b0 + j, 240))


def generate_chiller_module() -> None:
    random.seed(108)
    buf = bytearray()

    # Machine room epoxy floor + walls
    add_box(buf, 0.0, -1.5, 0.0, 12.0, 0.14, 9.0, (36, 56, 78), 9000, 0.075)
    add_box(buf, 0.0, 0.5, -4.5, 12.0, 4.0, 0.15, (64, 78, 96), 4800, 0.085)

    # 1# 磁悬浮冷热机组 (Left-Center: industrial cyan-blue chiller housing + dual axial fans on top)
    add_box(buf, -2.6, -0.35, -0.8, 3.2, 2.0, 1.5, (28, 125, 195), 7500, 0.052)
    add_box(buf, -2.6, 0.78, -0.8, 2.8, 0.25, 1.2, (165, 180, 195), 1400, 0.045)
    # Control HMI screen on front of 1# Chiller
    add_box(buf, -1.6, 0.0, 0.0, 0.55, 0.4, 0.06, (56, 232, 255), 500, 0.032)

    # 2# 螺杆式热泵机组 (Right-Center: industrial warm-orange/amber heat pump housing)
    add_box(buf, 2.4, -0.35, -0.8, 3.2, 2.0, 1.5, (215, 118, 38), 7500, 0.052)
    add_box(buf, 2.4, 0.78, -0.8, 2.8, 0.25, 1.2, (165, 180, 195), 1400, 0.045)
    add_box(buf, 1.5, 0.0, 0.0, 0.55, 0.4, 0.06, (255, 210, 65), 500, 0.032)

    # Chilled water supply & return header pipes (vivid cold blue)
    add_box(buf, 0.0, 1.45, -2.6, 9.6, 0.28, 0.28, (35, 165, 245), 3200, 0.042)
    add_box(buf, -2.6, 0.85, -2.0, 0.26, 1.3, 0.26, (35, 165, 245), 800, 0.04)

    # Hot / cooling water header pipes (vivid warm red-orange)
    add_box(buf, 0.0, 1.95, -2.6, 9.6, 0.28, 0.28, (235, 78, 58), 3200, 0.042)
    add_box(buf, 2.4, 1.1, -2.0, 0.26, 1.8, 0.26, (235, 78, 58), 800, 0.04)

    # Circulation Pumps Group (Front-Left: 3x green-teal pumps)
    for px in [-3.4, -2.2, -1.0]:
        add_box(buf, px, -0.95, 2.2, 0.75, 0.9, 0.85, (22, 168, 128), 1600, 0.042)

    # Plate Heat Exchanger & AI Group Control Cabinet (Front-Right)
    add_box(buf, 2.2, -0.7, 2.2, 1.2, 1.4, 0.9, (185, 198, 212), 2400, 0.045)
    add_box(buf, 4.2, -0.35, 1.6, 1.0, 2.1, 0.8, (215, 224, 234), 2600, 0.045)
    add_box(buf, 4.2, 0.2, 2.02, 0.55, 0.35, 0.04, (52, 211, 153), 380, 0.032)

    # Yellow safety boundary lines on floor
    add_box(buf, 0.0, -1.41, 3.6, 10.6, 0.03, 0.14, (245, 195, 35), 950, 0.04)

    OUT_FILE.write_bytes(buf)
    print(f"[GENERATED] {OUT_FILE.name}: {len(buf) / 1024 / 1024:.2f} MB ({len(buf) // 32} gaussians)")


if __name__ == "__main__":
    generate_chiller_module()
