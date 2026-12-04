"""把已有的 ASR 产物（旧版只有原文）补成「简体 + 原文」两份。

用途：`tools/bili_roll.py` 早期跑出来的 json/txt 没有繁转简，用这个补一遍，不必重新转写。

用法：
    python tools/asr_simplify.py build/asr/BV14QFMzSE5S-p1-0-1965.json
    python tools/asr_simplify.py build/asr/*.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor" / "pylibs"))

try:
    import opencc

    _CC = opencc.OpenCC("t2s")
except Exception as exc:  # pragma: no cover
    raise SystemExit(f"opencc 不可用：{exc}（先跑 tools/vendor_wheel.py opencc-python-reimplemented）")

try:
    sys.path.insert(0, str(ROOT / "tools"))
    from bili_roll import fmt  # 复用时间格式化
except Exception:  # pragma: no cover

    def fmt(t: float) -> str:
        t = int(t)
        return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}"


def process(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    chunks = data.get("chunks", [])
    for c in chunks:
        raw = c.get("textRaw") or c.get("text", "")
        c["textRaw"] = raw
        c["text"] = _CC.convert(raw)
    if data.get("full"):
        data["fullRaw"] = data["full"]
        data["full"] = _CC.convert(data["full"])
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    tag = path.stem
    out = path.parent
    lines = [f"[{fmt(c['start'])} - {fmt(c['end'])}] {c['text']}" for c in chunks]
    raw_lines = [f"[{fmt(c['start'])} - {fmt(c['end'])}] {c['textRaw']}" for c in chunks]
    (out / f"{tag}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / f"{tag}.raw.txt").write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
    return f"{path.name}: {len(chunks)} 段 → {tag}.txt / {tag}.raw.txt"


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    for a in args:
        p = Path(a)
        if p.is_file():
            print("[simplify]", process(p))
        else:
            print(f"[simplify] 跳过（不存在）: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
