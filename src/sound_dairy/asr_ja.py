"""日本語専用の速い音声認識（試作）。

Whisper は多言語で精度も高いが、CPU では重い。日本語だけなら、Transducer／CTC 系の日本語専用モデル
（ReazonSpeech、Parakeet 日本語版など）を sherpa-onnx で動かすと大幅に速くなる見込みがある。
sherpa-onnx は Python の拡張モジュール（.pyd）として動き、独自の exe を増やさない。

- 日本語の発話だけを日本語専用モデルに回し、英語と日英の自動判定は Whisper のまま使う（HybridAsr）。
- 日本語専用モデルは初期プロンプト（用語集）を使えないため、用語集は Whisper 側だけに効く。
  置換リストと聞き間違いの除去は、どちらのモデルの結果にも効く（pipeline 側で処理）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .asr import AsrResult
from .settings import SAMPLE_RATE


def find_onnx(folder: Path, stem: str) -> Optional[Path]:
    """encoder.onnx / encoder.int8.onnx / encoder-epoch-99-avg-1.int8.onnx などを探す（int8 を優先）。"""
    cands = sorted(folder.glob(f"{stem}*.onnx"), key=lambda p: (".int8." not in p.name, len(p.name)))
    return cands[0] if cands else None


def describe_model(folder: Path) -> dict:
    """モデルのフォルダーの中身から、sherpa-onnx での読み込み方を決める。"""
    folder = Path(folder)
    name = folder.name.lower()
    enc, dec, join = find_onnx(folder, "encoder"), find_onnx(folder, "decoder"), find_onnx(folder, "joiner")
    conv = find_onnx(folder, "conv_frontend")
    if "qwen3" in name and conv and enc and dec:
        tok = next((d for d in (folder / "tokenizer", folder) if (d / "tokenizer.json").exists()
                    or (d / "vocab.json").exists()), folder)
        return {"kind": "qwen3_asr", "conv_frontend": conv, "encoder": enc, "decoder": dec, "tokenizer": tok}
    tokens = folder / "tokens.txt"
    if not tokens.exists():
        raise FileNotFoundError(f"tokens.txt がありません: {folder}")
    if "cohere" in name and enc and dec and not join:
        return {"kind": "cohere_transcribe", "encoder": enc, "decoder": dec, "tokens": tokens}
    if enc and dec and join:
        nemo = any(k in name for k in ("nemo", "parakeet", "haas", "fastconformer"))
        return {"kind": "transducer", "encoder": enc, "decoder": dec, "joiner": join, "tokens": tokens,
                "model_type": "nemo_transducer" if nemo else ""}
    model = find_onnx(folder, "model")
    if model:
        return {"kind": "nemo_ctc", "model": model, "tokens": tokens}
    raise FileNotFoundError(f"対応する ONNX モデルが見つかりません（encoder/decoder/joiner か model）: {folder}")


class SherpaJaAsr:
    """sherpa-onnx の日本語専用モデル。結果は常に日本語として返す。"""

    def __init__(self, folder: Path, threads: int = 0):
        try:
            import sherpa_onnx
        except ImportError as e:
            raise RuntimeError("日本語専用モデルには sherpa-onnx が必要です（pip install 'sound-dairy[ja]'）") from e
        import os

        d = describe_model(Path(folder))
        # 音声の取得・発話検出の分を 1 つ空けておく（全部使うと取得が遅れて音声が欠けることがある）
        n = threads or max(1, min(4, (os.cpu_count() or 4) - 1))
        self.kind = d["kind"]
        self.hotwords = False
        if d["kind"] == "qwen3_asr":
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
                conv_frontend=str(d["conv_frontend"]), encoder=str(d["encoder"]), decoder=str(d["decoder"]),
                tokenizer=str(d["tokenizer"]), num_threads=n)
            self.hotwords = True
        elif d["kind"] == "cohere_transcribe":
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_cohere_transcribe(
                encoder=str(d["encoder"]), decoder=str(d["decoder"]), tokens=str(d["tokens"]), num_threads=n,
                language="ja", use_punct=True, use_itn=True)
        elif d["kind"] == "transducer":
            kw = dict(encoder=str(d["encoder"]), decoder=str(d["decoder"]), joiner=str(d["joiner"]),
                      tokens=str(d["tokens"]), num_threads=n, sample_rate=SAMPLE_RATE, feature_dim=80,
                      decoding_method="greedy_search")
            if d["model_type"]:
                kw["model_type"] = d["model_type"]
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(**kw)
        else:
            self.recognizer = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
                model=str(d["model"]), tokens=str(d["tokens"]), num_threads=n)
        self.folder = Path(folder)
        self._lock = threading.Lock()

    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False) -> AsrResult:
        # 文脈（直前の発話の末尾）は使えないので、重ねた分は切り落として認識する
        start = int(max(0.0, skip_before) * SAMPLE_RATE)
        samples = np.ascontiguousarray(np.asarray(audio, dtype=np.float32)[start:])
        if len(samples) < SAMPLE_RATE // 10:
            return AsrResult("", "ja")
        with self._lock:
            s = self.recognizer.create_stream()
            s.accept_waveform(SAMPLE_RATE, samples)
            self.recognizer.decode_stream(s)
            text = s.result.text.strip()
        return AsrResult(text=text, language="ja")


class HybridAsr:
    """日本語は日本語専用モデル、英語は Whisper。言語が決まっていなければ Whisper で判定してから回す。

    Whisper は必要になったときに読み込む（翻訳方向が日本語に決まっていれば読み込まない）。"""

    def __init__(self, ja: SherpaJaAsr, whisper_factory: Callable[[], object]):
        self.ja = ja
        self._whisper_factory = whisper_factory
        self._whisper = None
        self._whisper_error: Optional[Exception] = None
        self._lock = threading.Lock()

    @property
    def whisper(self):
        with self._lock:
            if self._whisper is None:
                self._whisper = self._whisper_factory()
            return self._whisper

    def whisper_available(self) -> bool:
        """Whisper を読み込めるか（読み込めなかったことは覚えておき、何度も試さない）。"""
        if self._whisper is not None:
            return True
        if self._whisper_error is not None:
            return False
        try:
            _ = self.whisper
            return True
        except Exception as e:  # noqa: BLE001
            self._whisper_error = e
            return False

    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False) -> AsrResult:
        prob, uncertain = 1.0, False
        if language is None:
            if self.whisper_available():
                language, prob, uncertain = self.whisper.detect(audio)
            else:  # Whisper が未導入なら日英の判定はできないので、日本語として扱う
                language, prob, uncertain = "ja", 0.0, True
        if language == "ja":
            r = self.ja.transcribe(audio, "ja", prompt, skip_before, fast)
            r.language_prob, r.uncertain = prob, uncertain
            return r
        r = self.whisper.transcribe(audio, language, prompt, skip_before, fast)
        r.language_prob, r.uncertain = prob, uncertain
        return r
