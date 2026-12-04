"""预合成与缓存（R1：全部提前落盘；R4：产物冻结）。

缓存键 = sha1(音色签名 + 播报文本)，值 = 一组变体 wav：
    cache/<key>/v0.wav, v1.wav, ... + meta.json
同一句话在一次滚榜里出现多次时，按出现序号轮换变体 —— 满足「同一语句多次生成，
每次应当不完全一样」，又是有限集合，彩排后可以冻结、现场可复现。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .model import Contest, Cue, RollEvent, Utterance
from .script_gen import Script
from .tts import TTSBackend, wav_duration_ms

SCHEMA_SCRIPT = "ai-resolver.script/1"
SCHEMA_MANIFEST = "ai-resolver.manifest/1"


@dataclass
class SynthSettings:
    variants: int = 2
    gap_ms: int = 1000
    instruct: Optional[str] = None
    speed: float = 1.0
    force: bool = False
    base_seed: int = 20261129
    limit: int = 0  # >0 时只合成前 N 条不同语句（冒烟测试，产物不完整）
    # 高频短句（通过/未通过 之类）多备几个变体，避免一场里反复同一句
    variant_boost: dict[str, int] = field(default_factory=dict)  # 精确文本 → 变体数
    variant_boost_per: int = 10   # 每出现 N 次，多备 1 个变体
    variant_boost_extra: int = 2  # 最多额外多备几个


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def _event_to_dict(e: Optional[RollEvent]) -> Optional[dict]:
    if e is None:
        return None
    return {
        "kind": e.kind,
        "zone": e.zone,
        "teamId": e.team_id,
        "rank": e.rank,
        "problemId": e.problem_id,
        "attempt": e.attempt,
        "accepted": e.accepted,
        "hasMore": e.has_more,
        "awardKind": e.award_kind,
        "awardName": e.award_name,
        "useLastRevisit": e.use_last_revisit,
        "acceptedLast": e.accepted_last,
    }


def _event_from_dict(d: dict) -> RollEvent:
    return RollEvent(
        kind=d["kind"],
        zone=d.get("zone"),
        team_id=d.get("teamId"),
        rank=d.get("rank"),
        problem_id=d.get("problemId"),
        attempt=d.get("attempt"),
        accepted=d.get("accepted"),
        has_more=bool(d.get("hasMore", False)),
        award_kind=d.get("awardKind"),
        award_name=d.get("awardName"),
        use_last_revisit=bool(d.get("useLastRevisit")),
        accepted_last=bool(d.get("acceptedLast")),
    )


def _utt_to_dict(u: Utterance) -> dict:
    return {
        "id": u.id,
        "template": u.template_id,
        "text": u.text,
        "slots": {k: v for k, v in u.slots.items()},
        "occurrence": u.occurrence,
    }


def script_to_dict(script: Script) -> dict:
    return {
        "schema": SCHEMA_SCRIPT,
        "meta": script.meta,
        "cues": [
            {
                "pauseIndex": c.pause_index,
                "stepIndex": c.step_index,
                "kind": c.kind,
                "postGapMs": c.post_gap_ms,
                "event": _event_to_dict(c.event),
                "pre": [_utt_to_dict(u) for u in c.pre],
                "reveal": [_utt_to_dict(u) for u in c.reveal],
            }
            for c in script.cues
        ],
    }


def script_from_dict(data: dict) -> Script:
    cues: list[Cue] = []
    for c in data.get("cues", []):
        cues.append(
            Cue(
                pause_index=int(c["pauseIndex"]),
                step_index=(
                    int(c["stepIndex"]) if c.get("stepIndex") is not None else None
                ),
                kind=c["kind"],
                post_gap_ms=int(c.get("postGapMs", 1000)),
                event=_event_from_dict(c["event"]) if c.get("event") else None,
                pre=[
                    Utterance(
                        id=u["id"],
                        template_id=u["template"],
                        text=u["text"],
                        slots=u.get("slots", {}),
                        occurrence=int(u.get("occurrence", 0)),
                    )
                    for u in c.get("pre", [])
                ],
                reveal=[
                    Utterance(
                        id=u["id"],
                        template_id=u["template"],
                        text=u["text"],
                        slots=u.get("slots", {}),
                        occurrence=int(u.get("occurrence", 0)),
                    )
                    for u in c.get("reveal", [])
                ],
            )
        )
    return Script(cues=cues, meta=data.get("meta", {}))


# ---------------------------------------------------------------------------
# 合成
# ---------------------------------------------------------------------------


def voice_signature(backend: TTSBackend) -> str:
    parts = [getattr(backend, "name", "unknown")]
    for attr in ("model_id", "device", "speaker", "ref_audio", "ref_text", "language"):
        value = getattr(backend, attr, None)
        if value:
            parts.append(f"{attr}={value}")
    return "|".join(str(p) for p in parts)


def text_key(voice_sig: str, text: str) -> str:
    return hashlib.sha1(f"{voice_sig}##{text}".encode("utf-8")).hexdigest()[:16]


@dataclass
class SynthResult:
    manifest: dict = field(default_factory=dict)
    generated: int = 0
    cached: int = 0
    distinct_texts: int = 0


def _print_flush(message: str) -> None:
    print(message, flush=True)


def synthesize_script(
    script: Script,
    out_dir: str | Path,
    backend: TTSBackend,
    settings: SynthSettings | None = None,
    *,
    log: Callable[[str], None] = _print_flush,
) -> SynthResult:
    settings = settings or SynthSettings()
    if settings.variants < 1:
        raise ValueError("variants 至少为 1")
    out_dir = Path(out_dir)
    cache_dir = out_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    voice_sig = voice_signature(backend)
    result = SynthResult()

    # 0) 统计每个文本出现次数（用于给高频句多备变体）
    occurrences: dict[str, int] = {}
    for cue in script.cues:
        for u in cue.utterances:
            occurrences[u.text] = occurrences.get(u.text, 0) + 1

    def target_variants(text: str) -> int:
        occ = occurrences.get(text, 1)
        boost = max(0, settings.variant_boost_extra)
        by_occ = settings.variants + min(boost, occ // max(1, settings.variant_boost_per))
        explicit = settings.variant_boost.get(text, 0)
        return max(settings.variants, by_occ, explicit)

    # 1) 收集不同文本（保持首次出现顺序，便于打印进度）
    distinct: list[str] = []
    seen: set[str] = set()
    for cue in script.cues:
        for u in cue.utterances:
            if u.text not in seen:
                seen.add(u.text)
                distinct.append(u.text)
    if settings.limit:
        distinct = distinct[: settings.limit]
        log(f"[synth] --limit {settings.limit}：只合成前 {len(distinct)} 条，manifest 不完整")
    result.distinct_texts = len(distinct)
    total_variants = sum(target_variants(x) for x in distinct)
    log(
        f"[synth] 不同语句 {len(distinct)} 条，变体合计 {total_variants} 个"
        f"（基准 {settings.variants}，高频句自动加，后端 {voice_sig}）"
    )

    # 2) 逐条准备变体
    index: dict[str, dict] = {}
    for i, text in enumerate(distinct, start=1):
        key = text_key(voice_sig, text)
        folder = cache_dir / key
        folder.mkdir(parents=True, exist_ok=True)
        meta_path = folder / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {"variants": []}
        variants = [] if settings.force else meta.get("variants", [])
        want = target_variants(text)
        if len(variants) >= want:
            result.cached += len(variants)  # 整条命中缓存
        while len(variants) < want:
            v = len(variants)
            wav_path = folder / f"v{v}.wav"
            seed = settings.base_seed + v
            if settings.force or not wav_path.exists():
                started = time.time()
                duration = backend.synthesize(
                    text,
                    wav_path,
                    seed=seed,
                    instruct=settings.instruct,
                    speed=settings.speed,
                )
                result.generated += 1
                log(
                    f"[synth] ({i}/{len(distinct)}) v{v} {duration}ms "
                    f"{time.time() - started:.2f}s · {text[:28]}"
                )
            else:
                result.cached += 1
                duration = wav_duration_ms(wav_path)
            variants.append(
                {
                    "file": wav_path.name,
                    "durationMs": duration,
                    "seed": seed,
                }
            )
        meta = {"text": text, "voice": voice_sig, "variants": variants}
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        index[text] = meta

    # 3) 按出现序号分配变体，生成 manifest
    cues_out = []
    total_audio_ms = 0
    total_utterances = 0
    skipped = 0
    for cue in script.cues:
        if any(u.text not in index for u in cue.utterances):
            skipped += 1
            continue
        cue_out = {
            "pauseIndex": cue.pause_index,
            "stepIndex": cue.step_index,
            "kind": cue.kind,
            "postGapMs": cue.post_gap_ms,
            "event": _event_to_dict(cue.event),
            "pre": [],
            "reveal": [],
        }
        for bucket, items in (("pre", cue.pre), ("reveal", cue.reveal)):
            for u in items:
                meta = index[u.text]
                variants = meta["variants"]
                variant = u.occurrence % len(variants)
                entry = variants[variant]
                rel = Path("cache") / text_key(voice_sig, u.text) / entry["file"]
                cue_out[bucket].append(
                    {
                        "id": u.id,
                        "template": u.template_id,
                        "text": u.text,
                        "audio": rel.as_posix(),
                        "durationMs": entry["durationMs"],
                        "variant": variant,
                    }
                )
                total_audio_ms += int(entry["durationMs"])
                total_utterances += 1
        cues_out.append(cue_out)

    manifest = {
        "schema": SCHEMA_MANIFEST,
        "partial": bool(settings.limit),
        "skippedCues": skipped,
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "backend": voice_sig,
        "voice": {
            "name": getattr(backend, "name", "unknown"),
            "model": getattr(backend, "model_id", None),
            "speaker": getattr(backend, "speaker", None),
            "refAudio": getattr(backend, "ref_audio", None),
            "language": getattr(backend, "language", None),
            "variantsPerText": settings.variants,
        },
        "meta": script.meta,
        "totals": {
            "cues": len(cues_out),
            "utterances": total_utterances,
            "audioMs": total_audio_ms,
            "gapsMs": sum(int(c["postGapMs"]) for c in cues_out),
        },
        "cues": cues_out,
    }
    result.manifest = manifest
    return result


def write_manifest(manifest: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
