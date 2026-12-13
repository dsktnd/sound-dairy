"""試験用の部品。音声認識・翻訳・要約は実モデルの代わりに決定的な偽物を使う。"""

from __future__ import annotations

import json
import re
import wave
from pathlib import Path

import numpy as np
import pytest

from sound_dairy.asr import AsrResult
from sound_dairy.engine import Engine
from sound_dairy.live import ActiveClock
from sound_dairy.settings import SAMPLE_RATE, Settings

JA_AMP = 0.5  # 偽 ASR: この振幅の音は日本語
EN_AMP = 0.3  # この振幅の音は英語


def amp_vad(frame: np.ndarray) -> float:
    """振幅で声の有無を返す偽 VAD。"""
    return 0.95 if np.max(np.abs(frame)) > 0.05 else 0.02


class FakeAsr:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False):
        self.calls.append({"n": len(audio), "language": language, "prompt": prompt,
                           "skip_before": skip_before, "fast": fast})
        body = audio[int(skip_before * SAMPLE_RATE):]
        loud = body[np.abs(body) > 0.05]
        if not len(loud):
            return AsrResult("", language or "ja")
        amp = float(np.max(np.abs(loud)))
        detected = "ja" if abs(amp - JA_AMP) < abs(amp - EN_AMP) else "en"
        lang = language or detected
        sec = len(loud) / SAMPLE_RATE
        text = f"発話{sec:.1f}秒です。" if lang == "ja" else f"Speech of {sec:.1f} seconds."
        return AsrResult(text, lang, 0.99, uncertain=False)


class FakeTranslator:
    def __init__(self):
        self.fail = 0  # 残り失敗回数
        self.calls = 0

    def translate(self, text, src, tgt):
        self.calls += 1
        if self.fail:
            self.fail -= 1
            raise RuntimeError("翻訳プロセス停止")
        return f"<{tgt}>{text}"


class FakeLLM:
    def __init__(self):
        self.fail = False
        self.calls = 0

    def complete(self, system, user):
        self.calls += 1
        if self.fail:
            raise RuntimeError("LLM 停止")
        times = re.findall(r"\[(\d\d:\d\d:\d\d)\]", user)
        return json.dumps({
            "要点": [{"text": "発言があった", "times": times[:1] + ["99:99:99"]}],
            "決定事項": [],
            "対応事項": [{"text": "資料を送付、担当者名は不明", "times": times[-1:]}],
            "未決事項": [],
        }, ensure_ascii=False)


class ManualTime:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def tone(sec: float, amp: float = JA_AMP) -> np.ndarray:
    n = int(sec * SAMPLE_RATE)
    return (amp * np.sin(2 * np.pi * 220 * np.arange(n) / SAMPLE_RATE)).astype(np.float32)


def silence(sec: float) -> np.ndarray:
    return np.zeros(int(sec * SAMPLE_RATE), dtype=np.float32)


def write_wav(path: Path, audio: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return path


@pytest.fixture
def make_engine(tmp_path):
    engines = []

    def make(interval_min=1, root=None, **kw):
        s = Settings(interval_min=interval_min, records_dir=str(tmp_path / "Records"))
        for k, v in kw.pop("settings", {}).items():
            setattr(s, k, v)
        events = []
        asr, tr, llm = FakeAsr(), FakeTranslator(), FakeLLM()
        e = Engine(s, emit=events.append, root=root or tmp_path / "home",
                   asr_factory=lambda: asr, translator_factory=lambda: tr,
                   llm_factory=lambda: llm, vad_factory=lambda: amp_vad, **kw)
        e.events, e.fake_asr, e.fake_tr, e.fake_llm = events, asr, tr, llm
        engines.append(e)
        return e

    yield make
    for e in engines:
        try:
            e.close()
        except Exception:
            pass


def manual_clock():
    mono = ManualTime()
    return ActiveClock(mono=mono), mono
