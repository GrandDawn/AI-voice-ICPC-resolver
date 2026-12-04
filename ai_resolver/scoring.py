"""ICPC 计分：罚时、排名、首 A、奖项区间。

口径与官方 resolver 一致（已在 P3 用 --dump-steps 比对，见 docs/P3-集成说明.md）：
- 罚时（毫秒）= AC 时刻 + 20 分钟 × AC 之前的非 AC 提交数；
- 排序 = 过题数降序 → 罚时升序 → 最后 AC 时刻升序 → 队名升序；
- 封榜提交（judged=false）在 include_frozen=False 时完全不计；
- 首 A = 每题最早 AC（用全部提交计算，不受封榜影响）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import Contest, Submission, Team

PENALTY_PER_WRONG_MS = 20 * 60 * 1000


@dataclass
class TeamState:
    team_id: str
    solved: int = 0
    penalty_ms: int = 0
    last_ac_ms: int = 0
    solved_problems: set[str] = field(default_factory=set)
    attempts: dict[str, int] = field(default_factory=dict)
    rank: int = 0

    @property
    def key(self) -> tuple[int, int, int, str]:
        return (-self.solved, self.penalty_ms, self.last_ac_ms, self.team_id)


def solve_stats(contest: Contest, *, include_frozen: bool) -> dict[str, TeamState]:
    """计算每队成绩。include_frozen=False 时忽略封榜提交（即封榜瞬间的榜）。"""
    states: dict[str, TeamState] = {t.id: TeamState(team_id=t.id) for t in contest.teams}

    by_team: dict[str, list[Submission]] = {t.id: [] for t in contest.teams}
    for s in contest.submissions:
        if s.team_id not in by_team:
            continue
        if not include_frozen and contest.hidden(s):
            continue
        by_team[s.team_id].append(s)

    for team_id, subs in by_team.items():
        st = states[team_id]
        subs = sorted(subs, key=lambda s: (s.time_ms, s.id))
        wrong: dict[str, int] = {}
        for s in subs:
            pid = s.problem_id
            if pid in st.solved_problems:
                continue  # 已经 AC 之后的提交不计
            if contest.is_solved(s):
                st.solved_problems.add(pid)
                st.solved += 1
                st.penalty_ms += s.time_ms + wrong.get(pid, 0) * contest.penalty_ms
                st.last_ac_ms = max(st.last_ac_ms, s.time_ms)
                st.attempts[pid] = wrong.get(pid, 0)
            else:
                wrong[pid] = wrong.get(pid, 0) + 1
                st.attempts[pid] = wrong[pid]
    return states


def rank_states(contest: Contest, states: dict[str, TeamState]) -> dict[str, TeamState]:
    names = {t.id: t.name for t in contest.teams}
    ordered = sorted(
        states.values(),
        key=lambda s: (-s.solved, s.penalty_ms, s.last_ac_ms, names.get(s.team_id, "")),
    )
    for i, st in enumerate(ordered, start=1):
        st.rank = i
    return states


def standings(contest: Contest, *, include_frozen: bool) -> list[TeamState]:
    states = solve_stats(contest, include_frozen=include_frozen)
    rank_states(contest, states)
    return sorted(states.values(), key=lambda s: s.rank)


def rank_map(contest: Contest, *, include_frozen: bool = True) -> dict[str, int]:
    return {st.team_id: st.rank for st in standings(contest, include_frozen=include_frozen)}


def first_to_solve(contest: Contest) -> dict[str, str]:
    """每题最早 AC 的队（含封榜提交）。"""
    best: dict[str, Submission] = {}
    for s in contest.submissions:
        if not contest.is_solved(s):
            continue
        cur = best.get(s.problem_id)
        if cur is None or (s.time_ms, s.id) < (cur.time_ms, cur.id):
            best[s.problem_id] = s
    return {pid: s.team_id for pid, s in best.items()}


MEDAL_KEYS = ("gold", "silver", "bronze")


def medal_awards(contest: Contest) -> list:
    """按 medal_counts 生成奖牌区间（按最终榜名次切分）。"""
    from .model import Award

    awards: list[Award] = []
    ranked = standings(contest, include_frozen=True)
    idx = 0
    names = {"gold": "金奖", "silver": "银奖", "bronze": "铜奖"}
    for key in MEDAL_KEYS:
        count = int(contest.medal_counts.get(key, 0))
        if count <= 0:
            continue
        chunk = ranked[idx : idx + count]
        idx += count
        if chunk:
            awards.append(Award(kind="medal", name=names[key], team_ids=tuple(s.team_id for s in chunk)))
    return awards


def first_solve_awards(contest: Contest) -> list:
    """每题一个「X题首A」。"""
    from .model import Award

    fts = first_to_solve(contest)
    return [
        Award(kind="first_to_solve", name=f"{contest.problem(pid).label}题首A", team_ids=(fts[pid],))
        for pid in sorted(fts, key=lambda p: contest.problem(p).label)
    ]


def default_awards(contest: Contest) -> list:
    """数据里没声明奖项时的兜底：奖牌区间 + 首A。"""
    return medal_awards(contest) + first_solve_awards(contest)


def team_ranks_by_id(contest: Contest) -> dict[str, int]:
    return {t.id: i for i, t in enumerate(contest.teams, start=1)}


def order_teams(teams: list[Team]) -> list[Team]:
    return sorted(teams, key=lambda t: t.name)
