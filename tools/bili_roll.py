"""B站滚榜视频 → 音频切片 → Whisper 转写（挖播报句式用）。

用法：
    python tools/bili_roll.py info --bvid BV14QFMzSE5S
    python tools/bili_roll.py run  --bvid BV14QFMzSE5S --out build/asr
    python tools/bili_roll.py run  --bvid BV1A6iDYLEB8 --start 6:44:30 --end 8:11:47 --out build/asr
    python tools/bili_roll.py run  --bvid BV1zw411M74g --page 2 --start 1:26:18 --end 2:32:40 --out build/asr
    python tools/bili_roll.py run  --bvid BV14QFMzSE5S --limit 240 --no-prompt   # 测速/对比

产物（<tag> = <bvid>-p<page>-<start>-<end>）：
    <tag>.txt      简体，带 [hh:mm:ss - hh:mm:ss]
    <tag>.raw.txt  原文（未繁转简）
    <tag>.json     text(简) / textRaw(原) / 起止秒
"""

from __future__ import annotations

import argparse
import json
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "vendor" / "pylibs"))  # opencc（手工解包的 wheel）
MODEL_DIR = ROOT / "model" / "whisper-base"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Safari/537.36"
)

# 领域提示词：告诉模型这是 ICPC 滚榜现场，专有术语的识别会明显改善
DOMAIN_PROMPT = (
    "ICPC 程序设计竞赛 滚榜 主持。封榜 冻结 解封 提交 通过 未通过 罚时 过题数 题区 排名 "
    "金牌 银牌 铜牌 奖牌 晋级 区域赛 总决赛 很遗憾 恭喜 止步 打铁"
)

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def api_json(url: str, referer: str = "https://www.bilibili.com") -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": referer})
    with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
        return json.loads(r.read().decode("utf-8"))


def video_info(bvid: str) -> dict:
    data = api_json(f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}")
    if data.get("code") != 0:
        raise SystemExit(f"view 失败: {data.get('code')} {data.get('message')}")
    return data["data"]


def page_cid(info: dict, page: int) -> tuple[str, int]:
    pages = info.get("pages") or []
    if not pages:
        return str(info["cid"]), int(info.get("duration") or 0)
    if page < 1 or page > len(pages):
        raise SystemExit(f"--page {page} 超出范围（共 {len(pages)} P）")
    p = pages[page - 1]
    return str(p["cid"]), int(p.get("duration") or 0)


def pick_audio_url(bvid: str, cid: str) -> str:
    url = (
        f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}"
        "&fnval=16&fnver=0&fourk=0"
    )
    data = api_json(url, referer=f"https://www.bilibili.com/video/{bvid}")
    if data.get("code") != 0:
        raise SystemExit(f"playurl 失败: {data.get('code')} {data.get('message')}")
    tracks = ((data["data"].get("dash") or {}).get("audio") or [])
    if not tracks:
        raise SystemExit("没有 dash 音频流（可能需要登录）")
    tracks.sort(key=lambda t: t.get("bandwidth", 0), reverse=True)
    return tracks[0]["baseUrl"]


def parse_time(value: str | None, default: float | None = None) -> float | None:
    if not value:
        return default
    if ":" in value:
        total = 0.0
        for part in value.split(":"):
            total = total * 60 + float(part)
        return total
    return float(value)


def fmt(t: float) -> str:
    t = int(t or 0)
    return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}"


def download_audio(url: str, dest: Path, bvid: str) -> Path:
    """urllib + 免校验 SSL（本机 curl 走 schannel 会 SEC_E_NO_CREDENTIALS）。"""
    if dest.exists() and dest.stat().st_size > 10_000:
        print(f"[bili] 已有音频，跳过下载: {dest}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Referer": f"https://www.bilibili.com/video/{bvid}",
            "Origin": "https://www.bilibili.com",
            "Accept": "*/*",
        },
    )
    print(f"[bili] 下载音频 → {dest}")
    total = 0
    with urllib.request.urlopen(req, timeout=60, context=_CTX) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            total += len(chunk)
    if total < 10_000:
        raise SystemExit(f"下载失败：只有 {total} 字节")
    print(f"[bili] 下载完成 {total / 1e6:.1f} MB")
    return dest


