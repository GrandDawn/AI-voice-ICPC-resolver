"""端到端与单元测试（只用标准库，`python -m unittest discover -s tests -v`）。"""

from __future__ import annotations

import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai_resolver.model import Contest, Problem, Submission, Team  # noqa: E402
from ai_resolver.normalize import cn_number, cn_ordinal, normalize_text  # noqa: E402
from ai_resolver.resolver import ScriptConfig, build_roll_plan  # noqa: E402
from ai_resolver.scoring import first_to_solve, solve_stats, standings  # noqa: E402
from ai_resolver.script_gen import build_script  # noqa: E402
from ai_resolver.synth import SynthSettings, script_from_dict, script_to_dict, synthesize_script  # noqa: E402
from ai_resolver.tts import FakeBackend, create_backend, wav_duration_ms  # noqa: E402
from ai_resolver.xml_loader import (  # noqa: E402
    XMLLoadError,
    load_contest,
    parse_hms_ms,
)

SAMPLE = ROOT / "examples" / "sample_contest.xml"


def _tmp_root() -> Path:
    """临时目录必须落在工作区内（沙箱只允许写 workspace）。"""
    p = ROOT / "build" / "_test_tmp"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _scratch(tag: str) -> Path:
    """自建临时目录。

    不用 tempfile.TemporaryDirectory：它以 0o700 建目录，在受限令牌下后续写入会被拒
    （WinError 5），而普通 mkdir 会继承父目录 ACL。
    """
    p = _tmp_root() / f"{tag}_{uuid.uuid4().hex[:8]}"
    p.mkdir(parents=True, exist_ok=True)
    return p


class TestNormalize(unittest.TestCase):
    def test_numbers(self):
        cases = {0: "零", 1: "一", 7: "七", 10: "十", 13: "十三", 20: "二十", 105: "一百零五"}
        for n, expected in cases.items():
            self.assertEqual(cn_number(n), expected, f"cn_number({n})")

    def test_ordinal(self):
        self.assertEqual(cn_ordinal(2), "第二")
        self.assertEqual(cn_ordinal(13), "第十三")

    def test_normalize_text(self):
        self.assertEqual(normalize_text("进入了13题区"), "进入了十三题区")
        self.assertEqual(normalize_text("第 2 名"), "第二名")

    def test_team_dict_override(self):
        self.assertIn("天王", normalize_text("T1队通过", team_dict={"T1队": "天王队"}))


def _tiny_contest() -> Contest:
    return Contest(
        name="tiny",
        problems=[Problem("A"), Problem("B")],
        teams=[Team("1", "甲队"), Team("2", "乙队"), Team("3", "丙队")],
        submissions=[
            Submission("s1", "1", "A", 10 * 60_000, "AC"),
            Submission("s2", "1", "A", 5 * 60_000, "WA"),
            Submission("s3", "2", "A", 20 * 60_000, "AC"),
            # 封榜后
            Submission("s4", "3", "A", 90 * 60_000, "WA", judged=False),
            Submission("s5", "2", "B", 95 * 60_000, "AC", judged=False),
        ],
        freeze_ms=60 * 60_000,
    )


class TestScoring(unittest.TestCase):
    def test_penalty_and_rank(self):
        c = _tiny_contest()
        stats = solve_stats(c, include_frozen=False)
        # 甲队：10 分钟 AC + 1 次罚时 20 分钟 = 30 分钟
        self.assertEqual(stats["1"].penalty_ms, 30 * 60_000)
        self.assertEqual(stats["1"].solved, 1)
        # 封榜提交不算
        self.assertEqual(stats["3"].solved, 0)
        self.assertEqual(stats["2"].solved, 1)

        ranked = standings(c, include_frozen=False)
        self.assertEqual([s.team_id for s in ranked], ["2", "1", "3"])  # 乙队罚时更少

        final = standings(c, include_frozen=True)
        self.assertEqual(final[0].team_id, "2")  # 解封后乙队 2 题反超
        self.assertEqual([s.team_id for s in final], ["2", "1", "3"])

    def test_first_to_solve(self):
        # 首A 用全部提交（含封榜）计算，B 题最早 AC 是乙队封榜后那一发
        self.assertEqual(first_to_solve(_tiny_contest()), {"A": "1", "B": "2"})


