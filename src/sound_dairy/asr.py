"""文字起こし（faster-whisper）。DEV-01: 多言語 small・CPU INT8 から試す。

VAD で切り出した発話だけを受け取るため、ここでは無音判定をしない（T02: 無音中の呼び出し 0 回）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Optional, Protocol

import numpy as np

from .settings import SAMPLE_RATE

LANGS = ("ja", "en")


@dataclass
class AsrResult:
    text: str
    language: str
    language_prob: float = 1.0
    uncertain: bool = False  # 日英自動で判定が難しかった（「言語要確認」）


class Transcriber(Protocol):
    def transcribe(
        self,
        audio: np.ndarray,
        language: Optional[str] = None,
        prompt: Optional[str] = None,
        skip_before: float = 0.0,
        fast: bool = False,
    ) -> AsrResult: ...


def join_words(words, lang: str) -> str:
    text = "".join(words).strip()
    return text


class WhisperAsr:
    UNCERTAIN_PROB = 0.75  # 日英の確率の比がこれ未満なら「言語要確認」
    SHORT_SEC = 1.0  # 短い相づちは判定が難しい

    def __init__(
        self,
        model: str,
        compute_type: str = "int8",
        cpu_threads: int = 0,
        device: str = "cpu",
        local_only: bool = True,
    ):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(
            model,
            device=device,
            compute_type=compute_type,
            cpu_threads=cpu_threads,
            local_files_only=local_only,
        )
        self._lock = threading.Lock()  # 1 つのモデルを複数スレッドから同時に使わない

    def detect(self, audio: np.ndarray):
        """日本語か英語かを判定する。(言語, 確率, 要確認) を返す。"""
        _, _, probs = self.model.detect_language(audio)
        d = dict(probs)
        ja, en = d.get("ja", 0.0), d.get("en", 0.0)
        if ja + en <= 0:
            return "ja", 0.0, True
        lang = "ja" if ja >= en else "en"
        p = max(ja, en) / (ja + en)
        uncertain = p < self.UNCERTAIN_PROB or len(audio) / SAMPLE_RATE < self.SHORT_SEC
        return lang, p, uncertain

    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False) -> AsrResult:
        with self._lock:
            prob, uncertain = 1.0, False
            if language is None:
                language, prob, uncertain = self.detect(audio)
            segments, _ = self.model.transcribe(
                audio,
                language=language,
                beam_size=1 if fast else 5,
                vad_filter=False,
                condition_on_previous_text=False,
                initial_prompt=prompt,
                word_timestamps=skip_before > 0,
            )
            if skip_before > 0:
                # 文脈として前の発話の末尾を付けた分は、時刻で重複を除く（RT-03）
                words = [
                    w.word
                    for s in segments
                    for w in (s.words or [])
                    if (w.start + w.end) / 2 >= skip_before
                ]
            else:
                words = [s.text for s in segments]
            text = join_words(words, language)
        return AsrResult(text=text, language=language, language_prob=prob, uncertain=uncertain)
