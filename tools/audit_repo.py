"""发布前审计：检查仓库里是否残留真实队伍/选手信息、绝对路径、邮箱、控制字符等。

用法：python tools/audit_repo.py
"""

from __future__ import annotations

import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TEAM_TAGS = ("team", "person")
SKIP_SUFFIX = (".png", ".jpg", ".jpeg", ".wav", ".ogg", ".mp3", ".ico")


def tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True, encoding="utf-8")
    return [Path(f) for f in out.stdout.split("\n") if f.strip()]


def names_from_xml(xml: Path) -> set[str]:
    names: set[str] = set()
    try:
        root = ET.parse(xml).getroot()
    except Exception:
        return names
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag not in TEAM_TAGS:
            continue
        for child in el:
            if child.tag.split("}")[-1] == "name" and child.text:
                text = child.text.strip()
                if len(text) >= 2:
                    names.add(text)
    return names


def main() -> int:
    xmls = [p for p in Path(".").glob("*.xml") if p.name != "examples/sample_contest.xml"]
    real_names: set[str] = set()
    for x in xmls:
        real_names |= names_from_xml(x)

    problems: list[str] = []
    files = tracked_files()
    for f in files:
        if not f.exists() or f.suffix.lower() in SKIP_SUFFIX:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        for i, line in enumerate(text.split("\n"), 1):
            where = f"{f}:{i}"
            if re.search(r"[A-Za-z]:\\\\|[A-Za-z]:\\", line):
                problems.append(f"{where} 绝对路径: {line.strip()[:80]}")
            if re.search(r"[\w.+-]+@(?!users\.noreply\.github\.com)[\w-]+\.[\w.]+", line):
                problems.append(f"{where} 邮箱: {line.strip()[:80]}")
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", line):
                problems.append(f"{where} 控制字符")
            for n in sorted(real_names, key=len, reverse=True):
                pattern = re.escape(n)
                if re.match(r"^[A-Za-z0-9_]+$", n):
                    pattern = r"(?<![A-Za-z0-9])" + pattern + r"(?![A-Za-z0-9])"
                if re.search(pattern, line):
                    problems.append(f"{where} 真实名称「{n}」: {line.strip()[:80]}")
                    break

    if not problems:
        print(f"审计通过：{len(files)} 个文件，未发现真实队名/选手名、绝对路径、邮箱或控制字符。")
        return 0

    print(f"发现 {len(problems)} 处问题：")
    for p in problems:
        print("  " + p)
    return 1


if __name__ == "__main__":
    sys.exit(main())
