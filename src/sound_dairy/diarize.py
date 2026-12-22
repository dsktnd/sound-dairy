"""話者分離（ファイルの文字起こし用）。音声全体から「いつ・誰が」話したかを求め、発話に話者を付ける。

すべて PC 内で処理する。sherpa-onnx の話者分離（10 秒の窓を 1 秒ずつずらす）は同じ声を約 10 回解析して遅いため、
同じモデルを使い、窓を 2.5 秒ずつずらして、声の特徴は複数のスレッドで求める。
- 区切り: pyannote segmentation 3.0（MIT）。話者が切り替わる位置を見つける
- 声の特徴: 3D-Speaker CAM++（Apache-2.0）。区切った部分の声を数値にして、近いものをまとめる
話者は登場順に 1, 2, 3… と番号を付ける。人数は自動で推定するか、人数または上限を指定できる。
自動のときは同じ人が別人に分かれやすい（距離・響き・雑音・声の調子の違い）ため、いったん分けたあとで
声の近い話者と、ごく短い話者をまとめる（merge_speakers）。
"""

from __future__ import annotations

import os
import queue
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

DIAR_FOLDER = "speaker-diarization"  # models_dir 内の保存名
SEGMENTATION_FILE = "segmentation.onnx"
EMBEDDING_FILE = "embedding.onnx"
RATE = 16000
WINDOW = 10 * RATE  # 区切りのモデルに 1 回で渡す長さ
HOP = 40000  # 窓をずらす幅（2.5 秒）。広げるほど速いが、5 秒では話者の境目がずれやすい
FRAME = 270  # 区切りのモデルの 1 コマ（サンプル数）
# モデルの出力 7 種類（0 人、1 人 ×3、2 人同時 ×3）→ 窓の中の話者 3 人それぞれが話しているか
POWERSET = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [1, 1, 0], [1, 0, 1], [0, 1, 1]], dtype=np.uint8)
MIN_ON, MIN_OFF = 0.3, 0.5  # これより短い発話は捨て、短い間はつなぐ（秒）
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


class _Cancelled(Exception):
    pass


def _runs(mask: np.ndarray) -> np.ndarray:
    """True が続く範囲の (開始, 終了) の並び。"""
    return np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))).reshape(-1, 2)


@dataclass
class _Piece:
    """1 つの窓の中の、1 人分の声。"""
    window: int
    local: int  # 窓の中の話者（0～2）
    parts: List[tuple]  # 1 人だけで話している範囲（サンプル）
    seconds: float
    voice: Optional[np.ndarray] = None


