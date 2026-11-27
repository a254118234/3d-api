from __future__ import annotations

from pathlib import Path
import httpx

SPLAT_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "splats"
SPLAT_DIR.mkdir(parents=True, exist_ok=True)

TARGETS = {
    "park_overview.splat": [
        "https://raw.githubusercontent.com/CedricGuillemet/dump/master/Halo_Believe.splat",
        "https://huggingface.co/cakewalk/splat-data/resolve/main/train.splat",
    ],
    "substation_room.splat": [
        "https://huggingface.co/cakewalk/splat-data/resolve/main/room.splat",
    ],
}


def download_all() -> None:
    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
        for filename, urls in TARGETS.items():
            dest = SPLAT_DIR / filename
            if dest.exists() and dest.stat().st_size > 500_000:
                print(f"[SKIP] {dest.name} already exists ({dest.stat().st_size / 1024 / 1024:.2f} MB)")
                continue
            for url in urls:
                try:
                    print(f"[DOWNLOAD] {url} -> {dest.name}", flush=True)
                    tmp = dest.with_suffix(".tmp")
                    with client.stream("GET", url) as resp:
                        resp.raise_for_status()
                        total = 0
                        with open(tmp, "wb") as f:
                            for chunk in resp.iter_bytes(chunk_size=1024 * 256):
                                f.write(chunk)
                                total += len(chunk)
                    tmp.replace(dest)
                    print(f"[DONE] {dest.name}: {total / 1024 / 1024:.2f} MB ({total // 32} gaussians)", flush=True)
                    break
                except Exception as exc:
                    print(f"[WARN] {url} failed: {exc}", flush=True)


if __name__ == "__main__":
    download_all()
