"""删除 build/cache 里没有被任何音频清单引用的音频。

用法:
    python tools/clean_cache.py            # 只统计
    python tools/clean_cache.py --delete   # 真的删除
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

CACHE = Path("build/cache")
MANIFESTS = [
    Path("build/audio-cues.tsv"),
    Path("build/auto/audio-cues.tsv"),
    Path("build/test/audio-cues.tsv"),
]


def referenced() -> set[str]:
    used: set[str] = set()
    for path in MANIFESTS:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) < 4 or cols[0] == "stepIndex":
                continue
            audio = cols[3]
            # 相对路径统一成 build/cache/... 形式
            if audio.startswith("cache/"):
                used.add(audio)
            elif "/cache/" in audio:
                used.add("cache/" + audio.split("/cache/", 1)[1])
    return used


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true", help="真的删除未引用的音频")
    args = ap.parse_args()

    used = referenced()
    kept = 0
    removed_dirs = 0
    removed_bytes = 0
    for d in sorted(CACHE.iterdir()) if CACHE.exists() else []:
        if not d.is_dir():
            continue
        files = list(d.glob("*.wav"))
        if not files:
            continue
        all_used = all(f"cache/{d.name}/{f.name}" in used for f in files)
        if all_used:
            kept += 1
            continue
        # 目录里只要有一条没被引用，就把该目录整体处理（通常 v0/v1 同源）
        if any(f"cache/{d.name}/{f.name}" in used for f in files):
            # 部分引用：只删没引用的文件
            for f in files:
                if f"cache/{d.name}/{f.name}" not in used:
                    removed_bytes += f.stat().st_size
                    if args.delete:
                        f.unlink()
            kept += 1
            continue
        removed_dirs += 1
        removed_bytes += sum(f.stat().st_size for f in files)
        if args.delete:
            shutil.rmtree(d)

    print(f"被引用目录 {kept} 个 · 可清理目录 {removed_dirs} 个 · "
          f"约 {removed_bytes / 1024 / 1024:.1f} MB")
    if not args.delete:
        print("（加上 --delete 才会真正删除）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
