"""顺序对比：忽略停顿号，只看文本内容与顺序。

用法: python tools/compare_order.py [spec] [cur]
"""

from __future__ import annotations

import difflib
import re
import sys
from pathlib import Path

CN = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def num_of(text: str) -> int | None:
    m = re.search(r"([零一二两三四五六七八九十百]+|\d+)", text)
    if not m:
        return None
    s = m.group(1)
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN.get(a, 1) if a else 1) * 10 + (CN.get(b, 0) if b else 0)
    return CN.get(s)


def zone_of(text: str) -> int | None:
    m = re.search(r"([零一二两三四五六七八九十百]+|\d+)题区", text)
    if not m:
        return None
    s = m.group(1)
    if s.isdigit():
        return int(s)
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN.get(a, 1) if a else 1) * 10 + (CN.get(b, 0) if b else 0)
    return CN.get(s)


def key(text: str) -> str:
    t = text.strip()
    if "一血" in t or "首个通过" in t:
        return "FTS"
    if "止步于" in t:
        return f"ZONE_END:{zone_of(t)}"
    if "题区" in t or "至少做出" in t:
        if any(k in t for k in ("进入", "来到", "都有通过", "至少做出")):
            return f"ZONE_IN:{zone_of(t)}"
        return f"ZONE_HERE:{zone_of(t)}"
    if "新的提交" in t or "没有任何提交" in t:
        return "STATUS"
    if "没有通过" in t:
        return "WA"
    if "通过" in t and "能否" not in t and "能通过吗" not in t:
        return "AC"
    if re.search(r"名", t):
        return f"RANK:{num_of(re.sub(r'^.*?(?:第|列)?', '', t))}"
    return "PRE"


def spec_lines(path: str) -> list[str]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("====="):
            continue
        s = re.sub(r"（.*?）", "", s).strip()
        m = re.match(r"\[?P(\d+) s\s*(-?\d+)\]\s+(\w+)\s+(.*?)\s+\(\d+ms\)$", s)
        out.append(m.group(4) if m else s)
    return out


def cur_lines(path: str) -> list[str]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = re.match(r"\[P\d+ s\s*(-?\d+)\]\s+(\w+)\s+(.*?)\s+\((\d+)ms\)$", line.strip())
        if m:
            out.append(m.group(3))
    return out


def main() -> int:
    spec = spec_lines(sys.argv[1] if len(sys.argv) > 1 else "文本_required.txt")
    cur = cur_lines(sys.argv[2] if len(sys.argv) > 2 else "build/台词表.txt")
    a = [(t, key(t)) for t in spec]
    b = [(t, key(t)) for t in cur]
    ka = [k for _, k in a]
    kb = [k for _, k in b]
    sm = difflib.SequenceMatcher(a=ka, b=kb, autojunk=False)
    ops = [o for o in sm.get_opcodes() if o[0] != "equal"]
    print(f"spec {len(a)} 句 · cur {len(b)} 句 · 顺序差异块 {len(ops)}")
    for tag, i1, i2, j1, j2 in ops:
        print(f"--- {tag}  spec[{i1}:{i2}]  cur[{j1}:{j2}]")
        for t, _k in a[i1:i2][:3]:
            print("    spec:", t[:56])
        for t, _k in b[j1:j2][:3]:
            print("    cur :", t[:56])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