class SpeakerDiarizer:
    def __init__(self, folder: Path, threads: int = 0):
        try:
            import onnxruntime
            import sherpa_onnx
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("話者分離には sherpa-onnx と onnxruntime が必要です") from e
        files = model_files(folder)
        missing = [str(p) for p in files.values() if not p.is_file()]
        if missing:
            raise FileNotFoundError("話者分離のモデルがありません: " + ", ".join(missing))
        self._so = sherpa_onnx
        self.files = files
        self.threads = threads or max(1, min(6, (os.cpu_count() or 4) - 1))
        opts = onnxruntime.SessionOptions()
        opts.intra_op_num_threads = min(4, self.threads)
        self._seg = onnxruntime.InferenceSession(str(files["segmentation"]), opts, providers=["CPUExecutionProvider"])
        self.timing: Dict[str, float] = {}  # 段階ごとの時間（診断ログ用）
        # 直前の process の結果。話者番号: (1 人だけで話した秒数, 声の特徴)。自分の声との照合に使う
        self.voices: Dict[int, tuple] = {}
        self.voice_model = f"embedding-{files['embedding'].stat().st_size}"  # 別のモデルの特徴とは比べない

    # --- 声の特徴 ---
    def _embed_all(self, audio: np.ndarray, jobs: Sequence[List[tuple]], step: Callable[[float], None]):
        """範囲の並び（サンプル）ごとの声の特徴。短すぎて求められないものは None。
        1 スレッドの抽出器を並べて動かす（1 つをスレッドで分けるより速い）。"""
        so, n = self._so, max(1, min(self.threads, len(jobs)))
        cfg = so.SpeakerEmbeddingExtractorConfig(model=str(self.files["embedding"]), num_threads=1)
        extractors: "queue.SimpleQueue" = queue.SimpleQueue()

        def one(parts):
            if not parts:
                return None
            try:
                ex = extractors.get_nowait()
            except queue.Empty:
                ex = so.SpeakerEmbeddingExtractor(cfg)
            try:
                st = ex.create_stream()
                st.accept_waveform(RATE, np.concatenate([audio[a:b] for a, b in parts]))
                st.input_finished()
                if not ex.is_ready(st):
                    return None
                v = np.asarray(ex.compute(st), dtype=np.float64)
                norm = np.linalg.norm(v)
                return v / norm if norm > 0 else None
            finally:
                extractors.put(ex)

        out: list = []
        with ThreadPoolExecutor(n, thread_name_prefix="diarize") as pool:
            for i in range(0, len(jobs), n * 4):  # 少しずつ渡し、合間に中止・保留を確かめる
                step(i / len(jobs))
                out += pool.map(one, jobs[i:i + n * 4])
        return out

    def _voices(self, audio: np.ndarray, turns: Sequence[SpeakerTurn], step: Callable[[float], None]):
        """話者ごとの (発話の合計秒, 声の特徴)。長い発話から順に、話者あたり合計 60 秒まで使う。"""
        durations: Dict[int, float] = {}
        for t in turns:
            durations[t.speaker] = durations.get(t.speaker, 0.0) + t.end - t.start
        who, jobs, secs = [], [], []
        for spk, parts in solo_parts(turns).items():
            used = 0.0
            for start, end in sorted(parts, key=lambda p: p[0] - p[1]):
                sec = min(10.0, end - start)
                if used >= 60.0 or sec < 0.3 or (sec < 1.0 and used):
                    break
                a = int(start * RATE)
                who.append(spk)
                jobs.append([(a, a + int(sec * RATE))])
                secs.append(sec)
                used += sec
        total: Dict[int, np.ndarray] = {}
        for spk, sec, v in zip(who, secs, self._embed_all(audio, jobs, step)):
            if v is not None:
                total[spk] = total.get(spk, 0.0) + v * sec
        return durations, {k: v / np.linalg.norm(v) for k, v in total.items() if np.linalg.norm(v) > 0}

    # --- 区切り ---
    def _segment(self, audio: np.ndarray, starts: List[int], step: Callable[[float], None]) -> np.ndarray:
        """窓ごとの、話者 3 人がコマごとに話しているか（窓, コマ, 3）。"""
        name, out = self._seg.get_inputs()[0].name, []
        for i in range(0, len(starts), 8):
            step(i / len(starts))
            batch = np.zeros((len(starts[i:i + 8]), 1, WINDOW), np.float32)
            for j, a in enumerate(starts[i:i + 8]):
                piece = audio[a:a + WINDOW]
                batch[j, 0, :len(piece)] = piece
            out.append(POWERSET[self._seg.run(None, {name: batch})[0].argmax(-1)])
        return np.concatenate(out)

    def _cluster(self, voices: np.ndarray, count: int, threshold: float) -> np.ndarray:
        if len(voices) < 2:
            return np.zeros(len(voices), int)
        so = self._so
        cfg = so.FastClusteringConfig(num_clusters=count if count > 0 else -1, threshold=threshold)
        return np.asarray(so.FastClustering(cfg)(voices.astype(np.float32)))

    def process(self, audio: np.ndarray, num_speakers: int = 0, threshold: float = DEFAULT_THRESHOLD,
                progress: Optional[Callable[[float], bool]] = None, max_speakers: int = 0) -> List[SpeakerTurn]:
        """16 kHz モノラルの音声全体を処理する。progress(割合) が True を返したら中止する。
        num_speakers: 話者の人数（0 は自動）。max_speakers: 自動のときの上限（0 はなし）。"""
        self.voices = {}
        audio = np.ascontiguousarray(np.asarray(audio, dtype=np.float32))
        if len(audio) < RATE:  # 1 秒未満は 1 人とみなす
            return [SpeakerTurn(0.0, len(audio) / RATE, 1)] if len(audio) else []

        def stage(lo: float, hi: float) -> Callable[[float], None]:
            def step(frac: float) -> None:
                if progress is not None and progress(lo + (hi - lo) * frac):
                    raise _Cancelled()
            return step

        try:
            return self._process(audio, num_speakers, threshold, max_speakers, stage)
        except _Cancelled:
            return []

    def _process(self, audio, num_speakers, threshold, max_speakers, stage) -> List[SpeakerTurn]:
        clock = [time.monotonic()]
        self.timing = {}

        def lap(name: str) -> None:
            now = time.monotonic()
            self.timing[name], clock[0] = round(now - clock[0], 1), now

        starts = list(range(0, max(1, len(audio) - WINDOW + HOP), HOP))
        active = self._segment(audio, starts, stage(0.0, 0.25))
        lap("区切り")
        frames = active.shape[1]
        total = len(audio) // FRAME + frames + 2
        offsets = [int(a / FRAME + 0.5) for a in starts]
        # コマごとの同時に話している人数（重なる窓の平均）
        heard, windows = np.zeros(total), np.zeros(total)
        for win, o in zip(active, offsets):
            heard[o:o + frames] += win.sum(1)
            windows[o:o + frames] += 1
        speaking = np.floor(heard / np.maximum(windows, 1) + 0.5).astype(int)

        pieces: List[_Piece] = []
        for w, win in enumerate(active):
            alone = win.sum(1) == 1
            for local in range(3):
                solo = (win[:, local] > 0) & alone
                if solo.sum() >= 10:
                    pieces.append(_Piece(w, local, [(starts[w] + a * FRAME, min(len(audio), starts[w] + b * FRAME))
                                                    for a, b in _runs(solo) if starts[w] + a * FRAME < len(audio)],
                                         float(solo.sum()) * FRAME / RATE))
        for p, v in zip(pieces, self._embed_all(audio, [p.parts for p in pieces], stage(0.25, 0.9))):
            p.voice = v
        pieces = [p for p in pieces if p.voice is not None]
        lap("声の特徴")
        if not pieces:
            return []

        # 十分に話している部分でまとまりを作り、短い部分は声の近いまとまりに入れる
        firm = [p for p in pieces if p.seconds >= 1.0] or pieces
        matrix = np.stack([p.voice for p in firm])

        def grouped(count: int):
            labels = self._cluster(matrix, count, threshold)
            keys = sorted(set(labels.tolist()))
            centers = np.stack([sum(p.voice * p.seconds for p, k in zip(firm, labels) if k == key) for key in keys])
            centers /= np.maximum(np.linalg.norm(centers, axis=1, keepdims=True), 1e-9)
            known = {id(p): keys.index(k) for p, k in zip(firm, labels.tolist())}
            return [known.get(id(p), int((centers @ p.voice).argmax())) for p in pieces], centers

        def turns_of(labels: List[int], count: int) -> List[SpeakerTurn]:
            votes = np.zeros((total, count), np.float32)
            for p, k in zip(pieces, labels):
                o = offsets[p.window]
                votes[o:o + frames, k] += active[p.window][:, p.local]
            rank = np.argsort(-votes, axis=1, kind="stable")
            on = np.zeros(votes.shape, bool)
            for i in range(min(3, count)):
                rows = np.flatnonzero(speaking > i)
                on[rows, rank[rows, i]] = votes[rows, rank[rows, i]] > 0
            out = []
            for k in range(count):
                joined: List[list] = []
                for a, b in _runs(on[:, k]) * FRAME / RATE:
                    if joined and a - joined[-1][1] < MIN_OFF:
                        joined[-1][1] = b
                    else:
                        joined.append([a, b])
                out += [SpeakerTurn(float(a), float(min(b, len(audio) / RATE)), k) for a, b in joined if b - a >= MIN_ON]
            return out

        # まず細かく分け、声の近いまとまりをつなぐ（最初から人数を決めて分けると、雑音などで外れた声が
        # 1 人分を占め、別の人どうしが混ざりやすい）
        labels, centers = grouped(0)
        turns = turns_of(labels, len(centers))
        if len({t.speaker for t in turns}) < num_speakers <= len(firm):  # 足りないので、人数を決めて分け直す
            labels, centers = grouped(num_speakers)
            turns = turns_of(labels, len(centers))
        if len({t.speaker for t in turns}) > 1:
            durations, voices = self._voices(audio, turns, stage(0.9, 1.0))
            to = merge_speakers(durations, voices, max_speakers, exact=num_speakers)
            # 結果に現れなかった小さなまとまりも、声の近い話者に含める（後から別の話者として現れないように）
            shown = sorted(to)
            for k in range(len(centers)):
                if k not in to:
                    to[k] = to[shown[int((centers[shown] @ centers[k]).argmax())]]
            labels = [to[k] for k in labels]
            turns = turns_of(labels, len(centers))
        result = renumber([(t.start, t.end, t.speaker) for t in turns])
        number = {old.speaker: new.speaker for old, new in
                  zip(sorted(turns, key=lambda t: (t.start, t.end)), result)}
        for k, n in number.items():
            mine = [p for p, label in zip(pieces, labels) if label == k]
            v = sum(p.voice * p.seconds for p in mine) if mine else np.zeros(1)
            if np.linalg.norm(v) > 0:
                # 窓は重なっているので、秒数は窓の重なりの分だけ割り引く
                sec = min(sum(p.seconds for p in mine) * HOP / WINDOW,
                          sum(t.end - t.start for t in turns if t.speaker == k))
                self.voices[n] = (sec, v / np.linalg.norm(v))
        lap("まとめ")
        return result


def speaker_name(n, names: Optional[dict] = None) -> str:
    """話者番号の表示名。名前が付いていればその名前。"""
    names = names or {}
    return str(names.get(str(n)) or f"話者{n}")
