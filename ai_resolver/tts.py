"""语音后端抽象。

- `FakeBackend`：离线、零依赖，写静音 wav，时长按字数估算。用于单测和端到端联调。
- `QwenBackend`：Qwen3-TTS 12Hz-1.7B（Base 克隆 / CustomVoice / VoiceDesign），
  支持 `--device cuda|cpu`（R8：保留 CPU 接口，虽然现场只用预合成产物）。

契约：`synthesize(text, out_path, seed=...) -> duration_ms`。
现场播放只读 wav，不碰模型（R1）。
"""

from __future__ import annotations

import hashlib
import struct
import wave
from pathlib import Path
from typing import Optional, Protocol


def wav_duration_ms(path: str | Path) -> int:
    with wave.open(str(path), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate() or 1
        return int(round(frames * 1000 / rate))


def write_silence(path: str | Path, duration_ms: int, sample_rate: int = 24000) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(round(duration_ms * sample_rate / 1000))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<h", 0) * frames)


class TTSBackend(Protocol):
    name: str

    def synthesize(
        self,
        text: str,
        out_path: str | Path,
        *,
        seed: int,
        instruct: Optional[str] = None,
        speed: float = 1.0,
    ) -> int: ...

    def close(self) -> None: ...


class FakeBackend:
    """确定性假后端：同一 (text, seed) 恒定产出同一时长。"""

    name = "fake"

    def __init__(self, sample_rate: int = 24000, ms_per_char: float = 190.0) -> None:
        self.sample_rate = sample_rate
        self.ms_per_char = ms_per_char

    def synthesize(self, text, out_path, *, seed=0, instruct=None, speed=1.0) -> int:
        digest = hashlib.sha1(f"{text}|{seed}".encode("utf-8")).hexdigest()
        jitter = (int(digest[:4], 16) % 240) - 120  # ±120ms，模拟采样时长抖动
        duration = int(max(500, len(text) * self.ms_per_char / max(0.5, speed)) + jitter)
        write_silence(out_path, duration, self.sample_rate)
        return wav_duration_ms(out_path)

    def close(self) -> None:  # pragma: no cover - 无资源
        return None


class QwenBackend:
    """Qwen3-TTS 后端（延迟导入，没装 `qwen-tts` 时才报错）。

    三种音色来源，按优先级：
    1. `ref_audio`（+ `ref_text`）→ 零样本克隆（`generate_voice_clone`）；
    2. `speaker` → 内置音色（`generate_custom_voice`，需 CustomVoice 权重）；
    3. 都没有 → 抛错，提示二选一。
    """

    name = "qwen3-tts"

    def __init__(
        self,
        model_id: str = "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        *,
        device: str = "cuda:0",
        dtype: str = "auto",
        ref_audio: Optional[str] = None,
        ref_text: Optional[str] = None,
        speaker: Optional[str] = None,
        language: str = "Chinese",
        x_vector_only: bool = False,
        sample_rate: int = 24000,
    ) -> None:
        self.model_id = model_id
        self.device = device
        self.dtype = dtype
        self.ref_audio = ref_audio
        self.ref_text = ref_text
        self.speaker = speaker
        self.language = language
        self.x_vector_only = x_vector_only
        self.sample_rate = sample_rate
        self._model = None
        self._prompt = None

    # --- 内部 ---
    def _ensure_model(self):
        if self._model is not None:
            return self._model
        # qwen_tts 会经 librosa 拉起 numba，numba 要在缓存目录建临时文件；
        # TEMP 不可写时会**卡死**（不是报错），所以先兜底一个工作区内的缓存目录。
        import os
        from pathlib import Path as _Path

        if not os.environ.get("NUMBA_CACHE_DIR"):
            cache = _Path.cwd() / "build" / "numba-cache"
            try:
                cache.mkdir(parents=True, exist_ok=True)
                os.environ["NUMBA_CACHE_DIR"] = str(cache)
            except OSError:
                pass

        try:
            import torch
            from qwen_tts import Qwen3TTSModel
        except ImportError as exc:  # pragma: no cover - 依赖缺失路径
            raise RuntimeError(
                "未安装 qwen-tts。请先 `pip install -U qwen-tts`（建议 Python 3.12 独立环境）。"
            ) from exc

        if self.dtype == "auto":
            # CPU 上用 bf16：1.7B 的 fp32 约 7.7GB，容易把 32G 机器打到 swap；
            # GPU 上用 bf16 是官方推荐。
            torch_dtype = torch.bfloat16
        else:
            torch_dtype = getattr(torch, self.dtype)
        self._torch = torch
        self._model = Qwen3TTSModel.from_pretrained(self.model_id, device_map=self.device, dtype=torch_dtype)

        if self.ref_audio:
            self._prompt = self._model.create_voice_clone_prompt(
                ref_audio=self.ref_audio,
                ref_text=self.ref_text,
                x_vector_only_mode=self.x_vector_only,
            )
        return self._model

    def _generate(self, text: str, *, seed: int, instruct: Optional[str], speed: float):
        model = self._ensure_model()  # 首次调用时才会 import torch 并设置 self._torch
        torch = self._torch
        torch.manual_seed(seed)
        kwargs = {"language": self.language}
        if instruct:
            kwargs["instruct"] = instruct

        if self._prompt is not None:
            wavs, sr = model.generate_voice_clone(
                text=text, voice_clone_prompt=self._prompt, **kwargs
            )
        elif self.speaker:
            wavs, sr = model.generate_custom_voice(text=text, speaker=self.speaker, **kwargs)
        else:
            raise RuntimeError("QwenBackend 需要 ref_audio（克隆）或 speaker（内置音色）之一")
        return wavs[0], sr

    def synthesize(self, text, out_path, *, seed=0, instruct=None, speed=1.0) -> int:
        wav, sr = self._generate(text, seed=seed, instruct=instruct, speed=speed)
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            import soundfile as sf

            sf.write(str(out_path), wav, sr)
        except ImportError:  # pragma: no cover - 兜底
            import numpy as np

            pcm = (np.clip(wav, -1.0, 1.0) * 32767).astype("<i2").tobytes()
            with wave.open(str(out_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(int(sr))
                wf.writeframes(pcm)
        return wav_duration_ms(out_path)

    def close(self) -> None:  # pragma: no cover - 显存释放
        self._model = None
        self._prompt = None


def create_backend(spec: dict) -> TTSBackend:
    """按配置造后端。spec 里 `backend` 取 `fake` / `qwen3-tts`。"""
    kind = (spec.get("backend") or "fake").lower()
    if kind == "fake":
        return FakeBackend(sample_rate=int(spec.get("sampleRate", 24000)))
    if kind in ("qwen3-tts", "qwen", "qwen-tts"):
        return QwenBackend(
            model_id=spec.get("model") or "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
            device=spec.get("device") or "cuda:0",
            dtype=spec.get("dtype") or "auto",
            ref_audio=spec.get("refAudio"),
            ref_text=spec.get("refText"),
            speaker=spec.get("speaker"),
            language=spec.get("language") or "Chinese",
            x_vector_only=bool(spec.get("xVectorOnly", False)),
            sample_rate=int(spec.get("sampleRate", 24000)),
        )
    raise ValueError(f"未知 TTS 后端: {kind}")
