"""把 Python 侧的播报 cue 对齐到 Java resolver 的真实步骤上。

有两种模式：

1. **direct（推荐，P3 dump-as-source）**：`prep --steps` 产出的 manifest 里，每条 cue 已经带
   `stepIndex`（揭晓步）和 `pauseIndex`（停顿号），这里只做平铺，不做任何猜测。
2. **fallback（旧 manifest）**：没有 `stepIndex` 时，按 `(队伍, 题目字母, 是否通过)` 做键匹配 +
   FIFO 配对。多重集相同但顺序可能不同，所以不能按位置配。

输出 `audio-cues.tsv`（UTF-8 / tab 分隔），Java 侧 `--audio-manifest` 直接读。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .steps_source import JavaStep, load_steps  # noqa: F401  （对外复用）

__all__ = ["JavaStep", "load_steps", "AlignReport", "align", "write_tsv"]


@dataclass
class AlignReport:
    mode: str = "fallback"
    java_steps: int = 0
    java_pauses: int = 0
    java_judgements: int = 0
    manifest_cues: int = 0
    manifest_submissions: int = 0
    matched: int = 0
    warnings: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)

    def ok(self) -> bool:
        if self.mode == "direct":
            return not self.warnings
        return self.matched == min(self.manifest_submissions, self.java_judgements)


def align(
    manifest: dict,
    steps: list[JavaStep],
    *,
    build_dir: Path,
    id2label: dict[str, str] | None = None,
) -> AlignReport:
    report = AlignReport()
    report.java_steps = len(steps)
    report.java_pauses = sum(1 for s in steps if s.kind == "pause")
    report.java_judgements = sum(1 for s in steps if s.kind == "judgement")

    cues = manifest.get("cues", [])
    report.manifest_cues = len(cues)
    submissions = [c for c in cues if (c.get("event") or {}).get("kind") == "submission"]
    report.manifest_submissions = len(submissions)

    steps_based = bool((manifest.get("meta") or {}).get("stepsBased"))
    has_step = [c for c in submissions if c.get("stepIndex") is not None]
    if steps_based or (submissions and len(has_step) == len(submissions)):
        report.mode = "direct"
        return _direct(manifest, steps, report)

    return _by_key(cues, steps, id2label or {}, report)


def _emit(report: AlignReport, step_index: int, pause_index: int, role: str, utt: dict) -> None:
    audio = utt.get("audio")
    if not audio:
        return
    report.rows.append(
        [
            str(step_index),
            str(pause_index),
            role,
            audio,
            str(int(utt.get("durationMs") or 0)),
            str(utt.get("text") or "").replace("\t", " "),
        ]
    )


def _predecessor_step(steps: list[JavaStep]) -> dict[int, int]:
    """每条揭晓步之前最近的一个「可播报步骤」（不是 pause、不是 delay）。

    同一个停顿里可能连着好几条揭晓；把「他们能否通过呢」挂到**揭晓前一步**，
    这样单步模式下每按一次空格先听到待播报，再按一次才揭晓，不会堆在停顿上一起播。
    """
    out: dict[int, int] = {}
    prev = -1
    for s in steps:
        if s.kind == "pause" or s.kind.startswith("delay:"):
            continue
        out[s.index] = prev
        prev = s.index
    return out


def _revisit_steps(steps: list[JavaStep]) -> dict[str, list[int]]:
    """每支队伍所有「选队（不带题）」步骤的 index，按出现顺序。"""
    out: dict[str, list[int]] = {}
    for s in steps:
        if s.is_selection and s.team_id and not s.problem_label:
            out.setdefault(s.team_id, []).append(s.index)
    return out


def _next_selection_step(steps: list[JavaStep]) -> dict[int, int]:
    """每个停顿号之后**第一个选队步骤**的 index。

    题区/没新提交这类播报原来挂在停顿上，会在「箭头还没移到该队」时就响；
    改挂到停顿后的第一个 ResolverSelection，语音就和画面同步了。
    """
    out: dict[int, int] = {}
    for s in steps:
        if not s.is_selection:
            continue
        pause = s.pause_index
        if pause is None or pause < 0:
            continue
        out.setdefault(pause, s.index)
    return out


def _direct(manifest: dict, steps: list[JavaStep], report: AlignReport) -> AlignReport:
    """manifest 自带 stepIndex/pauseIndex：直接平铺，零猜测。"""
    pred = _predecessor_step(steps)
    # 有题区播报的队伍：选中后多了一个停顿，状态句要再往后挪一个停顿
    zone_pauses = {
        max(0, int(c.get("pauseIndex") or 0))
        for c in manifest.get("cues", [])
        if (c.get("event") or {}).get("kind") == "enter_zone"
    }
    sel_of_pause = _next_selection_step(steps)
    revisits = _revisit_steps(steps)
    pause_numbers = {s.pause_index for s in steps if s.kind == "pause"}
    award_step = next((s.index for s in steps if s.kind == "other:Award"), -1)
    for cue in manifest.get("cues", []):
        step_index = cue.get("stepIndex")
        pause_index = max(0, int(cue.get("pauseIndex") or 0))
        kind = (cue.get("event") or {}).get("kind")
        if kind == "team_outcome" and step_index is not None:
            # 结局挂在该队「重新被选中」的那一步。
            # 通过收尾的队伍行会往上翻，resolver 会再次选中它——取最后一次选中，
            # 这样结局出现在它新位置被滚到的时候，而不是紧贴「通过」。
            team = (cue.get("event") or {}).get("teamId") or ""
            after = int(step_index)
            cand = [i for i in revisits.get(team, []) if i > after]
            ev_last_flag = (cue.get("event") or {}).get("acceptedLast")
            anchor = cand[-1] if (ev_last_flag and cand) else (cand[0] if cand else after)
            for utt in cue.get("reveal", []):
                _emit(report, anchor, pause_index, "reveal", utt)
            continue
        if kind in ("submission", "zone_end") and step_index is not None:
            step = int(step_index)
            report.matched += 1
            pre_step = pred.get(step, -1)
            for utt in cue.get("pre", []):
                # 止步句没有 pre；只有提交才有「能否通过」这句
                _emit(report, pre_step if kind == "submission" else step, pause_index, "pre", utt)
            for utt in cue.get("reveal", []):
                _emit(report, step, pause_index, "reveal", utt)
        else:
            # 非提交类（题区 / 没新提交 / 特殊路线开场 / 奖项）：尽量挂到具体步骤上
            anchor = -1
            pause_target = pause_index
            if kind == "award" and award_step >= 0:
                anchor = award_step
            elif kind == "enter_zone":
                # 题区：和「选中该队」同一次点击播（界面进入下一题区）
                if pause_index in sel_of_pause:
                    anchor = sel_of_pause[pause_index]
            elif pause_index in sel_of_pause:
                anchor = sel_of_pause[pause_index]
            # 所有语句都挂到具体步骤上：按 pause 挂的语句会在「停顿编号变化」后错位，
            # 而步骤索引与 resolver 的执行顺序一一对应，永远不会串。
            if anchor < 0 and pause_index in sel_of_pause:
                anchor = sel_of_pause[pause_index]
            for utt in cue.get("pre", []) + cue.get("reveal", []):
                _emit(report, anchor, pause_target, "pre", utt)
    fix_pause_from_step(report, steps)
    return report


def _by_key(cues: list[dict], steps: list[JavaStep], id2label: dict[str, str], report: AlignReport) -> AlignReport:
    def key_of(team: str, problem: str, accepted: bool | None) -> tuple[str, str, bool]:
        return (str(team), str(problem), bool(accepted))

    buckets: dict[tuple[str, str, bool], list[JavaStep]] = {}
    for st in steps:
        # 只要停顿之后的揭晓；pause<0 的是开场滚动阶段的回放，不能挂语音
        if st.kind == "judgement" and st.pause_index >= 0:
            buckets.setdefault(key_of(st.team_id, st.problem_label, st.solved), []).append(st)

    step_of: dict[int, JavaStep] = {}
    for i, cue in enumerate(cues):
        ev = cue.get("event") or {}
        if ev.get("kind") != "submission":
            continue
        pid = str(ev.get("problemId"))
        label = id2label.get(pid, pid)
        k = key_of(str(ev.get("teamId")), label, bool(ev.get("accepted")))
        bucket = buckets.get(k)
        if not bucket:
            report.warnings.append(f"manifest cue #{i} 在 Java 步骤里找不到对应揭晓：{k}")
            continue
        step_of[i] = bucket.pop(0)
        report.matched += 1

    leftover = sum(len(v) for v in buckets.values())
    if leftover:
        report.warnings.append(f"Java 还有 {leftover} 条揭晓没有 cue（Python 侧没生成）")

    pair_positions = sorted(step_of)
    last_pause = max(0, report.java_pauses - 1)

    def pause_of(cue_index: int) -> int:
        nxt = next((pos for pos in pair_positions if pos >= cue_index), None)
        if nxt is None:
            return last_pause
        return max(0, step_of[nxt].pause_index)

    for idx, cue in enumerate(cues):
        step = step_of.get(idx)
        if step is not None:
            pause = max(0, step.pause_index)
            for utt in cue.get("pre", []):
                _emit(report, step.index, pause, "pre", utt)
            for utt in cue.get("reveal", []):
                _emit(report, step.index, pause, "reveal", utt)
        else:
            pause = pause_of(idx)
            for utt in cue.get("pre", []) + cue.get("reveal", []):
                _emit(report, -1, pause, "pre", utt)
    return report


def fix_pause_from_step(report: AlignReport, steps: list[JavaStep]) -> None:
    """挂到具体步骤上的行，pause 列要用该步骤自己的 pause，而不是 cue 里的旧值。"""
    step_pause = {s.index: s.pause_index for s in steps}
    for row in report.rows:
        step = int(row[0]) if row[0] not in ("", "-1") else -1
        if step >= 0 and step in step_pause:
            row[1] = str(step_pause[step])
    # 按 (pause, step) 稳定排序：同一停顿内保持原有的先后（状态句在名次句之前）
    report.rows.sort(key=lambda r: (int(r[1]), int(r[0]) if r[0] not in ('', '-1') else -1))


def write_tsv(report: AlignReport, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# ai-resolver cues/1", "stepIndex\tpauseIndex\trole\taudio\tdurationMs\ttext"]
    lines += ["\t".join(r) for r in report.rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 由 cli.py 调用
    import argparse

    ap = argparse.ArgumentParser(description="manifest.json + steps.tsv → audio-cues.tsv")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--steps", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    steps = load_steps(args.steps)
    report = align(manifest, steps, build_dir=Path(args.manifest).parent)
    out = write_tsv(report, args.out)
    print(f"[align:{report.mode}] {len(report.rows)} 行 → {out}")
    return 0 if report.ok() else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
