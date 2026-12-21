"""発話検出（Silero VAD）と、発話単位への切り出し（RT-01～RT-03）。

- 16 kHz モノラルを 512 サンプル（32 ミリ秒）ずつ判定する。
- 無音待機中は直前約 0.5 秒だけをメモリ上で上書き保持し、無音を認識に回さない。
- 開始: 確率 0.60 以上が 3 回連続。終了: 0.35 未満が 25 回（約 0.8 秒）連続。
- 話が続く間は約 3 秒ごとに暫定チャンクを出し、20 秒で途中確定して末尾 1 秒を次の文脈に回す。
"""

from __future__ import annotations

import os
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Callable, List, Optional

import numpy as np

from .settings import SAMPLE_RATE, VadSettings

FRAME = 512
FRAME_SEC = FRAME / SAMPLE_RATE
_CONTEXT = 64


class SileroVad:
    """faster-whisper 同梱の Silero VAD (ONNX) を 1 フレームずつ状態を持って実行する。"""

    def __init__(self, path: Optional[str] = None):
        import onnxruntime
        from faster_whisper.utils import get_assets_path

        path = path or os.path.join(get_assets_path(), "silero_vad_v6.onnx")
        opts = onnxruntime.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self._session = onnxruntime.InferenceSession(
            path, providers=["CPUExecutionProvider"], sess_options=opts
        )
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._ctx = np.zeros(_CONTEXT, dtype=np.float32)
        self._silent_frames = 0

    def __call__(self, frame: np.ndarray) -> float:
        # 長時間のデジタル無音を流し続けると、再開直後の声への反応が鈍くなる。
        # 通常の終端判定を待ち、約1秒の連続ゼロで状態を初期化。環境音はそのまま判定する。
        if frame.any():
            self._silent_frames = 0
        else:
            self._silent_frames += 1
            if self._silent_frames == 32:
                self.reset()
                self._silent_frames = 32
            if self._silent_frames >= 32:
                return 0.0
        x = np.concatenate([self._ctx, frame.astype(np.float32, copy=False)])[None, :]
        out, self._h, self._c = self._session.run(None, {"input": x, "h": self._h, "c": self._c})
        self._ctx = x[0, -_CONTEXT:]
        return float(np.asarray(out).reshape(-1)[0])


@dataclass
class Chunk:
    """認識に回す音声のかたまり。

    kind: "interim"（暫定）/ "final"（確定）/ "discard"（暫定表示を取り消す）
    key: 発話 ID。暫定と確定で同じ ID を使い、revision で新旧を判定する。
    t_start / t_end: 共通の経過時刻（秒）。t_start は発話の開始時刻で区間の判定に使う。
    overlap: audio 先頭のうち、前の発話の末尾（文脈用）にあたる秒数。
    """

    kind: str
    key: str
    source: str
    t_start: float
    t_end: float
    audio: np.ndarray
    revision: int
    overlap: float = 0.0
    prev_key: Optional[str] = None
    reason: str = ""
    direction: Optional[str] = None

    @property
    def duration(self) -> float:
        return self.t_end - self.t_start


