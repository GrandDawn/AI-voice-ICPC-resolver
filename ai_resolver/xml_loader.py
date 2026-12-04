"""读取 ICPC Tools 的 XML 滚榜数据（legacy 格式 + 2.8 兼容格式）。

格式详见 docs/XML格式.md。要点：

- `<info><length>279:00:00</length>`：**H:MM:SS**，不是分钟；
- `<info><scoreboard-freeze-length>83:00:00</scoreboard-freeze-length>`：封榜时长，
  封榜时刻 = length - freeze-length（与 `Contest.getDuration() - getFreezeDuration()` 一致）；
- `<run><time>507</time>`：**相对秒**（legacy）；`<timestamp>1512824907.0</timestamp>`：**绝对 epoch 秒**。
  新版 resolver 必须有 timestamp，否则 `Judgement.getProperties()` NPE —— 用 tools/migrate_legacy_xml.py 补；
- 通过与否以 `<judgement>` 表里 `solved=true` 的缩写为准（默认 AC / OK）。

同一个文件既能被本模块读，也能被 ICPC Resolver 2.8 直接打开（`test_v2.xml` 已验证
`validate() == null`、`Total pauses: 36`）。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .model import Award, Contest, Problem, Submission, Team


class XMLLoadError(ValueError):
    pass


_HMS = re.compile(r"^(-)?(\d+):(\d{2}):(\d{2})(?:\.(\d{1,3}))?$")


def parse_hms_ms(value: str) -> int:
    """`1:23:45` / `279:00:00` / `1:23:45.6` → 毫秒。"""
    m = _HMS.match(value.strip())
    if not m:
        raise XMLLoadError(f"无法解析时长: {value!r}（应为 H:MM:SS）")
    sign, h, mm, ss, frac = m.groups()
    ms = int(h) * 3_600_000 + int(mm) * 60_000 + int(ss) * 1000
    if frac:
        ms += int(frac.ljust(3, "0"))
    return -ms if sign else ms


def _text(el: ET.Element | None, tag: str, default: str | None = None) -> str | None:
    if el is None:
        return default
    value = el.findtext(tag)
    return default if value is None else value.strip()


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "y")


def load_contest(path: str | Path) -> Contest:
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise XMLLoadError(f"{path} 不是合法 XML: {exc}") from exc
    except OSError as exc:
        raise XMLLoadError(f"读不到 {path}: {exc}") from exc

    if root.tag != "contest":
        raise XMLLoadError(f"根节点必须是 <contest>，实际是 <{root.tag}>")
    if root.find("info") is None and root.find("run") is None:
        raise XMLLoadError(
            "看不到 <info>/<run>，这不是 ICPC Tools 的滚榜 XML（自定义简式格式已移除，见 docs/XML格式.md）"
        )
    return _load_icpc(root)


def _load_icpc(root: ET.Element) -> Contest:
    info = root.find("info")
    contest = Contest(name=_text(info, "title") or _text(info, "short-title") or "")

    # --- 时长 / 封榜 / 罚时 / 开始时间 ---
    start_epoch: float | None = None
    raw_start = _text(info, "starttime")
    if raw_start:
        try:
            start_epoch = float(raw_start)
        except ValueError:
            start_epoch = None

    duration = _text(info, "length")
    freeze_len = _text(info, "scoreboard-freeze-length")
    if duration:
        contest.duration_ms = parse_hms_ms(duration)
    freeze_dur = parse_hms_ms(freeze_len) if freeze_len else None
    if contest.duration_ms is not None and freeze_dur is not None:
        contest.freeze_ms = contest.duration_ms - freeze_dur

    penalty = _text(info, "penalty")
    if penalty:
        try:
            contest.penalty_ms = int(round(float(penalty) * 60_000))
        except ValueError:
            pass

    # --- judgement 表：决定什么算通过 ---
    solved: list[str] = []
    for el in root.findall("judgement"):
        acronym = (_text(el, "acronym") or "").upper()
        if acronym and _truthy(_text(el, "solved")):
            solved.append(acronym)
    if solved:
        contest.solved_statuses = tuple(dict.fromkeys(solved))

    # --- 题目 ---
    for el in root.findall("problem"):
        pid = _text(el, "id")
        if not pid:
            raise XMLLoadError("problem 缺少 <id>")
        contest.problems.append(Problem(id=pid, label=_text(el, "letter") or pid.upper()))

    # --- 队伍 ---
    for el in root.findall("team"):
        tid = _text(el, "id")
        if not tid:
            raise XMLLoadError("team 缺少 <id>")
        name = _text(el, "name") or _text(el, "university") or f"Team {tid}"
        contest.teams.append(Team(id=tid, name=name, org=_text(el, "university") or ""))

    known_teams = {t.id for t in contest.teams}
    known_problems = {p.id for p in contest.problems}

    # --- 提交 ---
    for el in root.findall("run"):
        rid = _text(el, "id") or f"s{len(contest.submissions) + 1}"
        tid = _text(el, "team")
        pid = _text(el, "problem")
        if tid not in known_teams:
            raise XMLLoadError(f"run {rid} 引用未知队伍 {tid}")
        if pid not in known_problems:
            raise XMLLoadError(f"run {rid} 引用未知题目 {pid}（legacy 里 <problem> 是题目 id，不是字母）")

        time_ms = _run_time_ms(el, start_epoch, rid)
        judged = _truthy(_text(el, "judged"))
        contest.submissions.append(
            Submission(
                id=rid,
                team_id=tid,  # type: ignore[arg-type]
                problem_id=pid,  # type: ignore[arg-type]
                time_ms=time_ms,
                status=(_text(el, "result") or _text(el, "status") or "").upper(),
                judged=judged,
            )
        )

    # --- 奖项来源 1：显式 <award> ---
    for el in root.findall("award"):
        aid = _text(el, "id") or ""
        citation = _text(el, "citation") or aid
        ids = tuple((x.text or "").strip() for x in el.findall("teamId") if (x.text or "").strip())
        kind = "first_to_solve" if "first" in citation.lower() else "medal"
        if kind == "first_to_solve":
            contest.first_to_solve_declared = True
        contest.awards.append(Award(kind=kind, name=citation, team_ids=ids))

    # --- 奖项来源 2：<finalized> 的名次线 ---
    fin = root.find("finalized")
    if fin is not None:
        def _int(tag: str) -> int:
            raw = _text(fin, tag)
            try:
                return int(float(raw)) if raw else 0
            except ValueError:
                return 0

        last_gold, last_silver, last_bronze = _int("last-gold"), _int("last-silver"), _int("last-bronze")
        counts = {
            "gold": max(0, last_gold),
            "silver": max(0, last_silver - last_gold),
            "bronze": max(0, last_bronze - last_silver),
        }
        if any(counts.values()):
            contest.medal_counts = counts
        if _text(fin, "first-to-solve"):
            contest.first_to_solve_declared = True

    if not contest.teams:
        raise XMLLoadError("contest 至少要有一支队伍")
    if not contest.problems:
        raise XMLLoadError("contest 至少要有一道题")
    return contest


def _run_time_ms(el: ET.Element, start_epoch: float | None, rid: str) -> int:
    """优先用绝对 <timestamp>，退回相对 <time>（秒）/ <contest_time>（H:MM:SS）。"""
    stamp = _text(el, "timestamp")
    if stamp:
        try:
            absolute = float(stamp)
        except ValueError:
            absolute = None
        if absolute is not None and start_epoch is not None:
            return int(round((absolute - start_epoch) * 1000))
        if absolute is not None:
            return int(round(absolute * 1000))

    rel = _text(el, "time")
    if rel:
        try:
            return int(round(float(rel) * 1000))
        except ValueError as exc:
            raise XMLLoadError(f"run {rid} 的 <time> 不是数字: {rel!r}") from exc

    contest_time = _text(el, "contest_time")
    if contest_time:
        return parse_hms_ms(contest_time)

    raise XMLLoadError(f"run {rid} 既没有 <timestamp> 也没有 <time>")


def contest_to_dict(contest: Contest) -> dict:
    return {
        "name": contest.name,
        "durationMs": contest.duration_ms,
        "freezeMs": contest.freeze_ms,
        "penaltyMs": contest.penalty_ms,
        "solvedStatuses": list(contest.solved_statuses),
        "medalCounts": dict(contest.medal_counts),
        "problems": [{"id": p.id, "label": p.label} for p in contest.problems],
        "teams": [{"id": t.id, "name": t.name, "org": t.org} for t in contest.teams],
        "submissions": [
            {
                "id": s.id,
                "team": s.team_id,
                "problem": s.problem_id,
                "timeMs": s.time_ms,
                "status": s.status,
                "judged": s.judged,
                "hidden": contest.hidden(s),
            }
            for s in sorted(contest.submissions, key=lambda s: (s.time_ms, s.id))
        ],
        "awards": [{"kind": a.kind, "name": a.name, "teams": list(a.team_ids)} for a in contest.awards],
    }