class TestResolver(unittest.TestCase):
    def setUp(self):
        self.contest = load_contest(SAMPLE)
        self.plan = build_roll_plan(self.contest, ScriptConfig(seed=20261129))

    def test_zone_is_monotonic(self):
        zones = [e.zone for e in self.plan.events if e.kind == "enter_zone"]
        self.assertEqual(zones, sorted(zones))
        self.assertEqual(zones[0], min(zones), "第一个题区应当是全场最低题区")

    def test_no_new_sub_and_zone_end(self):
        kinds = [e.kind for e in self.plan.events]
        self.assertIn("no_new_sub", kinds)
        self.assertIn("zone_end", kinds)
        zone_end = next(e for e in self.plan.events if e.kind == "zone_end")
        self.assertEqual(zone_end.team_id, "5")  # 打铁队封榜后两发全没过

    def test_first_to_solve_awards_are_forced(self):
        awards = [e for e in self.plan.events if e.kind == "award"]
        fts = [e for e in awards if e.award_kind == "first_to_solve"]
        self.assertEqual(len(fts), len(self.contest.problems), "首A必须每題都说")

    def test_award_probability_reproducible(self):
        plan1 = build_roll_plan(self.contest, ScriptConfig(seed=7))
        plan2 = build_roll_plan(self.contest, ScriptConfig(seed=7))
        self.assertEqual([e.team_id for e in plan1.events], [e.team_id for e in plan2.events])

    def test_award_edge_count_forces_edges(self):
        cfg = ScriptConfig(seed=7, award_probability=0.0, award_edge_count=1)
        plan = build_roll_plan(self.contest, cfg)
        medals = [e for e in plan.events if e.kind == "award" and e.award_kind == "medal"]
        # 概率为 0，但每个奖项的首尾各 1 名仍必须说
        self.assertTrue(medals, "概率为 0 时首尾名次仍要播报")
        for e in medals:
            pos, total = e.award_pos
            self.assertTrue(pos == 1 or pos == total, f"{pos}/{total} 不在首尾")