class Segmenter:
    """1 つの入力元の音声を受け取り、発話の暫定／確定チャンクを on_chunk に渡す。"""

    GAP_SEC = 0.5  # 時刻がこれ以上飛んだら、音声が途切れたものとして扱う

    def __init__(
        self,
        source: str,
        vad: Callable[[np.ndarray], float],
        cfg: VadSettings,
        on_chunk: Callable[[Chunk], None],
        interim: bool = True,
    ):
        self.source = source
        self.vad = vad
        self.cfg = cfg
        self.on_chunk = on_chunk
        self.interim = interim
        self.direction: Optional[str] = None  # 次の発話から適用
        self.last_prob = 0.0
        self._preroll: deque = deque(maxlen=max(1, round(cfg.preroll_sec / FRAME_SEC)))
        self._pending = np.zeros(0, dtype=np.float32)
        self._t_pending: Optional[float] = None
        self._reset_speech()

    # --- 状態 ---
    def _reset_speech(self) -> None:
        self.in_speech = False
        self._start_run = 0
        self._end_run = 0
        self._frames: List[np.ndarray] = []
        self._audio_t0 = 0.0
        self._start = 0.0
        self._last_speech_end = 0.0
        self._key = ""
        self._rev = 0
        self._overlap = 0.0
        self._prev: Optional[str] = None
        self._next_interim = 0.0

    @property
    def current_start(self) -> Optional[float]:
        """発話中ならその開始時刻、無音待機中なら None。"""
        return self._start if self.in_speech else None

    @property
    def started(self) -> bool:
        return self._t_pending is not None

    @property
    def now(self) -> float:
        return (self._t_pending or 0.0) + len(self._pending) / SAMPLE_RATE

    # --- 入力 ---
    def feed(self, samples: np.ndarray, t_start: Optional[float] = None) -> None:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if self._t_pending is None:
            self._t_pending = t_start or 0.0
        elif t_start is not None and abs(t_start - self.now) > self.GAP_SEC:
            # 音声が届かなかった区間（再生音なし・機器の一時停止など）。無音として扱う。
            self.flush("gap")
            self._pending = np.zeros(0, dtype=np.float32)
            self._t_pending = t_start
        buf = np.concatenate([self._pending, samples]) if len(self._pending) else samples
        n = len(buf) // FRAME
        t0 = self._t_pending
        for i in range(n):
            self._process(buf[i * FRAME : (i + 1) * FRAME], t0 + i * FRAME_SEC)
        self._pending = buf[n * FRAME :].copy()
        self._t_pending = t0 + n * FRAME_SEC

    def flush(self, reason: str = "flush") -> None:
        """発話中なら確定し、直前の待機用音声と VAD の状態を消去する（一時停止・停止・途切れ）。"""
        if self.in_speech:
            self._finalize(reason)
        self._preroll.clear()
        self._start_run = 0
        if hasattr(self.vad, "reset"):
            self.vad.reset()

    def cut(self, reason: str = "cut", min_sec: float = 0.3) -> None:
        """話し中なら、ここで発話を確定する（話者の交代など）。続けて話していれば、すぐに次の発話として
        検出し直す。min_sec 未満の短い発話は区切らない。"""
        if self.in_speech and self._last_speech_end - self._start >= min_sec:
            self._finalize(reason)

    def discard_pending(self) -> None:
        """一時停止時用。未処理の端数サンプルも捨て、次の入力で時刻を合わせ直す。"""
        self._pending = np.zeros(0, dtype=np.float32)
        self._t_pending = None

    # --- 判定 ---
    def _process(self, frame: np.ndarray, t: float) -> None:
        cfg = self.cfg
        p = self.vad(frame)
        self.last_prob = p
        if not self.in_speech:
            self._preroll.append((t, frame))
            self._start_run = self._start_run + 1 if p >= cfg.start_threshold else 0
            if self._start_run >= cfg.start_frames:
                self._begin(t - (cfg.start_frames - 1) * FRAME_SEC, t)
            return

        self._frames.append(frame)
        if p < cfg.end_threshold:
            self._end_run += 1
        else:
            self._end_run = 0
            self._last_speech_end = t + FRAME_SEC
        if self._end_run >= cfg.end_frames:
            self._finalize("silence")
            return
        now = t + FRAME_SEC
        if now - self._start >= cfg.max_utterance_sec:
            self._split(now)
            return
        if self.interim and not self._end_run and now - self._start >= self._next_interim:
            self._next_interim += cfg.interim_sec
            self._rev += 1
            self.on_chunk(self._chunk("interim", now))

    def _begin(self, start: float, t: float) -> None:
        frames = list(self._preroll)
        self._preroll.clear()
        self.in_speech = True
        self._direction = self.direction  # 暫定・途中確定・最終確定で統一
        self._frames = [f for _, f in frames]
        self._audio_t0 = frames[0][0]
        self._start = start
        self._last_speech_end = t + FRAME_SEC
        self._end_run = 0
        self._key = uuid.uuid4().hex
        self._rev = 0
        self._overlap = 0.0
        self._prev = None
        self._next_interim = self.cfg.interim_sec

    def _chunk(self, kind: str, t_end: float, n_frames: Optional[int] = None, reason: str = "") -> Chunk:
        frames = self._frames if n_frames is None else self._frames[:n_frames]
        audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
        return Chunk(
            kind=kind,
            key=self._key,
            source=self.source,
            t_start=self._start,
            t_end=t_end,
            audio=audio,
            revision=self._rev,
            overlap=self._overlap,
            prev_key=self._prev,
            reason=reason,
            direction=self._direction,
        )

    def _finalize(self, reason: str) -> None:
        if self._last_speech_end <= self._start + FRAME_SEC:
            # 途中確定の直後に無音になった等、新しい声を含まない。暫定表示だけ取り消す。
            if self._rev:
                self.on_chunk(self._chunk("discard", self._start, 0, reason))
        else:
            keep_until = self._last_speech_end + 0.2  # 語尾を切らないよう少し残す
            n = min(len(self._frames), max(1, round((keep_until - self._audio_t0) / FRAME_SEC)))
            self._rev += 1
            self.on_chunk(self._chunk("final", self._last_speech_end, n, reason))
        self._reset_speech()

    def _split(self, now: float) -> None:
        """20 秒続いた発話を途中確定し、末尾約 1 秒を文脈として次の発話に引き継ぐ。"""
        self._rev += 1
        self.on_chunk(self._chunk("final", now, reason="max"))
        n_overlap = round(self.cfg.overlap_sec / FRAME_SEC)
        tail = self._frames[-n_overlap:] if n_overlap else []
        prev = self._key
        self._frames = list(tail)
        self._audio_t0 = now - len(tail) * FRAME_SEC
        self._start = now
        self._last_speech_end = now if self._end_run == 0 else self._last_speech_end
        self._key = uuid.uuid4().hex
        self._rev = 0
        self._overlap = len(tail) * FRAME_SEC
        self._prev = prev
        self._next_interim = self.cfg.interim_sec
