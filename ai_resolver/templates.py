"""播报模板注册表。

三处需要注意的约定：

1. **内置模板已外置**到 `config/templates_default.json`（可用 `--export-defaults` 重新导出），
   所以你只需改 JSON，不用碰代码。
2. **两个 weight 含义不同**：
   - 条目级 `"weight": 0.3` —— 这个模板在同组**候选之间**被抽中的概率；
   - 变体级 —— `"variants": [{"text": "...", "weight": 0.3}, "..."]`，控制同一条模板里
     各句说法出现的概率（不写就是 1.0）。
3. **互斥家族**：id 形如 `no_new_sub_x1/_x2` 的条目自动归为同一 family；
   标了 `"exclusive": true` 的家族，整场滚榜只会用到其中一个说法（不会两个都出现）。
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

from .normalize import (
    cn_digit,
    cn_number,
    cn_number_liang,
    cn_ordinal,
    pronounce_team,
    read_letter,
)

# 哪些槽位里的 2 读「两」（名次永远读「二」，否则会变成「第两名」）
LIANG_SLOTS = {"zone", "attempt", "number", "time"}

SUPPORTED_SLOTS = ("team", "rank", "zone", "letter", "attempt", "number", "award", "time")


@dataclass(frozen=True)
class Variant:
    text: str
    weight: float = 1.0


@dataclass(frozen=True)
class Template:
    id: str
    group: str
    variants: tuple[Variant, ...]
    slots: tuple[str, ...] = ()
    weight: float = 1.0
    exclusive: bool = False
    family: str = ""

    def __post_init__(self) -> None:
        if not self.variants:
            raise ValueError(f"template {self.id} 没有变体")
        if not self.family:
            object.__setattr__(self, "family", re.sub(r"_x\d+$", "", self.id))


def _t(tid: str, group: str, *variants: str, slots: tuple[str, ...] = (), weight: float = 1.0) -> Template:
    return Template(
        id=tid,
        group=group,
        variants=tuple(Variant(v) for v in variants),
        slots=slots,
        weight=weight,
    )


DEFAULT_TEMPLATES: tuple[Template, ...] = (
    _t("enter_zone", "enter_zone", "现在我们已经进入了{zone}题区", slots=("zone",)),
    _t("enter_zone_alt", "enter_zone", "接下来进入{zone}题区", slots=("zone",)),
    _t("enter_zone_first", "enter_zone_first", "大家现在都有通过的题目了", slots=("zone",)),
    _t(
        "outcome_rank_top",
        "outcome_rank_top",
        "获得第{rank}名",
        "恭喜他们获得第{rank}名",
        slots=("rank",),
    ),
    _t(
        "outcome_rank_named",
        "outcome_rank",
    "outcome_rank_top",
        "{team}，{rank}名",
        "{team}，获得{rank}名",
        "{team}，位列{rank}名",
        slots=("team", "rank"),
    ),
    _t(
        "outcome_zone_named",
        "outcome_zone",
        "{team}，位于{zone}题区",
        "{team}，{zone}题区",
        slots=("team", "zone"),
    ),
    _t(
        "first_to_solve_suffix",
        "fts_suffix",
    "outcome_rank",
    "outcome_rank_top",
    "outcome_zone",
        "同时也是{fts}的一血",
        "他们也是{fts}的首个通过",
        slots=("fts",),
    ),
    _t(
        "no_new_sub_high",
        "no_new_sub",
        "{team}，{rank}名",
        "{team}，目前{rank}名",
        "{team}，位列{rank}名",
        slots=("team", "rank"),
        weight=0.85,
    ),
    _t(
        "no_new_sub_low",
        "no_new_sub",
        "{team}，{rank}名，位置没有变化",
        slots=("team", "rank"),
        weight=0.15,
    ),
    _t(
        "no_new_sub_status",
        "status_no_sub",
        "{team}没有新的提交了",
        "{team}，这次没有新的提交",
        slots=("team",),
    ),
    _t(
        "no_new_sub_zero",
        "no_new_sub_zero",
        "{team}没有任何新提交",
        "{team}，这次没有新提交",
        slots=("team",),
    ),
    _t(
        "submission_pending",
        "submission",
        "{team}有一个{attempt}发的提交，他们能否通过呢？",
        slots=("team", "attempt"),
    ),
    _t(
        "submission_pending_alt",
        "submission",
        "看一下{team}的{letter}题提交，他们能否通过呢？",
        slots=("team", "letter"),
    ),
    _t(
        "submission_pending_alt2",
        "submission",
        "{team}的{letter}题第{attempt}发提交，他们能否通过呢？",
        slots=("team", "letter", "attempt"),
    ),
    _t(
        "submission_pending_noname",
        "submission_noname",
        "{letter}题还有一个{attempt}发的提交，这一发能否通过呢？",
        slots=("letter", "attempt"),
    ),
    _t(
        "submission_pending_noname_alt",
        "submission_noname",
        "下一发是{letter}题，他们能否通过呢？",
        "{letter}题还有提交，这一发呢？",
        "接着看{letter}题。",
        slots=("letter",),
    ),
    _t("submission_repeat", "submission_repeat", "{letter}题又交了一发，能过吗？", "{letter}题还有一发。", "{letter}题继续，这一发呢？", slots=("letter",)),
    _t("accepted", "accepted", "恭喜他们通过了{letter}题", slots=("letter",)),
    _t("accepted_short", "accepted", "恭喜通过了", slots=("letter",)),
    _t("accepted_alt", "accepted", "恭喜他们，{letter}题通过", slots=("letter",)),
    _t(
        "no_submissions_at_all",
        "no_submissions_at_all",
        "{team}没有任何提交",
        slots=("team",),
    ),
    _t(
        "late_submission",
        "late_submission",
        "{team}在{time}分钟交的{letter}题，能否通过呢？",
        "已经是第{time}分钟，{team}的{letter}题还有提交",
        "{team}，{time}分钟的{letter}题提交",
        slots=("team", "letter", "time"),
    ),
    _t(
        "many_submissions",
        "many_submissions",
        "{team}的{letter}题已经第{attempt}发了，还没过",
        "{team}在{letter}题上交了{attempt}发",
        "{team}的{letter}题，第{attempt}发提交",
        slots=("team", "letter", "attempt"),
    ),
    _t(
        "bulk_intro",
        "bulk_intro",
        "{team}交了很多发提交",
        "{team}在封榜之后交了很多发",
        slots=("team",),
    ),
    _t(
        "bulk_reject",
        "bulk_reject",
        "{letter}题没有通过",
        "{letter}题，没过",
        slots=("letter",),
    ),
    _t("rejected", "rejected", "很遗憾", slots=()),
    _t("rejected_alt", "rejected", "很遗憾，没有通过", slots=()),
    _t("zone_end", "zone_end", "止步于{zone}题区", slots=("zone",)),
    _t("zone_end_alt", "zone_end", "他们止步于{zone}题区", slots=("zone",)),
    _t("zone_here", "zone_here", "位于{zone}题区", slots=("zone",)),
    _t("zone_here_alt", "zone_here", "目前位于{zone}题区", slots=("zone",)),
    _t("award", "award", "恭喜获得{award}", "恭喜他们获得{award}", slots=("award",), weight=1.0),
)

# 需求 2 里「低频 / 高频」的概率分流（不是模板权重，而是二选一）
NO_NEW_SUB_LOW_PROBABILITY = 0.15

DEFAULT_JSON = Path("config/templates_default.json")

# script_gen 一定会用到的分组；人工删掉就补回内置
REQUIRED_GROUPS = (
    "enter_zone",
    "enter_zone_first",
    "fts_suffix",
    "outcome_rank",
    "outcome_rank_top",
    "outcome_zone",
    "status_no_sub",
    "no_new_sub",
    "no_new_sub_zero",
    "submission",
    "submission_noname",
    "accepted",
    "rejected",
    "zone_end",
    "zone_here",
    "no_submissions_at_all",
    "late_submission",
    "many_submissions",
    "bulk_intro",
    "bulk_reject",
    "award",
)
# script_gen 会按 id 直接取用的条目（留空：no_new_sub_low 不再自动补，缺了就走普通名次句）
REQUIRED_IDS: tuple[str, ...] = ()


def _parse_variants(raw) -> tuple[Variant, ...]:
    out: list[Variant] = []
    for item in raw or ():
        if isinstance(item, str):
            if item.strip():
                out.append(Variant(item))
        elif isinstance(item, dict) and item.get("text"):
            out.append(Variant(str(item["text"]), float(item.get("weight", 1.0))))
    return tuple(out)


def _template_to_dict(t: Template) -> dict:
    variants: list = []
    for v in t.variants:
        variants.append(v.text if v.weight == 1.0 else {"text": v.text, "weight": v.weight})
    d = {"group": t.group, "variants": variants}
    if t.weight != 1.0:
        d["weight"] = t.weight
    if t.exclusive:
        d["exclusive"] = True
    if t.slots:
        d["slots"] = list(t.slots)
    return d


def export_defaults(path: str | Path = DEFAULT_JSON, *, force: bool = False) -> Path:
    """把内置模板导出成 JSON（供人工修改）。

    已有文件默认不覆盖（里面可能有人工改动）；加 --force 才重写。
    """
    path = Path(path)
    if path.exists() and not force:
        raise SystemExit(f"{path} 已存在；确认要覆盖内置模板请加 --force")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "_comment": "内置播报模板（与代码默认值等价）。改这里即可调整默认说法；weight 是组内被抽中的权重。",
        **{t.id: _template_to_dict(t) for t in DEFAULT_TEMPLATES},
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


@dataclass
class TemplateRegistry:
    templates: dict[str, Template] = field(default_factory=dict)
    _last_variant: dict[str, int] = field(default_factory=dict)
    _used_family: set[str] = field(default_factory=set)
    team_pronounce: dict[str, str] = field(default_factory=dict)
    # 2 → 两 的槽位集合（可由 config 覆盖）
    liang_slots: set = field(default_factory=lambda: set(LIANG_SLOTS))

    # --- 构造 ---
    @classmethod
    def default(
        cls,
        extra_path: str | Path | None = None,
        team_pronounce: dict[str, str] | None = None,
        default_path: str | Path | None = DEFAULT_JSON,
    ) -> "TemplateRegistry":
        reg = cls(team_pronounce=dict(team_pronounce or {}))
        data = None
        if default_path and Path(default_path).exists():
            data = json.loads(Path(default_path).read_text(encoding="utf-8"))
        if data:
            for tid, spec in data.items():
                if tid.startswith("_") or not isinstance(spec, dict):
                    continue
                reg.add(
                    Template(
                        id=tid,
                        group=spec.get("group") or tid,
                        variants=_parse_variants(spec.get("variants")),
                        slots=tuple(spec.get("slots") or ()),
                        weight=float(spec.get("weight", 1.0)),
                        exclusive=bool(spec.get("exclusive", False)),
                        family=spec.get("family") or "",
                    )
                )
        else:
            for t in DEFAULT_TEMPLATES:
                reg.add(t)
        if extra_path:
            reg.load_extra(extra_path)
        reg._ensure_required()
        return reg

    def _ensure_required(self) -> None:
        """人工编辑的 JSON 可能删掉了某个分组；缺哪组就补回该组的内置模板。"""
        missing_groups = [g for g in REQUIRED_GROUPS if not self.by_group(g)]
        if missing_groups:
            for tpl in DEFAULT_TEMPLATES:
                if tpl.group in missing_groups:
                    self.add(tpl)
            print(f"[templates] 已补回内置模板（缺失分组）: {', '.join(missing_groups)}")
        missing_ids = [tid for tid in REQUIRED_IDS if tid not in self.templates]
        if missing_ids:
            for tpl in DEFAULT_TEMPLATES:
                if tpl.id in missing_ids:
                    self.add(tpl)
            print(f"[templates] 已补回内置模板（缺失条目）: {', '.join(missing_ids)}")

    # --- 扩展 ---
    def add(self, template: Template) -> None:
        self.templates[template.id] = template

    def load_extra(self, path: str | Path) -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for tid, spec in data.items():
            if tid.startswith("_") or not isinstance(spec, dict):
                continue  # 允许 _comment 之类的说明字段
            base = self.templates.get(tid)
            variants = _parse_variants(spec.get("variants"))
            if not variants:
                variants = base.variants if base else ()
            if not variants:
                continue
            self.add(
                Template(
                    id=tid,
                    group=spec.get("group") or (base.group if base else tid),
                    variants=variants,
                    slots=tuple(spec.get("slots") or ()),
                    weight=float(spec.get("weight", base.weight if base else 1.0)),
                    exclusive=bool(spec.get("exclusive", base.exclusive if base else False)),
                    family=spec.get("family") or (base.family if base else ""),
                )
            )

    def by_group(self, group: str) -> list[Template]:
        return [t for t in self.templates.values() if t.group == group]

    # --- 选择 ---
    def _available(
        self, group: str, exclude: tuple[str, ...], forbid_slots: tuple[str, ...] = ()
    ) -> list[Template]:
        out = []
        for t in self.by_group(group):
            if t.id in exclude:
                continue
            if t.exclusive and t.family in self._used_family:
                continue  # 该家族整场只用一句
            if forbid_slots and any(
                f"{{{name}}}" in v.text for v in t.variants for name in forbid_slots
            ):
                continue  # 例如「第一发」这类句式在 attempt==1 时不该出现
            out.append(t)
        return out

    @staticmethod
    def slots_used(template: Template) -> set[str]:
        found: set[str] = set()
        for v in template.variants:
            found.update(re.findall(r"\{(\w+)\}", v.text))
        return found

    def _pick_variant(self, template: Template, rng: random.Random) -> Variant:
        variants = template.variants
        if len(variants) == 1:
            return variants[0]
        last = self._last_variant.get(template.id)
        candidates = [i for i in range(len(variants)) if i != last] or list(range(len(variants)))
        total = sum(max(variants[i].weight, 0.0) for i in candidates) or float(len(candidates))
        pick = rng.random() * total
        acc = 0.0
        for i in candidates:
            acc += max(variants[i].weight, 0.0) or 1.0
            if pick <= acc:
                self._last_variant[template.id] = i
                return variants[i]
        self._last_variant[template.id] = candidates[-1]
        return variants[candidates[-1]]

    def render(self, template_id: str, slots: dict[str, object], rng: random.Random) -> tuple[str, str]:
        """返回 (variant 原文, 渲染后的文本)。

        每个占位符单独处理：
        - 紧跟「第」的数量词读「二」（第二发），否则 2 读「两」（两发、两题区）；
        - 名次永远读「二」。
        """
        template = self.templates.get(template_id)
        if template is None:
            raise KeyError(f"未注册的模板: {template_id}")

        variant = self._pick_variant(template, rng)
        if template.exclusive:
            self._used_family.add(template.family)

        raw: dict[str, object] = dict(slots)
        if isinstance(raw.get("team"), str):
            raw["team"] = pronounce_team(raw["team"], self.team_pronounce)

        def convert(name: str, value: object, ordinal: bool) -> str:
            if name == "rank" and isinstance(value, int):
                return cn_number(value)
            if name in ("zone", "attempt", "number", "time") and isinstance(value, int):
                if ordinal or name not in self.liang_slots:
                    return cn_digit(value) if name in ("attempt", "number") else cn_number(value)
                return cn_number_liang(value)
            return str(value)

        def repl(match: "re.Match[str]") -> str:
            prefix, name = match.group(1), match.group(2)
            if name not in raw:
                raise KeyError(
                    f"模板 {template_id} 用了未提供的槽位 {{{name}}}；当前可用槽位：{sorted(raw)}"
                )
            return prefix + convert(name, raw[name], ordinal=prefix == "第")

        try:
            text = re.sub(r"(第?)\{(\w+)\}", repl, variant.text)
        except KeyError:
            raise
        return variant.text, text

    def pick_group_template(
        self,
        group: str,
        rng: random.Random,
        *,
        exclude: tuple[str, ...] = (),
        forbid_slots: tuple[str, ...] = (),
    ) -> str:
        items = self._available(group, exclude, forbid_slots)
        if not items:
            raise KeyError(f"分组 {group} 下没有可用模板（exclude={exclude}, forbid={forbid_slots}）")
        total = sum(t.weight for t in items)
        pick = rng.random() * total
        acc = 0.0
        for t in items:
            acc += t.weight
            if pick <= acc:
                return t.id
        return items[-1].id
