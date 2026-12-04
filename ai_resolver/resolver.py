"""滚榜顺序编排：比赛数据 → RollEvent 序列。

算法（与官方 resolver 的语义对齐，但不保证逐步一致 —— P3 会用 `--dump-steps` 校验）：
1. 用全部提交算出「最终榜」，用它决定揭晓顺序（名次最差的队先滚）；
2. 从最差的队往上走，每队按时间顺序揭晓它自己那些封榜提交；
3. 题区号取该队的最终过题数；随着队伍变强，题区只增不减；
4. 没有任何封榜提交的队 → 「没新提交」事件（带最终名次）；
5. 有提交但一发都没过 → 该队最后一条之后追加「止步于 N 题区」；
6. 滚榜结束后进入颁奖：按奖项内的名次顺序，套用概率/强制规则。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, field

from .model import Award, Contest, RollEvent, Submission
from .scoring import first_to_solve, standings


@dataclass
class ScriptConfig:
    seed: int = 20261129
    award_probability: float = 0.5
    award_edge_count: int = 2
    post_reveal_gap_ms: int = 1000
    speak_zone_end: bool = True
    speak_no_new_sub: bool = True
    speak_first_to_solve: bool = True
    # 最后一发提交时间 ≥ (比赛时长 - 该分钟数) → 用 late_submission 组（带提交时间）
    late_minutes: int = 290  # 比赛时长未知时的兜底
    late_before_end_minutes: int = 5
    # late_submission 只用在「该题前 3 发以内」的提交上（第 4 发起改用普通/多发句式）
    late_max_attempts: int = 3
    # 封榜后跨 ≥ 该数量题目且全败 → 走「交了很多发」特殊路线
    bulk_problem_count: int = 4
    # 首 A（一血）队伍：结局句后面追加「同时也是 X 题的一血」，并把题区样式概率压到 0
    speak_first_to_solve_suffix: bool = True
    # 题区人数（当时显示该题数的人数）≤ 这个数就不播该题区，默认 1（即只有 1 人的题区不播）
    skip_zone_at_most: int = 1
    # 「翻上去」的队伍（封榜后有 AC）先不报结局，等所有提交揭晓完再统一播
    defer_climbers_outcome: bool = False  # 旧开关（保留兼容，已由下面的规则取代）
    # 该队最后一次揭晓是「通过」时，结局（名次/题区）延后到全部揭晓之后统一播
    defer_outcome_after_accept: bool = True
    # 长队名（字符数 ≥ 该值）从第二次提及起改用「第二读音」；为空/未配置则一直用原名
    long_team_name_threshold: int = 10
    # 队名（或队伍 id）→ 第二读音
    team_name_short: dict[str, str] = field(default_factory=dict)
    # 最终名次前 N 名一律用「获得第*名」句式
    top_rank_forced: int = 10
    # 同一队同一题第 ≥ 几发 → 用 many_submissions 组
    many_attempts: int = 10
    # 题号 J 读成「钩」的概率（**开场抽一次**，整场固定）
    j_as_gou_probability: float = 0.5
    # 每队结局样式的概率（三选一）：有奖项信息时 奖项/名次/题区；
    # 没有奖项信息时按 名次:题区 = 8:2 归一化
    style_award_probability: float = 0.8
    style_rank_probability: float = 0.16
    style_zone_probability: float = 0.04


@dataclass
class RollPlan:
    events: list[RollEvent] = field(default_factory=list)
    final_rank: dict[str, int] = field(default_factory=dict)
    frozen_rank: dict[str, int] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for e in self.events:
            out[e.kind] = out.get(e.kind, 0) + 1
        return out


def _attempts_index(contest: Contest, submission: Submission) -> int:
    """该提交是「本队本题的第几发」（含本次）。"""
    prior = [
        s
        for s in contest.submissions
        if s.team_id == submission.team_id
        and s.problem_id == submission.problem_id
        and (s.time_ms, s.id) <= (submission.time_ms, submission.id)
    ]
    return len(prior)


def build_roll_plan(contest: Contest, cfg: ScriptConfig | None = None) -> RollPlan:
    cfg = cfg or ScriptConfig()
    final = standings(contest, include_frozen=True)
    frozen = standings(contest, include_frozen=False)
    plan = RollPlan(
        final_rank={st.team_id: st.rank for st in final},
        frozen_rank={st.team_id: st.rank for st in frozen},
    )

    # 差的队先滚
    order = sorted(final, key=lambda st: -st.rank)
    current_zone: int | None = None
    for st in order:
        zone = st.solved
        if current_zone is None:
            # 第一个（最差的）队伍就是最低题区，只播它自己，不要从 0 开始补播
            current_zone = zone - 1
        if zone > current_zone:
            for z in range(current_zone + 1, zone + 1):
                if z <= 0:  # 0 题区不播报
                    continue
                plan.events.append(RollEvent(kind="enter_zone", zone=z))
            current_zone = zone

        frozen_subs = sorted(
            [s for s in contest.submissions_of(st.team_id) if contest.hidden(s)],
            key=lambda s: (s.time_ms, s.id),
        )

        if not frozen_subs:
            if cfg.speak_no_new_sub:
                plan.events.append(
                    RollEvent(
                        kind="no_new_sub",
                        team_id=st.team_id,
                        rank=st.rank,
                        zone=zone,
                        total_submissions=sum(1 for s in contest.submissions if s.team_id == st.team_id),
                    )
                )
            continue

        any_accepted = False
        for i, sub in enumerate(frozen_subs):
            any_accepted = any_accepted or contest.is_solved(sub)
            plan.events.append(
                RollEvent(
                    kind="submission",
                    team_id=st.team_id,
                    problem_id=sub.problem_id,
                    attempt=_attempts_index(contest, sub),
                    accepted=sub.accepted,
                    has_more=i < len(frozen_subs) - 1,
                    zone=zone,
                    time_minutes=int(sub.time_ms // 60000),
                    total_submissions=sum(1 for s in contest.submissions if s.team_id == st.team_id),
                )
            )

        if cfg.speak_zone_end and not any_accepted and zone > 0:
            plan.events.append(
                RollEvent(kind="zone_end", zone=zone, team_id=st.team_id, had_rejected=True)
            )

    plan.events.extend(build_award_events(contest, cfg, plan.final_rank))
    return plan


def _resolved_awards(contest: Contest, cfg: ScriptConfig) -> list[Award]:
    """奖项来源优先级：显式 <award> > <finalized> 名次线 > 兜底。

    只有在数据声明过「首A」（`<award>` 或 `<finalized><first-to-solve>`）时才播首A，
    否则会和现场 resolver 的画面不同步。
    """
    from .scoring import first_solve_awards, medal_awards

    awards = list(contest.awards) or medal_awards(contest)
    has_explicit_fts = any(a.kind == "first_to_solve" for a in contest.awards)
    if cfg.speak_first_to_solve and contest.first_to_solve_declared and not has_explicit_fts:
        awards = awards + first_solve_awards(contest)
    return awards


def build_award_events(
    contest: Contest, cfg: ScriptConfig, final_rank: dict[str, int]
) -> list[RollEvent]:
    """颁奖播报事件。

    规则（需求 7）：
    - 首 A 必说；
    - 同一奖项内，名次靠前的 award_edge_count 个、靠后的 award_edge_count 个必说；
    - 其余按 award_probability 随机（用固定 seed，可复现）。
    """
    rng = random.Random(cfg.seed ^ 0x5EED)
    events: list[RollEvent] = []
    for award in _resolved_awards(contest, cfg):
        ranked = sorted(award.team_ids, key=lambda tid: final_rank.get(tid, 10**9))
        total = len(ranked)
        for i, tid in enumerate(ranked, start=1):
            if award.kind == "first_to_solve":
                forced = True
            else:
                edge = max(0, cfg.award_edge_count)
                forced = i <= edge or i > total - edge
            if not forced and rng.random() >= cfg.award_probability:
                continue
            events.append(
                RollEvent(
                    kind="award",
                    team_id=tid,
                    award_kind=award.kind,
                    award_name=award.name,
                    award_pos=(i, total),
                )
            )
    return events


def first_solve_map(contest: Contest) -> dict[str, str]:
    return first_to_solve(contest)
