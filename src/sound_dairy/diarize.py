"""話者分離（ファイルの文字起こし用）。音声全体から「いつ・誰が」話したかを求め、発話に話者を付ける。

sherpa-onnx の話者分離を使う（すべて PC 内で処理）。
- 区切り: pyannote segmentation 3.0（MIT）。話者が切り替わる位置を見つける
- 声の特徴: 3D-Speaker CAM++（Apache-2.0）。区切った部分の声を数値にして、近いものをまとめる
話者は登場順に 1, 2, 3… と番号を付ける。人数は自動で推定するか、指定できる。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

DIAR_FOLDER = "speaker-diarization"  # models_dir 内の保存名
SEGMENTATION_FILE = "segmentation.onnx"
EMBEDDING_FILE = "embedding.onnx"
DEFAULT_THRESHOLD = 0.5  # 大きいほど話者をまとめる（少なく数える）


@dataclass
class SpeakerTurn:
    start: float
    end: float
    speaker: int  # 1 から（登場順）


def model_files(folder: Path) -> Dict[str, Path]:
    folder = Path(folder)
    return {"segmentation": folder / SEGMENTATION_FILE, "embedding": folder / EMBEDDING_FILE}


def is_installed(folder: Path) -> bool:
    return all(p.is_file() for p in model_files(folder).values())


def renumber(raw: Sequence[tuple]) -> List[SpeakerTurn]:
    """(開始, 終了, 話者番号) を開始順に並べ、話者番号を登場順の 1, 2, 3… に付け直す。"""
    order: Dict[int, int] = {}
    out = []
    for start, end, spk in sorted(raw, key=lambda r: (r[0], r[1])):
        if spk not in order:
            order[spk] = len(order) + 1
        out.append(SpeakerTurn(float(start), float(end), order[spk]))
    return out


def assign(turns: Sequence[SpeakerTurn], t0: float, t1: float, near: float = 1.0) -> Optional[int]:
    """発話 [t0, t1] にいちばん長く重なる話者。重なりがなければ near 秒以内のいちばん近い話者。"""
    overlap: Dict[int, float] = {}
    for t in turns:
        o = min(t1, t.end) - max(t0, t.start)
        if o > 0:
            overlap[t.speaker] = overlap.get(t.speaker, 0.0) + o
    if overlap:
        return max(overlap.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    best, dist = None, near
    for t in turns:
        d = max(t.start - t1, t0 - t.end, 0.0)
        if d <= dist:
            best, dist = t.speaker, d
    return best


def speaker_changes(turns: Sequence[SpeakerTurn], max_gap: float = 1.0) -> List[float]:
    """直前と別の話者が、間を置かずに（max_gap 秒以内に）話し始める時刻。"""
    out: List[float] = []
    prev: Optional[SpeakerTurn] = None
    for t in sorted(turns, key=lambda x: x.start):
        if prev is not None and t.speaker != prev.speaker and t.start - prev.end <= max_gap:
            out.append(max(t.start, prev.start))
        if prev is None or t.end > prev.end or t.speaker != prev.speaker:
            prev = t
    return out


class SpeakerDiarizer:
    def __init__(self, folder: Path, threads: int = 0):
        try:
            import sherpa_onnx
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("話者分離には sherpa-onnx が必要です") from e
        files = model_files(folder)
        missing = [str(p) for p in files.values() if not p.is_file()]
        if missing:
            raise FileNotFoundError("話者分離のモデルがありません: " + ", ".join(missing))
        self._so = sherpa_onnx
        self.files = files
        self.threads = threads or max(1, min(4, (os.cpu_count() or 4) - 1))

    def _make(self, num_speakers: int, threshold: float):
        so = self._so
        cfg = so.OfflineSpeakerDiarizationConfig(
            segmentation=so.OfflineSpeakerSegmentationModelConfig(
                pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(self.files["segmentation"])),
                num_threads=self.threads),
            embedding=so.SpeakerEmbeddingExtractorConfig(model=str(self.files["embedding"]), num_threads=self.threads),
            clustering=so.FastClusteringConfig(num_clusters=num_speakers if num_speakers > 0 else -1,
                                               threshold=threshold),
            min_duration_on=0.3, min_duration_off=0.5)
        if not cfg.validate():
            raise RuntimeError("話者分離の設定が正しくありません")
        return so.OfflineSpeakerDiarization(cfg)

    def process(self, audio: np.ndarray, num_speakers: int = 0, threshold: float = DEFAULT_THRESHOLD,
                progress: Optional[Callable[[float], bool]] = None) -> List[SpeakerTurn]:
        """16 kHz モノラルの音声全体を処理する。progress(割合) が True を返したら中止する。"""
        sd = self._make(num_speakers, threshold)
        audio = np.ascontiguousarray(np.asarray(audio, dtype=np.float32))
        if len(audio) < sd.sample_rate:  # 1 秒未満は 1 人とみなす
            return [SpeakerTurn(0.0, len(audio) / sd.sample_rate, 1)] if len(audio) else []

        def cb(done: int, total: int) -> int:
            return 1 if progress is not None and progress(done / total if total else 1.0) else 0

        res = sd.process(audio, callback=cb).sort_by_start_time()
        return renumber([(s.start, s.end, s.speaker) for s in res])


def speaker_name(n, names: Optional[dict] = None) -> str:
    """話者番号の表示名。名前が付いていればその名前。"""
    names = names or {}
    return str(names.get(str(n)) or f"話者{n}")
