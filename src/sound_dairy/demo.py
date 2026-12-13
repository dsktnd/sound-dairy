"""デモモード（`sound-dairy serve --demo`）。

モデルを導入していない環境で、画面アプリの開発・結合試験をするための代用品。
音量だけで発話を判定し、文字起こし・翻訳・要約は決まった文を返す。本番の動作の評価には使わない。
"""

from __future__ import annotations

import json
import re

import numpy as np

from .asr import AsrResult
from .settings import SAMPLE_RATE


class EnergyVad:
    def __init__(self, threshold: float = 0.02):
        self.threshold = threshold

    def __call__(self, frame: np.ndarray) -> float:
        return 0.95 if float(np.sqrt(np.mean(frame**2))) > self.threshold else 0.02


class DemoAsr:
    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False):
        sec = max(0.0, len(audio) / SAMPLE_RATE - skip_before)
        lang = language or "ja"
        text = f"（デモ）{sec:.1f}秒の発話です。" if lang == "ja" else f"(demo) A {sec:.1f} second utterance."
        return AsrResult(text, lang, 1.0, False)


class DemoTranslator:
    def translate(self, text, src, tgt):
        return f"[{tgt}] {text}"


class DemoLLM:
    def complete(self, system, user):
        times = re.findall(r"\[(\d\d:\d\d:\d\d)\]", user)
        return json.dumps({"要点": [{"text": f"デモの要約（発言 {len(times)} 件）", "times": times[:1]}],
                           "決定事項": [], "対応事項": [], "未決事項": []}, ensure_ascii=False)


def demo_factories() -> dict:
    return {"asr_factory": DemoAsr, "translator_factory": DemoTranslator,
            "llm_factory": DemoLLM, "vad_factory": EnergyVad}
