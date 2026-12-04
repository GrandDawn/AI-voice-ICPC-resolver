"""从 ASR 转写稿里挑出「适合当滚榜播报模板」的句子，按用途分组，供人工审查。

用法：
    python tools/asr_mine.py build/asr/BV14QFMzSE5S-p1-0-1965.json
    python tools/asr_mine.py build/asr/*.json --out build/asr/candidates.md

输出：
    <out>.md   人看的清单（时间戳 + 原句 + 猜测用途）
    <out>.json 机器用（同内容，便于后续合并进 templates_extra.json）

只做"挑与分组"，不改写句子——改写交给你。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

INTENTS: list[tuple[str, re.Pattern[str]]] = [
    ("题区", re.compile(r"(题区|第[一二三四五六七八九十百零\d]+题|进入.{0,4}题)")),
    ("奖项", re.compile(r"(奖牌|金奖|银牌|铜牌|颁奖|领奖|获奖|第一名|冠军|亚军|季军)")),
    ("未通过", re.compile(r"(遗憾|没过|没有通过|未通过|失败|打铁|错了)")),
    ("通过", re.compile(r"(恭喜|通过了|过了|正确|成功提交|Accepted|AC)")),
    ("待揭晓", re.compile(r"(提交|交了一发|发提交|能否通过|看一下|来看看|下一发)")),
    ("止步", re.compile(r"(止步|淘汰|无缘|告别|离开)")),
    ("名次", re.compile(r"(排名|名次|第[一二三四五六七八九十百零\d]+名|名)")),
]

# 明显是 ASR 噪声/寒暄的，直接丢
NOISE = re.compile(r"(大家好|谢谢大家|掌声|安静|麦克风|音乐|弹幕|关注|点赞)")


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"[，。！？；,.!?;]+", text)
    return [p.strip() for p in parts if p.strip()]


def classify(sentence: str) -> list[str]:
    hits = [name for name, pat in INTENTS if pat.search(sentence)]
    return hits


def mine(data: dict) -> dict:
    kept: list[dict] = []
    seen: set[str] = set()
    for ch in data.get("chunks", []):
        for s in split_sentences(ch.get("text", "")):
            if len(s) < 6 or NOISE.search(s):
                continue
            key = re.sub(r"\W", "", s)
            if key in seen:
                continue
            seen.add(key)
            intents = classify(s)
            if not intents:
                continue
            kept.append(
                {
                    "start": ch.get("start"),
                    "end": ch.get("end"),
                    "text": s,
                    "textRaw": s,  # 已在简体稿上切句
                    "intents": intents,
                }
            )
    return {"count": len(kept), "sentences": kept}


def to_md(result: dict, tag: str) -> str:
    by_intent: dict[str, list[dict]] = {}
    for s in result["sentences"]:
        for i in s["intents"]:
            by_intent.setdefault(i, []).append(s)

    def fmt(t: float) -> str:
        t = int(t or 0)
        return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}"

    lines = [f"# 候选播报句式 · {tag}", "", f"共 {result['count']} 句（未改写，仅挑出并按用途分组）", ""]
    for name, _ in INTENTS:
        items = by_intent.get(name) or []
        if not items:
            continue
        lines.append(f"## {name}（{len(items)}）")
        lines.append("")
        for it in items:
            lines.append(f"- `{fmt(it['start'])}` {it['text']}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从 ASR 稿里挑候选播报句式")
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--out", default="build/asr/candidates")
    args = ap.parse_args(argv)

    all_items: list[dict] = []
    md_parts: list[str] = []
    for path in args.inputs:
        p = Path(path)
        if not p.is_file():
            print(f"[mine] 跳过 {p}")
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        result = mine(data)
        print(f"[mine] {p.name}: {result['count']} 句")
        all_items.extend(result["sentences"])
        md_parts.append(to_md(result, p.stem))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".md").write_text("\n\n".join(md_parts) + "\n", encoding="utf-8")
    out.with_suffix(".json").write_text(
        json.dumps({"count": len(all_items), "sentences": all_items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[mine] 写出 {out.with_suffix('.md')} / {out.with_suffix('.json')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
