"""对比 文本_required.txt 与 build/台词表.txt 的「文字内容」（忽略停顿/步号）。

用法: python tools/compare_narration.py [spec] [cur]
"""

from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

CN = {
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def zone_of(text: str) -> int | None:
    m = re.search(r"([零一二两三四五六七八九十百]+|\d+)题区", text)
    if not m:
        return None
    s = m.group(1)
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, _, b = s.partition("十")
        tens = CN.get(a, 1) if a else 1
        ones = CN.get(b, 0) if b else 0
        return tens * 10 + ones
    return CN.get(s)


def cat(text: str) -> str:
    if "一血" in text or "首个通过" in text:
        return "FTS"
    if "止步于" in text:
        return "ZONE_END:" + str(zone_of(text))
    if "题区" in text:
        if any(k in text for k in ("进入", "来到", "都有通过", "至少做出")):
            return "ZONE_IN:" + str(zone_of(text))
        return "ZONE_HERE:" + str(zone_of(text))
    if "新的提交" in text or "没有任何提交" in text:
        return "STATUS"
    if "没有通过" in text:
        return "WA"
    if "通过" in text and "能否" not in text:
        return "AC"
    if re.search(r"名", text):
        return "RANK"
    return "PRE"


def spec_lines(path: str = "文本_required.txt") -> list[str]:
    out: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("====="):
            continue
        s = re.sub(r"（.*?）$", "", s)
        m = re.match(r"\[?P(\d+) s\s*(-?\d+)\]\s+(\w+)\s+(.*?)\s+\(\d+ms\)$", s)
        out.append(m.group(4) if m else s)
    return out


def cur_lines(path: str = "build/台词表.txt") -> list[str]:
    out: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"\[P\d+ s\s*(-?\d+)\]\s+(\w+)\s+(.*?)\s+\((\d+)ms\)$", line.strip())
        if m:
            out.append(m.group(3))
    return out


def main() -> int:
    spec = spec_lines(sys.argv[1] if len(sys.argv) > 1 else "文本_required.txt")
    cur = cur_lines(sys.argv[2] if len(sys.argv) > 2 else "build/台词表.txt")
    a = Counter(cat(t) for t in spec)
    b = Counter(cat(t) for t in cur)
    print("spec 句数", len(spec), "· cur 句数", len(cur))
    print("类别".ljust(26), "spec".rjust(6), "cur".rjust(6))
    diffs = 0
    for k in sorted(set(a) | set(b)):
        ca, cb = a.get(k, 0), b.get(k, 0)
        mark = "" if ca == cb else "   <-- 不一致"
        if ca != cb:
            diffs += 1
        print(k.ljust(26), str(ca).rjust(6), str(cb).rjust(6), mark)
    print("不一致类别数:", diffs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
