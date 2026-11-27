#!/usr/bin/env python3
"""
山西省第五人民医院全院区与冷热管网三维模型
1:500 室外空调供回水管网总平面图 -> 高精度实景贴图 + 室外管网 3D GLB 生成器

零外部依赖（纯 Python 标准库 struct / json / math / zlib）：
1. 严格按照 1:500 施工总平面图（X: 4187252~4187446, Y: 637449~637622，约 175m × 193m）构建全院区建筑：
   - 11F 住院主楼 (H=42.20m) + 3F 裙房
   - 6F/11F 北翼综合楼 (H=33.60m)
   - 4F 东侧弧形医技门诊楼 (H=17.30m，标志性大弧面立面 + 内庭院)
   - 4F 中东侧医技综合楼 (H=15.10m) + 2F 连廊
   - 3F 中西侧综合业务楼 (H=14.10m)
   - 7F 南侧康复门诊主楼 (H=29.25m) + 4F 沿学府街门诊裙楼 (H=14.20m) + 1#康复楼2F连廊 + 4F观光电梯核
   - 西北侧冷热源风冷热泵机房（含屋顶风冷热泵机组阵列、风机罩、集分水器）
   - 西侧板式换热与水力输配站
2. 完整构建室外空调供回水管网（Pipe_HVAC_室外空调供回水管网）：
   - DN200 主干管 + DN150 / DN125 / DN100 支管双管并行（青色供水管 + 橙色回水管）
   - 沿 2400×1400 现状综合管沟敷设，并在各栋楼入口处设置供暖/供冷入口阀组立管
3. 内嵌程序化高分辨率 PNG 材质贴图（现代医院幕墙、暖色石材外立面、工业百叶、防水屋面、沥青路面、绿化草坪），
   全部打包进单一标准 Binary glTF 2.0 (.glb) 文件，每个楼栋保持独立命名节点 `Bldg_*` 以支持前端整栋楼 GPU 悬停高亮。
"""

from __future__ import annotations

import json
import math
import os
import struct
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

OUT_PATH = Path("/Volumes/Data/workspace/3d-ngx/apps/web/public/models/shanxi_5th_hospital.glb")


