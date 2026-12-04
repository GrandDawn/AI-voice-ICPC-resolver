"""顺序差异的上下文对比：把每个差异块前后的几句都打出来。

用法: python tools/compare_context.py [--ctx 3] [spec] [cur]
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from compare_order import cur_lines, key, spec_lines  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ctx", type=int, default=3)
    ap.add_argument("--only", default="", help="只显示包含该关键词的差异块")
    ap.add_argument("spec", nargs="?", default="文本_required.txt")
    ap.add_argument("cur", nargs="?", default="build/台词表.txt")
    args = ap.parse_args()

    sp = spec_lines(args.spec)
    cu = cur_lines(args.cur)
    ka = [key(t) for t in sp]
    kb = [key(t) for t in cu]
    sm = difflib.SequenceMatcher(a=ka, b=kb, autojunk=False)
    ops = [o for o in sm.get_opcodes() if o[0] != "equal"]
    print(f"spec {len(sp)} 句 · cur {len(cu)} 句 · 差异块 {len(ops)}")
    n = 0
    for tag, i1, i2, j1, j2 in ops:
        block_spec = sp[i1:i2]
        block_cur = cu[j1:j2]
        if args.only and not any(args.only in t for t in block_spec + block_cur):
            continue
        n += 1
        c = args.ctx
        print(f"\n=== 差异 {n}: {tag} | spec[{i1}:{i2}] cur[{j1}:{j2}] ===")
        print("  [spec 上下文]")
        for t in sp[max(0, i1 - c) : i2 + c]:
            mark = "✗" if t in block_spec and i1 <= sp.index(t) < i2 else " "
            print(f"   {mark} {t}")
        print("  [cur 上下文]")
        for t in cu[max(0, j1 - c) : j2 + c]:
            print(f"   * {t}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
