"""兼容入口：python tools/dump_script.py build/fake/script.json。

真正的实现在 ai_resolver/exporter.py；推荐直接用：
    python -m ai_resolver dump --build build/fake --out build/fake/台词表.txt
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ai_resolver.exporter import dump_script  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="导出台词表")
    ap.add_argument("script", nargs="?", default="build/fake/script.json")
    ap.add_argument("--out", default=None)
    ap.add_argument("--simple", action="store_true")
    args = ap.parse_args(argv)

    path = Path(args.script)
    if not path.is_file():
        print(f"[dump] 找不到 {path}", file=sys.stderr)
        return 2
    text = dump_script(json.loads(path.read_text(encoding="utf-8")), simple=args.simple)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[dump] 写出 {out}")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