class TestScript(unittest.TestCase):
    def setUp(self):
        self.contest = load_contest(SAMPLE)
        cfg = ScriptConfig(seed=20261129)
        self.plan = build_roll_plan(self.contest, cfg)
        self.script = build_script(self.contest, self.plan, cfg=cfg)

    def test_cue_count_matches_events(self):
        # 结局样式是概率抽的，被跳过的 cue 会被丢弃，所以 cue 数是事件数的子集
        self.assertLessEqual(len(self.script.cues), len(self.plan.events))
        # 结局 cue 是事后补的（挂在该队下一次被选中的步骤上），停顿号不保证单调
        pauses = [c.pause_index for c in self.script.cues]
        self.assertTrue(all(p >= 0 for p in pauses))
        # 事件数 + 每队补的结局 cue 就是上限
        self.assertLessEqual(len(self.script.cues), len(self.plan.events) + 80)

    def test_every_cue_has_utterance(self):
        for cue in self.script.cues:
            self.assertTrue(cue.pre or cue.reveal, f"pause {cue.pause_index} 没有播报")

    def test_no_team_name_repeat_after_rejected(self):
        cues = self.script.cues
        for i, cue in enumerate(cues):
            if cue.kind != "submission" or not cue.reveal:
                continue
            rejected = cue.reveal[0].template_id.startswith("rejected")
            if not rejected:
                continue
            team_id = cue.event.team_id  # type: ignore[union-attr]
            nxt = cues[i + 1] if i + 1 < len(cues) else None
            if nxt and nxt.kind == "submission" and nxt.event.team_id == team_id:  # type: ignore[union-attr]
                self.assertTrue("noname" in nxt.pre[0].template_id, "未通过之后不应重复队名")
                self.assertNotIn(self.contest.team(team_id).name, nxt.pre[0].text)

    def test_attempt_phrase_only_from_second(self):
        for cue in self.script.cues:
            if cue.kind != "submission":
                continue
            if (cue.event.attempt or 1) < 2:  # type: ignore[union-attr]
                self.assertFalse(cue.pre[0].template_id in ("submission_pending", "submission_pending_alt2"))

    def test_zone_end_says_zone(self):
        # 强制所有队伍走「题区」结局，才能稳定断言止步句
        cfg = ScriptConfig(
            seed=20261129,
            style_award_probability=0.0,
            style_rank_probability=0.0,
            style_zone_probability=1.0,
            top_rank_forced=0,  # 样例比赛队伍少，关掉「前十名强制名次」才能测到止步句
        )
        plan = build_roll_plan(self.contest, cfg)
        script = build_script(self.contest, plan, cfg=cfg)
        ends = [c for c in script.cues if c.kind == "zone_end"]
        self.assertTrue(ends, "强制题区样式时应至少有一句止步")
        self.assertIn("题区", ends[0].reveal[0].text)
        self.assertNotIn("零", ends[0].reveal[0].text)

    def test_serialization_roundtrip(self):
        again = script_from_dict(script_to_dict(self.script))
        self.assertEqual(len(again.cues), len(self.script.cues))
        self.assertEqual(again.cues[0].pre[0].text, self.script.cues[0].pre[0].text)


class TestXMLFormat(unittest.TestCase):
    """ICPC Tools XML 格式（legacy + 2.8 兼容）解析。"""

    def test_hms(self):
        self.assertEqual(parse_hms_ms("3:00:00"), 3 * 3_600_000)
        self.assertEqual(parse_hms_ms("279:00:00"), 279 * 3_600_000)
        self.assertEqual(parse_hms_ms("1:23:45.6"), 3_600_000 + 23 * 60_000 + 45_000 + 600)

    def test_sample_contest(self):
        c = load_contest(SAMPLE)
        self.assertEqual((len(c.teams), len(c.problems), len(c.submissions)), (7, 5, 27))
        self.assertEqual(c.duration_ms, 3 * 3_600_000)
        # 封榜时刻 = duration - freeze-length = 2h
        self.assertEqual(c.freeze_ms, 2 * 3_600_000)
        self.assertEqual(c.penalty_ms, 20 * 60_000)
        # 封榜后 9 条提交要在滚榜时逐条揭晓
        self.assertEqual(sum(1 for s in c.submissions if c.hidden(s)), 9)
        # <finalized> 的名次线：gold=1, silver=3-1, bronze=6-3
        self.assertEqual(c.medal_counts, {"gold": 1, "silver": 2, "bronze": 3})
        self.assertTrue(c.first_to_solve_declared)
        # 通过与否来自 <judgement> 的 solved=true
        self.assertTrue(c.is_solved(next(s for s in c.submissions if s.status == "AC")))
        self.assertFalse(c.is_solved(next(s for s in c.submissions if s.status == "WA")))

    def test_legacy_without_timestamp_falls_back_to_time(self):
        """legacy（2.4 时代）只有 <time>，我们退回相对秒；新版 resolver 需要先跑 migrate。"""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<contest>
  <info><length>1:00:00</length><penalty>20</penalty><starttime>1512824400.0</starttime>
        <title>legacy</title><scoreboard-freeze-length>0:20:00</scoreboard-freeze-length></info>
  <judgement><acronym>AC</acronym><name>Accepted</name><solved>true</solved><penalty>false</penalty></judgement>
  <problem><id>1</id><letter>A</letter><name>A</name><test_data_count>1</test_data_count></problem>
  <team><id>1</id><name>甲队</name><university>X</university></team>
  <run><id>1</id><problem>1</problem><team>1</team><judged>true</judged><result>AC</result>
       <time>507</time><status>done</status></run>
