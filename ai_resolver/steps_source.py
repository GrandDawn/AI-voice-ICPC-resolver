"""以 Java resolver 的 `steps.tsv` 为唯一事实源生成播报事件（P3 的 dump-as-source 模式）。

为什么需要它：Python 自己算的滚榜顺序和官方 `ResolverLogic` 不一致，按我们自己的顺序写台词，
画面顺序一变就会出现「第一次提交却说『再看一发』」这种承接错位。改用 resolver 自己导出的
步骤清单后，顺序、承接、停顿位置全部与现场一致。

数据来源（`--dump-steps` 产物，steps/2 格式）每行：
    index  kind  pauseIndex  submissionId  teamId  teamName  problemLabel  judgementType  solved  teamIds  selectType

产出：`RollEvent` 列表，其中每个事件都带 `pause_index`（Java 的停顿号）和 `step_index`
（提交揭晓所在的 Java 步骤号），供 manifest / audio-cues.tsv 直接定位。
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Contest, RollEvent
from .resolver import RollPlan, ScriptConfig, build_award_events
from .scoring import standings


@dataclass
class JavaStep:
    index: int
    kind: str
    pause_index: int
    submission_id: str = ""
    team_id: str = ""
    team_name: str = ""
    problem_label: str = ""
    judgement_type: str = ""
    solved: bool | None = None
    team_ids: tuple[str, ...] = ()
    select_type: str = ""

    @property
    def is_pause(self) -> bool:
        return self.kind == "pause"

    @property
    def is_judgement(self) -> bool:
        return self.kind == "judgement"

    @property
    def is_selection(self) -> bool:
        return self.kind.endswith("ResolverSelection")


def load_steps(path) -> list[JavaStep]:
    from pathlib import Path

    steps: list[JavaStep] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if parts[0] == "index" or len(parts) < 9:
            continue
        solved_raw = parts[8].strip().lower()
        team_ids = tuple(x for x in (parts[9] if len(parts) > 9 else "").split(",") if x)
        steps.append(
            JavaStep(
                index=int(parts[0]),
                kind=parts[1],
                pause_index=int(parts[2]),
                submission_id=parts[3],
                team_id=parts[4],
                team_name=parts[5],
                problem_label=parts[6],
                judgement_type=parts[7],
                solved=None if solved_raw == "" else solved_raw == "true",
                team_ids=team_ids,
                select_type=parts[10] if len(parts) > 10 else "",
            )
        )
    return steps


def _submission(contest: Contest, submission_id: str):
    return next((s for s in contest.submissions if s.id == submission_id), None)


def _attempt_no(contest: Contest, submission_id: str) -> int:
    """这条提交是该队该题的第几发（含封榜前）。"""
    sub = _submission(contest, submission_id)
    if sub is None:
        return 1
    # CE（编译错误）不计入「第几发」
    prior = [
        s
        for s in contest.submissions
        if s.team_id == sub.team_id
        and s.problem_id == sub.problem_id
        and s.status.upper() != "CE"
        and (s.time_ms, s.id) <= (sub.time_ms, sub.id)
    ]
    return len(prior)


def build_plan_from_steps(
    contest: Contest, steps: list[JavaStep], cfg: ScriptConfig | None = None
) -> RollPlan:
    """按 Java 步骤生成播报事件。

    关键点：**不能**用「一个 pause 里有没有 judgement」来判断某队有没有新提交 ——
    开 `--singleStep` 后，选队步骤会各自占一个 pause，有提交的队伍也会出现「只有选队、没有揭晓」
    的 pause。是否「没新提交」必须由比赛数据（该队有没有封榜提交）决定。
    """
    cfg = cfg or ScriptConfig()
    final = {st.team_id: st for st in standings(contest, include_frozen=True)}
    label2id = {p.label: p.id for p in contest.problems}
    id2rank = {tid: st.rank for tid, st in final.items()}
    plan = RollPlan(
        final_rank=id2rank,
        frozen_rank={st.team_id: st.rank for st in standings(contest, include_frozen=False)},
    )

    # 收集：每队首次被选中的 pause；每条揭晓（按步骤顺序）
    first_sel_pause: dict[str, int] = {}
    judgements: list[JavaStep] = []
    last_pause = 0
    for s in steps:
        if s.is_pause:
            last_pause = max(last_pause, s.pause_index)
        elif s.is_selection and s.team_id:
            first_sel_pause.setdefault(s.team_id, s.pause_index)
        elif s.is_judgement and s.pause_index >= 0:
            judgements.append(s)

    total_by_team: dict[str, int] = {}
    for s in contest.submissions:
        total_by_team[s.team_id] = total_by_team.get(s.team_id, 0) + 1

    hidden_by_team: dict[str, int] = {}
    hidden_ac_team: set[str] = set()
    hidden_problems: dict[str, set[str]] = {}
    for s in contest.submissions:
        if not contest.hidden(s):
            continue
        hidden_by_team[s.team_id] = hidden_by_team.get(s.team_id, 0) + 1
        hidden_problems.setdefault(s.team_id, set()).add(s.problem_id)
        if s.accepted:
            hidden_ac_team.add(s.team_id)

    # 特殊路线：封榜后很多题都交了且一条没过
    bulk_teams = {
        tid
        for tid, probs in hidden_problems.items()
        if len(probs) >= cfg.bulk_problem_count and tid not in hidden_ac_team
    }

    announcements: list[tuple[int, int, RollEvent]] = []  # (pause, step, event)
    zone_announcements: list[tuple[int, int, RollEvent]] = []

    # 1) 没新提交的队伍：在它第一次被选中时报「没有新的提交 + 名次/题区」
    for team_id, pause in sorted(first_sel_pause.items(), key=lambda kv: kv[1]):
        zone = final[team_id].solved if team_id in final else 0
        if hidden_by_team.get(team_id):
            continue
        announcements.append(
            (
                pause,
                -1,
                RollEvent(
                    kind="no_new_sub",
                    team_id=team_id,
                    rank=id2rank.get(team_id, 0),
                    zone=zone,
                    total_submissions=total_by_team.get(team_id, 0),
                    pause_index=pause,
                ),
            )
        )

    # 1b) 特殊路线开场：{team}交了很多发提交
    for team_id in sorted(bulk_teams, key=lambda tid: first_sel_pause.get(tid, 1 << 30)):
        pause = first_sel_pause.get(team_id)
        if pause is None:
            continue
        announcements.append(
            (
                pause,
                -1,
                RollEvent(
                    kind="bulk_intro",
                    team_id=team_id,
                    zone=final[team_id].solved if team_id in final else 0,
                    total_submissions=total_by_team.get(team_id, 0),
                    bulk=True,
                    pause_index=pause,
                ),
            )
        )

    # 2) 揭晓：同一队同一题只播一次「成绩」
    #    Java 会把同一队同一题的多发提交逐条揭晓（实测有队伍一题交了 25 发），
    #    但播报只需要一次结论：优先取该组合的第一条 AC，否则取最后一条。
    by_team: dict[str, list[JavaStep]] = {}
    for j in judgements:
        by_team.setdefault(j.team_id, []).append(j)

    anchor_of: dict[tuple[str, str], int] = {}
    for team_id, js in by_team.items():
        seen: dict[str, list[JavaStep]] = {}
        for j in js:
            seen.setdefault(j.problem_label, []).append(j)
        for label, group in seen.items():
            ac = next((x for x in group if x.solved), None)
            anchor_of[(team_id, label)] = (ac or group[-1]).index

    for j in judgements:
        if anchor_of.get((j.team_id, j.problem_label)) != j.index:
            continue
        zone = final[j.team_id].solved if j.team_id in final else 0
        team_js = by_team[j.team_id]
        idx = team_js.index(j)
        _sub = _submission(contest, j.submission_id)
        announcements.append(
            (
                max(0, j.pause_index),
                j.index,
                RollEvent(
                    kind="submission",
                    team_id=j.team_id,
                    problem_id=label2id.get(j.problem_label, j.problem_label),
                    attempt=_attempt_no(contest, j.submission_id),
                    accepted=bool(j.solved),
                    zone=zone,
                    time_minutes=round(_sub.time_ms / 60000) if _sub is not None else None,
                    has_more=idx + 1 < len(team_js),
                    had_rejected=any(not x.solved for x in team_js[:idx]),
                    bulk=j.team_id in bulk_teams,
                    step_index=j.index,
                    pause_index=max(0, j.pause_index),
                ),
            )
        )

    # 3) 止步于 N 题区：封榜后有提交、但一条都没通过的队伍，在最后一次揭晓时报
    last_judge: dict[str, JavaStep] = {}
    for j in judgements:
        last_judge[j.team_id] = j
    for team_id, step in last_judge.items():
        # 只有「封榜后有提交、且一条都没通过」的队伍才说「止步于 N 题区」
        if not hidden_by_team.get(team_id) or team_id in hidden_ac_team:
            continue
        announcements.append(
            (
                max(0, step.pause_index),
                step.index + 1,
                RollEvent(
                    kind="zone_end",
                    team_id=team_id,
                    zone=final[team_id].solved if team_id in final else 0,
                    rank=id2rank.get(team_id, 0),
                    step_index=step.index,
                    pause_index=max(0, step.pause_index),
                ),
            )
        )


    # 题区：进入 N 题区 = 「上一题区里名次最高那支队伍，在它还停留在 N-1 题区时
    # 的最后一条揭晓」之后的下一次选中。
    # 等价于：本区第一支显示 N 题、且不是「滚榜中从 N-1 涨到 N」的队伍被选中。
    # 题区人数（skipZoneAtMostTeams）= 过程中会恰好显示 N 题的人数，
    # 等价于：封榜过题数 <= N <= 最终过题数。
    frozen_solved = {st.team_id: st.solved for st in standings(contest, include_frozen=False)}
    final_solved = {st.team_id: st.solved for st in standings(contest, include_frozen=True)}
    frozen_rank = {st.team_id: st.rank for st in standings(contest, include_frozen=False)}
    selections = [s for s in steps if s.is_selection and s.team_id and s.pause_index >= 0]
    max_zone = max(final_solved.values(), default=0)
    population = {
        z: sum(1 for t in frozen_solved if frozen_solved[t] <= z <= final_solved.get(t, frozen_solved[t]))
        for z in range(1, max_zone + 1)
    }
    if cfg.speak_zone_end:
        # 先算出每支队伍每条判定之后的显示题数
        display = dict(frozen_solved)
        judge_display: dict[int, tuple[str, int]] = {}
        for s in steps:
            if s.is_judgement and s.team_id and s.solved and s.pause_index >= 0:
                display[s.team_id] = display.get(s.team_id, 0) + 1
            if s.is_judgement and s.team_id and s.pause_index >= 0:
                judge_display[s.index] = (s.team_id, display.get(s.team_id, 0))
        for zone in range(1, max_zone + 1):
            if population.get(zone, 0) <= cfg.skip_zone_at_most:
                continue
            # 题区边界（滚榜当时的现场状态，与终榜/封榜名次无关）：
            # 取「此刻仍处于上一题区」的最后一支队伍报完的位置——包括从上一区滚出去的那一击，
            # 也包括没有提交、只报「没有新的提交 + 名次」的队伍。
            # 只看第一支「封榜时就已经在该题区」的队伍被选中之前的步骤，避免被后面才滚过去的队伍拖走。
            anchor: JavaStep | None = None
            if zone == 1:
                members = [t for t in frozen_solved if frozen_solved[t] == 1]
                cands = [s for s in selections if s.team_id in members]
                anchor = cands[0] if cands else None
            else:
                first_n_sel = next(
                    (s for s in selections if frozen_solved.get(s.team_id) == zone), None
                )
                limit = first_n_sel.pause_index if first_n_sel is not None else 10**9
                cands: list[tuple[int, str]] = []
                for st in steps:
                    if not (st.is_judgement and st.team_id and st.pause_index >= 0):
                        continue
                    if st.pause_index > limit:
                        break
                    after = judge_display.get(st.index, (st.team_id, 0))[1]
                    before = after - 1 if st.solved else after
                    if before <= zone - 1 <= after:
                        cands.append((st.pause_index, st.team_id))
                for tid, cnt in frozen_solved.items():
                    if cnt != zone - 1 or hidden_by_team.get(tid):
                        continue
                    first_p = first_sel_pause.get(tid)
                    if first_p is not None and first_p + 1 <= limit:
                        cands.append((first_p + 1, tid))
                if cands:
                    boundary_pause, boundary_team = max(cands)
                    anchor = next(
                        (
                            s
                            for s in selections
                            if s.pause_index > boundary_pause and s.team_id != boundary_team
                        ),
                        None,
                    )
            if anchor is None:
                continue
            zone_announcements.append(
                (
                    anchor.pause_index,
                    -2,
                    RollEvent(
                        kind="enter_zone",
                        zone=zone,
                        team_id=anchor.team_id,
                        pause_index=anchor.pause_index,
                    ),
                )
            )

    # 同一 pause 内：题区(-2) → 没新提交(-1) → 按 step 顺序
    all_events = sorted(zone_announcements + announcements, key=lambda t: (t[0], t[1]))
    plan.events.extend(e for _p, _s, e in all_events)

    # 5) 奖项：仍在最后统一播
    for e in build_award_events(contest, cfg, id2rank):
        e.pause_index = last_pause
        plan.events.append(e)

    return plan
