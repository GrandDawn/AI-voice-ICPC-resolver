"""按 resolver 的步骤序列模拟「音频何时播」，用于检查播报顺序。

规则（与 ResolverUI 一致）：
- 每前进一步，先播该 step 的 cue（按 stepIndex 挂的行）；
- 遇到 pause 行，pause 号 +1，然后播该 pause 的 cue（stepIndex < 0 的行）。
"""

from __future__ import annotations

import sys
from pathlib import Path


def load_steps(path: str) -> list[tuple[int, str, int]]:
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        f = line.split("\t")
        if f[0] == "index":
            continue
        rows.append((int(f[0]), f[1], int(f[2])))
    return rows


def load_cues(path: str) -> tuple[dict[int, list[str]], dict[int, list[str]]]:
    by_step: dict[int, list[str]] = {}
    by_pause: dict[int, list[str]] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        f = line.split("\t")
        if f[0] == "stepIndex":
            continue
        step, pause, text = int(f[0]), int(f[1]), f[5] if len(f) > 5 else ""
        if step >= 0:
            by_step.setdefault(step, []).append(text)
        else:
            by_pause.setdefault(pause, []).append(text)
    return by_step, by_pause


def main() -> int:
    steps = load_steps(sys.argv[1] if len(sys.argv) > 1 else "build/ustc-steps-single.tsv")
    by_step, by_pause = load_cues(sys.argv[2] if len(sys.argv) > 2 else "build/audio-cues.tsv")

    played: list[tuple[str, int, str]] = []
    pause = -1
    for index, kind, row_pause in steps:
        if kind == "pause":
            pause = row_pause
            for text in by_pause.get(pause, []):
                played.append(("pause", pause, text))
            continue
        for text in by_step.get(index, []):
            played.append(("step", index, text))

    # 只保留带名次的句子，检查是否严格递减
    cn = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

    def parse_num(s: str) -> int:
        s = s.replace("两", "二")
        total = cur = 0
        for ch in s:
            if ch in cn:
                cur = cn[ch]
            elif ch == "十":
                total += (cur or 1) * 10
                cur = 0
            elif ch == "百":
                total += (cur or 1) * 100
                cur = 0
        return total + cur

    import re

    ranks = []
    for kind, idx, text in played:
        m = re.search(r"(?:获得第|位列第|第)?([零一二三四五六七八九十百]+)名", text)
        if m:
            ranks.append((kind, idx, parse_num(m.group(1)), text))

    print(f"共播放 {len(played)} 句 · 其中名次 {len(ranks)} 句")
    prev = None
    bad = 0
    for kind, idx, num, text in ranks:
        flag = ""
        if prev is not None and num >= prev:
            flag = "   ← 违反递减"
            bad += 1
        print(f"  {kind:5} {idx:>4}  {num:>3}  {text[:26]}{flag}")
        prev = num
    print("违反递减次数:", bad)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
