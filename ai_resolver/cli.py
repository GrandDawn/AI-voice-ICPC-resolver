"""命令行入口。

    python -m ai_resolver prep   --xml examples/sample_contest.xml --out build
    python -m ai_resolver synth  --build build --backend fake
    python -m ai_resolver all    --xml examples/sample_contest.xml --out build
    python -m ai_resolver play   --build build [--dry-run]
    python -m ai_resolver verify --build build --dump steps.json   # P3

`--config` 缺省读 `config/default.json`。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .model import Contest
from .resolver import ScriptConfig, build_roll_plan
from .script_gen import Script, build_script
from .synth import (
    SynthSettings,
    script_from_dict,
    script_to_dict,
    synthesize_script,
    write_manifest,
)
from .templates import TemplateRegistry
from .tts import create_backend
from .xml_loader import XMLLoadError, contest_to_dict, load_contest

DEFAULT_CONFIG = Path("config/default.json")


def load_config(path: str | Path | None) -> dict:
    p = Path(path) if path else DEFAULT_CONFIG
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _script_cfg(cfg: dict) -> ScriptConfig:
    # 兼容两种写法：写在顶层，或写在 "script" 里（后者优先）
    sc = {**cfg, **(cfg.get("script") or {})}
    return ScriptConfig(
        seed=int(sc.get("seed", 20261129)),
        award_probability=float(sc.get("awardProbability", 0.5)),
        award_edge_count=int(sc.get("awardEdgeCount", 2)),
        post_reveal_gap_ms=int(sc.get("postRevealGapMs", 1000)),
        speak_zone_end=bool(sc.get("speakZoneEnd", True)),
        speak_no_new_sub=bool(sc.get("speakNoNewSub", True)),
        speak_first_to_solve=bool(sc.get("speakFirstToSolve", True)),
        late_minutes=int(sc.get("lateSubmissionMinutes", 290)),
        late_before_end_minutes=int(sc.get("lateBeforeEndMinutes", 5)),
        late_max_attempts=int(sc.get("lateMaxAttempts", 3)),
        bulk_problem_count=int(sc.get("bulkProblemCount", 4)),
        speak_first_to_solve_suffix=bool(sc.get("speakFirstToSolveSuffix", True)),
        defer_climbers_outcome=bool(sc.get("deferClimbersOutcome", False)),
        defer_outcome_after_accept=bool(sc.get("deferOutcomeAfterAccept", True)),
        top_rank_forced=int(sc.get("topRankForced", 10)),
        skip_zone_at_most=int(sc.get("skipZoneAtMostTeams", 1)),
        many_attempts=int(sc.get("manySubmissionAttempts", 10)),
        j_as_gou_probability=float(sc.get("jAsGouProbability", 0.5)),
        long_team_name_threshold=int(sc.get("longTeamNameThreshold", 10)),
        team_name_short=dict(sc.get("teamNameShort") or {}),
    )


def _do_prep(contest: Contest, cfg: dict, steps_path: str | None = None) -> Script:
    team_pronounce = cfg.get("teamPronounce") or {}
    if isinstance(team_pronounce, str):  # 允许写成文件路径
        team_pronounce = json.loads(Path(team_pronounce).read_text(encoding="utf-8"))
    if not isinstance(team_pronounce, dict):
        raise ValueError("config 里的 teamPronounce 必须是 {队名: 念法} 的对象或 JSON 文件路径")
    registry = TemplateRegistry.default(cfg.get("templatesExtra"), team_pronounce=team_pronounce)
    # 2 读「两」的槽位（config 可覆盖）：默认 zone / attempt / number / time
    slots = cfg.get("liangSlots")
    if slots is not None:
        registry.liang_slots = {str(s) for s in slots}
    sc = _script_cfg(cfg)
    if steps_path:
        from .steps_source import build_plan_from_steps, load_steps

        plan = build_plan_from_steps(contest, load_steps(steps_path), sc)
    else:
        plan = build_roll_plan(contest, sc)
    return build_script(contest, plan, registry, sc, steps_based=bool(steps_path))


def cmd_prep(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    contest = load_contest(args.xml)
    script = _do_prep(contest, cfg, getattr(args, "steps", None))
    out = Path(args.out or "build")
    out.mkdir(parents=True, exist_ok=True)
    payload = {"contest": contest_to_dict(contest), **script_to_dict(script)}
    (out / "script.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[prep] {contest.name or '(未命名)'} · 队伍 {len(contest.teams)} · 题目 {len(contest.problems)}")
    print(f"[prep] cues {len(script.cues)} · 语句 {script.utterance_count()}")
    print(f"[prep] 事件分布 {script.meta.get('eventCounts')}")
    print(f"[prep] 已写 {out / 'script.json'}")
    return 0


def _load_script(build: Path) -> Script:
    return script_from_dict(json.loads((build / "script.json").read_text(encoding="utf-8")))


def cmd_synth(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    build = Path(args.build or "build")
    script = _load_script(build)

    tts_spec = dict(cfg.get("tts", {}))
    if args.backend:
        tts_spec["backend"] = args.backend
    if args.device:
        tts_spec["device"] = args.device
    if args.dtype:
        tts_spec["dtype"] = args.dtype
    backend = create_backend(tts_spec)

    settings = SynthSettings(
        variants=int(args.variants or cfg.get("synth", {}).get("variantsPerText", 2)),
        gap_ms=_script_cfg(cfg).post_reveal_gap_ms,
        instruct=args.instruct or tts_spec.get("instruct"),
        speed=float(args.speed or 1.0),
        force=bool(args.force),
        base_seed=int(cfg.get("script", {}).get("seed", 20261129)),
        limit=int(args.limit or 0),
        variant_boost=dict(cfg.get("variantBoost") or {}),
        variant_boost_per=int(cfg.get("variantBoostPer", 10)),
        variant_boost_extra=int(cfg.get("variantBoostExtra", 2)),
    )
    result = synthesize_script(script, build, backend, settings)
    manifest = result.manifest
    path = write_manifest(manifest, build / "manifest.json")
    backend.close()
    print(f"[synth] 生成 {result.generated} 段 / 命中缓存 {result.cached} 段")
    print(
        f"[synth] 语音总时长 {manifest['totals']['audioMs'] / 1000:.1f}s "
        f"· 静默 {manifest['totals']['gapsMs'] / 1000:.1f}s · 语句 {manifest['totals']['utterances']}"
    )
    print(f"[synth] 已写 {path}")
    return 0


def cmd_all(args: argparse.Namespace) -> int:
    # prep 写 --out，synth 读 --build；只给 --out 时两者必须一致，否则会合成到旧脚本上
    if (args.build in (None, "build")) and args.out and args.out != "build":
        args.build = args.out
    rc = cmd_prep(args)
    if rc:
        return rc
    return cmd_synth(args)


def cmd_play(args: argparse.Namespace) -> int:
    build = Path(args.build or "build")
    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    cues = manifest["cues"]
    print(f"[play] {len(cues)} 个 pause，共 {manifest['totals']['audioMs'] / 1000:.1f}s 语音")
    if args.dry_run:
        for c in cues:
            for u in c["pre"]:
                print(f"  pause {c['pauseIndex']:03d} [pre]    {u['durationMs']:5d}ms {u['text']}")
            for u in c["reveal"]:
                print(f"  pause {c['pauseIndex']:03d} [reveal] {u['durationMs']:5d}ms {u['text']}")
            print(f"  pause {c['pauseIndex']:03d} …静默 {c['postGapMs']}ms")
        return 0

    if sys.platform != "win32":
        print("[play] 仅 Windows 支持本地试播，可加 --dry-run 只看时间轴")
        return 2

    import winsound

    for c in cues:
        for bucket in ("pre", "reveal"):
            for u in c[bucket]:
                path = build / u["audio"]
                if not path.exists():
                    print(f"[play] 缺文件 {path}")
                    return 3
                winsound.PlaySound(str(path), winsound.SND_FILENAME)
        time.sleep(c["postGapMs"] / 1000)
    print("[play] 完成")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """P3 用：拿 Java 侧 --dump-steps 的产物校验 pause 数与队伍/题目顺序。"""
    build = Path(args.build or "build")
    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    dump = json.loads(Path(args.dump).read_text(encoding="utf-8"))
    pauses = dump.get("pauses") or []
    mine = manifest["cues"]
    problems = []
    if len(pauses) != len(mine):
        problems.append(f"pause 数不一致：java {len(pauses)} vs python {len(mine)}")
    for i, (a, b) in enumerate(zip(pauses, mine)):
        ev = b.get("event") or {}
        if a.get("teamId") and ev.get("teamId") and a["teamId"] != ev["teamId"]:
            problems.append(f"pause {i}: 队伍 java={a['teamId']} python={ev['teamId']}")
        if a.get("problemId") and ev.get("problemId") and a["problemId"] != ev["problemId"]:
            problems.append(f"pause {i}: 题目 java={a['problemId']} python={ev['problemId']}")
    if problems:
        print(f"[verify] {len(problems)} 处不一致：")
        for p in problems[:40]:
            print("  - " + p)
        return 1
    print(f"[verify] 一致：{len(mine)} 个 pause")
    return 0


def cmd_align(args: argparse.Namespace) -> int:
    """manifest.json + Java steps.tsv → audio-cues.tsv（P3 的运行契约）。"""
    from .align import align, load_steps, write_tsv

    build = Path(args.build or "build")
    manifest = json.loads((build / "manifest.json").read_text(encoding="utf-8"))
    steps = load_steps(args.steps)
    id2label = (manifest.get("meta") or {}).get("problems") or {}
    if not id2label and args.xml:
        id2label = {p.id: p.label for p in load_contest(args.xml).problems}
    report = align(manifest, steps, build_dir=build, id2label=id2label)
    out = write_tsv(report, args.out or (build / "audio-cues.tsv"))
    print(
        f"[align] java {report.java_steps} 步 / {report.java_pauses} pause / "
        f"{report.java_judgements} judgement"
    )
    print(
        f"[align] manifest {report.manifest_cues} cue（提交 {report.manifest_submissions} 条），"
        f"匹配 {report.matched}，写出 {len(report.rows)} 行 → {out}"
    )
    for w in report.warnings[:20]:
        print("  ⚠ " + w)
    if not report.ok():
        print("[align] 提交条数与 Java judgement 不一致，音频可能与画面错位", file=sys.stderr)
        return 1
    return 0


def cmd_zone_beats(args) -> int:
    """把「需要单独播报题区的队伍」导出成 Java 用的列表（每行一个队 id）。

    Java 会在这支队伍被选中之前多插一个停顿，于是题区播报独占一次空格。
    """
    from .steps_source import build_plan_from_steps, load_steps

    contest = load_contest(args.xml)
    steps = load_steps(args.steps)
    plan = build_plan_from_steps(contest, steps, _script_cfg(load_config(getattr(args, "config", None))))
    teams = [e.team_id for e in plan.events if e.kind == "enter_zone" and e.team_id]
    out = Path(args.out or "build/zone-beats.txt")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(teams) + "\n", encoding="utf-8")
    print(f"[zone-beats] {len(teams)} 支队伍 → {out}")
    for tid in teams:
        name = contest.team(tid).name if contest.team(tid) else tid
        print(f"   {tid}  {name}")
    return 0


def cmd_dump(args) -> int:
    """把 script.json 导成台词表（按停顿顺序，供人工通读）。"""
    from .exporter import dump_aligned, dump_build

    try:
        if getattr(args, "aligned", False):
            result = dump_aligned(Path(args.build), Path(args.out or (Path(args.build) / "台词表.txt")))
        else:
            result = dump_build(args.build, out=args.out, simple=args.simple)
    except FileNotFoundError as exc:
        print(f"[dump] {exc}")
        return 2
    if isinstance(result, Path):
        print(f"[dump] 写出 {result}")
    else:
        print(result, end="")
    return 0


def cmd_export_templates(args) -> int:
    from .templates import export_defaults

    path = export_defaults(args.out, force=getattr(args, "force", False))
    print(f"[templates] 已导出内置模板 → {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ai_resolver", description="ICPC 滚榜 AI 语音（Python 侧）")
    p.add_argument("--config", default=None, help="配置文件，默认 config/default.json")
    sub = p.add_subparsers(dest="cmd", required=True)

    for name, fn, help_text in (
        ("prep", cmd_prep, "XML → 播报脚本 build/script.json"),
        ("synth", cmd_synth, "脚本 → 预合成 wav + build/manifest.json"),
        ("all", cmd_all, "prep + synth"),
    ):
        sp = sub.add_parser(name, help=help_text)
        sp.add_argument("--xml", default="examples/sample_contest.xml")
        sp.add_argument("--out", default="build")
        sp.add_argument("--build", default="build")
        sp.add_argument("--backend", default=None, help="fake / qwen3-tts")
        sp.add_argument("--device", default=None, help="cuda:0 / cpu")
        sp.add_argument("--dtype", default=None, help="float32 / bfloat16 / float16（默认 auto）")
        sp.add_argument("--variants", type=int, default=None, help="每句变体数")
        sp.add_argument("--instruct", default=None, help="Qwen3-TTS 风格指令")
        sp.add_argument("--speed", type=float, default=None)
        sp.add_argument("--force", action="store_true", help="忽略缓存重新合成")
        sp.add_argument("--limit", type=int, default=0, help="只合成前 N 条不同语句（冒烟测试）")
        sp.add_argument(
            "--steps",
            default=None,
            help="Java --dump-steps 的产物；给了就按 resolver 的真实顺序生成台词（推荐）",
        )
        sp.set_defaults(func=fn)

    sp = sub.add_parser("play", help="按时间轴本地试播")
    sp.add_argument("--build", default="build")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_play)

    sp = sub.add_parser("align", help="manifest + Java steps.tsv → audio-cues.tsv（P3）")
    sp.add_argument("--build", default="build")
    sp.add_argument("--steps", required=True, help="resolver --dump-steps 的产物")
    sp.add_argument("--out", default=None, help="默认 <build>/audio-cues.tsv")
    sp.add_argument("--xml", default=None, help="manifest 里没有题目映射时用它补")
    sp.set_defaults(func=cmd_align)

    sp = sub.add_parser("zone-beats", help="导出需要单独停顿的题区队伍（给 Java --zone-beats 用）")
    sp.add_argument("--xml", required=True)
    sp.add_argument("--steps", required=True)
    sp.add_argument("--out", default="build/zone-beats.txt")
    sp.add_argument("--config", default=None)
    sp.set_defaults(func=cmd_zone_beats)

    sp = sub.add_parser("dump", help="把 build/script.json 导成台词表（txt）")
    sp.add_argument("--build", default="build")
    sp.add_argument("--out", default=None, help="默认打印到屏幕")
    sp.add_argument("--simple", action="store_true", help="只输出句子，不带停顿/角色标记")
    sp.add_argument("--aligned", action="store_true", help="用 align 之后的实际步号打印（推荐）")
    sp.set_defaults(func=cmd_dump)

    sp = sub.add_parser("export-templates", help="把内置模板导出成 config/templates_default.json")
    sp.add_argument("--out", default="config/templates_default.json")
    sp.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    sp.set_defaults(func=cmd_export_templates)

    sp = sub.add_parser("verify", help="与 Java resolver 的 step dump 对账（P3）")
    sp.add_argument("--build", default="build")
    sp.add_argument("--dump", required=True)
    sp.set_defaults(func=cmd_verify)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except XMLLoadError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
