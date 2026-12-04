"""中文播报的文本归一化。

只做三件事（按 R3 的决策）：
1. 数字 → 汉字（`第 2 名` → `第二名`，`13 题区` → `十三题区`）；
2. 题号字母 → 可配置的读法（默认保留大写字母，`A` → `A`）；
3. 队名发音覆盖表（保留接口，默认空；生僻字/英文队名以后再往里加）。

其他归一化（拼音、破音字纠正）按 R3 明确跳过，但接口已预留。
"""

from __future__ import annotations

import re
import unicodedata

_CN_DIGITS = "零一二三四五六七八九"
_CN_UNITS = ("", "十", "百", "千")

# 默认读法：保留拉丁字母（Qwen3-TTS 对单个大写字母的读法稳定）。
# 若现场发现读成英文单词，改成 {"A": "诶", "B": "必", ...} 或 "pinyin" 模式。
DEFAULT_LETTER_TABLE: dict[str, str] = {}


def cn_number(n: int) -> str:
    """整数 → 中文数字（支持 0..9999，够用）。

    >>> cn_number(0), cn_number(7), cn_number(10), cn_number(13), cn_number(20), cn_number(105)
    ('零', '七', '十', '十三', '二十', '一百零五')
    """
    if n < 0:
        return "负" + cn_number(-n)
    if n == 0:
        return "零"
    if n >= 10000:
        return str(n)

    digits = [int(c) for c in str(n)]
    length = len(digits)
    parts: list[str] = []
    zero_pending = False
    for i, d in enumerate(digits):
        unit_index = length - i - 1
        if d == 0:
            zero_pending = bool(parts)
            continue
        if zero_pending:
            parts.append("零")
            zero_pending = False
        parts.append(_CN_DIGITS[d] + _CN_UNITS[unit_index])
    text = "".join(parts).rstrip("零")
    # 10..19 习惯读作「十X」而不是「一十X」
    if text.startswith("一十"):
        text = text[1:]
    return text or "零"


def cn_number_liang(n: int) -> str:
    """数量词里的 2 读「两」（2题区 → 两题区、2分钟 → 两分钟）。"""
    if n == 2:
        return "两"
    return cn_number(n)


def cn_digit(n: int) -> str:
    """单个数字逐位读（用于「第 N 发」这类量词）。"""
    if 0 <= n <= 9:
        return _CN_DIGITS[n]
    return cn_number(n)


def cn_ordinal(n: int) -> str:
    """名次读法：2 → 「第二」。模板里写 `{rank}名` 即得「第二名」。"""
    return "第" + cn_number(n)


def read_letter(label: str, table: dict[str, str] | None = None) -> str:
    """题号字母的读法。默认原样返回，便于以后替换成音译表。"""
    if not label:
        return label
    key = label.strip().upper()
    if table:
        return table.get(key, key)
    return DEFAULT_LETTER_TABLE.get(key, key)


def _normalize_punct(text: str) -> str:
    # 全角→半角符号类，去掉 TTS 容易吞掉或读出来的符号
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("……", "，").replace("…", "，")
    text = text.replace("--", "，").replace("~~", "")
    text = re.sub(r"\s+", "", text)
    return text.strip()


def normalize_text(
    text: str,
    *,
    team_dict: dict[str, str] | None = None,
    letter_table: dict[str, str] | None = None,
) -> str:
    """对「已经渲染好槽位」的播报文本做归一化。

    槽位渲染阶段就应该给出汉字数字；这里兜底处理模板作者手写的阿拉伯数字。
    """
    if not text:
        return ""

    def _num(m: re.Match[str]) -> str:
        return cn_number(int(m.group(0)))

    # 队名替换必须排在数字汉字化之前，否则「T1队」会先变成「T一队」而匹配不上
    if team_dict:
        for raw, spoken in sorted(team_dict.items(), key=lambda kv: -len(kv[0])):
            if raw:
                text = text.replace(raw, spoken)

    # 只替换独立的阿拉伯数字串
    text = re.sub(r"\d+", _num, text)
    text = _normalize_punct(text)
    return text


def pronounce_team(name: str, team_dict: dict[str, str] | None = None) -> str:
    """队名发音（R3：除数字外的问题本次 skip，用覆盖表解决）。

    覆盖表里空字符串表示「还没填」，会退回原名，避免整句变成空播报。
    """
    if team_dict:
        spoken = team_dict.get(name)
        if spoken:
            return spoken
    return name
