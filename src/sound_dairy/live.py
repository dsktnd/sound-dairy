"""ライブ記録（F-02, F-03, IN-01～IN-03, TM-01, DEV-02）。

音声取得側（C# アプリの WASAPI、または試作用の capture.py）が feed() で 16 kHz モノラルを渡す。
入力元ごとに発話検出を持ち、声がある入力だけを認識に回す。両方無音の間は認識処理を始めない。
区間の時計は「開始」からの経過時間（無音待機を含み、一時停止中は進めない）で、
音声が届かない間も進む。
"""

from __future__ import annotations

import itertools
import queue
import threading
import time
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional

import numpy as np

from .pipeline import RecordPipeline, TranslateJob
from .settings import SAMPLE_RATE, VadSettings
from .vad import Chunk, Segmenter

MODES = {"mic": ("mic",), "pc": ("pc",), "both": ("mic", "pc")}
MODE_LABELS = {"mic": "マイクのみ", "pc": "PC再生音のみ", "both": "マイク＋PC再生音"}


class ActiveClock:
    """一時停止中は進まない経過時計。開始・再開ごとに (経過秒, 実日時) を記録する。"""

    def __init__(self, mono: Callable[[], float] = time.monotonic,
                 wall: Callable[[], datetime] = datetime.now):
        self._mono = mono
        self._wall = wall
        self._base = 0.0
        self._since: Optional[float] = None
        self.anchors: List[list] = []

    def start(self) -> None:
        self.resume()

    def pause(self) -> None:
        if self._since is not None:
            self._base += self._mono() - self._since
            self._since = None

    def resume(self) -> None:
        if self._since is None:
            self._since = self._mono()
            self.anchors.append([self._base, self._wall().isoformat(timespec="milliseconds")])

    @property
    def running(self) -> bool:
        return self._since is not None

    def now(self) -> float:
        return self._base + (self._mono() - self._since if self._since is not None else 0.0)


class Worker:
    """優先度付きの待ち行列を 1 スレッドで処理する。"""

    def __init__(self, name: str, handler: Callable[[object], None]):
        self.handler = handler
        self._q: "queue.PriorityQueue" = queue.PriorityQueue()
        self._seq = itertools.count()
        self._busy = 0
        self._cv = threading.Condition()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def put(self, priority: int, item: object) -> None:
        with self._cv:
            self._busy += 1
        self._q.put((priority, next(self._seq), item))

    def _run(self) -> None:
        while True:
            _, _, item = self._q.get()
            if item is None:
                return
            try:
                self.handler(item)
            finally:
                with self._cv:
                    self._busy -= 1
                    self._cv.notify_all()

    def join(self, timeout: Optional[float] = None) -> bool:
        with self._cv:
            return self._cv.wait_for(lambda: self._busy == 0, timeout=timeout)

    @property
    def pending(self) -> int:
        return self._busy

    def stop(self) -> None:
        self._q.put((10**9, next(self._seq), None))


