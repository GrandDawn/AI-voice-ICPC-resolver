"""把 script.json 导出成便于人工通读的台词表。

命令行入口：`python -m ai_resolver dump --build build/fake`
（`tools/dump_script.py` 只是这个模块的薄封装。）
"""

from __future__ import annotations

import json
from pathlib import Path


def fmt_pause(idx: int) -> str:
    return f"P{idx:03d}"


def dump_script(data: dict, *, simple: bool = False) -> str:
    cues = list(data.get("cues") or [])
    cues.sort(
        key=lambda c: (
            c.get("pauseIndex") or 0,
            c.get("stepIndex") if c.get("stepIndex") is not None else 1 << 30,
        )
    )

    lines: list[str] = []
    meta = data.get("meta") or {}
    if not simple:
        lines.append(
            f"# {meta.get('contest') or 'contest'} · cues={len(cues)} · utterances={meta.get('utterances')}"
        )
        lines.append("")

    last_pause = None
    for cue in cues:
        pause = int(cue.get("pauseIndex") or 0)
        if not simple and pause != last_pause:
            lines.append("")
            lines.append(f"===== {fmt_pause(pause)} =====")
            last_pause = pause
        step = cue.get("stepIndex")
        kind = cue.get("kind") or ""
        for role in ("pre", "reveal"):
            for utt in cue.get(role) or []:
                if simple:
                    lines.append(utt["text"])
                else:
                    lines.append(
                        f"[{fmt_pause(pause)} s{('-' if step is None else step):>4}] "
                        f"{role:<6} {kind:<14} {utt['text']}"
                    )
    return "\n".join(lines) + "\n"


def dump_build(build: str | Path, *, out: str | Path | None = None, simple: bool = False) -> Path | str:
    """读 <build>/script.json，写出（或返回）台词表。"""
    build = Path(build)
    script = build / "script.json"
    if not script.is_file():
        raise FileNotFoundError(f"找不到 {script}，先跑 prep/all")
    text = dump_script(json.loads(script.read_text(encoding="utf-8")), simple=simple)
    if out:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        return out_path
    return text


def dump_aligned(build_dir: Path, out_path: Path) -> int:
    """按「实际对齐后的步骤」打印台词表（步号来自 audio-cues.tsv，而不是脚本里的预估）。"""
    tsv = Path(build_dir) / "audio-cues.tsv"
    if not tsv.exists():
        raise FileNotFoundError(f"找不到 {tsv}，先跑一次 align")
    rows = [
        line.split("\t")
        for line in tsv.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ][1:]
    lines: list[str] = []
    lines.append(f"# {tsv.parent.name} · 已对齐 {len(rows)} 句\n")
    cur = None
    for step, pause, role, _path, dur, text in rows:
        if pause != cur:
            cur = pause
            lines.append(f"\n===== P{pause} =====")
        lines.append(f"[P{pause} s{step:>4}] {role:<14} {text}   ({dur}ms)")
    out_path = Path(out_path)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(rows)