</contest>
"""
        path = _scratch("legacy") / "legacy.xml"
        path.write_text(xml, encoding="utf-8")
        c = load_contest(path)
        self.assertEqual(c.submissions[0].time_ms, 507_000)
        self.assertEqual(c.freeze_ms, 40 * 60_000)  # 60 - 20 分钟

    def test_unknown_team_rejected(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<contest>
  <info><length>1:00:00</length><starttime>1512824400.0</starttime></info>
  <problem><id>1</id><letter>A</letter></problem>
  <team><id>1</id><name>甲队</name></team>
  <run><id>1</id><problem>1</problem><team>99</team><judged>true</judged><result>AC</result><time>5</time></run>
</contest>
"""
        path = _scratch("bad") / "bad.xml"
        path.write_text(xml, encoding="utf-8")
        with self.assertRaises(XMLLoadError):
            load_contest(path)


class TestTeamPronounce(unittest.TestCase):
    """队名发音覆盖表（R3 的落地方式）。"""

    def test_dictionary_applied(self):
        import random

        from ai_resolver.templates import TemplateRegistry

        from ai_resolver.templates import Template, Variant

        reg = TemplateRegistry.default(team_pronounce={"1": "一号队"})
        # 用自建模板测注音机制，避免依赖会被人工修改的 templates_default.json
        reg.add(Template(id="_probe", group="_probe", variants=(Variant("{team}，测试"),)))
        _raw, text = reg.render("_probe", {"team": "1"}, random.Random(0))
        self.assertIn("一号队", text)
        self.assertNotIn("1，", text)

    def test_empty_value_keeps_original(self):
        import random

        from ai_resolver.templates import TemplateRegistry

        from ai_resolver.templates import Template, Variant

        reg = TemplateRegistry.default(team_pronounce={"1": "", "示例队": ""})
        reg.add(Template(id="_probe", group="_probe", variants=(Variant("{team}，测试"),)))
        _raw, text = reg.render("_probe", {"team": "1"}, random.Random(0))
        self.assertTrue(text.startswith("1，"), text)

    def test_cli_reads_config(self):
        from ai_resolver.cli import _do_prep

        contest = load_contest(SAMPLE)
        script = _do_prep(contest, {"teamPronounce": {"星河队": "银河战队"}})
        texts = [u.text for c in script.cues for u in c.utterances]
        self.assertTrue(any("银河战队" in t for t in texts))
        self.assertFalse(any("星河队" in t for t in texts))