class LiveSession:
    # DEV-02 の初期値
    DELAY_HOLD_SEC = 10.0  # 認識待ちがこれを超えたら遅延表示・要約を保留
    DELAY_OK_SEC = 2.0  # 待ちがこれ未満で
    DELAY_OK_HOLD_SEC = 30.0  # これだけ続いたら要約を再開
    BACKLOG_PAUSE_SEC = 120.0  # 未処理音声がこれに達したら入力を一時停止
    TRANSLATION_RETRIES = 2

    def __init__(
        self,
        pipeline: RecordPipeline,
        sources: Iterable[str],
        vad_factory: Callable[[], Callable[[np.ndarray], float]],
        vad_cfg: VadSettings,
        clock: Optional[ActiveClock] = None,
        on_summary_hold: Callable[[bool, str], None] = lambda on, reason: None,
        ticker: bool = True,
    ):
        self.pipeline = pipeline
        self.emit = pipeline.emit
        self.store = pipeline.store
        self.clock = clock or ActiveClock()
        self.on_summary_hold = on_summary_hold
        self.sources = list(sources)
        self.state = "stopped"
        self.muted: Dict[str, bool] = {s: False for s in self.sources}
        self.lost: Dict[str, bool] = {s: False for s in self.sources}
        self.segmenters: Dict[str, Segmenter] = {
            s: Segmenter(s, vad_factory(), vad_cfg, self._on_chunk) for s in self.sources
        }
        self._feed_locks = {s: threading.Lock() for s in self.sources}
        self._inflight: Dict[str, Chunk] = {}  # 確定待ちのチャンク
        self._inflight_lock = threading.Lock()
        self._delayed = False
        self._ok_since: Optional[float] = None
        self._last_level: Dict[str, float] = {}
        self._last_clock = -1
        self._asr = Worker("asr", self._asr_job)
        self._tr = Worker("translate", self._tr_job)
        self._stop_ticker = threading.Event()
        self._ticker = threading.Thread(target=self._tick_loop, name="tick", daemon=True) if ticker else None

    # --- 操作 ---
    def start(self) -> None:
        self.clock.start()
        self.state = "listening"
        self._save_anchors()
        self.store.update_record(self.pipeline.record.id, status="running")
        if self._ticker:
            self._ticker.start()
        self.emit({"type": "state", "state": "無音待機", "record_id": self.pipeline.record.id})

    def pause(self, reason: str = "") -> None:
        """入力を解放し、直前までの発話を確定。待機用の音声は消去する（RT-01）。"""
        if self.state != "listening":
            return
        self.state = "paused"
        for s, seg in self.segmenters.items():
            with self._feed_locks[s]:
                seg.flush("pause")
                seg.discard_pending()
        self.clock.pause()
        self.store.update_record(self.pipeline.record.id, status="paused", position=self.clock.now())
        self.emit({"type": "state", "state": "一時停止", "reason": reason})

    def resume(self) -> None:
        if self.state != "paused":
            return
        self.clock.resume()
        self._save_anchors()
        self.state = "listening"
        self.store.update_record(self.pipeline.record.id, status="running")
        self.emit({"type": "state", "state": "無音待機"})

    def mute(self, source: str, on: bool) -> None:
        """入力別ミュート。取得を止めても区間の時計は進む（IN-03）。"""
        with self._feed_locks[source]:
            self.muted[source] = on
            if on:
                self.segmenters[source].flush("mute")
                self.segmenters[source].discard_pending()
        self.emit({"type": "mute", "source": source, "muted": on})

    def set_direction(self, source: str, direction: str) -> None:
        self.pipeline.set_direction(source, direction)
        self.emit({"type": "direction", "source": source, "direction": direction})

    def input_lost(self, source: str, detail: str = "") -> None:
        """機器の切断・権限不足。他の入力は継続し、全入力が失われたら一時停止する（DEV-02）。"""
        with self._feed_locks[source]:
            self.lost[source] = True
            self.segmenters[source].flush("lost")
            self.segmenters[source].discard_pending()
        self.store.add_event(self.pipeline.record.id, self.clock.now(), "input_lost", source, detail)
        self.emit({"type": "error", "kind": "input_lost", "source": source, "message": detail})
        if all(self.lost.values()):
            self.pause("全入力が切断されました")

    def input_restored(self, source: str) -> None:
        self.lost[source] = False
        self.store.add_event(self.pipeline.record.id, self.clock.now(), "input_restored", source)
        self.emit({"type": "input_restored", "source": source})

    def feed(self, source: str, samples: np.ndarray, t_start: Optional[float] = None) -> None:
        """音声取得側から呼ぶ。t_start 省略時は受け取った時刻から逆算する。"""
        if self.state != "listening" or self.muted.get(source) or self.lost.get(source):
            return
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        with self._feed_locks[source]:
            seg = self.segmenters[source]
            if t_start is None:
                # 時刻の指定がなければサンプル数で連続させる。まとめて届いても（取得側の遅れ）発話を
                # 分断しない。時計より 0.5 秒以上遅れている（音声が届かなかった）ときだけ時計に合わせる。
                est = max(0.0, self.clock.now() - len(samples) / SAMPLE_RATE)
                expected = seg.now if seg.started else est
                t_start = est if est - expected > Segmenter.GAP_SEC else expected
            seg.feed(samples, t_start)
        self._level(source, samples, seg)

    def stop(self, timeout: Optional[float] = None) -> dict:
        """入力を閉じ、認識待ちの音声を処理してから最後の区間まで保存する。"""
        if self.state == "listening":
            for s, seg in self.segmenters.items():
                with self._feed_locks[s]:
                    seg.flush("stop")
            self.clock.pause()
        self.state = "stopping"
        t_stop = self.clock.now()
        self._stop_ticker.set()
        self.emit({"type": "state", "state": "停止処理中"})
        self._asr.join(timeout)
        self._retry_failed_translations()
        self._tr.join(timeout)
        self._asr.stop()
        self._tr.stop()
        info = self.pipeline.finish(t_stop, "completed")
        self.state = "stopped"
        self.on_summary_hold(False, "")
        return info

    # --- 内部 ---
    def _save_anchors(self) -> None:
        self.pipeline.record.anchors = list(self.clock.anchors)
        self.store.update_record(self.pipeline.record.id, anchors=self.clock.anchors)

    def _level(self, source: str, samples: np.ndarray, seg: Segmenter) -> None:
        now = time.monotonic()
        if now - self._last_level.get(source, 0) < 0.1:
            return
        self._last_level[source] = now
        rms = float(np.sqrt(np.mean(samples**2))) if len(samples) else 0.0
        self.emit({"type": "level", "source": source, "db": round(20 * np.log10(max(rms, 1e-6)), 1),
                   "speech": seg.in_speech, "prob": round(seg.last_prob, 2),
                   "state": "認識中" if seg.in_speech else "無音待機"})

    def _on_chunk(self, chunk: Chunk) -> None:
        self.pipeline.note_chunk(chunk)
        if chunk.kind == "final":
            with self._inflight_lock:
                self._inflight[chunk.key] = chunk
            self._asr.put(0, chunk)  # 確定を優先
        elif chunk.kind == "interim":
            self.emit({"type": "speech", "source": chunk.source, "utterance_id": chunk.key,
                       "status": "認識中"})
            self._asr.put(1, chunk)
        else:
            self._asr.put(0, chunk)

    def _asr_job(self, chunk: Chunk) -> None:
        try:
            if chunk.kind == "final":
                job = self.pipeline.handle_final(chunk)
                if job:
                    self._tr.put(0, (job, 0))
            elif chunk.kind == "interim":
                job = self.pipeline.handle_interim(chunk)
                if job:
                    self._tr.put(1, (job, 0))
            else:
                self.pipeline.handle_discard(chunk)
        except Exception as e:  # noqa: BLE001
            self.emit({"type": "error", "kind": "internal", "message": str(e)})
        finally:
            if chunk.kind == "final":
                with self._inflight_lock:
                    self._inflight.pop(chunk.key, None)

    def _tr_job(self, item) -> None:
        job, attempt = item
        try:
            ok = self.pipeline.translate(job)
        except Exception as e:  # noqa: BLE001
            self.emit({"type": "error", "kind": "internal", "message": str(e)})
            return
        if not ok and attempt < self.TRANSLATION_RETRIES and self.state != "stopped":
            time.sleep(min(2.0, 0.5 * (attempt + 1)))
            self._tr.put(0, (job, attempt + 1))

    def _retry_failed_translations(self) -> None:
        for row in self.store.translations_with_status("failed"):
            if row["record_id"] != self.pipeline.record.id:
                continue
            self._tr.put(0, (TranslateJob(row["utterance_id"], "", row["src_text"], row["src"], row["tgt"],
                                          10**6, True, row["record_id"], row["section"]),
                             self.TRANSLATION_RETRIES))

    def open_start(self) -> Optional[float]:
        """未確定の発話（発話中・確定待ち）のうち最も早い開始時刻。"""
        starts = [s.current_start for s in self.segmenters.values() if s.current_start is not None]
        with self._inflight_lock:
            starts += [c.t_start for c in self._inflight.values()]
        return min(starts) if starts else None

    def backlog_sec(self) -> float:
        with self._inflight_lock:
            return sum(c.duration for c in self._inflight.values())

    def delay_sec(self, now: float) -> float:
        with self._inflight_lock:
            return max((now - c.t_end for c in self._inflight.values()), default=0.0)

    def tick(self) -> None:
        if self.state not in ("listening", "paused"):
            return
        now = self.clock.now()
        self.pipeline.close_until(now, self.open_start())
        if int(now) != self._last_clock:
            self._last_clock = int(now)
            interval = self.pipeline.interval
            self.emit({"type": "clock", "elapsed": round(now, 1),
                       "section": int(now // interval) + 1,
                       "remaining": round(interval - now % interval, 1),
                       "delay": round(self.delay_sec(now), 1)})
        # 処理の遅れ（DEV-02）
        delay = self.delay_sec(now)
        if delay > self.DELAY_HOLD_SEC and not self._delayed:
            self._delayed = True
            self._ok_since = None
            self.on_summary_hold(True, "認識の遅れ")
            self.emit({"type": "delay", "seconds": round(delay, 1), "status": "処理遅延"})
        elif self._delayed:
            if delay < self.DELAY_OK_SEC:
                self._ok_since = self._ok_since if self._ok_since is not None else now
                if now - self._ok_since >= self.DELAY_OK_HOLD_SEC:
                    self._delayed = False
                    self.on_summary_hold(False, "")
                    self.emit({"type": "delay", "seconds": round(delay, 1), "status": "通常"})
            else:
                self._ok_since = None
        if self.state == "listening" and self.backlog_sec() >= self.BACKLOG_PAUSE_SEC:
            self.pause("未処理の音声が120秒に達したため一時停止しました。処理後に再開してください。")

    def _tick_loop(self) -> None:
        while not self._stop_ticker.wait(0.25):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                self.emit({"type": "error", "kind": "internal", "message": str(e)})