def cut_wav(src: Path, dest: Path, start: float | None, end: float | None) -> Path:
    if dest.exists() and dest.stat().st_size > 10_000:
        print(f"[bili] 已有切片，跳过: {dest}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", str(src)]
    if end is not None:
        dur = max(1.0, (end - (start or 0)))
        cmd += ["-t", str(dur)]
    cmd += ["-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(dest)]
    print(f"[bili] 切段 → {dest}")
    subprocess.check_call(cmd)
    return dest


def transcribe(
    wav: Path,
    out_dir: Path,
    *,
    chunk_sec: float = 15.0,
    limit_sec: float | None = None,
    prompt: str | None = DOMAIN_PROMPT,
    tag: str = "asr",
) -> dict:
    import soundfile as sf
    import torch
    from transformers import WhisperForConditionalGeneration, WhisperProcessor, pipeline

    print(f"[asr] 加载模型 {MODEL_DIR}")
    t0 = time.time()
    processor = WhisperProcessor.from_pretrained(str(MODEL_DIR))
    model = WhisperForConditionalGeneration.from_pretrained(str(MODEL_DIR))
    model.eval()
    print(f"[asr] 模型就绪 {time.time() - t0:.1f}s")

    audio, sr = sf.read(str(wav), dtype="float32")
    if sr != 16000:
        raise SystemExit(f"采样率 {sr}，应为 16000")
    total = len(audio) / sr
    if limit_sec:
        total = min(total, limit_sec)
        audio = audio[: int(total * sr)]

    pipe = pipeline(
        "automatic-speech-recognition",
        model=model,
        tokenizer=processor.tokenizer,
        feature_extractor=processor.feature_extractor,
        chunk_length_s=chunk_sec,
        return_timestamps=True,
        ignore_warning=True,
    )

    gen_kwargs: dict = {"language": "chinese", "task": "transcribe"}
    if prompt:
        try:
            gen_kwargs["prompt_ids"] = processor.get_prompt_ids(prompt, return_tensors="pt")
            print(f"[asr] 领域提示词: {prompt[:40]}…")
        except Exception as exc:  # pragma: no cover
            print(f"[asr] 提示词不可用（{exc}），按无提示转写")

    print(f"[asr] 开始转写 {total / 60:.1f} 分钟音频")
    t1 = time.time()
    result = pipe({"array": audio, "sampling_rate": sr}, generate_kwargs=gen_kwargs)
    took = time.time() - t1
    print(f"[asr] 完成，用时 {took / 60:.1f} 分钟（{total / max(took, 1e-6):.2f}x 实时）")

    try:
        import opencc

        cc = opencc.OpenCC("t2s")
        simplify = cc.convert
    except Exception as exc:  # pragma: no cover
        print(f"[asr] opencc 不可用（{exc}），保持原文")
        simplify = lambda s: s  # noqa: E731

    chunks = []
    for c in result.get("chunks", []):
        raw = (c.get("text") or "").strip()
        if not raw:
            continue
        chunks.append(
            {
                "start": round(float(c["timestamp"][0] or 0), 2),
                "end": round(float(c["timestamp"][1] or 0), 2),
                "text": simplify(raw),
                "textRaw": raw,
            }
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"[{fmt(c['start'])} - {fmt(c['end'])}] {c['text']}" for c in chunks]
    raw_lines = [f"[{fmt(c['start'])} - {fmt(c['end'])}] {c['textRaw']}" for c in chunks]
    (out_dir / f"{tag}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / f"{tag}.raw.txt").write_text("\n".join(raw_lines) + "\n", encoding="utf-8")
    data = {
        "chunks": chunks,
        "full": simplify(result.get("text", "").strip()),
        "durationSec": round(total, 1),
        "elapsedSec": round(took, 1),
        "prompt": prompt or "",
        "tag": tag,
    }
    (out_dir / f"{tag}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[asr] 写出 {out_dir / (tag + '.txt')}（{len(chunks)} 段）")
    for line in lines[:6]:
        print("   ", line)
    return data


def cmd_info(args) -> int:
    info = video_info(args.bvid)
    cid, dur = page_cid(info, args.page)
    print(f"标题: {info['title']}")
    print(f"时长: {fmt(dur)}  分P: {len(info.get('pages') or [])}  cid: {cid}")
    for i, p in enumerate(info.get("pages") or [], 1):
        print(f"  P{i}: {p.get('part')}  {fmt(p.get('duration') or 0)}")
    return 0


def cmd_run(args) -> int:
    info = video_info(args.bvid)
    cid, dur = page_cid(info, args.page)
    start = parse_time(args.start, 0.0) or 0.0
    end = parse_time(args.end, float(dur)) or float(dur)
    print(f"[bili] {args.bvid} P{args.page} 「{info['title']}」 {fmt(start)} → {fmt(end)}")

    out_dir = Path(args.out or "build/asr")
    tag = f"{args.bvid}-p{args.page}-{int(start)}-{int(end)}"
    raw = out_dir / f"{tag}.m4s"
    wav = out_dir / f"{tag}.wav"

    download_audio(pick_audio_url(args.bvid, cid), raw, args.bvid)
    cut_wav(raw, wav, start, end)

    # 实测：transformers 的 chunk 式 pipeline + prompt_ids 会让模型陷入复读退化，
    # 因此默认**不使用**提示词；--prompt 仅作实验用。
    prompt = args.prompt if args.prompt else None
    transcribe(wav, out_dir, chunk_sec=args.chunk, limit_sec=args.limit, prompt=prompt, tag=tag)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="B站滚榜视频转写")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("info")
    sp.add_argument("--bvid", required=True)
    sp.add_argument("--page", type=int, default=1)
    sp.set_defaults(func=cmd_info)

    sp = sub.add_parser("run")
    sp.add_argument("--bvid", required=True)
    sp.add_argument("--page", type=int, default=1)
    sp.add_argument("--start", default=None)
    sp.add_argument("--end", default=None)
    sp.add_argument("--out", default="build/asr")
    sp.add_argument("--chunk", type=float, default=15.0)
    sp.add_argument("--limit", type=float, default=None)
    sp.add_argument("--prompt", default=None, help="自定义领域提示词")
    sp.add_argument("--no-prompt", action="store_true", help="（默认已是关闭，保留兼容）")
    sp.set_defaults(func=cmd_run)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
