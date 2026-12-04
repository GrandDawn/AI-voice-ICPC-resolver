"""数据模型：比赛、题目、队伍、提交、滚榜事件、播报单元。

设计原则：这里只描述「事实」，不含任何播报措辞。
措辞在 templates.py，编排在 script_gen.py，音频在 synth.py。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

ACCEPTED = "AC"


@dataclass(frozen=True)
class Problem:
    id: str
    label: str = ""

    def __post_init__(self) -> None:
        if not self.label:
            object.__setattr__(self, "label", self.id.upper())


@dataclass(frozen=True)
class Team:
    id: str
    name: str
    org: str = ""


@dataclass(frozen=True)
class Submission:
    id: str
    team_id: str
    problem_id: str
    time_ms: int
    status: str = ACCEPTED
    judged: bool = True

    @property
    def accepted(self) -> bool:
        """宽松判断（默认 AC / OK）；严格判断请用 `Contest.is_solved()`。"""
        return self.status.upper() in ("AC", "OK")

    @property
    def frozen(self) -> bool:
        """未判题的提交；封榜导致的隐藏请用 `Contest.hidden()`。"""
        return not self.judged


@dataclass(frozen=True)
class Award:
    kind: str  # "first_to_solve" | "medal" | "rank" | "group"
    name: str  # 播报用奖项名，如「金奖」「首A」「一等奖」
    team_ids: tuple[str, ...] = ()


@dataclass
class Contest:
    name: str = ""
    problems: list[Problem] = field(default_factory=list)
    teams: list[Team] = field(default_factory=list)
    submissions: list[Submission] = field(default_factory=list)
    freeze_ms: Optional[int] = None
    duration_ms: Optional[int] = None
    penalty_ms: int = 20 * 60 * 1000
    solved_statuses: tuple[str, ...] = ("AC", "OK")
    awards: list[Award] = field(default_factory=list)
    medal_counts: dict[str, int] = field(default_factory=dict)  # {"gold":4,...}
    first_to_solve_declared: bool = False  # 数据里是否声明了「首A」奖项

    # --- 索引 ---
    def team(self, team_id: str) -> Team:
        for t in self.teams:
            if t.id == team_id:
                return t
        raise KeyError(f"unknown team id: {team_id}")

    def problem(self, problem_id: str) -> Problem:
        for p in self.problems:
            if p.id == problem_id:
                return p
        raise KeyError(f"unknown problem id: {problem_id}")

    def team_map(self) -> dict[str, Team]:
        return {t.id: t for t in self.teams}

    def problem_map(self) -> dict[str, Problem]:
        return {p.id: p for p in self.problems}

    def submissions_of(self, team_id: str) -> list[Submission]:
        return [s for s in self.submissions if s.team_id == team_id]

    # --- 判定 ---
    def is_solved(self, s: Submission) -> bool:
        """通过与否：以 <judgement> 表里 solved=true 的缩写为准（默认 AC / OK）。"""
        return s.status.upper() in {x.upper() for x in self.solved_statuses}

    def hidden(self, s: Submission) -> bool:
        """这条提交在封榜期间对观众不可见（= 滚榜时要逐条揭晓的「pending」）。

        - `judged=false`：未判题（resolver 需要 --test 才接受，我们也当隐藏处理）；
        - 否则：提交时刻 >= 封榜时刻即隐藏。封榜时刻 = duration - freezeDuration，
          与 ICPC Tools 的 `Contest.getDuration() - getFreezeDuration()` 完全一致。
        """
        if not s.judged:
            return True
        if self.freeze_ms is None:
            return False
        return s.time_ms >= self.freeze_ms



# ---------------------------------------------------------------------------
# 滚榜事件（resolver.py 产出，不含文本）
# ---------------------------------------------------------------------------


@dataclass
class RollEvent:
    """滚榜的一个语义动作，对应一个 pause。

    kind:
      enter_zone      进入 N 题区            (zone)
      no_new_sub      该队没有新提交          (team_id, rank)
      submission      一个待揭晓的提交        (team_id, problem_id, attempt, accepted, has_more)
      zone_end        止步于 N 题区           (zone, team_id, had_rejected)
      award           奖项                    (team_id, award_kind, award_name, award_pos)
    """

    kind: str
    zone: Optional[int] = None
    team_id: Optional[str] = None
    rank: Optional[int] = None
    problem_id: Optional[str] = None
    attempt: Optional[int] = None
    accepted: Optional[bool] = None
    has_more: bool = False
    had_rejected: bool = False
    award_kind: Optional[str] = None
    award_name: Optional[str] = None
    award_pos: Optional[tuple[int, int]] = None
    # 「提交时间」与「该队总提交数」：late_submission / many_submissions / 无提交 模板要用
    time_minutes: Optional[int] = None
    total_submissions: Optional[int] = None
    # 该队走「交了很多发、一题一题看」的特殊路线（≥4 道题封榜后提交且全未通过）
    bulk: bool = False
    # 结局要挂在该队「最后一次被选中」的那一步（通过收尾的队伍，行会往上翻并被再次选中）
    use_last_revisit: bool = False
    accepted_last: bool = False
    # 来自 Java steps.tsv 的真实锚点（P3 的 dump-as-source 模式才会填）
    step_index: Optional[int] = None
    pause_index: Optional[int] = None


# ---------------------------------------------------------------------------
# 播报单元（script_gen.py 产出）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Utterance:
    id: str
    template_id: str
    text: str
    slots: dict[str, Any] = field(default_factory=dict)
    occurrence: int = 0
    audio_path: Optional[str] = None
    duration_ms: Optional[int] = None


@dataclass
class Cue:
    """一个 pause 对应的播报。

    pre    —— 停顿期间（等主持人按空格）播报，播完才揭晓；
    reveal —— 揭晓瞬间播报（通过/未通过/奖项）；
    post_gap_ms —— 本 cue 结束后、进入下一个 pause 前的静默（默认 1000ms）。
    """

    pause_index: int
    kind: str
    step_index: Optional[int] = None
    pre: list[Utterance] = field(default_factory=list)
    reveal: list[Utterance] = field(default_factory=list)
    post_gap_ms: int = 1000
    event: Optional[RollEvent] = None

    @property
    def utterances(self) -> list[Utterance]:
        return [*self.pre, *self.reveal]
