"""队名发音表：扫描可疑队名、生成草稿、检查手改有没有写错。

判为「建议确认」的四类：
    纯数字   `1` / `7`        —— 会被读成「一」「四十二」
    纯拉丁   DemoTeam30 / Alpha —— 会被中文音色读出怪调
    中英混排 `A队` / `队2024`   —— 同上
    符号     `★` / `（）`       —— 可能被吞掉

用法：

    # 1. 看哪些队名需要处理
    python tools/team_pronounce.py --xml contest.xml

    # 2. 生成草稿（已存在则**合并**，不会覆盖你手填的内容）
    python tools/team_pronounce.py --xml contest.xml \
        --write config/team_pronounce.json --with-suggestions

    # 3. 手改完检查：键写错、漏填、没覆盖的可疑队名
    python tools/team_pronounce.py --xml contest.xml --check

字典格式（`config/team_pronounce.json`）：

    {
      "1": "一号队",              // 键 = XML 里 <team><name> 的原文，必须一模一样
      "DemoTeam30": "Demo 三十",
      "Example Player Name": ""  // 空串 = 保持原名，留着当 TODO
    }
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_resolver.normalize import cn_number  # noqa: E402
from ai_resolver.xml_loader import load_contest  # noqa: E402

CJK = re.compile(r"[\u3400-\u9fff]")
LATIN = re.compile(r"[A-Za-z]")
DIGIT = re.compile(r"\d")
SYMBOL = re.compile(r"[^\w\u3400-\u9fff ]")


def classify(name: str) -> str | None:
    """返回类型名；None 表示不需要处理。"""
    stripped = name.strip()
    if not stripped:
        return None
    if re.fullmatch(r"\d+", stripped):
        return "纯数字"
    if re.fullmatch(r"[A-Za-z0-9 ._\-'’]+", stripped):
        return "纯拉丁"
    if CJK.search(stripped) and (LATIN.search(stripped) or DIGIT.search(stripped)):
        return "中英混排"
    if SYMBOL.search(stripped):
        return "符号"
    return None


def suggest(name: str, kind: str) -> str:
    """只对「纯数字」给保守建议，其余留空等人工填。"""
    if kind == "纯数字":
        return f"{cn_number(int(name.strip()))}号队"
    return ""


def _norm(name: str) -> str:
    """把空格/符号/大小写抹平，用来猜「用户想写的是哪个队名」。"""
    return re.sub(r"[^\w\u3400-\u9fff]", "", name).lower()


def load_dict(path: str | None) -> dict[str, str]:
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"{p} 必须是 {{队名: 念法}} 的 JSON 对象")
    return {str(k): str(v) for k, v in data.items()}


def cmd_scan(args, contest, current: dict[str, str]) -> int:
    rows = []
    for team in contest.teams:
        kind = classify(team.name)
        if kind is None:
            continue
        rows.append((team.id, team.name, kind))

    if not rows:
        print(f"[team] {len(contest.teams)} 支队伍，队名都适合直接朗读")
        return 0

    print(f"[team] {len(contest.teams)} 支队伍，{len(rows)} 个队名建议确认：\n")
    width = max(len(r[1]) for r in rows)
    for tid, name, kind in rows:
        mark = "已填" if current.get(name) else "    "
        print(f"  {tid:>4}  {name:<{width}}  {kind}  {mark}")

    if args.write:
        merged = dict(current)
        added = 0
        for _tid, name, kind in rows:
            if name not in merged:  # 已有的（含手填的）一律保留
                merged[name] = suggest(name, kind) if args.with_suggestions else ""
                added += 1
        out = Path(args.write)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(
            f"\n[team] 已写 {out}：共 {len(merged)} 条，新增 {added} 条，"
            f"保留已有 {len(merged) - added} 条（不动你手填的内容）"
        )
        print(f'[team] config/default.json 里：  "teamPronounce": "{Path(args.write).as_posix()}"')
    else:
        print("\n[team] 加 --write <path> 生成/合并草稿；改完用 --check 检查")
    return 0


def cmd_check(args, contest, current: dict[str, str]) -> int:
    names = {t.name for t in contest.teams}
    problems = 0

    unknown_teams = [k for k in current if k not in names]
    if unknown_teams:
        problems += len(unknown_teams)
        print(f"[check] ⚠ {len(unknown_teams)} 个键在 XML 里找不到对应队名（多半是拼写/空格不一致）：")
        for k in unknown_teams:
            print(f"        {k!r}")
        # 给出「最像的」候选，便于直接改（忽略空格/大小写/符号差异）
        for k in unknown_teams:
            nk = _norm(k)
            close = [n for n in names if _norm(n) == nk] or [n for n in names if nk and nk in _norm(n)]
            for c in close[:2]:
                print(f"        → 是不是 {c!r} ?")

    uncovered = [t for t in contest.teams if classify(t.name) and not current.get(t.name)]
    filled = {k: v for k, v in current.items() if v}
    print(f"[check] 字典 {len(current)} 条：已填 {len(filled)}，留空 {len(current) - len(filled)}")
    print(f"[check] 队伍 {len(contest.teams)} 支；仍按原名朗读的可疑队名 {len(uncovered)} 个")

    bad_chars = {k: v for k, v in filled.items() if SYMBOL.search(v) and re.search(r"[（）()《》「」【】,，。！!?？~～]", v)}
    if bad_chars:
        print(f"[check] ⚠ {len(bad_chars)} 条念法里还带标点/符号，TTS 可能吞掉：")
        for k, v in bad_chars.items():
            print(f"        {k!r} → {v!r}")

    if not problems and not uncovered and not bad_chars:
        print("[check] ✓ 没有发现明显问题")
        return 0
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="队名发音表：扫描 / 生成草稿 / 检查")
    ap.add_argument("--xml", required=True, help="滚榜 XML（队名以它为准）")
    ap.add_argument("--dict", dest="dict_path", default="config/team_pronounce.json")
    ap.add_argument("--write", default=None, help="生成/合并草稿到该文件")
    ap.add_argument("--check", action="store_true", help="检查手改结果")
    ap.add_argument("--with-suggestions", action="store_true", help="纯数字队名填入建议读音")
    args = ap.parse_args(argv)

    contest = load_contest(args.xml)
    current = load_dict(args.dict_path if (args.check or args.write) else args.dict_path)

    if args.check:
        return cmd_check(args, contest, current)
    return cmd_scan(args, contest, current)


if __name__ == "__main__":
    sys.exit(main())
