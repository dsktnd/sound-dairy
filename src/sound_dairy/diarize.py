"""話者分離（ファイルの文字起こし用）。音声全体から「いつ・誰が」話したかを求め、発話に話者を付ける。

sherpa-onnx の話者分離を使う（すべて PC 内で処理）。
- 区切り: pyannote segmentation 3.0（MIT）。話者が切り替わる位置を見つける
- 声の特徴: 3D-Speaker CAM++（Apache-2.0）。区切った部分の声を数値にして、近いものをまとめる
話者は登場順に 1, 2, 3… と番号を付ける。人数は自動で推定するか、人数または上限を指定できる。
自動のときは同じ人が別人に分かれやすい（距離・響き・雑音・声の調子の違い）ため、いったん分けたあとで
声の近い話者と、ごく短い話者をまとめる（merge_speakers）。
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
MERGE_SIMILARITY = 0.65  # 話者全体の声の近さ（コサイン類似度）がこれ以上なら同じ人とみなす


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


def min_speech(total: float) -> float:
    """独立した話者とみなす発話の合計（秒）。全体の 3 %、ただし 1.5～10 秒。"""
    return min(10.0, max(1.5, total * 0.03))


def merge_speakers(durations: Dict[int, float], voices: Dict[int, np.ndarray], max_speakers: int = 0,
                   similarity: float = MERGE_SIMILARITY, exact: int = 0) -> Dict[int, int]:
    """分かれすぎた話者をまとめる。{元の話者: まとめた先の話者} を返す。

    durations: 話者ごとの発話の合計（秒）。voices: 声の特徴（長さ 1 のベクトル。短すぎて求められない話者は含めない）。
    1. 十分に話した話者どうしを、声の近い順に similarity 未満になるまでまとめる（max_speakers 人を超える間は続ける）
    2. ごく短い話者は、声のいちばん近い話者に含める
    exact: 人数の指定。声の近さによらず、ちょうどこの人数になるまでまとめる（元がそれより少なければそのまま）"""
    if not durations:
        return {}
    longest = max(durations, key=lambda k: (durations[k], -k))
    need = min_speech(sum(durations.values()))
    main = [k for k in durations if k in voices and durations[k] >= need]
    if exact and len(main) < exact:  # ほとんど話さない人も人数に含める
        rest = sorted((k for k in voices if k not in main), key=lambda k: (-durations[k], k))
        main += rest[:exact - len(main)]
    if not main:
        if longest not in voices:
            return {k: longest for k in durations}
        main = [longest]
    groups = {k: [k] for k in main}
    total = {k: np.asarray(voices[k], dtype=np.float64) * durations[k] for k in main}

    def unit(v):
        return v / (np.linalg.norm(v) or 1.0)

    while len(groups) > 1:
        keys = list(groups)
        m = np.stack([unit(total[k]) for k in keys])
        sim = m @ m.T
        np.fill_diagonal(sim, -2.0)
        i, j = np.unravel_index(int(np.argmax(sim)), sim.shape)
        if exact:
            if len(groups) <= exact:
                break
        elif sim[i, j] < similarity and not (max_speakers and len(groups) > max_speakers):
            break
        a, b = keys[i], keys[j]
        groups[a] += groups.pop(b)
        total[a] = total[a] + total.pop(b)
    out = {k: g for g, members in groups.items() for k in members}
    biggest = max(groups, key=lambda g: sum(durations[k] for k in groups[g]))
    for k in durations:
        if k not in out:
            out[k] = max(groups, key=lambda g: float(unit(total[g]) @ voices[k])) if k in voices else biggest
    return out


def solo_parts(turns: Sequence[SpeakerTurn]) -> Dict[int, List[tuple]]:
    """話者ごとの、ほかの人と重なっていない部分 (開始, 終了)。"""
    points = sorted({p for t in turns for p in (t.start, t.end)})
    out: Dict[int, List[tuple]] = {t.speaker: [] for t in turns}
    ts = sorted(turns, key=lambda t: t.start)
    active: List[SpeakerTurn] = []
    i = 0
    for a, b in zip(points, points[1:]):
        while i < len(ts) and ts[i].start <= a:
            active.append(ts[i])
            i += 1
        active = [t for t in active if t.end > a]
        who = {t.speaker for t in active}
        if len(who) == 1:
            parts = out[who.pop()]
            if parts and parts[-1][1] == a:
                parts[-1] = (parts[-1][0], b)
            else:
                parts.append((a, b))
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

    def _voices(self, audio: np.ndarray, turns: Sequence[SpeakerTurn], stop: Callable[[], bool]):
        """話者ごとの (発話の合計秒, 声の特徴)。長い発話から順に、話者あたり合計 60 秒まで使う。"""
        so = self._so
        ex = so.SpeakerEmbeddingExtractor(so.SpeakerEmbeddingExtractorConfig(
            model=str(self.files["embedding"]), num_threads=self.threads))
        durations: Dict[int, float] = {}
        for t in turns:
            durations[t.speaker] = durations.get(t.speaker, 0.0) + t.end - t.start
        voices: Dict[int, np.ndarray] = {}
        for spk, parts in solo_parts(turns).items():
            total, used = None, 0.0
            for start, end in sorted(parts, key=lambda p: p[0] - p[1]):
                if stop():
                    return durations, voices
                sec = min(10.0, end - start)
                if used >= 60.0 or sec < 0.3 or (sec < 1.0 and total is not None):
                    break
                st = ex.create_stream()
                a = int(start * 16000)
                st.accept_waveform(16000, audio[a:a + int(sec * 16000)])
                st.input_finished()
                if not ex.is_ready(st):
                    continue
                v = np.asarray(ex.compute(st), dtype=np.float64)
                n = np.linalg.norm(v)
                if n > 0:
                    total = v / n * sec + (0.0 if total is None else total)
                    used += sec
            if total is not None and np.linalg.norm(total) > 0:
                voices[spk] = total / np.linalg.norm(total)
        return durations, voices

    def process(self, audio: np.ndarray, num_speakers: int = 0, threshold: float = DEFAULT_THRESHOLD,
                progress: Optional[Callable[[float], bool]] = None, max_speakers: int = 0) -> List[SpeakerTurn]:
        """16 kHz モノラルの音声全体を処理する。progress(割合) が True を返したら中止する。
        num_speakers: 話者の人数（0 は自動）。max_speakers: 自動のときの上限（0 はなし）。"""
        # 人数の指定があっても、まず自動で細かく分けてからまとめる（最初から人数を決めて分けると、
        # 雑音などで外れた声が 1 人分を占め、別の人どうしが混ざりやすい）
        sd = self._make(0, threshold)
        audio = np.ascontiguousarray(np.asarray(audio, dtype=np.float32))
        if len(audio) < sd.sample_rate:  # 1 秒未満は 1 人とみなす
            return [SpeakerTurn(0.0, len(audio) / sd.sample_rate, 1)] if len(audio) else []

        def cb(done: int, total: int) -> int:
            return 1 if progress is not None and progress(done / total if total else 1.0) else 0

        res = sd.process(audio, callback=cb).sort_by_start_time()
        turns = renumber([(s.start, s.end, s.speaker) for s in res])
        found = len({t.speaker for t in turns})
        if num_speakers > found and turns:  # 自動では足りないので、人数を決めて分け直す
            res = self._make(num_speakers, threshold).process(audio, callback=cb).sort_by_start_time()
            return renumber([(s.start, s.end, s.speaker) for s in res])
        if found < 2:
            return turns
        durations, voices = self._voices(audio, turns, lambda: progress is not None and progress(1.0))
        to = merge_speakers(durations, voices, max_speakers, exact=num_speakers)
        return renumber([(t.start, t.end, to[t.speaker]) for t in turns])


def speaker_name(n, names: Optional[dict] = None) -> str:
    """話者番号の表示名。名前が付いていればその名前。"""
    names = names or {}
    return str(names.get(str(n)) or f"話者{n}")
