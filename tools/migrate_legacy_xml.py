"""把 legacy 版 ICPC Tools XML 滚榜文件迁移成「新版 resolver（2.6+ / 2.8）能跑」的格式。

## 为什么需要迁移（诊断依据，详见 docs/XML格式.md）

XML 解析器 `XMLFeedParser` 从 2.4.727 到 2.8.1474 **一行都没变**，所以不是「格式不再支持」，
而是**下游模型对时间与必填字段变严了**：

1. `<run>` 只有相对时间 `<time>`（秒）时，`Submission`/`Judgement` 拿不到绝对时间。
   2.4 能容忍；2.8 在 `Judgement.getProperties()` 里对 `Long startTime` 拆箱 →
   `NullPointerException`，日志里还会刷 `Invalid time: 507000 / null`。
   → 解决：给每个 `<run>` 补 `<timestamp>` = `starttime + time`。
2. `<finalized>` 依赖 `getStartTime()` / `getDuration()` 才把 state 标成 final；
   新 resolver 在 `Resolver.loadFromSource()` 里硬校验 `state.isFinal()`，否则 `exit(1)`。
   → 补 timestamp 后 state 正常 final。
3. `Contest.validate()` 新增了必填项（只 WARNING，不影响运行，但会刷屏）：
   `<judgement>` 缺 `<name>`、`<problem>` 缺 `<test_data_count>`、`<run>` 缺 `<language>`。

本脚本做上述三件事，保留原有缩进与其余内容（不做 XML 重新序列化）。

用法：
    python tools/migrate_legacy_xml.py test.xml test_v2.xml
    python tools/migrate_legacy_xml.py test.xml out.xml --start 1512824400.0 --no-extras
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

RUN_RE = re.compile(r"(?P<indent>[ \t]*)<run>(?P<body>.*?)</run>", re.S)
PROBLEM_RE = re.compile(r"(?P<indent>[ \t]*)<problem>(?P<body>.*?)</problem>", re.S)
JUDGEMENT_RE = re.compile(r"(?P<indent>[ \t]*)<judgement>(?P<body>.*?)</judgement>", re.S)

JUDGEMENT_NAMES = {
    "OK": "Accepted",
    "AC": "Accepted",
    "WA": "Wrong Answer",
    "TL": "Time Limit Exceeded",
    "TLE": "Time Limit Exceeded",
    "RT": "Runtime Error",
    "RTE": "Runtime Error",
    "RJ": "Rejected",
    "CE": "Compilation Error",
    "PE": "Presentation Error",
}


def _tag(body: str, name: str) -> str | None:
    m = re.search(rf"<{name}>(.*?)</{name}>", body, re.S)
    return m.group(1).strip() if m else None


def _insert_after(body: str, anchor_tag: str, new_line: str) -> str | None:
    """在 `<anchor>…</anchor>` 那一行后面插入一行（保持缩进）。"""
    m = re.search(rf"[ \t]*<{anchor_tag}>.*?</{anchor_tag}>[ \t]*\r?\n", body, re.S)
    if not m:
        return None
    return body[: m.end()] + new_line + body[m.end() :]


def migrate(text: str, start: float | None = None, extras: bool = True) -> tuple[str, dict]:
    info = re.search(r"<info>(.*?)</info>", text, re.S)
    if not info:
        raise SystemExit("找不到 <info>，不像是 ICPC Tools 的 legacy XML")

    if start is None:
        raw = _tag(info.group(1), "starttime")
        if raw is None:
            raise SystemExit("<info> 里没有 <starttime>，请用 --start 指定")
        start = float(raw)

    lang_block = re.search(r"<language>(.*?)</language>", text, re.S)
    lang = (_tag(lang_block.group(1), "name") if lang_block else None) or "c++"

    stats: dict[str, object] = {
        "runs": 0,
        "tsAdded": 0,
        "tsAlready": 0,
        "tsSkipped": 0,
        "judgementNames": 0,
        "testDataCounts": 0,
        "runLanguages": 0,
        "start": start,
    }
    max_ts = start

    # --- 1. <run>：补 <timestamp>，并按需补 <language> ---
    def _run(m: re.Match[str]) -> str:
        indent, body = m.group("indent"), m.group("body")
        stats["runs"] = int(stats["runs"]) + 1  # type: ignore[arg-type]

        if re.search(r"<timestamp>", body):
            stats["tsAlready"] = int(stats["tsAlready"]) + 1  # type: ignore[arg-type]
        else:
            raw_time = _tag(body, "time")
            if raw_time is None:
                stats["tsSkipped"] = int(stats["tsSkipped"]) + 1  # type: ignore[arg-type]
            else:
                nonlocal max_ts
                ts = start + float(raw_time)
                max_ts = max(max_ts, ts)
                line = f"{indent}    <timestamp>{ts:.1f}</timestamp>\n"
                body2 = _insert_after(body, "time", line)
                if body2 is None:  # 退化：单行 run
                    body2 = body.replace(
                        f"<time>{raw_time}</time>", f"<time>{raw_time}</time>\n{line}"
                    )
                body = body2
                stats["tsAdded"] = int(stats["tsAdded"]) + 1  # type: ignore[arg-type]

        if extras and not re.search(r"<language>", body):
            line = f"{indent}    <language>{lang}</language>\n"
            body3 = _insert_after(body, "team", line)
            if body3 is not None:
                body = body3
                stats["runLanguages"] = int(stats["runLanguages"]) + 1  # type: ignore[arg-type]

        return f"{indent}<run>{body}</run>"

    text = RUN_RE.sub(_run, text)

    if extras:
        # --- 2. <judgement>：补 <name> ---
        def _judgement(m: re.Match[str]) -> str:
            indent, body = m.group("indent"), m.group("body")
            if re.search(r"<name>", body):
                return m.group(0)
            acronym = (_tag(body, "acronym") or "").upper()
            name = JUDGEMENT_NAMES.get(acronym, acronym or "Judgement")
            line = f"{indent}    <name>{name}</name>\n"
            body2 = _insert_after(body, "acronym", line)
            if body2 is None:
                return m.group(0)
            stats["judgementNames"] = int(stats["judgementNames"]) + 1  # type: ignore[arg-type]
            return f"{indent}<judgement>{body2}</judgement>"

        text = JUDGEMENT_RE.sub(_judgement, text)

        # --- 3. <problem>：补 <test_data_count> ---
        def _problem(m: re.Match[str]) -> str:
            indent, body = m.group("indent"), m.group("body")
            if re.search(r"<test_data_count>", body):
                return m.group(0)
            line = f"{indent}    <test_data_count>10</test_data_count>\n"
            body2 = _insert_after(body, "name", line) or _insert_after(body, "letter", line)
            if body2 is None:
                return m.group(0)
            stats["testDataCounts"] = int(stats["testDataCounts"]) + 1  # type: ignore[arg-type]
            return f"{indent}<problem>{body2}</problem>"

        text = PROBLEM_RE.sub(_problem, text)

    stats["maxTimestamp"] = max_ts
    return text, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="legacy ICPC XML → 新版 resolver 可用 XML")
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--start", type=float, default=None, help="覆盖 <info><starttime>")
    ap.add_argument("--no-extras", action="store_true", help="只补 timestamp，不补 name/test_data_count/language")
    args = ap.parse_args(argv)

    src, dst = Path(args.src), Path(args.dst)
    out, stats = migrate(src.read_text(encoding="utf-8"), args.start, extras=not args.no_extras)
    dst.write_text(out, encoding="utf-8")

    print(f"[migrate] {src} → {dst}")
    print(
        f"[migrate] run {stats['runs']}：补 timestamp {stats['tsAdded']}，"
        f"已有 {stats['tsAlready']}，无 time 跳过 {stats['tsSkipped']}，补 language {stats['runLanguages']}"
    )
    print(f"[migrate] 补 judgement name {stats['judgementNames']}，补 problem test_data_count {stats['testDataCounts']}")
    print(f"[migrate] start={stats['start']:.1f} 最后一条 timestamp={stats['maxTimestamp']:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
