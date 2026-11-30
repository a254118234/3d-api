#!/usr/bin/env python3
"""
twin_asset_cli.py — Deterministic Local 3DGS (.ply/.splat) & glTF (.glb) Asset Pipeline CLI
===========================================================================================
Designed for heavy 3D assets (10MB ~ 500MB+) and seamless local AI agent collaboration
(WorkBuddy / DeepSeek / Codewhale). Processes binary 3D files locally without sending binary
payloads to online LLMs, and emits compact (<5KB) `asset-manifest.json` sidecars.

Subcommands:
  1. inspect <path> [--out <manifest.json>]
  2. process-splat <in.ply|in.splat> -o <out.splat> [--center] [--crop-bbox x0,y0,z0,x1,y1,z1]
                   [--max-radius R] [--min-alpha A] [--max-splats N]
  3. process-glb <in.glb> -o <out.glb> [--center]
  4. register <path> [--label <name>] [--policy hybrid-3dgs-glb|pure-glb]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import struct
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SH_C0 = 0.28209479177387814
PLY_TYPE_FMT: Dict[str, Tuple[str, int]] = {
    "char": ("b", 1),
    "int8": ("b", 1),
    "uchar": ("B", 1),
    "uint8": ("B", 1),
    "short": ("h", 2),
    "int16": ("h", 2),
    "ushort": ("H", 2),
    "uint16": ("H", 2),
    "int": ("i", 4),
    "int32": ("i", 4),
    "uint": ("I", 4),
    "uint32": ("I", 4),
    "float": ("f", 4),
    "float32": ("f", 4),
    "double": ("d", 8),
    "float64": ("d", 8),
}


def compute_sha256(fp: Path) -> str:
    h = hashlib.sha256()
    with fp.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _clamp_u8(v: float) -> int:
    if math.isnan(v) or math.isinf(v):
        return 0
    return max(0, min(255, int(round(v))))


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-min(x, 60.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(x, -60.0))
    return z / (1.0 + z)


def _recommend_camera(bounds_min: List[float], bounds_max: List[float]) -> Dict[str, Any]:
    cx = (bounds_min[0] + bounds_max[0]) * 0.5
    cy = (bounds_min[1] + bounds_max[1]) * 0.5
    cz = (bounds_min[2] + bounds_max[2]) * 0.5
    span = max(
        bounds_max[0] - bounds_min[0],
        bounds_max[1] - bounds_min[1],
        bounds_max[2] - bounds_min[2],
        1.0,
    )
    dist = round(span * 1.35, 2)
    return {
        "position": [round(cx, 2), round(cy + dist * 0.48, 2), round(cz + dist, 2)],
        "target": [round(cx, 2), round(cy, 2), round(cz, 2)],
        "fov": 45.0,
    }


def _mat4_mul(a: List[float], b: List[float]) -> List[float]:
    out = [0.0] * 16
    for col in range(4):
        c4 = col * 4
        b0, b1, b2, b3 = b[c4], b[c4 + 1], b[c4 + 2], b[c4 + 3]
        out[c4] = a[0] * b0 + a[4] * b1 + a[8] * b2 + a[12] * b3
        out[c4 + 1] = a[1] * b0 + a[5] * b1 + a[9] * b2 + a[13] * b3
        out[c4 + 2] = a[2] * b0 + a[6] * b1 + a[10] * b2 + a[14] * b3
        out[c4 + 3] = a[3] * b0 + a[7] * b1 + a[11] * b2 + a[15] * b3
    return out


def _mat4_from_trs(
    t: Optional[List[float]],
    q: Optional[List[float]],
    s: Optional[List[float]],
) -> List[float]:
    tx, ty, tz = (t or [0.0, 0.0, 0.0])[:3]
    qx, qy, qz, qw = (q or [0.0, 0.0, 0.0, 1.0])[:4]
    sx, sy, sz = (s or [1.0, 1.0, 1.0])[:3]
    x2, y2, z2 = qx + qx, qy + qy, qz + qz
    xx, xy, xz = qx * x2, qx * y2, qx * z2
    yy, yz, zz = qy * y2, qy * z2, qz * z2
    wx, wy, wz = qw * x2, qw * y2, qw * z2
    return [
        (1.0 - (yy + zz)) * sx, (xy + wz) * sx, (xz - wy) * sx, 0.0,
        (xy - wz) * sy, (1.0 - (xx + zz)) * sy, (yz + wx) * sy, 0.0,
        (xz + wy) * sz, (yz - wx) * sz, (1.0 - (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


# =============================================================================
# 1. GLB Inspection & Origin-Centering Preprocessor
# =============================================================================


def inspect_glb(fp: Path) -> Dict[str, Any]:
    raw = fp.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError(f"{fp}: Not a valid glTF 2.0 binary (.glb)")
    version, _ = struct.unpack_from("<II", raw, 4)
    offset = 12
    gltf: Optional[Dict[str, Any]] = None
    while offset + 8 <= len(raw):
        c_len, c_type = struct.unpack_from("<II", raw, offset)
        offset += 8
        if c_type == 0x4E4F534A:
            gltf = json.loads(raw[offset : offset + c_len].decode("utf-8"))
            break
        offset += c_len
    if not isinstance(gltf, dict):
        raise ValueError(f"{fp}: Missing JSON chunk in .glb")

    nodes = gltf.get("nodes") or []
    meshes = gltf.get("meshes") or []
    accessors = gltf.get("accessors") or []
    materials = gltf.get("materials") or []
    animations = gltf.get("animations") or []

    min_xyz = [float("inf")] * 3
    max_xyz = [float("-inf")] * 3
    fans: List[str] = []
    pipes: List[str] = []
    interactive_nodes: List[Dict[str, Any]] = []
    seen_interactive: set[str] = set()
    ident = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]

    def walk(n_idx: int, parent_m: List[float], depth: int, group_key: Optional[str] = None) -> None:
        if n_idx < 0 or n_idx >= len(nodes):
            return
        nd = nodes[n_idx]
        nm = str(nd.get("name") or f"Node_{n_idx}")
        if nm.endswith("_flow"):
            return
        lm = list(nd["matrix"]) if isinstance(nd.get("matrix"), list) and len(nd["matrix"]) == 16 else _mat4_from_trs(nd.get("translation"), nd.get("rotation"), nd.get("scale"))
        wm = _mat4_mul(parent_m, lm)

        lower = nm.lower()
        is_fan = ("_spin_fan" in lower or lower.endswith("_fan") or "扇叶" in nm) and "fan-rim" not in lower
        is_pipe = nm.startswith(("Pipe_", "L-")) or lower.endswith("_pipe") or any(k in nm for k in ("管网", "供水", "回水", "弯头", "三通", "两通", "四通", "管线"))
        is_env = nm.startswith(("Env_", "Ground", "Road")) or any(k in nm for k in ("地面", "道路", "绿化", "停车场", "连廊", "出入口"))
        is_container = (depth == 0 and nd.get("mesh") is None and bool(nd.get("children"))) or nm in {"设备", "管线", "地下设施与管网示意"}

        if is_fan and nm not in fans:
            fans.append(nm)
        if is_pipe and nm not in pipes:
            pipes.append(nm)

        curr_group = group_key
        if not curr_group and not is_fan and not is_pipe and not is_env and not is_container and depth <= 2 and not lower.startswith(("scene", "root", "world")):
            curr_group = nm
            if nm not in seen_interactive and (nd.get("mesh") is not None or nd.get("children")):
                seen_interactive.add(nm)
                interactive_nodes.append({"nodeName": nm, "depth": depth})

        m_idx = nd.get("mesh")
        if isinstance(m_idx, int) and 0 <= m_idx < len(meshes):
            for pr in meshes[m_idx].get("primitives") or []:
                p_idx = (pr.get("attributes") or {}).get("POSITION")
                if isinstance(p_idx, int) and 0 <= p_idx < len(accessors):
                    acc = accessors[p_idx]
                    amin, amax = acc.get("min"), acc.get("max")
                    if isinstance(amin, list) and isinstance(amax, list) and len(amin) >= 3 and len(amax) >= 3:
                        norm_div = 1.0
                        if acc.get("normalized"):
                            ctype = acc.get("componentType")
                            norm_div = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}.get(ctype, 1.0)
                        for x0 in (amin[0] / norm_div, amax[0] / norm_div):
                            for y0 in (amin[1] / norm_div, amax[1] / norm_div):
                                for z0 in (amin[2] / norm_div, amax[2] / norm_div):
                                    wx = wm[0] * x0 + wm[4] * y0 + wm[8] * z0 + wm[12]
                                    wy = wm[1] * x0 + wm[5] * y0 + wm[9] * z0 + wm[13]
                                    wz = wm[2] * x0 + wm[6] * y0 + wm[10] * z0 + wm[14]
                                    min_xyz[0] = min(min_xyz[0], wx)
                                    max_xyz[0] = max(max_xyz[0], wx)
                                    min_xyz[1] = min(min_xyz[1], wy)
                                    max_xyz[1] = max(max_xyz[1], wy)
                                    min_xyz[2] = min(min_xyz[2], wz)
                                    max_xyz[2] = max(max_xyz[2], wz)
        for ch in nd.get("children") or []:
            walk(ch, wm, depth + 1, curr_group)

    scenes = gltf.get("scenes") or []
    sc_idx = int(gltf.get("scene") or 0)
    roots = scenes[sc_idx].get("nodes", []) if 0 <= sc_idx < len(scenes) else list(range(len(nodes)))
    for r in roots:
        walk(r, ident, 0)

    if not math.isfinite(min_xyz[0]):
        min_xyz, max_xyz = [-1.0, 0.0, -1.0], [1.0, 2.0, 1.0]
    b_min = [round(v, 3) for v in min_xyz]
    b_max = [round(v, 3) for v in max_xyz]
    center = [round((b_min[i] + b_max[i]) * 0.5, 3) for i in range(3)]
    size = [round(b_max[i] - b_min[i], 3) for i in range(3)]
    offset_m = round(math.hypot(center[0], center[2]), 2)

    return {
        "schemaVersion": "1.0.0",
        "manifestType": "twin-asset-manifest",
        "fileName": fp.name,
        "format": "glb",
        "gltfVersion": f"{version}.0",
        "fileSizeBytes": fp.stat().st_size,
        "sha256": compute_sha256(fp),
        "recommendedPolicy": "pure-glb",
        "stats": {
            "nodeCount": len(nodes),
            "meshCount": len(meshes),
            "materialCount": len(materials),
            "animationCount": len(animations),
            "interactiveCount": len(interactive_nodes),
            "fanCount": len(fans),
            "pipeCount": len(pipes),
        },
        "bounds": {"min": b_min, "max": b_max, "center": center, "size": size},
        "originHealth": {
            "status": "ok" if offset_m < 250.0 else "warn_cad_drift",
            "offsetMeters": offset_m,
        },
        "recommendedCamera": _recommend_camera(b_min, b_max),
        "interactiveNodes": interactive_nodes[:40],
        "fans": fans[:24],
        "pipes": pipes[:32],
    }


def process_glb_center(in_fp: Path, out_fp: Path, center_origin: bool = True) -> Dict[str, Any]:
    info = inspect_glb(in_fp)
    if not center_origin:
        if in_fp.resolve() != out_fp.resolve():
            shutil.copy2(in_fp, out_fp)
        manifest = inspect_glb(out_fp)
        out_fp.with_suffix(out_fp.suffix + ".asset-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return manifest

    raw = in_fp.read_bytes()
    version, _ = struct.unpack_from("<II", raw, 4)
    offset = 12
    chunks: List[Tuple[int, bytes]] = []
    gltf: Optional[Dict[str, Any]] = None
    while offset + 8 <= len(raw):
        c_len, c_type = struct.unpack_from("<II", raw, offset)
        offset += 8
        c_bytes = raw[offset : offset + c_len]
        offset += c_len
        if c_type == 0x4E4F534A:
            gltf = json.loads(c_bytes.decode("utf-8"))
        chunks.append((c_type, c_bytes))
    assert isinstance(gltf, dict)

    cx, min_y, cz = info["bounds"]["center"][0], info["bounds"]["min"][1], info["bounds"]["center"][2]
    scenes = gltf.get("scenes") or []
    sc_idx = int(gltf.get("scene") or 0)
    roots = scenes[sc_idx].get("nodes", []) if 0 <= sc_idx < len(scenes) else []
    nodes = gltf.get("nodes") or []
    for r_idx in roots:
        nd = nodes[r_idx]
        if isinstance(nd.get("matrix"), list) and len(nd["matrix"]) == 16:
            nd["matrix"][12] -= cx
            nd["matrix"][13] -= min_y
            nd["matrix"][14] -= cz
        else:
            t = list(nd.get("translation") or [0.0, 0.0, 0.0])
            nd["translation"] = [t[0] - cx, t[1] - min_y, t[2] - cz]

    json_bytes = json.dumps(gltf, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    pad = (4 - (len(json_bytes) % 4)) % 4
    if pad:
        json_bytes += b" " * pad

    out_chunks = bytearray()
    for c_type, c_bytes in chunks:
        payload = json_bytes if c_type == 0x4E4F534A else c_bytes
        out_chunks += struct.pack("<II", len(payload), c_type) + payload

    total_len = 12 + len(out_chunks)
    out_fp.parent.mkdir(parents=True, exist_ok=True)
    out_fp.write_bytes(struct.pack("<4sII", b"glTF", version, total_len) + bytes(out_chunks))
    manifest = inspect_glb(out_fp)
    out_fp.with_suffix(".asset-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


# =============================================================================
# 2. 3DGS (.splat & .ply) Streaming Parser, Crop/Center/Decimate & Manifest CLI
# =============================================================================


def _parse_ply_header(f) -> Tuple[str, int, List[Tuple[str, str]]]:
    first = f.readline().strip()
    if first != b"ply":
        raise ValueError("Invalid PLY magic header")
    fmt = "binary_little_endian"
    vertex_count = 0
    in_vertex = False
    props: List[Tuple[str, str]] = []
    while True:
        line = f.readline()
        if not line:
            raise ValueError("Unexpected EOF inside PLY header")
        s = line.decode("ascii", errors="ignore").strip()
        if s == "end_header":
            break
        parts = s.split()
        if not parts:
            continue
        if parts[0] == "format":
            fmt = parts[1]
        elif parts[0] == "element":
            in_vertex = parts[1] == "vertex"
            if in_vertex:
                vertex_count = int(parts[2])
        elif parts[0] == "property" and in_vertex and len(parts) >= 3 and parts[1] != "list":
            props.append((parts[1], parts[2]))
    return fmt, vertex_count, props


def _iter_splat_records_from_file(fp: Path):
    """Yield `(x, y, z, sx, sy, sz, r, g, b, a, qw, qx, qy, qz)` from `.splat` or `.ply`."""
    suffix = fp.suffix.lower()
    if suffix == ".splat":
        rec_struct = struct.Struct("<ffffffBBBBBBBB")
        with fp.open("rb") as f:
            while True:
                buf = f.read(32 * 8192)
                if not buf:
                    break
                n = len(buf) // 32
                for i in range(n):
                    yield rec_struct.unpack_from(buf, i * 32)
        return

    if suffix == ".ply":
        with fp.open("rb") as f:
            fmt, v_count, props = _parse_ply_header(f)
            prop_names = [p[1] for p in props]
            idx_map = {name: idx for idx, name in enumerate(prop_names)}
            ix, iy, iz = idx_map.get("x", 0), idx_map.get("y", 1), idx_map.get("z", 2)
            i_fdc0, i_fdc1, i_fdc2 = idx_map.get("f_dc_0"), idx_map.get("f_dc_1"), idx_map.get("f_dc_2")
            i_r = idx_map.get("red", idx_map.get("r"))
            i_g = idx_map.get("green", idx_map.get("g"))
            i_b = idx_map.get("blue", idx_map.get("b"))
            i_op = idx_map.get("opacity", idx_map.get("alpha"))
            i_s0, i_s1, i_s2 = idx_map.get("scale_0"), idx_map.get("scale_1"), idx_map.get("scale_2")
            i_r0, i_r1, i_r2, i_r3 = idx_map.get("rot_0"), idx_map.get("rot_1"), idx_map.get("rot_2"), idx_map.get("rot_3")

            if fmt == "binary_little_endian":
                fmt_str = "<" + "".join(PLY_TYPE_FMT[p[0]][0] for p in props)
                row_struct = struct.Struct(fmt_str)
                row_size = row_struct.size
                remaining = v_count
                while remaining > 0:
                    batch_n = min(remaining, 4096)
                    buf = f.read(row_size * batch_n)
                    actual_n = len(buf) // row_size
                    if actual_n == 0:
                        break
                    for i in range(actual_n):
                        vals = row_struct.unpack_from(buf, i * row_size)
                        x, y, z = float(vals[ix]), float(vals[iy]), float(vals[iz])
                        if i_fdc0 is not None and i_fdc1 is not None and i_fdc2 is not None:
                            r = _clamp_u8((0.5 + SH_C0 * float(vals[i_fdc0])) * 255.0)
                            g = _clamp_u8((0.5 + SH_C0 * float(vals[i_fdc1])) * 255.0)
                            b = _clamp_u8((0.5 + SH_C0 * float(vals[i_fdc2])) * 255.0)
                        elif i_r is not None and i_g is not None and i_b is not None:
                            rv, gv, bv = float(vals[i_r]), float(vals[i_g]), float(vals[i_b])
                            scale_c = 255.0 if max(rv, gv, bv) <= 1.0 else 1.0
                            r, g, b = _clamp_u8(rv * scale_c), _clamp_u8(gv * scale_c), _clamp_u8(bv * scale_c)
                        else:
                            r, g, b = 180, 210, 240

                        a = _clamp_u8(_sigmoid(float(vals[i_op])) * 255.0) if i_op is not None else 235
                        if i_s0 is not None and i_s1 is not None and i_s2 is not None:
                            sx = math.exp(max(-12.0, min(6.0, float(vals[i_s0]))))
                            sy = math.exp(max(-12.0, min(6.0, float(vals[i_s1]))))
                            sz = math.exp(max(-12.0, min(6.0, float(vals[i_s2]))))
                        else:
                            sx = sy = sz = 0.05

                        if i_r0 is not None and i_r1 is not None and i_r2 is not None and i_r3 is not None:
                            q0, q1, q2, q3 = float(vals[i_r0]), float(vals[i_r1]), float(vals[i_r2]), float(vals[i_r3])
                            qlen = math.sqrt(q0 * q0 + q1 * q1 + q2 * q2 + q3 * q3) or 1.0
                            qw = _clamp_u8((q0 / qlen) * 128.0 + 128.0)
                            qx = _clamp_u8((q1 / qlen) * 128.0 + 128.0)
                            qy = _clamp_u8((q2 / qlen) * 128.0 + 128.0)
                            qz = _clamp_u8((q3 / qlen) * 128.0 + 128.0)
                        else:
                            qw, qx, qy, qz = 255, 128, 128, 128
                        yield (x, y, z, sx, sy, sz, r, g, b, a, qw, qx, qy, qz)
                    remaining -= actual_n
            else:
                for _ in range(v_count):
                    line = f.readline()
                    if not line:
                        break
                    vals_s = line.decode("ascii", errors="ignore").split()
                    if len(vals_s) < len(props):
                        continue
                    x, y, z = float(vals_s[ix]), float(vals_s[iy]), float(vals_s[iz])
                    if i_fdc0 is not None and i_fdc1 is not None and i_fdc2 is not None:
                        r = _clamp_u8((0.5 + SH_C0 * float(vals_s[i_fdc0])) * 255.0)
                        g = _clamp_u8((0.5 + SH_C0 * float(vals_s[i_fdc1])) * 255.0)
                        b = _clamp_u8((0.5 + SH_C0 * float(vals_s[i_fdc2])) * 255.0)
                    elif i_r is not None and i_g is not None and i_b is not None:
                        r, g, b = _clamp_u8(float(vals_s[i_r])), _clamp_u8(float(vals_s[i_g])), _clamp_u8(float(vals_s[i_b]))
                    else:
                        r, g, b = 180, 210, 240
                    a = _clamp_u8(_sigmoid(float(vals_s[i_op])) * 255.0) if i_op is not None else 235
                    sx = math.exp(float(vals_s[i_s0])) if i_s0 is not None else 0.05
                    sy = math.exp(float(vals_s[i_s1])) if i_s1 is not None else 0.05
                    sz = math.exp(float(vals_s[i_s2])) if i_s2 is not None else 0.05
                    yield (x, y, z, sx, sy, sz, r, g, b, a, 255, 128, 128, 128)
        return

    raise ValueError(f"Unsupported 3DGS asset extension: {suffix}")


def inspect_3dgs(fp: Path) -> Dict[str, Any]:
    min_xyz = [float("inf")] * 3
    max_xyz = [float("-inf")] * 3
    count = 0
    low_alpha_count = 0
    for rec in _iter_splat_records_from_file(fp):
        x, y, z = rec[0], rec[1], rec[2]
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            continue
        count += 1
        if rec[9] < 12:
            low_alpha_count += 1
        if x < min_xyz[0]:
            min_xyz[0] = x
        if x > max_xyz[0]:
            max_xyz[0] = x
        if y < min_xyz[1]:
            min_xyz[1] = y
        if y > max_xyz[1]:
            max_xyz[1] = y
        if z < min_xyz[2]:
            min_xyz[2] = z
        if z > max_xyz[2]:
            max_xyz[2] = z

    if count == 0:
        min_xyz, max_xyz = [-1.0, 0.0, -1.0], [1.0, 2.0, 1.0]
    b_min = [round(v, 3) for v in min_xyz]
    b_max = [round(v, 3) for v in max_xyz]
    center = [round((b_min[i] + b_max[i]) * 0.5, 3) for i in range(3)]
    size = [round(b_max[i] - b_min[i], 3) for i in range(3)]
    offset_m = round(math.hypot(center[0], center[2]), 2)

    return {
        "schemaVersion": "1.0.0",
        "manifestType": "twin-asset-manifest",
        "fileName": fp.name,
        "format": fp.suffix.lstrip(".").lower(),
        "fileSizeBytes": fp.stat().st_size,
        "sha256": compute_sha256(fp),
        "recommendedPolicy": "hybrid-3dgs-glb",
        "stats": {
            "splatCount": count,
            "lowAlphaNoiseCount": low_alpha_count,
            "bytesPerSplat": 32 if fp.suffix.lower() == ".splat" else round(fp.stat().st_size / max(count, 1), 1),
        },
        "bounds": {"min": b_min, "max": b_max, "center": center, "size": size},
        "originHealth": {
            "status": "ok" if offset_m < 250.0 else "warn_origin_offset",
            "offsetMeters": offset_m,
        },
        "recommendedCamera": _recommend_camera(b_min, b_max),
        "suggestedHitVolume": {
            "id": "hv-main-zone",
            "label": "实景核心监控设备区",
            "min": [-0.8, -0.5, -0.8],
            "max": [0.8, 0.8, 0.8],
            "action": "role_drawer",
            "hmiRole": "heat_pump_units",
            "hmiIndex": 0,
        },
    }


def process_splat(
    in_fp: Path,
    out_fp: Path,
    center_origin: bool = False,
    crop_bbox: Optional[Tuple[float, float, float, float, float, float]] = None,
    max_radius: Optional[float] = None,
    min_alpha: float = 6,
    max_splats: Optional[int] = None,
) -> Dict[str, Any]:
    alpha_thresh = int(round(min_alpha * 255.0)) if 0.0 < float(min_alpha) < 1.0 else int(min_alpha)
    records: List[Tuple[float, float, float, float, float, float, int, int, int, int, int, int, int, int]] = []
    sum_x = sum_y = sum_z = 0.0
    for rec in _iter_splat_records_from_file(in_fp):
        x, y, z, sx, sy, sz, r, g, b, a, qw, qx, qy, qz = rec
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            continue
        if a < alpha_thresh:
            continue
        if crop_bbox is not None:
            if not (crop_bbox[0] <= x <= crop_bbox[3] and crop_bbox[1] <= y <= crop_bbox[4] and crop_bbox[2] <= z <= crop_bbox[5]):
                continue
        records.append(rec)
        sum_x += x
        sum_y += y
        sum_z += z

    if not records:
        raise ValueError("All splats were filtered out; relax --crop-bbox / --min-alpha")

    xs_sorted = sorted(r[0] for r in records)
    ys_sorted = sorted(r[1] for r in records)
    zs_sorted = sorted(r[2] for r in records)
    mid = len(records) // 2
    cx = xs_sorted[mid]
    cy = ys_sorted[mid]
    cz = zs_sorted[mid]

    if max_radius is not None:
        r2_lim = max_radius * max_radius
        records = [r for r in records if ((r[0] - cx) ** 2 + (r[1] - cy) ** 2 + (r[2] - cz) ** 2) <= r2_lim]
        if not records:
            raise ValueError("All splats exceeded --max-radius")

    if max_splats is not None and len(records) > max_splats:
        # Importance sort by opacity * geometric mean scale so main structures stay crisp
        records.sort(key=lambda r: r[9] * ((r[3] * r[4] * r[5]) ** (1.0 / 3.0)), reverse=True)
        records = records[:max_splats]

    if center_origin:
        min_y = min(r[1] for r in records)
        cx = sum(r[0] for r in records) / len(records)
        cz = sum(r[2] for r in records) / len(records)
        records = [
            (r[0] - cx, r[1] - min_y, r[2] - cz, r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13])
            for r in records
        ]

    rec_struct = struct.Struct("<ffffffBBBBBBBB")
    out_fp.parent.mkdir(parents=True, exist_ok=True)
    with out_fp.open("wb") as out_f:
        for r in records:
            out_f.write(rec_struct.pack(*r))

    manifest = inspect_3dgs(out_fp)
    manifest_fp = out_fp.with_suffix(".asset-manifest.json")
    manifest_fp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def inspect_any_asset(fp: Path, out_manifest: Optional[Path] = None) -> Dict[str, Any]:
    ext = fp.suffix.lower()
    manifest = inspect_glb(fp) if ext == ".glb" else inspect_3dgs(fp)
    if out_manifest:
        out_manifest.parent.mkdir(parents=True, exist_ok=True)
        out_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def register_local_asset(fp: Path, label: Optional[str] = None, policy: Optional[str] = None) -> Dict[str, Any]:
    repo_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(repo_root))
    from app.db import get_db_path
    from app.services.topology_service import register_custom_scene_model

    fp = fp.resolve()
    manifest = inspect_any_asset(fp)
    sha = manifest["sha256"][:10]
    ext = fp.suffix.lower()
    if ext not in {".glb", ".splat"}:
        raise ValueError("Only processed .glb or .splat files can be registered directly; run process-splat on .ply first")

    obj_dir = get_db_path().parent / "object_store"
    obj_dir.mkdir(parents=True, exist_ok=True)
    disk_name = f"custom-{sha}{ext}"
    dest = obj_dir / disk_name
    if fp != dest:
        shutil.copy2(fp, dest)
    manifest_dest = obj_dir / f"custom-{sha}.asset-manifest.json"
    manifest_dest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    model_type = "splat" if ext == ".splat" else "glb"
    eff_policy = policy or ("hybrid-3dgs-glb" if model_type == "splat" else "pure-glb")
    size_mb = manifest["fileSizeBytes"] / (1024 * 1024)
    size_str = f"{size_mb:.2f} MB" if size_mb >= 1.0 else f"{max(1, manifest['fileSizeBytes'] // 1024)} KB"
    disp = (label or fp.stem).strip()
    url = f"/api/energy/custom-models/{sha}/{fp.name}"

    entry = {
        "id": f"scene-custom-{sha}",
        "name": f"{disp} ({model_type.upper()} · {size_str})",
        "fileName": fp.name,
        "diskFile": disk_name,
        "manifestFile": manifest_dest.name,
        "size": manifest["fileSizeBytes"],
        "sha256": manifest["sha256"],
        "builtin": False,
        "modelType": model_type,
        "assetPolicy": eff_policy,
        "splatUrl": url if model_type == "splat" else "",
        "modelUrl": url,
        "camera": manifest["recommendedCamera"],
        "uploadedTime": int(time.time() * 1000),
    }
    register_custom_scene_model(entry)
    return {"registered": entry, "manifestPath": str(manifest_dest)}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic 3DGS (.ply/.splat) & GLB Asset Pipeline CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_insp = sub.add_parser("inspect", help="Inspect .glb / .splat / .ply and output lightweight JSON manifest")
    p_insp.add_argument("path", type=Path)
    p_insp.add_argument("--out", type=Path, default=None)

    p_sp = sub.add_parser("process-splat", help="Convert/crop/center/decimate .ply or .splat -> 32-byte .splat + manifest")
    p_sp.add_argument("input", type=Path)
    p_sp.add_argument("-o", "--output", type=Path, required=True)
    p_sp.add_argument("--center", action="store_true", help="Zero horizontal centroid and align base Y to 0")
    p_sp.add_argument("--crop-bbox", type=str, default=None, help="minX,minY,minZ,maxX,maxY,maxZ")
    p_sp.add_argument("--max-radius", type=float, default=None, help="Prune outlier floaters beyond radius R from centroid")
    p_sp.add_argument("--min-alpha", type=float, default=6.0, help="Minimum alpha ([0..1] ratio or [1..255] byte) to keep")
    p_sp.add_argument("--max-splats", type=int, default=None, help="Importance-decimate to at most N splats")

    p_glb = sub.add_parser("process-glb", help="Zero CAD origin offset on .glb and generate sidecar manifest")
    p_glb.add_argument("input", type=Path)
    p_glb.add_argument("-o", "--output", type=Path, required=True)
    p_glb.add_argument("--center", action="store_true", help="Shift root nodes so world center is at (0,0,0)")

    p_reg = sub.add_parser("register", help="Register local .glb or .splat + manifest into platform catalog")
    p_reg.add_argument("path", type=Path)
    p_reg.add_argument("--label", type=str, default=None)
    p_reg.add_argument("--policy", type=str, choices=["pure-glb", "hybrid-3dgs-glb"], default=None)

    p_exp_tpl = sub.add_parser("export-template", help="Export a scene template package (.zip) with sha256 manifest lock")
    p_exp_tpl.add_argument("template_id", type=str)
    p_exp_tpl.add_argument("-o", "--output", type=Path, required=True)
    p_exp_tpl.add_argument("--include-model", action="store_true", help="Bundle binary .glb/.splat inside the ZIP")

    p_ver_tpl = sub.add_parser("verify-template-zip", help="Verify sha256 integrity of a template package .zip")
    p_ver_tpl.add_argument("zip_path", type=Path)

    p_imp_tpl = sub.add_parser("import-template", help="Verify sha256 and import a template package .zip into SQLite")
    p_imp_tpl.add_argument("zip_path", type=Path)
    p_imp_tpl.add_argument("--mode", type=str, choices=["create", "upsert"], default="create")
    p_imp_tpl.add_argument("--target-id", type=str, default=None)
    p_imp_tpl.add_argument("--title", type=str, default=None)

    args = parser.parse_args(argv)
    if args.cmd == "inspect":
        res = inspect_any_asset(args.path, args.out)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "process-splat":
        bbox = tuple(float(x) for x in args.crop_bbox.split(",")) if args.crop_bbox else None
        if bbox is not None and len(bbox) != 6:
            raise ValueError("--crop-bbox requires 6 comma-separated floats")
        res = process_splat(
            args.input,
            args.output,
            center_origin=args.center,
            crop_bbox=bbox,  # type: ignore[arg-type]
            max_radius=args.max_radius,
            min_alpha=args.min_alpha,
            max_splats=args.max_splats,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "process-glb":
        res = process_glb_center(args.input, args.output, center_origin=args.center)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "register":
        res = register_local_asset(args.path, label=args.label, policy=args.policy)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "export-template":
        repo_root = Path(__file__).resolve().parent.parent
        sys.path.insert(0, str(repo_root))
        from app.db import init_db, seed_db
        from app.services.template_package_service import export_template_package_zip

        init_db()
        seed_db()
        zip_bytes, dl_name, manifest = export_template_package_zip(
            template_id=args.template_id,
            tenant_id="tenant-001",
            include_model=bool(args.include_model),
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_bytes(zip_bytes)
        print(json.dumps({"ok": True, "output": str(args.output), "fileName": dl_name, "manifest": manifest}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "verify-template-zip":
        repo_root = Path(__file__).resolve().parent.parent
        sys.path.insert(0, str(repo_root))
        from app.services.template_package_service import _extract_verified_zip_entries

        manifest, entries = _extract_verified_zip_entries(args.zip_path.read_bytes())
        print(json.dumps({"ok": True, "verifiedFiles": len(entries) - 1, "manifest": manifest}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "import-template":
        repo_root = Path(__file__).resolve().parent.parent
        sys.path.insert(0, str(repo_root))
        from app.db import init_db, seed_db
        from app.services.template_package_service import import_template_package_zip

        init_db()
        seed_db()
        res = import_template_package_zip(
            zip_bytes=args.zip_path.read_bytes(),
            tenant_id="tenant-001",
            actor="twin_asset_cli",
            mode=args.mode,
            target_template_id=args.target_id,
            title_override=args.title,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