class TestAlign(unittest.TestCase):
    """P3：manifest 的 cue 对齐到 Java 的真实 step（按键匹配，与顺序无关）。"""

    def _steps(self):
        from ai_resolver.align import JavaStep

        return [
            JavaStep(index=0, kind="pause", pause_index=0),
            JavaStep(index=1, kind="judgement", pause_index=0, team_id="1", problem_label="A", solved=True),
            JavaStep(index=2, kind="pause", pause_index=1),
            JavaStep(index=3, kind="judgement", pause_index=1, team_id="2", problem_label="B", solved=False),
        ]

    def _manifest(self):
        return {
            "cues": [
                {
                    "pauseIndex": 0,
                    "event": {"kind": "submission", "teamId": "2", "problemId": "2", "accepted": False},
                    "pre": [{"audio": "a.wav", "durationMs": 100, "text": "p2"}],
                    "reveal": [{"audio": "b.wav", "durationMs": 100, "text": "r2"}],
                },
                {
                    "pauseIndex": 1,
                    "event": {"kind": "submission", "teamId": "1", "problemId": "1", "accepted": True},
                    "pre": [{"audio": "c.wav", "durationMs": 100, "text": "p1"}],
                    "reveal": [{"audio": "d.wav", "durationMs": 100, "text": "r1"}],
                },
            ]
        }

    def test_matches_by_key_not_position(self):
        from ai_resolver.align import align

        report = align(
            self._manifest(),
            self._steps(),
            build_dir=Path("."),
            id2label={"1": "A", "2": "B"},
        )
        self.assertEqual(report.matched, 2)
        self.assertTrue(report.ok(), report.warnings)
        # cue#0 是队伍 2 / B / 未通过 → 应挂到 step 3（而不是按位置的 step 1）
        rows = {r[5]: r for r in report.rows}
        self.assertEqual(rows["r2"][0], "3")
        self.assertEqual(rows["r1"][0], "1")

    def test_unmatched_cue_is_reported(self):
        from ai_resolver.align import align

        manifest = self._manifest()
        manifest["cues"][0]["event"]["teamId"] = "99"
        report = align(manifest, self._steps(), build_dir=Path("."), id2label={"1": "A", "2": "B"})
        self.assertEqual(report.matched, 1)
        self.assertTrue(any("找不到对应揭晓" in w for w in report.warnings))


class TestSynth(unittest.TestCase):
    def test_end_to_end_with_fake_backend(self):
        contest = load_contest(SAMPLE)
        cfg = ScriptConfig(seed=20261129)
        script = build_script(contest, build_roll_plan(contest, cfg), cfg=cfg)

        out = _scratch("synth")
        try:
            settings = SynthSettings(variants=2, base_seed=1)
            backend = FakeBackend()
            first = synthesize_script(script, out, backend, settings, log=lambda *_: None)
            self.assertGreater(first.generated, 0)
            self.assertEqual(first.cached, 0)

            manifest = first.manifest
            self.assertEqual(manifest["schema"], "ai-resolver.manifest/1")
            self.assertEqual(len(manifest["cues"]), len(script.cues))
            for cue in manifest["cues"]:
                self.assertGreater(cue["postGapMs"], 0)
                for u in cue["pre"] + cue["reveal"]:
                    path = out / u["audio"]
                    self.assertTrue(path.exists(), path)
                    self.assertAlmostEqual(wav_duration_ms(path), u["durationMs"], delta=2)

            # 第二次跑同样输入：全命中缓存，不变
            second = synthesize_script(script, out, backend, settings, log=lambda *_: None)
            self.assertEqual(second.generated, 0)
            self.assertEqual(second.cached, first.generated)
            self.assertEqual(
                [c["pre"] for c in second.manifest["cues"]], [c["pre"] for c in manifest["cues"]]
            )

            # 同一句话多次出现 → 变体轮换
            occurrences: dict[str, set[int]] = {}
            for cue in manifest["cues"]:
                for u in cue["pre"] + cue["reveal"]:
                    occurrences.setdefault(u["text"], set()).add(u["variant"])
            repeated = [v for v in occurrences.values() if len(v) > 1]
            self.assertTrue(repeated, "重复语句应至少出现两种变体")

            # 总时长统计自洽
            total = sum(u["durationMs"] for c in manifest["cues"] for u in c["pre"] + c["reveal"])
            self.assertEqual(manifest["totals"]["audioMs"], total)
        finally:
            shutil.rmtree(out, ignore_errors=True)

    def test_factory_rejects_unknown_backend(self):
        with self.assertRaises(ValueError):
            create_backend({"backend": "nope"})

    def test_qwen_backend_keeps_cpu_interface(self):
        from ai_resolver.tts import QwenBackend

        backend = QwenBackend(device="cpu", ref_audio="ref.wav", ref_text="你好")
        self.assertEqual(backend.device, "cpu")
        self.assertEqual(backend.model_id, "Qwen/Qwen3-TTS-12Hz-1.7B-Base")


if __name__ == "__main__":
    unittest.main()