# =============================================================================
# 1. Pure-Python PNG Encoder & Procedural Architectural Texture Generators
# =============================================================================
def encode_png_rgba(width: int, height: int, rgba_bytes: bytes) -> bytes:
    """Encode raw RGBA bytes into a valid PNG binary using only zlib + struct."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = bytearray()
    row_len = width * 4
    for y in range(height):
        raw.append(0)  # Filter type 0 (None)
        raw.extend(rgba_bytes[y * row_len : (y + 1) * row_len])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + chunk(b"IEND", b"")
    )


def _hash2(x: int, y: int, seed: int = 0) -> float:
    n = (x * 374761393 + y * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65535.0


def make_facade_texture(
    wall_rgb: Tuple[int, int, int],
    spandrel_rgb: Tuple[int, int, int],
    glass_rgb: Tuple[int, int, int],
    mullion_rgb: Tuple[int, int, int],
    floors: int = 4,
    cols: int = 8,
    size: int = 256,
    seed: int = 1,
) -> bytes:
    """Generate crisp hospital curtain-wall & stone/tile facade texture."""
    buf = bytearray(size * size * 4)
    fw = size / cols
    fh = size / floors

    for py in range(size):
        fy = (py % fh) / fh  # 0..1 within floor
        fl_idx = int(py // fh)
        for px in range(size):
            fx = (px % fw) / fw  # 0..1 within bay
            col_idx = int(px // fw)

            # Horizontal floor slab / spandrel band & parapet shadow
            if fy < 0.24 or fy > 0.88:
                n = (_hash2(px // 3, py // 3, seed) - 0.5) * 10
                r, g, b = wall_rgb[0] + n, wall_rgb[1] + n, wall_rgb[2] + n
                if fy < 0.05:  # Subtle floor ledge shadow
                    r *= 0.82; g *= 0.82; b *= 0.84
                elif 0.20 <= fy < 0.24:  # Window sill highlight
                    r = spandrel_rgb[0]; g = spandrel_rgb[1]; b = spandrel_rgb[2]
            # Vertical structural pier between window bays
            elif fx < 0.11 or fx > 0.89:
                n = (_hash2(px // 3, py // 3, seed + 7) - 0.5) * 8
                r, g, b = wall_rgb[0] + n, wall_rgb[1] + n, wall_rgb[2] + n
            # Thin aluminum window frame & center mullion
            elif (
                0.11 <= fx < 0.145
                or 0.855 < fx <= 0.89
                or 0.485 <= fx <= 0.515
                or 0.24 <= fy < 0.275
                or 0.845 < fy <= 0.88
            ):
                r, g, b = mullion_rgb
            else:
                # Reflective glass pane with sky gradient + subtle interior room variation
                room_v = _hash2(col_idx, fl_idx, seed + 31)
                grad = 1.0 - (fy - 0.27) * 0.42
                diag_sheen = 0.0
                if abs((fx * 0.8 + fy * 0.5) - 0.58) < 0.09:
                    diag_sheen = 22.0
                if room_v > 0.78:
                    # Warm interior lit office/ward hint
                    r = glass_rgb[0] * grad + 48 + diag_sheen * 0.5
                    g = glass_rgb[1] * grad + 44 + diag_sheen * 0.5
                    b = glass_rgb[2] * grad + 18 + diag_sheen * 0.5
                else:
                    r = glass_rgb[0] * grad + room_v * 18 + diag_sheen
                    g = glass_rgb[1] * grad + room_v * 22 + diag_sheen
                    b = glass_rgb[2] * grad + room_v * 28 + diag_sheen

            idx = (py * size + px) * 4
            buf[idx] = max(0, min(255, int(r)))
            buf[idx + 1] = max(0, min(255, int(g)))
            buf[idx + 2] = max(0, min(255, int(b)))
            buf[idx + 3] = 255
    return encode_png_rgba(size, size, bytes(buf))


def make_louver_texture(base_rgb: Tuple[int, int, int], size: int = 128) -> bytes:
    """Industrial plant wall with metallic ventilation louver bands."""
    buf = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            n = (_hash2(px // 2, py // 2, 19) - 0.5) * 10
            r, g, b = base_rgb[0] + n, base_rgb[1] + n, base_rgb[2] + n
            # Louver panels in middle band
            if 28 <= py <= 96 and (12 <= px <= 54 or 74 <= px <= 116):
                slat = (py % 6) / 6.0
                k = 0.42 + 0.35 * slat
                r, g, b = 78 * k, 92 * k, 108 * k
            elif py < 8 or py > 120:
                r *= 0.78; g *= 0.78; b *= 0.80
            idx = (py * size + px) * 4
            buf[idx] = max(0, min(255, int(r)))
            buf[idx + 1] = max(0, min(255, int(g)))
            buf[idx + 2] = max(0, min(255, int(b)))
            buf[idx + 3] = 255
    return encode_png_rgba(size, size, bytes(buf))


def make_roof_texture(base_rgb: Tuple[int, int, int], size: int = 128) -> bytes:
    """Waterproof membrane roof tiles with subtle seams."""
    buf = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            n = (_hash2(px // 2, py // 2, 43) - 0.5) * 12
            r, g, b = base_rgb[0] + n, base_rgb[1] + n, base_rgb[2] + n
            if px % 32 == 0 or py % 32 == 0:
                r *= 0.84; g *= 0.84; b *= 0.85
            idx = (py * size + px) * 4
            buf[idx] = max(0, min(255, int(r)))
            buf[idx + 1] = max(0, min(255, int(g)))
            buf[idx + 2] = max(0, min(255, int(b)))
            buf[idx + 3] = 255
    return encode_png_rgba(size, size, bytes(buf))


def make_asphalt_texture(size: int = 128) -> bytes:
    """Realistic asphalt road grain."""
    buf = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            n = (_hash2(px, py, 71) - 0.5) * 18
            v = max(0, min(255, int(52 + n)))
            idx = (py * size + px) * 4
            buf[idx] = v
            buf[idx + 1] = max(0, min(255, v + 3))
            buf[idx + 2] = max(0, min(255, v + 8))
            buf[idx + 3] = 255
    return encode_png_rgba(size, size, bytes(buf))


def make_grass_texture(size: int = 128) -> bytes:
    """Natural mottled campus lawn texture."""
    buf = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            n1 = (_hash2(px // 4, py // 4, 97) - 0.5) * 20
            n2 = (_hash2(px, py, 101) - 0.5) * 14
            r = max(0, min(255, int(46 + n1 * 0.7 + n2 * 0.5)))
            g = max(0, min(255, int(98 + n1 + n2 * 0.8)))
            b = max(0, min(255, int(56 + n1 * 0.5 + n2 * 0.4)))
            idx = (py * size + px) * 4
            buf[idx] = r; buf[idx + 1] = g; buf[idx + 2] = b; buf[idx + 3] = 255
    return encode_png_rgba(size, size, bytes(buf))


def make_paver_texture(size: int = 128) -> bytes:
    """Light concrete campus plaza & courtyard pavers."""
    buf = bytearray(size * size * 4)
    for py in range(size):
        for px in range(size):
            n = (_hash2(px // 2, py // 2, 131) - 0.5) * 12
            r, g, b = 152 + n, 158 + n, 165 + n
            if px % 16 == 0 or py % 16 == 0:
                r *= 0.88; g *= 0.88; b *= 0.89
            idx = (py * size + px) * 4
            buf[idx] = max(0, min(255, int(r)))
            buf[idx + 1] = max(0, min(255, int(g)))
            buf[idx + 2] = max(0, min(255, int(b)))
            buf[idx + 3] = 255
    return encode_png_rgba(size, size, bytes(buf))


# =============================================================================
# 2. Pure-Python Textured Mesh & Binary glTF 2.0 (.glb) Builder
# =============================================================================
class MeshBuilder:
    """Collects textured/untextured geometry grouped by material name."""

    def __init__(self) -> None:
        # mat_name -> {pos:[], norm:[], uv:[], idx:[]}
        self.parts: Dict[str, Dict[str, list]] = {}

    def _get(self, mat: str) -> Dict[str, list]:
        if mat not in self.parts:
            self.parts[mat] = {"pos": [], "norm": [], "uv": [], "idx": []}
        return self.parts[mat]

    def add_quad(
        self,
        p0: Tuple[float, float, float],
        p1: Tuple[float, float, float],
        p2: Tuple[float, float, float],
        p3: Tuple[float, float, float],
        normal: Tuple[float, float, float],
        mat: str,
        uv0: Tuple[float, float] = (0.0, 0.0),
        uv1: Tuple[float, float] = (1.0, 0.0),
        uv2: Tuple[float, float] = (1.0, 1.0),
        uv3: Tuple[float, float] = (0.0, 1.0),
    ) -> None:
        g = self._get(mat)
        base = len(g["pos"]) // 3
        for p, uv in ((p0, uv0), (p1, uv1), (p2, uv2), (p3, uv3)):
            g["pos"].extend(p)
            g["norm"].extend(normal)
            g["uv"].extend(uv)
        g["idx"].extend([base, base + 1, base + 2, base, base + 2, base + 3])

    def add_box(
        self,
        cx: float,
        cy: float,
        cz: float,
        w: float,
        h: float,
        d: float,
        mat_wall: str,
        mat_roof: Optional[str] = None,
        uv_tile_x: float = 12.0,
        uv_tile_y: float = 12.0,
    ) -> None:
        """Axis-aligned box centered at (cx, cy, cz) with world-scaled UVs."""
        if mat_roof is None:
            mat_roof = mat_wall
        x0, x1 = cx - w * 0.5, cx + w * 0.5
        y0, y1 = cy - h * 0.5, cy + h * 0.5
        z0, z1 = cz - d * 0.5, cz + d * 0.5

        uw = max(0.25, w / uv_tile_x)
        ud = max(0.25, d / uv_tile_x)
        uh = max(0.25, h / uv_tile_y)

        # +Z (South)
        self.add_quad((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1), (0, 0, 1), mat_wall, (0, uh), (uw, uh), (uw, 0), (0, 0))
        # -Z (North)
        self.add_quad((x1, y0, z0), (x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (0, 0, -1), mat_wall, (0, uh), (uw, uh), (uw, 0), (0, 0))
        # +X (East)
        self.add_quad((x1, y0, z1), (x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (1, 0, 0), mat_wall, (0, uh), (ud, uh), (ud, 0), (0, 0))
        # -X (West)
        self.add_quad((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0), (-1, 0, 0), mat_wall, (0, uh), (ud, uh), (ud, 0), (0, 0))
        # +Y (Top Roof)
        self.add_quad((x0, y1, z1), (x1, y1, z1), (x1, y1, z0), (x0, y1, z0), (0, 1, 0), mat_roof, (0, 0), (uw, 0), (uw, ud), (0, ud))

    def add_polygon_prism(
        self,
        ring_xz: List[Tuple[float, float]],
        y0: float,
        y1: float,
        mat_wall: str,
        mat_roof: str,
        uv_tile_x: float = 12.0,
        uv_tile_y: float = 12.0,
    ) -> None:
        """Extrude a 2D CCW/CW polygon ring into a textured 3D architectural prism."""
        pts = list(ring_xz)
        if len(pts) < 3:
            return
        # Ensure consistent winding via signed area (in XZ, positive area -> clockwise looking down +Y)
        area = 0.0
        for i in range(len(pts)):
            x1, z1 = pts[i]
            x2, z2 = pts[(i + 1) % len(pts)]
            area += (x1 * z2 - x2 * z1)
        if area > 0:
            pts.reverse()

        h = y1 - y0
        uh = max(0.25, h / uv_tile_y)
        acc_u = 0.0
        for i in range(len(pts)):
            x1, z1 = pts[i]
            x2, z2 = pts[(i + 1) % len(pts)]
            dx, dz = x2 - x1, z2 - z1
            seg_len = math.hypot(dx, dz)
            if seg_len < 1e-4:
                continue
            # Outward normal for CCW ring in XZ
            nx, nz = -dz / seg_len, dx / seg_len
            u0 = acc_u / uv_tile_x
            acc_u += seg_len
            u1 = acc_u / uv_tile_x
            self.add_quad(
                (x1, y0, z1),
                (x2, y0, z2),
                (x2, y1, z2),
                (x1, y1, z1),
                (nx, 0.0, nz),
                mat_wall,
                (u0, uh),
                (u1, uh),
                (u1, 0.0),
                (u0, 0.0),
            )

        # Fan-triangulate roof around centroid (works cleanly for convex & star-shaped footprints)
        cx = sum(p[0] for p in pts) / len(pts)
        cz = sum(p[1] for p in pts) / len(pts)
        g = self._get(mat_roof)
        base = len(g["pos"]) // 3
        g["pos"].extend([cx, y1, cz])
        g["norm"].extend([0.0, 1.0, 0.0])
        g["uv"].extend([cx / 16.0, cz / 16.0])
        for x, z in pts:
            g["pos"].extend([x, y1, z])
            g["norm"].extend([0.0, 1.0, 0.0])
            g["uv"].extend([x / 16.0, z / 16.0])
        n = len(pts)
        for i in range(n):
            i1 = base + 1 + i
            i2 = base + 1 + ((i + 1) % n)
            g["idx"].extend([base, i2, i1])

    def add_cylinder(
        self,
        p0: Tuple[float, float, float],
        p1: Tuple[float, float, float],
        radius: float,
        mat: str,
        segs: int = 10,
    ) -> None:
        """Add a 3D cylindrical pipe/column segment between p0 and p1."""
        dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length < 1e-4:
            return
        ax, ay, az = dx / length, dy / length, dz / length
        # Pick orthonormal basis (u, v) perpendicular to axis a
        if abs(ay) < 0.9:
            rx, ry, rz = 0.0, 1.0, 0.0
        else:
            rx, ry, rz = 1.0, 0.0, 0.0
        ux = ay * rz - az * ry
        uy = az * rx - ax * rz
        uz = ax * ry - ay * rx
        ulen = math.sqrt(ux * ux + uy * uy + uz * uz)
        ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
        vx = ay * uz - az * uy
        vy = az * ux - ax * uz
        vz = ax * uy - ay * ux

        ring0 = []
        ring1 = []
        norms = []
        for i in range(segs):
            ang = 2.0 * math.pi * i / segs
            ca, sa = math.cos(ang), math.sin(ang)
            nx = ux * ca + vx * sa
            ny = uy * ca + vy * sa
            nz = uz * ca + vz * sa
            norms.append((nx, ny, nz))
            ring0.append((p0[0] + nx * radius, p0[1] + ny * radius, p0[2] + nz * radius))
            ring1.append((p1[0] + nx * radius, p1[1] + ny * radius, p1[2] + nz * radius))

        g = self._get(mat)
        for i in range(segs):
            j = (i + 1) % segs
            base = len(g["pos"]) // 3
            n_avg = (
                (norms[i][0] + norms[j][0]) * 0.5,
                (norms[i][1] + norms[j][1]) * 0.5,
                (norms[i][2] + norms[j][2]) * 0.5,
            )
            for p, nrm, uv in (
                (ring0[i], norms[i], (0.0, 0.0)),
                (ring0[j], norms[j], (1.0, 0.0)),
                (ring1[j], norms[j], (1.0, length / 4.0)),
                (ring1[i], norms[i], (0.0, length / 4.0)),
            ):
                g["pos"].extend(p)
                g["norm"].extend(nrm)
                g["uv"].extend(uv)
            g["idx"].extend([base, base + 1, base + 2, base, base + 2, base + 3])

    def add_pipe_run(
        self,
        waypoints: List[Tuple[float, float, float]],
        radius: float,
        mat: str,
        segs: int = 10,
    ) -> None:
        """Continuous 3D pipe polyline with smooth elbow spheres/cubes at bends."""
        for i in range(len(waypoints) - 1):
            self.add_cylinder(waypoints[i], waypoints[i + 1], radius, mat, segs=segs)
        # Elbow joint sleeves
        for pt in waypoints[1:-1]:
            self.add_box(pt[0], pt[1], pt[2], radius * 2.25, radius * 2.25, radius * 2.25, mat, mat)

    def add_tree(self, x: float, z: float, scale: float = 1.0) -> None:
        """Layered architectural landscape tree (trunk + 2-tier foliage)."""
        th = 2.6 * scale
        self.add_cylinder((x, 0.0, z), (x, th, z), 0.28 * scale, "mat_trunk", segs=6)
        # Two-tier hexagonal canopy
        for tier, (y_off, rad, h_t, mat_c) in enumerate([
            (th * 0.85, 2.3 * scale, 2.2 * scale, "mat_foliage_dark"),
            (th * 0.85 + 1.5 * scale, 1.65 * scale, 1.8 * scale, "mat_foliage_light"),
        ]):
            pts = [
                (x + math.cos(2 * math.pi * k / 7) * rad, z + math.sin(2 * math.pi * k / 7) * rad)
                for k in range(7)
            ]
            self.add_polygon_prism(pts, y_off, y_off + h_t, mat_c, mat_c, uv_tile_x=8.0, uv_tile_y=8.0)


def add_building_details(
    mb: MeshBuilder,
    cx: float,
    cz: float,
    w: float,
    d: float,
    y_top: float,
    parapet_h: float = 1.1,
    add_penthouse: bool = True,
    add_rooftop_units: bool = True,
    mat_parapet: str = "mat_parapet",
    mat_roof: str = "mat_roof",
) -> None:
    """Add parapet rim, elevator penthouse, and rooftop ventilation/HVAC pads."""
    t = 0.75
    # 4-sided rooftop parapet
    mb.add_box(cx, y_top + parapet_h * 0.5, cz - d * 0.5 + t * 0.5, w, parapet_h, t, mat_parapet, mat_parapet)
    mb.add_box(cx, y_top + parapet_h * 0.5, cz + d * 0.5 - t * 0.5, w, parapet_h, t, mat_parapet, mat_parapet)
    mb.add_box(cx - w * 0.5 + t * 0.5, y_top + parapet_h * 0.5, cz, t, parapet_h, d - 2 * t, mat_parapet, mat_parapet)
    mb.add_box(cx + w * 0.5 - t * 0.5, y_top + parapet_h * 0.5, cz, t, parapet_h, d - 2 * t, mat_parapet, mat_parapet)

    if add_penthouse and w >= 16 and d >= 12:
        pw, pd, ph = min(11.0, w * 0.28), min(8.5, d * 0.34), 3.6
        mb.add_box(cx - w * 0.14, y_top + ph * 0.5, cz, pw, ph, pd, "mat_louver", mat_roof, uv_tile_x=8.0, uv_tile_y=6.0)

    if add_rooftop_units and w >= 18 and d >= 12:
        for i in range(2):
            ux = cx + w * 0.18 + i * 4.2
            mb.add_box(ux, y_top + 1.0, cz + d * 0.12, 3.0, 1.8, 2.2, "mat_equipment", "mat_equipment")
            mb.add_cylinder((ux, y_top + 1.9, cz + d * 0.12), (ux, y_top + 2.35, cz + d * 0.12), 0.75, "mat_dark_metal", segs=8)


def add_curved_building(
    mb: MeshBuilder,
    center_x: float,
    center_z: float,
    inner_r: float,
    outer_r: float,
    ang_start_deg: float,
    ang_end_deg: float,
    y0: float,
    y1: float,
    mat_wall: str,
    mat_roof: str,
    segs: int = 16,
) -> None:
    """Build the signature D-shaped / arched 4F outpatient-medical wing from the CAD blueprint."""
    # Construct annular sector polygon in XZ (angle 0 = +X East, +90 = +Z South)
    outer_pts = []
    inner_pts = []
    for i in range(segs + 1):
        t = i / segs
        ang = math.radians(ang_start_deg + (ang_end_deg - ang_start_deg) * t)
        outer_pts.append((center_x + math.cos(ang) * outer_r, center_z + math.sin(ang) * outer_r))
        inner_pts.append((center_x + math.cos(ang) * inner_r, center_z + math.sin(ang) * inner_r))

    # Build segment-by-segment quads so concave inner courtyard triangulates 100% cleanly
    h = y1 - y0
    uh = max(0.5, h / 12.0)
    u_out = 0.0
    u_in = 0.0
    for i in range(segs):
        o0, o1 = outer_pts[i], outer_pts[i + 1]
        i0, i1 = inner_pts[i], inner_pts[i + 1]

        # Outer curved curtain-wall face
        dx, dz = o1[0] - o0[0], o1[1] - o0[1]
        slen = math.hypot(dx, dz)
        nx, nz = dz / slen, -dx / slen
        u0 = u_out / 12.0
        u_out += slen
        u1 = u_out / 12.0
        mb.add_quad((o0[0], y0, o0[1]), (o1[0], y0, o1[1]), (o1[0], y1, o1[1]), (o0[0], y1, o0[1]), (nx, 0, nz), mat_wall, (u0, uh), (u1, uh), (u1, 0), (u0, 0))

        # Inner courtyard curved face
        idx, idz = i0[0] - i1[0], i0[1] - i1[1]
        islen = math.hypot(idx, idz)
        inx, inz = idz / islen, -idx / islen
        iu0 = u_in / 12.0
        u_in += islen
        iu1 = u_in / 12.0
        mb.add_quad((i1[0], y0, i1[1]), (i0[0], y0, i0[1]), (i0[0], y1, i0[1]), (i1[0], y1, i1[1]), (inx, 0, inz), mat_wall, (iu0, uh), (iu1, uh), (iu1, 0), (iu0, 0))

        # Roof sector quad
        mb.add_quad(
            (i0[0], y1, i0[1]),
            (o0[0], y1, o0[1]),
            (o1[0], y1, o1[1]),
            (i1[0], y1, i1[1]),
            (0, 1, 0),
            mat_roof,
            (i0[0] / 16.0, i0[1] / 16.0),
            (o0[0] / 16.0, o0[1] / 16.0),
            (o1[0] / 16.0, o1[1] / 16.0),
            (i1[0] / 16.0, i1[1] / 16.0),
        )
        # Outer parapet rim strip
        mb.add_quad((o0[0], y1, o0[1]), (o1[0], y1, o1[1]), (o1[0], y1 + 1.1, o1[1]), (o0[0], y1 + 1.1, o0[1]), (nx, 0, nz), "mat_parapet")

    # End caps (start & end of arc)
    for (a, b, flip) in [(inner_pts[0], outer_pts[0], False), (outer_pts[-1], inner_pts[-1], False)]:
        dx, dz = b[0] - a[0], b[1] - a[1]
        slen = math.hypot(dx, dz)
        nx, nz = dz / slen, -dx / slen
        mb.add_quad((a[0], y0, a[1]), (b[0], y0, b[1]), (b[0], y1, b[1]), (a[0], y1, a[1]), (nx, 0, nz), mat_wall, (0, uh), (slen / 12.0, uh), (slen / 12.0, 0), (0, 0))


# =============================================================================
# 3. Construct Campus Cold & Hot Energy Station from 1:500 CAD Site Plan
# =============================================================================
def build_campus_nodes() -> List[Tuple[str, MeshBuilder]]:
    """Build all named campus nodes aligned to the 1:500 CAD blueprint."""
    nodes: List[Tuple[str, MeshBuilder]] = []

    # -------------------------------------------------------------------------
    # Node 1: Env_CampusGround (Site ground, Xuefu St, curved east loop, greenery, trees)
    # -------------------------------------------------------------------------
    env = MeshBuilder()
    # Base campus concrete/paver ground (184m x 204m)
    env.add_box(0.0, -0.35, 0.0, 196.0, 0.7, 214.0, "mat_paver", "mat_paver", uv_tile_x=18.0, uv_tile_y=18.0)

    # South arterial road: 学府街 (Xuefu Street)
    env.add_box(0.0, 0.04, 102.0, 212.0, 0.08, 18.0, "mat_asphalt", "mat_asphalt", uv_tile_x=14.0)
    # White dashed road lane markings along 学府街
    for rx in range(-92, 96, 14):
        env.add_box(rx, 0.10, 102.0, 6.5, 0.04, 0.45, "mat_lane_mark", "mat_lane_mark")
    # North road (北侧道路)
    env.add_box(0.0, 0.04, -101.0, 200.0, 0.08, 11.0, "mat_asphalt", "mat_asphalt", uv_tile_x=14.0)
    # West internal service road (综合管沟通道)
    env.add_box(-47.0, 0.05, 5.0, 11.5, 0.08, 178.0, "mat_asphalt", "mat_asphalt", uv_tile_x=12.0)
    # East curving campus driveway loop (from CAD east plaza)
    env.add_box(60.0, 0.05, 8.0, 11.0, 0.08, 168.0, "mat_asphalt", "mat_asphalt", uv_tile_x=12.0)
    env.add_box(16.0, 0.05, 26.0, 96.0, 0.08, 9.0, "mat_asphalt", "mat_asphalt", uv_tile_x=12.0)
    env.add_box(-6.0, 0.05, -24.0, 84.0, 0.08, 8.5, "mat_asphalt", "mat_asphalt", uv_tile_x=12.0)

    # Underground garage deck (-1F 覆土绿化广场, central-west)
    env.add_box(-33.0, 0.14, -38.0, 32.0, 0.22, 30.0, "mat_grass", "mat_grass", uv_tile_x=12.0)
    # Garage ramp entrance canopy
    env.add_box(-42.0, 0.9, -22.0, 7.5, 1.8, 11.0, "mat_glass_canopy", "mat_glass_canopy")

    # Green courtyards & 学府公园 greenery (SE & East)
    env.add_box(76.0, 0.12, 46.0, 22.0, 0.18, 84.0, "mat_grass", "mat_grass", uv_tile_x=12.0)
    env.add_box(76.0, 0.12, -48.0, 22.0, 0.18, 72.0, "mat_grass", "mat_grass", uv_tile_x=12.0)
    env.add_box(8.0, 0.12, -43.0, 24.0, 0.18, 22.0, "mat_grass", "mat_grass", uv_tile_x=10.0)
    env.add_box(38.0, 0.12, 54.0, 26.0, 0.18, 44.0, "mat_grass", "mat_grass", uv_tile_x=12.0)
    env.add_box(-76.0, 0.12, 62.0, 18.0, 0.18, 42.0, "mat_grass", "mat_grass", uv_tile_x=10.0)

    # Campus perimeter boundary wall + East Gatehouse (1F 门卫)
    env.add_box(-88.0, 1.1, 0.0, 0.8, 2.2, 184.0, "mat_parapet", "mat_parapet")
    env.add_box(88.0, 1.1, -48.0, 0.8, 2.2, 88.0, "mat_parapet", "mat_parapet")
    env.add_box(88.0, 1.1, 56.0, 0.8, 2.2, 72.0, "mat_parapet", "mat_parapet")
    env.add_box(84.0, 2.0, 6.0, 5.5, 4.0, 7.5, "mat_facade_warm", "mat_roof", uv_tile_x=8.0, uv_tile_y=6.0)

    # Stylized 3D trees lining 学府街, east plaza, and central courtyard
    tree_coords = [
        (-74, 90, 1.1), (-58, 90, 1.0), (-36, 90, 1.15), (-14, 90, 1.05), (12, 90, 1.1), (34, 90, 1.0), (54, 90, 1.1), (74, 90, 1.2),
        (74, 72, 1.15), (76, 54, 1.2), (74, 34, 1.05), (76, -24, 1.1), (74, -46, 1.15), (76, -68, 1.05),
        (42, 42, 1.0), (46, 62, 1.1), (34, 72, 0.95),
        (-30, -34, 0.95), (-22, -44, 1.0), (6, -42, 0.95), (14, -48, 0.9),
        (-76, 52, 1.0), (-74, 72, 1.05),
    ]
    for tx, tz, ts in tree_coords:
        env.add_tree(tx, tz, ts)

    nodes.append(("Env_CampusGround", env))

    # -------------------------------------------------------------------------
    # Node 2: Bldg_NW_11F住院主楼 (CAD: 11F H=42.20m + 3F 裙房)
    # -------------------------------------------------------------------------
    b_nw = MeshBuilder()
    # 11F Main Inpatient Tower (H=42.2m)
    b_nw.add_box(-44.0, 21.1, -74.0, 44.0, 42.2, 22.0, "mat_facade_tower", "mat_roof", uv_tile_x=14.0, uv_tile_y=15.0)
    # 3F South-West Podium & Entrance Canopy (H=13.5m)
    b_nw.add_box(-56.0, 6.75, -59.0, 20.0, 13.5, 11.0, "mat_facade_tower", "mat_roof", uv_tile_x=12.0, uv_tile_y=12.0)
    b_nw.add_box(-36.0, 2.4, -61.5, 14.0, 0.7, 5.5, "mat_glass_canopy", "mat_glass_canopy")
    add_building_details(b_nw, -44.0, -74.0, 44.0, 22.0, 42.2, parapet_h=1.4, add_penthouse=True, add_rooftop_units=True)
    nodes.append(("Bldg_NW_11F住院主楼", b_nw))

    # -------------------------------------------------------------------------
    # Node 3: Bldg_NE_北翼综合楼 (CAD: 6F/11F H=33.60m)
    # -------------------------------------------------------------------------
    b_ne = MeshBuilder()
    b_ne.add_box(12.0, 16.8, -76.0, 56.0, 33.6, 17.5, "mat_facade_tower", "mat_roof", uv_tile_x=14.0, uv_tile_y=14.5)
    # East 6F stepped annex (H=22.5m)
    b_ne.add_box(48.0, 11.25, -74.0, 18.0, 22.5, 16.0, "mat_facade_warm", "mat_roof", uv_tile_x=12.0, uv_tile_y=13.5)
    add_building_details(b_ne, 12.0, -76.0, 56.0, 17.5, 33.6, parapet_h=1.2, add_penthouse=True, add_rooftop_units=True)
    nodes.append(("Bldg_NE_北翼综合楼", b_ne))

    # -------------------------------------------------------------------------
    # Node 4: Bldg_Curve_4F弧形医技门诊楼 (CAD: 标志性半圆形/D形 4F H=17.30m)
    # -------------------------------------------------------------------------
    b_curve = MeshBuilder()
    # Sweeping semi-circular east-facing wing around courtyard (16 smooth segments)
    add_curved_building(
        b_curve,
        center_x=12.0,
        center_z=-42.0,
        inner_r=17.0,
        outer_r=36.0,
        ang_start_deg=-86.0,
        ang_end_deg=86.0,
        y0=0.0,
        y1=17.3,
        mat_wall="mat_facade_warm",
        mat_roof="mat_roof",
        segs=16,
    )
    # West linear spine closing the D-shaped courtyard
    b_curve.add_box(-6.0, 8.65, -42.0, 14.0, 17.3, 44.0, "mat_facade_warm", "mat_roof", uv_tile_x=12.0, uv_tile_y=13.0)
    add_building_details(b_curve, -6.0, -42.0, 14.0, 44.0, 17.3, parapet_h=1.0, add_penthouse=False, add_rooftop_units=True)
    nodes.append(("Bldg_Curve_4F弧形医技门诊楼", b_curve))

    # -------------------------------------------------------------------------
    # Node 5: Bldg_MidE_6号医技综合楼 (CAD: 4F H=15.10m + 2F 东翼与连廊)
    # -------------------------------------------------------------------------
    b_mide = MeshBuilder()
    b_mide.add_box(8.0, 7.55, 4.0, 38.0, 15.1, 24.0, "mat_facade_south", "mat_roof", uv_tile_x=13.0, uv_tile_y=13.0)
    # East 2F annex (H=8.8m)
    b_mide.add_box(36.0, 4.4, 4.0, 18.0, 8.8, 20.0, "mat_facade_warm", "mat_roof", uv_tile_x=11.0, uv_tile_y=11.0)
    # 2F elevated glass skybridge connecting north curved wing
    b_mide.add_box(2.0, 6.2, -13.0, 7.5, 4.2, 12.0, "mat_glass_canopy", "mat_roof")
    add_building_details(b_mide, 8.0, 4.0, 38.0, 24.0, 15.1, parapet_h=0.9, add_penthouse=True, add_rooftop_units=False)
    nodes.append(("Bldg_MidE_6号医技综合楼", b_mide))

    # -------------------------------------------------------------------------
    # Node 6: Bldg_MidW_综合业务楼 (CAD: 西侧 3F H=14.10m)
    # -------------------------------------------------------------------------
    b_midw = MeshBuilder()
    b_midw.add_box(-33.0, 7.05, 1.0, 32.0, 14.1, 22.0, "mat_facade_warm", "mat_roof", uv_tile_x=12.0, uv_tile_y=13.0)
    add_building_details(b_midw, -33.0, 1.0, 32.0, 22.0, 14.1, parapet_h=0.9, add_penthouse=False, add_rooftop_units=True)
    nodes.append(("Bldg_MidW_综合业务楼", b_midw))

    # -------------------------------------------------------------------------
    # Node 7: Bldg_South_1号康复门诊主楼 (CAD: 7F H=29.25m + 4F H=14.20m + 2F连廊 + 4F电梯)
    # -------------------------------------------------------------------------
    b_south = MeshBuilder()
    # Rear 7F main block (H=29.25m)
    b_south.add_box(-16.0, 14.625, 44.0, 66.0, 29.25, 20.0, "mat_facade_south", "mat_roof", uv_tile_x=14.0, uv_tile_y=14.5)
    add_building_details(b_south, -16.0, 44.0, 66.0, 20.0, 29.25, parapet_h=1.2, add_penthouse=True, add_rooftop_units=True)
    # Front 4F outpatient building along 学府街 (H=14.20m)
    b_south.add_box(-16.0, 7.1, 74.0, 68.0, 14.2, 18.0, "mat_facade_warm", "mat_roof", uv_tile_x=13.0, uv_tile_y=13.0)
    add_building_details(b_south, -16.0, 74.0, 68.0, 18.0, 14.2, parapet_h=0.9, add_penthouse=False, add_rooftop_units=False)
    # 1#康复楼2F连廊 (Elevated glazed corridor linking 7F and 4F)
    b_south.add_box(-16.0, 6.4, 59.0, 11.0, 4.4, 14.0, "mat_glass_canopy", "mat_roof")
    # 1#康复楼电梯 4F (Vertical glass elevator tower on west side)
    b_south.add_box(-52.0, 8.8, 56.0, 6.0, 17.6, 6.0, "mat_glass_canopy", "mat_roof")
    # South entrance grand glass canopy facing 学府街
    b_south.add_box(-16.0, 4.2, 85.5, 22.0, 0.8, 5.5, "mat_glass_canopy", "mat_glass_canopy")
    nodes.append(("Bldg_South_1号康复门诊主楼", b_south))

    # -------------------------------------------------------------------------
    # Node 8: Bldg_HVAC_冷热源风冷热泵机房 (Northwest plant + 4 heat-pump arrays)
    # -------------------------------------------------------------------------
    b_hvac = MeshBuilder()
    # Main plant house
    b_hvac.add_box(-69.0, 4.6, -46.0, 24.0, 9.2, 26.0, "mat_louver", "mat_roof", uv_tile_x=10.0, uv_tile_y=8.0)
    add_building_details(b_hvac, -69.0, -46.0, 24.0, 26.0, 9.2, parapet_h=0.9, add_penthouse=False, add_rooftop_units=False)
    # 4 detailed rooftop air-cooled heat pump modular chillers with fan shrouds
    for r_idx in range(2):
        for c_idx in range(2):
            ux = -74.5 + c_idx * 10.5
            uz = -52.5 + r_idx * 12.5
            b_hvac.add_box(ux, 10.7, uz, 7.6, 3.0, 4.4, "mat_equipment", "mat_equipment")
            for f_off in (-2.2, 0.0, 2.2):
                b_hvac.add_cylinder((ux + f_off, 12.2, uz), (ux + f_off, 12.9, uz), 0.85, "mat_dark_metal", segs=10)
    nodes.append(("Bldg_HVAC_冷热源风冷热泵机房", b_hvac))

    # -------------------------------------------------------------------------
    # Node 9: Bldg_HYD_板式换热与水力输配站 (West hydronic_station)
    # -------------------------------------------------------------------------
    b_sub = MeshBuilder()
    b_sub.add_box(-69.0, 4.2, 26.0, 20.0, 8.4, 22.0, "mat_louver", "mat_roof", uv_tile_x=10.0, uv_tile_y=8.0)
    # Warning accent trim band
    b_sub.add_box(-69.0, 7.6, 26.0, 20.4, 0.65, 22.4, "mat_warning_amber", "mat_warning_amber")
    add_building_details(b_sub, -69.0, 26.0, 20.0, 22.0, 8.4, parapet_h=0.8, add_penthouse=False, add_rooftop_units=False)
    nodes.append(("Bldg_HYD_板式换热与水力输配站", b_sub))

    # -------------------------------------------------------------------------
    # Node 10: Pipe_HVAC_室外空调供回水管网 (CAD 1:500 Outdoor HVAC Supply/Return Piping)
    # -------------------------------------------------------------------------
    pipe = MeshBuilder()

    def add_dual_pipe(
        pts_xz: List[Tuple[float, float]],
        radius: float,
        y_elev: float = 1.35,
        sep: float = 0.85,
    ) -> None:
        """Draw parallel Supply (cyan) and Return (orange) 3D pipes with support piers."""
        sup_pts = [(x - sep * 0.5, y_elev, z - sep * 0.5) for (x, z) in pts_xz]
        ret_pts = [(x + sep * 0.5, y_elev, z + sep * 0.5) for (x, z) in pts_xz]
        pipe.add_pipe_run(sup_pts, radius, "mat_pipe_supply", segs=10)
        pipe.add_pipe_run(ret_pts, radius, "mat_pipe_return", segs=10)
        # Concrete pipe-trench guide pedestals along straight runs
        for i in range(len(pts_xz) - 1):
            x0, z0 = pts_xz[i]
            x1, z1 = pts_xz[i + 1]
            dist = math.hypot(x1 - x0, z1 - z0)
            steps = max(1, int(dist // 14.0))
            for s in range(1, steps + 1):
                t = s / (steps + 1)
                px = x0 + (x1 - x0) * t
                pz = z0 + (z1 - z0) * t
                pipe.add_box(px, y_elev * 0.45, pz, 1.5, y_elev * 0.9, 1.5, "mat_pipe_support", "mat_pipe_support")

    def add_entry_manifold(x: float, z: float, y_elev: float = 1.35) -> None:
        """Building entry HVAC manifold / valve station (供暖/供冷入口装置大样)."""
        # Vertical risers into building
        pipe.add_cylinder((x - 0.45, 0.2, z), (x - 0.45, y_elev + 1.8, z), 0.34, "mat_pipe_supply", segs=8)
        pipe.add_cylinder((x + 0.45, 0.2, z), (x + 0.45, y_elev + 1.8, z), 0.34, "mat_pipe_return", segs=8)
        # Balancing valve body & actuator housing
        pipe.add_box(x, y_elev + 1.4, z, 1.8, 0.9, 1.1, "mat_valve_gold", "mat_valve_gold")

    # 1. DN200 主干管：从西北冷热源风冷热泵机房出发，沿 2400×1400 现状综合管沟向南贯穿全院
    add_dual_pipe([(-57.0, -46.0), (-51.0, -46.0), (-51.0, 26.0), (-51.0, 58.0)], radius=0.46, y_elev=1.45, sep=1.15)

    # 2. 北支干管 (DN200 -> DN150)：接入 11F 住院主楼、6F/11F 北翼综合楼、4F 弧形医技门诊楼
    add_dual_pipe([(-51.0, -46.0), (-51.0, -61.0), (-36.0, -61.0), (-14.0, -61.0), (-14.0, -66.0)], radius=0.40, y_elev=1.40, sep=1.0)
    add_dual_pipe([(-14.0, -61.0), (14.0, -61.0), (14.0, -66.0)], radius=0.34, y_elev=1.35, sep=0.9)
    add_entry_manifold(-36.0, -62.5)   # 11F 住院主楼入口
    add_entry_manifold(14.0, -66.5)    # 北翼综合楼入口
    add_entry_manifold(-12.5, -48.0)   # 4F 弧形楼西侧入口
    add_dual_pipe([(-51.0, -48.0), (-13.0, -48.0)], radius=0.34, y_elev=1.35, sep=0.9)

    # 3. 中部支管 (DN100 / DN125)：接入中西侧 3F 综合业务楼 & 中东侧 6号医技综合楼
    add_dual_pipe([(-51.0, -8.0), (-49.0, -8.0), (-33.0, -8.0)], radius=0.30, y_elev=1.30, sep=0.8)
    add_entry_manifold(-33.0, -9.5)    # 3F 综合业务楼入口
    add_dual_pipe([(-51.0, 20.0), (-14.0, 20.0), (8.0, 20.0), (8.0, 16.5)], radius=0.34, y_elev=1.32, sep=0.85)
    add_entry_manifold(8.0, 16.0)      # 6号医技综合楼入口

    # 4. 南侧支干管 (DN150 -> DN100)：接入 7F 1号康复门诊主楼 & 4F 沿学府街门诊裙楼
    add_dual_pipe([(-51.0, 58.0), (-32.0, 58.0), (12.0, 58.0)], radius=0.36, y_elev=1.35, sep=0.9)
    add_dual_pipe([(-32.0, 58.0), (-32.0, 54.5)], radius=0.30, y_elev=1.30, sep=0.8)
    add_dual_pipe([(-32.0, 58.0), (-32.0, 64.5)], radius=0.30, y_elev=1.30, sep=0.8)
    add_dual_pipe([(12.0, 58.0), (12.0, 54.5)], radius=0.30, y_elev=1.30, sep=0.8)
    add_dual_pipe([(12.0, 58.0), (12.0, 64.5)], radius=0.30, y_elev=1.30, sep=0.8)
    add_entry_manifold(-32.0, 54.0)    # 7F 康复主楼西入口
    add_entry_manifold(12.0, 54.0)     # 7F 康复主楼东入口
    add_entry_manifold(-32.0, 65.0)    # 4F 沿街门诊楼西入口
    add_entry_manifold(12.0, 65.0)     # 4F 沿街门诊楼东入口

    nodes.append(("Pipe_HVAC_室外空调供回水管网", pipe))
    return nodes


# =============================================================================
# 4. Pack All Meshes + Embedded PNG Textures into Binary glTF 2.0 (.glb)
# =============================================================================
def export_glb(nodes: List[Tuple[str, MeshBuilder]], out_path: Path) -> None:
    # Generate procedural PNG textures
    tex_pngs: Dict[str, bytes] = {
        "tex_facade_tower": make_facade_texture((228, 232, 236), (186, 196, 206), (48, 86, 118), (110, 122, 134), floors=5, cols=8, size=256, seed=11),
        "tex_facade_warm": make_facade_texture((226, 214, 194), (192, 174, 150), (54, 88, 112), (122, 114, 104), floors=4, cols=8, size=256, seed=23),
        "tex_facade_south": make_facade_texture((218, 224, 230), (176, 148, 134), (44, 78, 108), (105, 115, 125), floors=5, cols=8, size=256, seed=37),
        "tex_louver": make_louver_texture((156, 166, 178), size=128),
        "tex_roof": make_roof_texture((162, 169, 176), size=128),
        "tex_asphalt": make_asphalt_texture(size=128),
        "tex_grass": make_grass_texture(size=128),
        "tex_paver": make_paver_texture(size=128),
    }

    # Material definitions: (baseColorFactor, metallic, roughness, emissive, texture_key)
    mat_specs: Dict[str, Tuple[List[float], float, float, List[float], Optional[str]]] = {
        "mat_facade_tower": ([1.0, 1.0, 1.0, 1.0], 0.15, 0.35, [0.0, 0.0, 0.0], "tex_facade_tower"),
        "mat_facade_warm": ([1.0, 1.0, 1.0, 1.0], 0.10, 0.42, [0.0, 0.0, 0.0], "tex_facade_warm"),
        "mat_facade_south": ([1.0, 1.0, 1.0, 1.0], 0.14, 0.38, [0.0, 0.0, 0.0], "tex_facade_south"),
        "mat_louver": ([1.0, 1.0, 1.0, 1.0], 0.25, 0.55, [0.0, 0.0, 0.0], "tex_louver"),
        "mat_roof": ([1.0, 1.0, 1.0, 1.0], 0.05, 0.78, [0.0, 0.0, 0.0], "tex_roof"),
        "mat_asphalt": ([1.0, 1.0, 1.0, 1.0], 0.02, 0.88, [0.0, 0.0, 0.0], "tex_asphalt"),
        "mat_grass": ([1.0, 1.0, 1.0, 1.0], 0.0, 0.90, [0.0, 0.0, 0.0], "tex_grass"),
        "mat_paver": ([1.0, 1.0, 1.0, 1.0], 0.02, 0.82, [0.0, 0.0, 0.0], "tex_paver"),
        "mat_parapet": ([0.82, 0.85, 0.88, 1.0], 0.05, 0.65, [0.0, 0.0, 0.0], None),
        "mat_glass_canopy": ([0.34, 0.64, 0.84, 1.0], 0.35, 0.18, [0.03, 0.08, 0.14], None),
        "mat_equipment": ([0.68, 0.74, 0.80, 1.0], 0.35, 0.45, [0.0, 0.0, 0.0], None),
        "mat_dark_metal": ([0.20, 0.24, 0.30, 1.0], 0.50, 0.40, [0.0, 0.0, 0.0], None),
        "mat_warning_amber": ([0.94, 0.66, 0.14, 1.0], 0.10, 0.50, [0.08, 0.05, 0.0], None),
        "mat_lane_mark": ([0.92, 0.94, 0.96, 1.0], 0.0, 0.80, [0.02, 0.02, 0.02], None),
        "mat_trunk": ([0.36, 0.25, 0.18, 1.0], 0.0, 0.90, [0.0, 0.0, 0.0], None),
        "mat_foliage_dark": ([0.16, 0.42, 0.22, 1.0], 0.0, 0.85, [0.0, 0.0, 0.0], None),
        "mat_foliage_light": ([0.26, 0.54, 0.28, 1.0], 0.0, 0.82, [0.0, 0.0, 0.0], None),
        # Outdoor HVAC Piping (clearly visible with subtle engineering emissive glow)
        "mat_pipe_supply": ([0.08, 0.78, 0.96, 1.0], 0.45, 0.25, [0.06, 0.26, 0.36], None),
        "mat_pipe_return": ([0.98, 0.46, 0.16, 1.0], 0.45, 0.25, [0.32, 0.12, 0.04], None),
        "mat_pipe_support": ([0.52, 0.56, 0.62, 1.0], 0.10, 0.80, [0.0, 0.0, 0.0], None),
        "mat_valve_gold": ([0.96, 0.76, 0.18, 1.0], 0.55, 0.30, [0.16, 0.11, 0.02], None),
    }

    bin_data = bytearray()
    buffer_views: List[dict] = []
    accessors: List[dict] = []
    images: List[dict] = []
    textures: List[dict] = []
    materials: List[dict] = []
    meshes: List[dict] = []
    gltf_nodes: List[dict] = []

    def append_bytes(raw: bytes, target: Optional[int] = None) -> int:
        while len(bin_data) % 4 != 0:
            bin_data.append(0)
        offset = len(bin_data)
        bin_data.extend(raw)
        bv = {"buffer": 0, "byteOffset": offset, "byteLength": len(raw)}
        if target is not None:
            bv["target"] = target
        idx = len(buffer_views)
        buffer_views.append(bv)
        return idx

    # 1. Embed PNG images & textures
    tex_index_map: Dict[str, int] = {}
    for tex_key, png_bytes in tex_pngs.items():
        bv_idx = append_bytes(png_bytes)
        img_idx = len(images)
        images.append({"bufferView": bv_idx, "mimeType": "image/png", "name": tex_key})
        tex_idx = len(textures)
        textures.append({"sampler": 0, "source": img_idx, "name": tex_key})
        tex_index_map[tex_key] = tex_idx

    # 2. Build materials list
    mat_index_map: Dict[str, int] = {}
    for m_name, (col, met, rough, emis, tex_key) in mat_specs.items():
        pbr: dict = {
            "baseColorFactor": col,
            "metallicFactor": met,
            "roughnessFactor": rough,
        }
        if tex_key is not None:
            pbr["baseColorTexture"] = {"index": tex_index_map[tex_key]}
        m_obj: dict = {"name": m_name, "pbrMetallicRoughness": pbr}
        if any(v > 0 for v in emis):
            m_obj["emissiveFactor"] = emis
        mat_index_map[m_name] = len(materials)
        materials.append(m_obj)

    # 3. Build meshes & nodes
    for node_name, mb in nodes:
        prims = []
        for mat_name, geom in mb.parts.items():
            if not geom["idx"]:
                continue
            pos = geom["pos"]
            norm = geom["norm"]
            uv = geom["uv"]
            idx = geom["idx"]
            v_count = len(pos) // 3

            # Compute min/max for POSITION accessor
            xs, ys, zs = pos[0::3], pos[1::3], pos[2::3]
            p_min = [min(xs), min(ys), min(zs)]
            p_max = [max(xs), max(ys), max(zs)]

            bv_pos = append_bytes(struct.pack(f"<{len(pos)}f", *pos), target=34962)
            acc_pos = len(accessors)
            accessors.append({
                "bufferView": bv_pos, "componentType": 5126, "count": v_count,
                "type": "VEC3", "min": p_min, "max": p_max,
            })

            bv_norm = append_bytes(struct.pack(f"<{len(norm)}f", *norm), target=34962)
            acc_norm = len(accessors)
            accessors.append({
                "bufferView": bv_norm, "componentType": 5126, "count": v_count, "type": "VEC3",
            })

            bv_uv = append_bytes(struct.pack(f"<{len(uv)}f", *uv), target=34962)
            acc_uv = len(accessors)
            accessors.append({
                "bufferView": bv_uv, "componentType": 5126, "count": v_count, "type": "VEC2",
            })

            if v_count < 65536:
                bv_idx = append_bytes(struct.pack(f"<{len(idx)}H", *idx), target=34963)
                idx_comp = 5123
            else:
                bv_idx = append_bytes(struct.pack(f"<{len(idx)}I", *idx), target=34963)
                idx_comp = 5125
            acc_idx = len(accessors)
            accessors.append({
                "bufferView": bv_idx, "componentType": idx_comp, "count": len(idx), "type": "SCALAR",
            })

            prims.append({
                "attributes": {
                    "POSITION": acc_pos,
                    "NORMAL": acc_norm,
                    "TEXCOORD_0": acc_uv,
                },
                "indices": acc_idx,
                "material": mat_index_map[mat_name],
            })

        mesh_idx = len(meshes)
        meshes.append({"name": f"Mesh_{node_name}", "primitives": prims})
        gltf_nodes.append({"name": node_name, "mesh": mesh_idx})

    while len(bin_data) % 4 != 0:
        bin_data.append(0)

    hmi_devices = []
    hmi_pipes = []
    for n in gltf_nodes:
        nm = n.get("name", "")
        if nm.startswith("Bldg_"):
            disp = nm.split("_", 2)[-1] if nm.count("_") >= 2 else nm
            hmi_devices.append({
                "node": nm,
                "name": disp,
                "data": [
                    {"name": "供水温度", "unit": "℃", "val": "7.0"},
                    {"name": "回水温度", "unit": "℃", "val": "12.0"},
                ],
            })
        elif nm.startswith("Pipe_"):
            hmi_pipes.append({
                "node": nm,
                "no": nm,
                "name": "供水干管" if "Supply" in nm else "回水干管",
                "mediumLabel": "冷冻/采暖供水" if "Supply" in nm else "冷冻/采暖回水",
            })
    if gltf_nodes:
        gltf_nodes[0]["extras"] = {
            "hmi": {
                "schema": "1.0.0",
                "name": "山西省第五人民医院 · 院区冷热源管网",
                "units": "m",
                "up": "Y",
                "devices": hmi_devices,
                "pipes": hmi_pipes,
            }
        }

    gltf = {
        "asset": {"version": "2.0", "generator": "CampusHvacNetwork-GLB-Builder/2.0"},
        "scene": 0,
        "scenes": [{"name": "Shanxi5thHospitalCampus", "nodes": list(range(len(gltf_nodes)))}],
        "nodes": gltf_nodes,
        "meshes": meshes,
        "materials": materials,
        "textures": textures,
        "images": images,
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}],
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_data)}],
    }

    json_bytes = json.dumps(gltf, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_data)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total_len))
        f.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))
        f.write(json_bytes)
        f.write(struct.pack("<II", len(bin_data), 0x004E4942))
        f.write(bin_data)

    print(f"Generated {out_path} ({out_path.stat().st_size / 1024:.1f} KB), nodes={len(gltf_nodes)}, textures={len(textures)}")


if __name__ == "__main__":
    campus_nodes = build_campus_nodes()
    export_glb(campus_nodes, OUT_PATH)
