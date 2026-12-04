"""ICPC 滚榜 AI 语音 —— Python 侧（P0–P2）。

模块职责：
    xml_loader  读取 XML 滚榜数据
    scoring     ICPC 罚时/排名/首A
    resolver    滚榜顺序编排（RollEvent）
    templates   播报模板注册表（槽位化，可外部扩展）
    script_gen  RollEvent → 播报 cue（含「不重复队名」状态机）
    tts         语音后端（Qwen3-TTS 1.7B / fake）
    synth       预合成、缓存、manifest 产出
    cli         命令行
"""

from __future__ import annotations

__version__ = "0.2.0"

__all__ = [
    "model",
    "xml_loader",
    "scoring",
    "resolver",
    "templates",
    "script_gen",
    "tts",
    "synth",
    "cli",
]
