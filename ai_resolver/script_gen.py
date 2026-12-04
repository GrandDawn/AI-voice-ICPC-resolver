"""RollEvent 序列 → 播报 cue 序列（含「不重复队名」的对话状态机）。

时序约定（需求 2）：
- `pre`    —— 停顿期间播报，播完才揭晓（`submission` 的「他们能否通过呢？」）；
- `reveal` —— 揭晓瞬间播报（「恭喜通过了 A 题」/「很遗憾」/「止步于 N 题区」/「恭喜获得金奖」）；
- `post_gap_ms` —— 本 cue 播完后静默，默认 1000ms，再进入下一个 pause。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .model import Contest, Cue, RollEvent, Utterance
from .normalize import pronounce_team, read_letter
from .resolver import RollPlan, ScriptConfig
from .templates import NO_NEW_SUB_LOW_PROBABILITY, TemplateRegistry

# 依赖 {attempt} 槽位的模板：第 1 发时不使用（「一个一发的提交」太啰嗦）
ATTEMPT_TEMPLATES = ("submission_pending", "submission_pending_alt2")
NONAME_ATTEMPT_TEMPLATES = ("submission_pending_noname",)


@dataclass
class Script:
    cues: list[Cue] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def utterance_count(self) -> int:
        return sum(len(c.pre) + len(c.reveal) for c in self.cues)


class ScriptBuilder:
    def __init__(
        self,
        contest: Contest,
        registry: TemplateRegistry | None = None,
        cfg: ScriptConfig | None = None,
    ) -> None:
        self.contest = contest
        self.registry = registry or TemplateRegistry.default()
        # 每队只播一次「结局」（名次 / 止步 / 奖项 三选一），状态句（有没有新提交）不占结局名额
        self._outcome_teams: set[str] = set()
        self._awarded: set[str] = set()
        self._award_names: dict[str, str] = {}
        self._styles: dict[str, str | None] = {}
        self.cfg = cfg or ScriptConfig()
        self.rng = random.Random(self.cfg.seed)
        # 需求：题号 J 以 j_as_gou_probability 读成「钩」，概率**开场抽一次**，整场固定
        self._name_cache: dict[tuple[str, int], str] = {}
        self._announced_teams: set[str] = set()
        self._j_as_gou = (
            random.Random(f"{self.cfg.seed}-j-as-gou").random() < self.cfg.j_as_gou_probability
        )
        self._occurrence: dict[tuple[str, str], int] = {}
        self._last_rejected_team: str | None = None
        self._last_sub_key: tuple[str | None, str | None] | None = None
        self._repeat_count = 0
        self._sub_seen: set[str] = set()      # 某队是否已经出现过待揭晓句（特殊句式只用在第一次）
        self._late_min: int = self.cfg.late_minutes

    # --- 内部 ---
    def _utterance(self, cue_index: int, seq: int, template_id: str, slots: dict) -> Utterance:
        _raw, text = self.registry.render(template_id, slots, self.rng)
        key = (template_id, text)
        occ = self._occurrence.get(key, 0)
        self._occurrence[key] = occ + 1
        return Utterance(
            id=f"u{cue_index:04d}_{seq}",
            template_id=template_id,
            text=text,
            slots=dict(slots),
            occurrence=occ,
        )

    @staticmethod
    def _slots(**kw) -> dict:
        """所有事件类型都提供一整套槽位（用不到的留空），这样模板可以自由取用。

        例如 no_new_sub_zero 组也能写 {zone}，submission 组也能写 {rank}。
        """
        base = {
            "team": "", "rank": "", "zone": "", "letter": "", "attempt": "",
            "number": "", "award": "", "time": "",
        }
        base.update({k: v for k, v in kw.items() if v is not None})
        return base

    def _rank_template(self, team_id: str) -> str:
        """名次句用哪个模板：前十名固定「获得第*名」。"""
        top = self.cfg.top_rank_forced
        if top and self._ranks.get(team_id, 10**9) <= top and self.registry.by_group("outcome_rank_top"):
            return self.registry.pick_group_template("outcome_rank_top", self.rng)
        return self.registry.pick_group_template("no_new_sub", self.rng, exclude=("no_new_sub_low",))

    def _append_fts_suffix(self, cue: Cue, team_id: str, seq: int = 9) -> None:
        """该队是某题一血时，在结局句后追加「同时也是 X 题的一血」。"""
        if not self.cfg.speak_first_to_solve_suffix:
            return
        labels = getattr(self, "_fts_of", {}).get(team_id)
        if not labels or not self.registry.by_group("fts_suffix"):
            return
        spoken = [self._letter(lab) + "题" for lab in labels]
        if len(spoken) == 1:
            joined = spoken[0]
        elif len(spoken) == 2:
            joined = spoken[0] + "和" + spoken[1]
        else:
            joined = "、".join(spoken[:-1]) + "和" + spoken[-1]
        slot = self._slots(letter=self._letter(labels[0]))
        slot["fts"] = joined
        tid = self.registry.pick_group_template("fts_suffix", self.rng)
        cue.reveal.append(self._utterance(len(self._outcome_teams) + 1000, seq, tid, slot))

    def _team_name(self, team_id: str) -> str:
        name = self.contest.team(team_id).name
        # 长队名：第一次「播报」念全名，之后再念配置里的第二读音。
        # 注意：同一个 cue 里可能多次取队名，所以按 (cue, 队) 缓存，避免一次消息就翻成短名。
        short_map = getattr(self.cfg, "team_name_short", None) or {}
        threshold = getattr(self.cfg, "long_team_name_threshold", 10)
        short = short_map.get(name) or short_map.get(team_id)
        if not short or len(name or "") < threshold:
            return name
        key = (team_id, getattr(self, "_cue_index", 0))
        if key in self._name_cache:
            return self._name_cache[key]
        value = short if team_id in self._announced_teams else name
        self._announced_teams.add(team_id)
        self._name_cache[key] = value
        return value

    def _letter(self, label: str) -> str:
        """题号读法：J 按开场抽到的概率读「钩」，其余照常。"""
        if label and label.strip().upper() == "J" and self._j_as_gou:
            return "钩"
        return read_letter(label)

    def _problem_label(self, problem_id: str) -> str:
        return self.contest.problem(problem_id).label

    # --- 单个事件 → cue ---
    def build_cue(self, index: int, event: RollEvent) -> Cue:
        cue = Cue(
            pause_index=event.pause_index if event.pause_index is not None else index,
            step_index=event.step_index,
            kind=event.kind,
            event=event,
            post_gap_ms=self.cfg.post_reveal_gap_ms,
        )

        if event.kind == "enter_zone":
            group = (
                "enter_zone_first"
                if (event.zone or 0) == 1 and self.registry.by_group("enter_zone_first")
                else "enter_zone"
            )
            tid = self.registry.pick_group_template(group, self.rng)
            cue.pre.append(self._utterance(index, 0, tid, self._slots(zone=event.zone)))
            self._last_rejected_team = None

        elif event.kind == "no_new_sub":
            team = self._team_name(event.team_id or "")
            slots = self._slots(team=team, rank=event.rank, zone=event.zone)
            if (event.zone or 0) <= 0:
                # 0 题区：只报队名，绝不报名次；整场一次都没交过的队伍有专门说法
                group = (
                    "no_submissions_at_all"
                    if (event.total_submissions or 0) == 0 and self.registry.by_group("no_submissions_at_all")
                    else "no_new_sub_zero"
                )
                tid = self.registry.pick_group_template(group, self.rng)
                cue.pre.append(self._utterance(index, 0, tid, slots))
                self._last_rejected_team = None
                return cue

            # ① 状态句：「没有新提交」单独成句，与结局无关，永远都可以说
            sid = self.registry.pick_group_template("status_no_sub", self.rng)
            cue.pre.append(self._utterance(index, 0, sid, slots))

            # ② 结局句：名次 / 题区 / 奖项 三选一（开场按概率抽定，整队一致）
            team_key = event.team_id or ""
            style = self._styles.get(team_key)
            if style in ("rank", "zone") and team_key not in self._outcome_teams:
                self._outcome_teams.add(team_key)
                if style == "rank":
                    low_ok = "no_new_sub_low" in self.registry.templates
                    if low_ok and self.rng.random() < NO_NEW_SUB_LOW_PROBABILITY:
                        cue.pre.append(self._utterance(index, 1, "no_new_sub_low", slots))
                    else:
                        tid = self._rank_template(team_key)
                        cue.pre.append(self._utterance(index, 1, tid, slots))
                else:
                    tid = self.registry.pick_group_template("zone_here", self.rng)
                    cue.pre.append(self._utterance(index, 1, tid, slots))
                self._append_fts_suffix(cue, team_key, seq=2)
            self._last_rejected_team = None

        elif event.kind == "bulk_intro":
            team = self._team_name(event.team_id or "")
            tid = self.registry.pick_group_template("bulk_intro", self.rng)
            cue.pre.append(self._utterance(index, 0, tid, self._slots(team=team, zone=event.zone)))
            self._last_rejected_team = None

        elif event.kind == "submission":
            team = self._team_name(event.team_id or "")
            letter = self._letter(self._problem_label(event.problem_id or ""))
            slots = self._slots(
                team=team, letter=letter, attempt=event.attempt, number=event.attempt,
                rank=event.rank, zone=event.zone, time=event.time_minutes or 0,
            )
            # 同队同题连发计数：第 3 发起换短句，避免「再看一发O题的提交」念五遍
            key = (event.team_id, event.problem_id)
            same = key == self._last_sub_key
            self._last_sub_key = key
            self._repeat_count = self._repeat_count + 1 if same else 1

            # 「第一发」人人都有，说出来没信息量；第 1 发时禁用一切含 {attempt}/{number} 的句式
            forbid = () if (event.attempt or 1) >= 2 else ("attempt", "number")
            # 「交了很多发」特殊路线：不播待揭晓，只在揭晓时逐题报「X题没有通过」
            if event.bulk:
                rid = self.registry.pick_group_template("bulk_reject", self.rng)
                cue.reveal.append(self._utterance(index, 0, rid, self._slots(team=team, letter=letter)))
                self._last_rejected_team = event.team_id
                return cue

            # 特殊句式：任意非 noname（不重复队名）的待揭晓都能用
            self._sub_seen.add(event.team_id or "")
            noname = self._last_rejected_team == event.team_id
            special = None
            if not noname:
                if (event.attempt or 0) >= self.cfg.many_attempts and self.registry.by_group("many_submissions"):
                    special = "many_submissions"
                elif (
                    (event.time_minutes or 0) >= self._late_min
                    and (event.attempt or 1) <= self.cfg.late_max_attempts
                    and self.registry.by_group("late_submission")
                ):
                    special = "late_submission"

            repeat_ok = bool(self.registry.by_group("submission_repeat"))
            if special:
                tid = self.registry.pick_group_template(special, self.rng)
            elif self._repeat_count >= 3 and repeat_ok:
                tid = self.registry.pick_group_template("submission_repeat", self.rng)
            elif self._last_rejected_team == event.team_id:
                tid = self.registry.pick_group_template(
                    "submission_noname", self.rng, forbid_slots=forbid
                )
            else:
                tid = self.registry.pick_group_template("submission", self.rng, forbid_slots=forbid)
            cue.pre.append(self._utterance(index, 0, tid, slots))

            if event.accepted:
                aid = self.registry.pick_group_template("accepted", self.rng)
                cue.reveal.append(self._utterance(index, 1, aid, slots))
                self._last_rejected_team = None
            else:
                rid = self.registry.pick_group_template("rejected", self.rng)
                cue.reveal.append(self._utterance(index, 1, rid, self._slots(team=team, letter=letter)))
                self._last_rejected_team = event.team_id

        elif event.kind == "zone_end":
            team_key = event.team_id or ""
            if self._styles.get(team_key) != "zone" or (team_key and team_key in self._outcome_teams):
                self._last_rejected_team = None
                return cue  # 该队结局是名次/奖项，或已经播过，就不再提止步
            if team_key:
                self._outcome_teams.add(team_key)
            tid = self.registry.pick_group_template("zone_end", self.rng)
            cue.reveal.append(self._utterance(index, 0, tid, self._slots(zone=event.zone, rank=event.rank)))
            self._last_rejected_team = None

        elif event.kind == "award":
            team_key = event.team_id or ""
            if self._styles.get(team_key) != "award":
                return cue  # 该队结局定为名次/题区，奖项只在数据里留档，不播
            if team_key:
                self._outcome_teams.add(team_key)
            cue.reveal.append(
                self._utterance(
                    index, 0, "award",
                    self._slots(award=event.award_name or "", team=self._team_name(team_key) if team_key else ""),
                )
            )
            if team_key:
                self._append_fts_suffix(cue, team_key, seq=2)
            self._last_rejected_team = None

        else:  # pragma: no cover - 防御
            raise ValueError(f"未知事件类型: {event.kind}")

        return cue

    def _cue_rng(self, event: RollEvent) -> random.Random:
        """按事件身份派生随机源：增删事件不会让其它句子的抽签整体平移。"""
        key = "|".join(
            str(x)
            for x in (
                event.kind,
                event.team_id,
                event.problem_id,
                event.attempt,
                event.zone,
                event.award_name,
            )
        )
        return random.Random(f"{self.cfg.seed}-{key}")

    def _pick_style(self, team_id: str, zone: int | None, rank: int | None = None) -> str | None:
        """每队只选一种结局说法：奖项 0.8 / 名次 0.16 / 题区 0.04。

        没有奖项信息的队伍，把那 0.04 按比例并回名次与题区（名次:题区 = 8:2）。
        0 题区队伍既不报名次也不报题区，只有拿了奖才会在最后播奖项。
        """
        if (
            self.cfg.top_rank_forced
            and rank is not None
            and rank <= self.cfg.top_rank_forced
        ):
            return "rank"  # 前十名一律用「获得第*名」
        if team_id in self._fts_of:
            # 一血队伍不提题区，避免和「一血」这句话打架
            return "award" if team_id in self._award_names else "rank"
        has_award = team_id in self._award_names
        if team_id in getattr(self, "_bulk_teams", set()):
            return "award" if has_award else None
        if zone is not None and zone <= 0:
            return "award" if has_award else None
        r = random.Random(f"{self.cfg.seed}-style-{team_id}").random()
        if has_award:
            pa = self.cfg.style_award_probability
            pr = self.cfg.style_rank_probability
            if r < pa:
                return "award"
            if r < pa + pr:
                return "rank"
            return "zone"
        pr = self.cfg.style_rank_probability
        pz = self.cfg.style_zone_probability
        return "rank" if r < pr / max(pr + pz, 1e-9) else "zone"

    def build(self, plan: RollPlan, *, steps_based: bool = False) -> Script:
        # 先扫出奖项与每队最终题区，再一次性抽定「结局样式」，保证同一队前后一致
        self._awarded = {e.team_id for e in plan.events if e.kind == "award" and e.team_id}
        self._award_names = {
            e.team_id: (e.award_name or "") for e in plan.events if e.kind == "award" and e.team_id
        }
        zones: dict[str, int] = {}
        for e in plan.events:
            if e.team_id and e.zone is not None:
                zones[e.team_id] = max(zones.get(e.team_id, 0), e.zone)
        if self.contest.duration_ms:
            self._late_min = max(0, int(self.contest.duration_ms / 60000) - self.cfg.late_before_end_minutes)
        self._bulk_teams = {e.team_id for e in plan.events if e.bulk and e.team_id}
        from .scoring import first_to_solve as _fts
        from .scoring import standings as _standings

        # 最终名次/封榜名次：一血与「前十名」判定都要用
        final_st = _standings(self.contest, include_frozen=True)
        frozen_st = _standings(self.contest, include_frozen=False)
        ranks = {st.team_id: st.rank for st in final_st}
        frozen_solved = {st.team_id: st.solved for st in frozen_st}

        # 一血：题目 id → 队 id；反查成「队 → 题目 label 列表」
        label_of = {p.id: p.label for p in self.contest.problems}
        self._fts_of: dict[str, list[str]] = {}
        for pid, tid in _fts(self.contest).items():
            self._fts_of.setdefault(tid, []).append(label_of.get(pid, pid))
        self._ranks = ranks
        self._styles = {tid: self._pick_style(tid, zones[tid], ranks.get(tid)) for tid in sorted(zones)}
        script = Script()
        for i, event in enumerate(plan.events):
            self._cue_index = i
            saved_rng = self.rng
            self.rng = self._cue_rng(event)
            try:
                cue = self.build_cue(i, event)
            finally:
                self.rng = saved_rng
            if cue.pre or cue.reveal:  # 结局被概率跳过的 cue 不留空壳
                script.cues.append(cue)
        # 结局补播：有提交的队伍不会走 no_new_sub，这里补一条独立的 cue。
        # 它不挂在揭晓那一步，而是挂在「该队这一行重新被选中」的那一步（行往上翻之后），
        # 由 align 负责找到那个选队步骤。
        last_cue: dict[str, Cue] = {}
        for cue in script.cues:
            ev = cue.event
            if cue.kind == "submission" and ev is not None and ev.team_id:
                last_cue[ev.team_id] = cue

        tail_outcomes: list[tuple[str, str, dict]] = []
        for team_id, cue in last_cue.items():
            style = self._styles.get(team_id)
            if style not in ("rank", "zone") or team_id in self._outcome_teams:
                continue
            ev_last = cue.event
            slots_probe = self._slots(
                team=self._team_name(team_id),
                rank=ranks.get(team_id, ev_last.rank if ev_last else None),
                zone=ev_last.zone if ev_last else None,
            )
            last_accepted = ev_last is not None and bool(ev_last.accepted)
            self._outcome_teams.add(team_id)
            if ev_last is not None and not ev_last.accepted:
                # 最后一次是「没有通过」：名次/题区紧跟这一次点击（同一个 cue）
                tid_inline = (
                    self._rank_template(team_id)
                    if style == "rank"
                    else self.registry.pick_group_template("zone_here", self.rng)
                )
                inline = self._utterance(90000 + len(script.cues), 8, tid_inline, slots_probe)
                cue.reveal.append(inline)
                self._append_fts_suffix(cue, team_id, seq=9)
                continue
            ev = cue.event
            slots = self._slots(
                team=self._team_name(team_id),
                rank=ranks.get(team_id, ev.rank if ev else None),
                zone=ev.zone if ev else None,
            )
            tid = self._rank_template(team_id) if style == "rank" else self.registry.pick_group_template("zone_here", self.rng)
            outcome = Cue(
                pause_index=cue.pause_index,
                step_index=ev.step_index if ev else None,
                kind="team_outcome",
                event=RollEvent(
                    kind="team_outcome",
                    team_id=team_id,
                    zone=ev.zone if ev else None,
                    rank=ranks.get(team_id, ev.rank if ev else None),
                    step_index=ev.step_index if ev else None,
                    pause_index=cue.pause_index,
                    use_last_revisit=last_accepted,
                    accepted_last=last_accepted,
                ),
            )
            # 名次前面只允许两种话：「没有新的提交了」/「*题没有通过」。
            # 最后一次揭晓是「没有通过」时，名次直接接在后面；
            # 是「通过」时（行已往上翻），先补一句「没有新的提交了」再报名次。
            if ev is not None and ev.accepted and self.registry.by_group("status_no_sub"):
                sid = self.registry.pick_group_template("status_no_sub", self.rng)
                outcome.reveal.append(self._utterance(len(script.cues) + 1, 0, sid, slots))
            outcome.reveal.append(self._utterance(len(script.cues) + 2, 1, tid, slots))
            self._append_fts_suffix(outcome, team_id, seq=2)
            script.cues.append(outcome)

        # （已取消：通过收尾的队伍改为挂在该队最后一次被选中的步骤上）
        if False and tail_outcomes:
            tail_outcomes.sort(key=lambda item: ranks.get(item[0], 10**9))
            target = script.cues[-1] if script.cues else None
            for c in script.cues:
                if c.kind == "award":
                    target = c
                    break
            if target is not None:
                for i, (team_id, style, slots) in enumerate(tail_outcomes):
                    if self.registry.by_group("status_no_sub"):
                        sid = self.registry.pick_group_template("status_no_sub", self.rng)
                        utt = self._utterance(95000 + i, 7, sid, slots)
                        team_spoken = pronounce_team(
                            str(slots.get("team") or ""), self.registry.team_pronounce
                        ).strip()
                        # 有些模板只有 {team} 一个槽位，念出来光秃秃；结尾榜里补全一句
                        if utt.text.strip() == team_spoken:
                            from dataclasses import replace as _replace

                            utt = _replace(utt, text=f"{team_spoken}没有新的提交了")
                        target.reveal.append(utt)
                    tid = (
                        self._rank_template(team_id)
                        if style == "rank"
                        else self.registry.pick_group_template("zone_here", self.rng)
                    )
                    target.reveal.append(self._utterance(96000 + i, 8, tid, slots))
                    self._append_fts_suffix(target, team_id, seq=9)

        script.meta = {
            "contest": self.contest.name,
            "seed": self.cfg.seed,
            "cues": len(script.cues),
            "utterances": script.utterance_count(),
            "eventCounts": plan.counts(),
            "stepsBased": steps_based,
            # 题目 id → 字母，P3 的 align 要用它把 Python 的 problemId 对上 Java 的 label
            "problems": {p.id: p.label for p in self.contest.problems},
        }
        return script


def build_script(
    contest: Contest,
    plan: RollPlan,
    registry: TemplateRegistry | None = None,
    cfg: ScriptConfig | None = None,
    *,
    steps_based: bool = False,
) -> Script:
    return ScriptBuilder(contest, registry, cfg).build(plan, steps_based=steps_based)
