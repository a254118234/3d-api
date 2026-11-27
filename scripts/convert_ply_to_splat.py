from __future__ import annotations

import math
import struct
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
IN_PLY = BASE_DIR / "app" / "static" / "splats" / "scene.ply"
OUT_SPLAT = BASE_DIR / "app" / "static" / "splats" / "hospital_campus.splat"

SH_C0 = 0.28209479177387814
TARGET_MAX_SPLATS = 900_000


def convert() -> None:
    t0 = time.time()
    with open(IN_PLY, "rb") as f:
        vertex_count = 0
        props: list[str] = []
        while True:
            line = f.readline().decode("ascii").strip()
            if line.startswith("element vertex"):
                vertex_count = int(line.split()[-1])
            elif line.startswith("property float"):
                props.append(line.split()[-1])
            elif line == "end_header":
                break
        data_offset = f.tell()

    num_floats = len(props)
    stride = num_floats * 4
    idx = {name: i for i, name in enumerate(props)}
    ix, iy, iz = idx["x"], idx["y"], idx["z"]
    ir0, ir1, ir2, ir3 = idx["rot_0"], idx["rot_1"], idx["rot_2"], idx["rot_3"]
    is0, is1, is2 = idx["scale_0"], idx["scale_1"], idx["scale_2"]
    iop = idx["opacity"]
    id0, id1, id2 = idx["f_dc_0"], idx["f_dc_1"], idx["f_dc_2"]

    print(f"[INFO] Reading {vertex_count:,} vertices ({num_floats} floats/vertex, stride={stride}B)...", flush=True)

    # Pass 1: fast stride sampling + opacity filtering to keep ~420k highest-quality splats
    # First compute rough spatial bounds from 10k samples to reject distant sky floaters
    rec_fmt = f"<{num_floats}f"
    rec_struct = struct.Struct(rec_fmt)

    with open(IN_PLY, "rb") as f:
        f.seek(data_offset)
        xs, ys, zs = [], [], []
        sample_every = max(1, vertex_count // 12000)
        for i in range(0, vertex_count, sample_every):
            f.seek(data_offset + i * stride)
            vals = rec_struct.unpack(f.read(stride))
            x, y, z = vals[ix], vals[iy], vals[iz]
            if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                xs.append(x); ys.append(y); zs.append(z)

    xs.sort(); ys.sort(); zs.sort()
    q = lambda arr, p: arr[int(len(arr) * p)]
    cx, cy, cz = q(xs, 0.5), q(ys, 0.5), q(zs, 0.5)
    rx = max(q(xs, 0.96) - q(xs, 0.04), 1.0) * 0.75
    ry = max(q(ys, 0.96) - q(ys, 0.04), 1.0) * 0.75
    rz = max(q(zs, 0.96) - q(zs, 0.04), 1.0) * 0.75
    print(f"[INFO] Center=({cx:.2f}, {cy:.2f}, {cz:.2f}), HalfExtent=({rx:.2f}, {ry:.2f}, {rz:.2f})", flush=True)

    # Pass 2: stream in 20,000-vertex chunks, filter by opacity & bounds, stride to ~420k
    # Estimate keep rate ~ 0.8 -> choose step so we land cleanly around 380k-450k crisp splats
    step = max(1, vertex_count // int(TARGET_MAX_SPLATS * 1.15))
    pack_out = struct.Struct("<ffffffBBBBBBBB").pack
    out_buf = bytearray()
    kept = 0
    chunk_recs = 20000

    with open(IN_PLY, "rb") as f:
        f.seek(data_offset)
        rec_idx = 0
        while rec_idx < vertex_count:
            n_read = min(chunk_recs, vertex_count - rec_idx)
            raw = f.read(n_read * stride)
            for local_i in range(0, n_read, step):
                off = local_i * stride
                # Unpack only the first 14 floats (x..f_dc_2) for speed!
                x, y, z, r0, r1, r2, r3, s0, s1, s2, op, dc0, dc1, dc2 = struct.unpack_from("<14f", raw, off)
                if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
                    continue
                if abs(x - cx) > rx or abs(y - cy) > ry or abs(z - cz) > rz:
                    continue
                # Sigmoid opacity filter (drop near-invisible floaters < 0.08)
                if op < -2.44:
                    continue
                alpha_f = 1.0 / (1.0 + math.exp(-op)) if op > -20.0 else 0.0
                a = max(0, min(255, int(alpha_f * 255.0)))

                # Exp scale (reject giant background blobs)
                sx = math.exp(max(-15.0, min(4.0, s0)))
                sy = math.exp(max(-15.0, min(4.0, s1)))
                sz = math.exp(max(-15.0, min(4.0, s2)))

                # SH DC -> RGB
                r = max(0, min(255, int((0.5 + SH_C0 * dc0) * 255.0)))
                g = max(0, min(255, int((0.5 + SH_C0 * dc1) * 255.0)))
                b = max(0, min(255, int((0.5 + SH_C0 * dc2) * 255.0)))

                # Normalize quaternion
                qlen = math.sqrt(r0 * r0 + r1 * r1 + r2 * r2 + r3 * r3) or 1.0
                q0 = max(0, min(255, int((r0 / qlen) * 128.0 + 128.0)))
                q1 = max(0, min(255, int((r1 / qlen) * 128.0 + 128.0)))
                q2 = max(0, min(255, int((r2 / qlen) * 128.0 + 128.0)))
                q3 = max(0, min(255, int((r3 / qlen) * 128.0 + 128.0)))

                out_buf.extend(pack_out(x, y, z, sx, sy, sz, r, g, b, a, q0, q1, q2, q3))
                kept += 1
            rec_idx += n_read

    OUT_SPLAT.write_bytes(out_buf)
    elapsed = time.time() - t0
    print(f"[DONE] {OUT_SPLAT.name}: {len(out_buf) / 1024 / 1024:.2f} MB ({kept:,} gaussians) in {elapsed:.1f}s", flush=True)


if __name__ == "__main__":
    convert()
