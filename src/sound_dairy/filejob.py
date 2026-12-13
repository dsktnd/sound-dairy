"""録音済みファイルの変換（F-01, UI-02）。

元音声の先頭を 0 秒とし、再生位置で区間を分ける（処理時間には左右されない）。
発話がある箇所だけを認識し、確定分はその都度保存する。キャンセル時は確定分を「中断」として残す。
ライブ開始時は区間の途中でも保留し（hold）、終了後に続きから処理する（UI-03）。
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

import numpy as np

from .audio_io import AudioInfo, iter_pcm
from .pipeline import RecordPipeline
from .settings import SAMPLE_RATE, VadSettings
from .vad import Chunk, Segmenter


class FileJob:
    def __init__(
        self,
        pipeline: RecordPipeline,
        info: AudioInfo,
        vad: Callable[[np.ndarray], float],
        vad_cfg: VadSettings,
        translate_retries: int = 1,
    ):
        self.pipeline = pipeline
        self.info = info
        self.emit = pipeline.emit
        self.translate_retries = translate_retries
        self.segmenter = Segmenter("file", vad, vad_cfg, self._on_chunk, interim=False)
        self._cancel = threading.Event()
        self._run_ok = threading.Event()
        self._run_ok.set()
        self.position = 0.0
        self.result: Optional[dict] = None

    # --- 操作（別スレッドから呼べる） ---
    def cancel(self) -> None:
        self._cancel.set()
        self._run_ok.set()

    def hold(self) -> None:
        if self._run_ok.is_set() and not self._cancel.is_set():
            self._run_ok.clear()
            self.pipeline.store.update_record(self.pipeline.record.id, status="held")
            self.emit({"type": "file_held", "record_id": self.pipeline.record.id,
                       "position": round(self.position, 1), "status": "ライブ中のため保留"})

    def resume(self) -> None:
        if not self._run_ok.is_set():
            self.pipeline.store.update_record(self.pipeline.record.id, status="processing")
            self.emit({"type": "file_resumed", "record_id": self.pipeline.record.id})
            self._run_ok.set()

    # --- 処理 ---
    def _on_chunk(self, chunk: Chunk) -> None:
        if chunk.kind != "final":
            return
        self.pipeline.note_chunk(chunk)
        job = self.pipeline.handle_final(chunk)
        if job:
            for _ in range(self.translate_retries + 1):
                if self.pipeline.translate(job):
                    break

    def run(self) -> dict:
        rec_id = self.pipeline.record.id
        duration = self.info.duration
        self.pipeline.store.update_record(rec_id, status="processing", duration=duration)
        self.emit({"type": "file_started", "record_id": rec_id, "path": str(self.info.path),
                   "duration": round(duration, 1)})
        last_pct = -1.0
        status, message = "completed", None
        try:
            for block in iter_pcm(self.info.path):
                self._run_ok.wait()
                if self._cancel.is_set():
                    status, message = "interrupted", "キャンセルされました（確定分のみ保存）"
                    break
                self.segmenter.feed(block, self.position)
                self.position += len(block) / SAMPLE_RATE
                self.pipeline.close_until(self.position, self.segmenter.current_start)
                pct = min(100.0, self.position / duration * 100) if duration else 0.0
                if pct - last_pct >= 0.5:
                    last_pct = pct
                    self.emit({"type": "progress", "record_id": rec_id, "position": round(self.position, 1),
                               "duration": round(duration, 1), "percent": round(pct, 1)})
            else:
                self.segmenter.flush("end")
        except Exception as e:  # noqa: BLE001  途中で壊れていた場合も確定分は残す
            status, message = "interrupted", f"処理を中断しました: {e}"
        # 正常終了は元音声の長さまで（端数の区間も対象）、中断は処理済みの位置まで
        t_stop = (duration or self.position) if status == "completed" else self.position
        if status == "completed" and self.pipeline.utterance_count == 0:
            message = "発話が検出されませんでした"
        self.result = self.pipeline.finish(t_stop, status, message)
        return self.result
